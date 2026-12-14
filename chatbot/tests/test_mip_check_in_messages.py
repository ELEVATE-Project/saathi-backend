"""
MIP check-in messages: the rules data (chatbot/scripts/bot_setup/mip_check_in_rules.py), the retired-rule
handling in sync_saathi_bot.py, and the check-in writer (chatbot/services/mip/check_in_messages.py).

The writer bot (/saathi-mip-check-in) writes each check-in from the MIP's state, the earlier check-ins and
the chat, so a repeated question is never sent word for word twice. With no writer bot, a gateway error,
no tool call or an unusable message, the rule's template is sent. compose_check_in never raises.
"""
import datetime
import json
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from chatbot.celery_tasks.common_chat_tasks import save_in_company_db
from chatbot.constants.constants import (
    EXTRA_CONTENT_KEY, FINISH_REASON_STOP, INITIATED_BY_AI, LLM_ROLE_SYSTEM, LLM_ROLE_USER, MIP_ARG_SUCCESS_INDICATORS,
    MIP_CHECK_IN_BOT_ROUTE_KEY, MIP_CHECK_IN_CALL_KIND, MIP_CHECK_IN_KEY, MIP_CHECK_IN_MAX_CHARS,
    MIP_CHECK_IN_SOURCE_TEMPLATE, MIP_CHECK_IN_SOURCE_WRITER, MIP_FILE_DOCX, MIP_FILE_PDF,
    MIP_HISTORY_REASON_CHECK_IN_ASKED, MIP_HISTORY_REASON_CREATED, MIP_IDS_KEY,
    MIP_INDICATOR_KEY, MIP_INDICATOR_SESSION_KEY, MIP_INDICATOR_TAG_KEY, MIP_TAG_GENERATED, MIP_OTHER_PARAMS_KEY, MIP_READY_MESSAGE,
    MIP_RULE_ASK_START_DATE, QUICK_REPLY_CHIPS_KEY,
)
from chatbot.constants.messages import MIP_MSG_CHECK_IN_END_DATE_QUESTION
from chatbot.models import ChatSession, ChatStatus, CompanyChat, Flow, Mip, MipCheckInRule, MipStory
from chatbot.models.enums import MipStoryProvider, MipStoryStatus
from chatbot.scripts.bot_setup import (
    engine, mip_check_in_bot, mip_check_in_rules, saathi_bot, saathi_media_templates, sync_saathi_bot,
)
from chatbot.services.mip import check_in_engine, check_in_messages
from chatbot.services.mip.check_in_messages import PreviousCheckIn, check_in_extra_content, compose_check_in
from chatbot.services.mip.creation import render_rule_message
from chatbot.services.response_handlers.common_handler import CommonResponseHandler
from chatbot.tests.fixtures import (
    COMPLETE_MIP_ARGUMENTS, MIP_FILES, SAATHI_BOT_ROUTE, SAATHI_FLOW, USERID_A, make_bot, make_company,
    make_profiles, make_session,
)

SESSION = 'check-in-session'
OTHER_SESSION = 'check-in-other-session'
GATEWAY = 'chatbot.services.mip.check_in_messages.call_llm_gateway'
RULES = {spec['code']: spec for spec in mip_check_in_rules.RULES}
DATE_QUESTIONS = ('ASK_START_DATE', 'ASK_END_DATE')


def written(message, name='write_check_in', usage=None):
    """A gateway response whose only tool call is `name` with the given message."""
    response = {'choices': [{'message': {'tool_calls': [
        {'function': {'name': name, 'arguments': json.dumps({'message': message})}},
    ]}}]}
    if usage:
        response['usage'] = usage
    return response


# ── rules data ──────────────────────────────────────────────────────────────

class CheckInRulesDataTests(SimpleTestCase):

    def test_sync_validator_accepts_the_rules(self):
        validate = sync_saathi_bot.make_validator(mip_check_in_rules, saathi_media_templates)
        self.assertEqual(validate(saathi_bot), [])

    def test_codes(self):
        self.assertEqual(set(RULES), {
            'ASK_START_DATE', 'PROGRESS_CHECK_IN', 'MIDPOINT_CHECK_IN', 'END_CHECK_IN', 'WEEKLY_CHECK_IN',
            'ASK_END_DATE', 'REPORT_REMINDER', 'REPORT_CONTINUE',
        })
        self.assertEqual(len(RULES), len(mip_check_in_rules.RULES))

    def test_start_date_reask_is_retired(self):
        self.assertEqual(mip_check_in_rules.RETIRED_CODES, ['REASK_START_DATE'])
        self.assertFalse(set(mip_check_in_rules.RETIRED_CODES) & set(RULES))

    def test_product_cadence(self):
        """code: (trigger, schedule, every_n_days, percent_of_timeline, max_asks, priority), product table 7 Dec."""
        expected = {
            'ASK_START_DATE': ('MIP_CREATED', 'EVERY_N_DAYS', 1, None, None, 10),
            'PROGRESS_CHECK_IN': ('START_DATE_SET', 'EVERY_N_DAYS', 7, None, None, 25),
            'MIDPOINT_CHECK_IN': ('START_DATE_SET', 'PERCENT_OF_TIMELINE', None, 50, 1, 20),
            'END_CHECK_IN': ('START_DATE_SET', 'PERCENT_OF_TIMELINE', None, 100, 1, 19),   # 19: beats a missed follow-up
            'WEEKLY_CHECK_IN': ('TIMELINE_ENDED', 'EVERY_N_DAYS', 3, None, None, 20),
            'ASK_END_DATE': ('COMPLETION_CLAIMED', 'EVERY_N_DAYS', 1, None, None, 30),
            'REPORT_REMINDER': ('MIP_COMPLETED', 'EVERY_N_DAYS', 7, None, None, 40),
            'REPORT_CONTINUE': ('STORY_LEFT', 'EVERY_N_DAYS', 7, None, None, 40),
        }
        for code, values in expected.items():
            spec = RULES[code]
            actual = (spec['trigger'], spec['schedule_type'], spec['every_n_days'], spec['percent_of_timeline'],
                      spec['max_asks'], spec['priority'])
            self.assertEqual(actual, values, code)
            self.assertIsNone(spec['day_offsets'], code)
            self.assertTrue(spec['is_active'], code)

    def test_date_questions_have_no_chips(self):
        for code in DATE_QUESTIONS:
            self.assertEqual(RULES[code]['quick_reply_chips'], [], code)

    def test_chips(self):
        progress = ["I'm still working on it", "I've completed it", 'I need help']
        self.assertEqual(RULES['PROGRESS_CHECK_IN']['quick_reply_chips'], progress)
        self.assertEqual(RULES['WEEKLY_CHECK_IN']['quick_reply_chips'], progress)
        self.assertEqual(RULES['MIDPOINT_CHECK_IN']['quick_reply_chips'],
                         ['Going well', "I'm facing challenges", "I've completed it"])
        self.assertEqual(RULES['END_CHECK_IN']['quick_reply_chips'], ["Yes, I've completed it", 'Not yet'])
        self.assertEqual(RULES['REPORT_REMINDER']['quick_reply_chips'], ['Share now', 'Later'])
        self.assertEqual(RULES['REPORT_CONTINUE']['quick_reply_chips'], ['Continue', 'Later'])

    def test_first_start_date_question_keeps_its_wording(self):
        """Sent right under the download card, so it says 'this MIP' instead of repeating the title."""
        self.assertEqual(RULES['ASK_START_DATE']['message_template'],
                         'When would you like to start working on this MIP?')

    def test_saathi_bot_names_the_writer_bot(self):
        self.assertEqual(saathi_bot.OTHER_PARAMS[MIP_OTHER_PARAMS_KEY][MIP_CHECK_IN_BOT_ROUTE_KEY],
                         mip_check_in_bot.ROUTE)

    def test_writer_bot_tool_matches_the_service(self):
        function = mip_check_in_bot.TOOL_CONTEXT['tools'][0]['function']
        self.assertEqual(function['name'], 'write_check_in')
        self.assertEqual(function['parameters']['required'], ['message'])


# ── sync: retired rules ─────────────────────────────────────────────────────

class RetiredRuleSyncTests(TestCase):

    def setUp(self):
        self.company = make_company()
        self.bot = make_bot(self.company)
        self.flow = Flow.objects.create(flow_name='saathi', flow_route=SAATHI_FLOW, bot=self.bot)

    def old_rule(self, code, **overrides):
        values = dict(flow=self.flow, code=code, name=code, trigger='MIP_CREATED', schedule_type='EVERY_N_DAYS',
                      every_n_days=1, priority=10, message_template='old copy', quick_reply_chips=['Today'])
        values.update(overrides)
        return MipCheckInRule.objects.create(**values)

    def sync(self):
        ctx = engine.Context(script='test_bot_setup', bot_module=None, company=self.company,
                             log=lambda *args: None, link_hints=None)
        ctx.flow_op = engine.Op('flow', f'[flow {self.flow.flow_route}]', self.flow, engine.UNCHANGED,
                                engine.PART_FLOW)
        sync_saathi_bot.make_rules_planner(mip_check_in_rules)(ctx)
        ops = [op for op in ctx.ops if op.kind == 'rule']
        engine.apply_ops(ctx, [op for op in ops if op.action in engine.CHANGES])
        for op in ops:
            if op.verify and op.action in engine.CHANGES:
                self.assertEqual(op.verify(op), [], op.label)
        return {op.label: op for op in ops}

    def test_fresh_database_gets_the_rules_and_no_retired_row(self):
        ops = self.sync()
        self.assertEqual(set(MipCheckInRule.objects.filter(flow=self.flow).values_list('code', flat=True)),
                         set(RULES))
        self.assertFalse(MipCheckInRule.objects.filter(code='REASK_START_DATE').exists())
        self.assertFalse([label for label in ops if 'REASK_START_DATE' in label])
        self.assertTrue(all(MipCheckInRule.objects.filter(flow=self.flow).values_list('is_active', flat=True)))

    def test_existing_reask_row_is_deactivated_and_kept(self):
        reask = self.old_rule('REASK_START_DATE')
        self.old_rule(MIP_RULE_ASK_START_DATE, schedule_type='DAY_OFFSETS', every_n_days=None, day_offsets=[0],
                      max_asks=1, quick_reply_chips=['Today', 'Tomorrow', 'Pick a date'])
        ops = self.sync()
        op = ops['[retired] rule REASK_START_DATE']
        self.assertEqual(op.action, engine.UPDATED)
        self.assertEqual(op.fields, ['is_active'])
        reask.refresh_from_db()
        self.assertFalse(reask.is_active)
        self.assertEqual(reask.message_template, 'old copy')   # only is_active changes
        ask = MipCheckInRule.objects.get(flow=self.flow, code=MIP_RULE_ASK_START_DATE)
        self.assertEqual((ask.schedule_type, ask.day_offsets, ask.every_n_days, ask.max_asks, ask.quick_reply_chips),
                         ('EVERY_N_DAYS', None, 1, None, []))

    def test_inactive_retired_row_is_left_alone(self):
        self.old_rule('REASK_START_DATE', is_active=False)
        ops = self.sync()
        self.assertEqual(ops['[retired] rule REASK_START_DATE'].action, engine.UNCHANGED)

    def test_second_run_changes_nothing(self):
        self.old_rule('REASK_START_DATE')
        self.sync()
        ops = self.sync()
        self.assertEqual([label for label, op in ops.items() if op.action in engine.CHANGES], [])

    def test_unmanaged_rule_is_still_reported(self):
        self.old_rule('ADMIN_ADDED_RULE')
        ops = self.sync()
        self.assertIn('[not managed] rule ADMIN_ADDED_RULE', ops)
        self.assertTrue(MipCheckInRule.objects.get(code='ADMIN_ADDED_RULE').is_active)

    def test_validator_refuses_a_code_both_managed_and_retired(self):
        module = mock.Mock(RULES=mip_check_in_rules.RULES, RETIRED_CODES=['ASK_START_DATE'],
                           FLOW_ROUTE=mip_check_in_rules.FLOW_ROUTE)
        problems = sync_saathi_bot.make_validator(module, saathi_media_templates)(saathi_bot)
        self.assertTrue(any('RETIRED_CODES' in p for p in problems), problems)


# ── writer ──────────────────────────────────────────────────────────────────

@override_settings(MIP_DEFAULT_MAX_PER_CHAT=1)
class ComposeCheckInTests(TestCase):

    def setUp(self):
        self.company = make_company()
        self.bot = make_bot(self.company, SAATHI_BOT_ROUTE, other_params={
            MIP_OTHER_PARAMS_KEY: {MIP_CHECK_IN_BOT_ROUTE_KEY: mip_check_in_bot.ROUTE},
        })
        self.writer = make_bot(self.company, mip_check_in_bot.ROUTE)
        self.writer.context = 'writer prompt'
        self.writer.tool_context = json.dumps(mip_check_in_bot.TOOL_CONTEXT)   # stored as text, like the sync
        self.writer.save()
        self.flow = Flow.objects.create(flow_name='saathi', flow_route=SAATHI_FLOW, bot=self.bot)
        self.ai, self.a, self.b = make_profiles()
        self.session = make_session(SESSION, self.a, self.bot, user_id=USERID_A)
        self.mip = self.download(self.session).mip
        self.rule = self.rule_from_file('ASK_START_DATE')

    def download(self, session):
        return CommonResponseHandler()._save_mip_if_complete(
            arguments=COMPLETE_MIP_ARGUMENTS, chat_session=session, company_bot=self.bot,
            profile_id=self.a.id, flow_name=SAATHI_FLOW, session_id=session.session, language='en',
        )

    def rule_from_file(self, code):
        spec = {k: v for k, v in RULES[code].items() if k != 'code'}
        rule, _ = MipCheckInRule.objects.get_or_create(flow=self.flow, code=code, defaults=spec)
        return rule

    def save_bot_message(self, text, extra=None, session=SESSION):
        save_in_company_db(session_id=session, profile_id=self.a.id, initiated_by=INITIATED_BY_AI, message=text,
                           chunks=None, status=ChatStatus.IN_PROGRESS,
                           other_params={EXTRA_CONTENT_KEY: extra} if extra else None)

    def save_user_message(self, text):
        save_in_company_db(session_id=SESSION, profile_id=self.a.id, initiated_by='USER', message=text,
                           chunks=None, status=ChatStatus.IN_PROGRESS)

    def compose(self, response=None, side_effect=None, rule=None, **kwargs):
        with mock.patch(GATEWAY, return_value=response, side_effect=side_effect) as gateway:
            result = compose_check_in(self.mip, rule or self.rule, **kwargs)
        return result, gateway

    def sent_input(self, gateway):
        return gateway.call_args.kwargs['messages'][-1]['content']

    # writer path

    def test_writer_message_is_used(self):
        result, gateway = self.compose(written('  Have you picked a day   to begin your homework MIP? '))
        self.assertEqual(result, ('Have you picked a day to begin your homework MIP?', [], MIP_CHECK_IN_SOURCE_WRITER))
        gateway.assert_called_once()

    def test_request_ends_with_one_user_message(self):
        _, gateway = self.compose(written('Ready to begin?'))
        kwargs = gateway.call_args.kwargs
        self.assertEqual([m['role'] for m in kwargs['messages']], [LLM_ROLE_SYSTEM, LLM_ROLE_USER])
        self.assertEqual(kwargs['messages'][0]['content'], 'writer prompt')
        self.assertEqual(kwargs['tools'], mip_check_in_bot.TOOL_CONTEXT['tools'])
        self.assertEqual(kwargs['tool_choice'], 'auto')
        self.assertEqual(kwargs['metadata']['call_kind'], MIP_CHECK_IN_CALL_KIND)
        self.assertEqual(kwargs['metadata']['session_id'], SESSION)

    def test_input_describes_the_check_in_and_the_mip(self):
        _, gateway = self.compose(written('Ready to begin?'))
        text = self.sent_input(gateway)
        for expected in ('TODAY:', 'CHECK-IN', '- code: ASK_START_DATE', '- chips: none',
                         '- reference wording: When would you like to start working on this MIP?',
                         '- already asked for this MIP: never', f'- title: {self.mip.title}',
                         '- status: plan made, no start date yet', '- start date: not given yet',
                         '- duration: 28 days', '- action steps: 0 of', 'PREVIOUS CHECK-INS (newest first)',
                         'RECENT CONVERSATION (oldest first)',
                         '- has made a celebratory report for another MIP before: no'):
            self.assertIn(expected, text)

    def test_input_has_this_mips_check_ins_and_the_chat(self):
        self.save_bot_message('When would you like to start working on this MIP?',
                              check_in_extra_content(self.mip, MIP_RULE_ASK_START_DATE, []))
        self.save_user_message('Can you give me a parents day activity?')
        self.save_bot_message('Here are three ideas for parents day.')
        self.save_bot_message('Another MIP question', {**check_in_extra_content(self.mip, 'ASK_START_DATE', []),
                                                       MIP_IDS_KEY: [self.mip.pk + 1000]})
        self.save_bot_message('Plain reply with chips', {QUICK_REPLY_CHIPS_KEY: ['Yes']})
        _, gateway = self.compose(written('Ready to begin?'))
        text = self.sent_input(gateway)
        previous = text.split('PREVIOUS CHECK-INS (newest first)\n')[1].split('\n\n')[0]
        self.assertEqual(previous.count('\n- '), 0)   # one line only
        self.assertIn('"When would you like to start working on this MIP?"', previous)
        self.assertNotIn('Another MIP question', previous)
        self.assertNotIn('Plain reply', previous)
        self.assertIn('- already asked for this MIP: 1 time', text)
        conversation = text.split('RECENT CONVERSATION (oldest first)\n')[1]
        self.assertIn('User: Can you give me a parents day activity?', conversation)
        self.assertIn('Saathi: Here are three ideas for parents day.', conversation)

    def test_other_chat_is_not_read(self):
        other = make_session(OTHER_SESSION, self.a, self.bot, user_id=USERID_A)
        self.save_bot_message('Other chat question', check_in_extra_content(self.mip, MIP_RULE_ASK_START_DATE, []),
                              session=other.session)
        _, gateway = self.compose(written('Ready to begin?'))
        self.assertNotIn('Other chat question', self.sent_input(gateway))

    def test_previous_override_and_count(self):
        previous = [PreviousCheckIn(datetime.date(2026, 12, 8), 'ASK_START_DATE', 'Shall we pick a start day?'),
                    PreviousCheckIn(datetime.date(2026, 12, 7), 'OTHER', 'Something else')]
        _, gateway = self.compose(written('Ready to begin?'), previous=previous)
        text = self.sent_input(gateway)
        self.assertIn('- 8 December 2026: "Shall we pick a start day?"', text)
        self.assertIn('- already asked for this MIP: 1 time', text)

    def test_started_mip_shows_plan_day_and_days_left(self):
        start = datetime.date(2026, 11, 20)
        self.mip.start_date = start
        self.mip.planned_end_date = start + datetime.timedelta(days=27)
        self.mip.status = 'STARTED'
        self.mip.save()
        rule = self.rule_from_file('PROGRESS_CHECK_IN')
        _, gateway = self.compose(written('How is it going?'), rule=rule, today=start + datetime.timedelta(days=14))
        text = self.sent_input(gateway)
        self.assertIn('- status: in progress', text)
        self.assertIn('- start date: 20 November 2026 (14 days ago)', text)
        self.assertIn('- today is day 15 of 28 of the plan', text)
        self.assertIn('- planned end date: 17 December 2026 (in 13 days)', text)
        self.assertIn('''- chips: "I'm still working on it", "I've completed it", "I need help"''', text)

    def test_report_before_flag(self):
        other_session = make_session(OTHER_SESSION, self.a, self.bot, user_id=USERID_A)
        other_mip = self.download(other_session).mip
        MipStory.objects.create(mip=other_mip, status=MipStoryStatus.GENERATED, provider=MipStoryProvider.MITRA,
                                language='en', captured_elements={}, files={MIP_FILE_PDF: 'https://files.test/s.pdf'},
                                generated_at=timezone.now())
        _, gateway = self.compose(written('Would you like a report?'), rule=self.rule_from_file('REPORT_REMINDER'))
        self.assertIn('- has made a celebratory report for another MIP before: yes', self.sent_input(gateway))

    def test_chips_always_come_from_the_rule(self):
        rule = self.rule_from_file('END_CHECK_IN')
        result, _ = self.compose(written('Have you completed it? Choose Yes or No.'), rule=rule)
        self.assertEqual(result.chips, ["Yes, I've completed it", 'Not yet'])
        self.assertEqual(result.source, MIP_CHECK_IN_SOURCE_WRITER)

    def test_usage_is_added_to_the_chat(self):
        self.compose(written('Ready?', usage={'input_tokens': 120, 'output_tokens': 30, 'total_tokens': 150}))
        usage = ChatSession.objects.get(session=SESSION).other_params['usage']
        self.assertEqual((usage['total_input_tokens'], usage['total_output_tokens']), (120, 30))

    # fallbacks

    def assert_template(self, result):
        self.assertEqual(result, ('When would you like to start working on this MIP?', [],
                                  MIP_CHECK_IN_SOURCE_TEMPLATE))

    def test_no_writer_route_uses_the_template(self):
        self.bot.other_params = None
        self.bot.save()
        result, gateway = self.compose(written('Ready?'))
        self.assert_template(result)
        gateway.assert_not_called()

    def test_missing_writer_bot_uses_the_template(self):
        self.writer.delete()
        result, gateway = self.compose(written('Ready?'))
        self.assert_template(result)
        gateway.assert_not_called()

    def test_gateway_failures_use_the_template(self):
        for response, side_effect in ((None, None), ({}, None), (None, RuntimeError('boom')),
                                      ({'choices': [{'message': {'content': 'Ready to begin?'}}]}, None),
                                      (written('Ready?', name='other_tool'), None)):
            with self.subTest(response=response, side_effect=side_effect):
                result, _ = self.compose(response, side_effect=side_effect)
                self.assert_template(result)

    def test_unusable_messages_use_the_template(self):
        for message in ('', '   ', 'x' * (MIP_CHECK_IN_MAX_CHARS + 1), 'When will you start your {title} MIP?'):
            with self.subTest(message=message[:30]):
                result, _ = self.compose(written(message))
                self.assert_template(result)

    def test_broken_arguments_use_the_template(self):
        response = {'choices': [{'message': {'tool_calls': [
            {'function': {'name': 'write_check_in', 'arguments': '{not json'}}]}}]}
        result, _ = self.compose(response)
        self.assert_template(result)

    def test_title_fills_the_fallback_template(self):
        self.bot.other_params = None
        self.bot.save()
        result, _ = self.compose(rule=self.rule_from_file('PROGRESS_CHECK_IN'))
        self.assertEqual(result.text, f'How is your MIP on {self.mip.title} going? Are you still working on it?')

    def test_word_for_word_repeat_is_logged(self):
        previous = [PreviousCheckIn(datetime.date(2026, 12, 8), 'ASK_START_DATE', 'Ready to begin?')]
        with self.assertLogs('django', level='WARNING') as logs:
            result, _ = self.compose(written('ready to  begin?'), previous=previous)
        self.assertEqual(result.source, MIP_CHECK_IN_SOURCE_WRITER)
        self.assertTrue(any('repeats an earlier check-in' in line for line in logs.output))

    # saved dates in the template ({start_date}, {end_date})

    def start(self, start=datetime.date(2026, 11, 20)):
        self.mip.start_date = start
        self.mip.planned_end_date = start + datetime.timedelta(days=27)
        self.mip.status = 'STARTED'
        self.mip.save()

    def progress_rule(self, template):
        rule = self.rule_from_file('PROGRESS_CHECK_IN')
        rule.message_template = template
        return rule

    def test_saved_start_date_fills_the_writer_reference_and_the_fallback(self):
        self.start()
        rule = self.progress_rule('You started on {start_date}. How is it going?')
        filled = 'You started on 20 November 2026. How is it going?'
        result, gateway = self.compose(written('How is the plan going?'), rule=rule)
        self.assertEqual(result.source, MIP_CHECK_IN_SOURCE_WRITER)
        self.assertIn(f'- reference wording: {filled}', self.sent_input(gateway))
        result, _ = self.compose(None, rule=rule)   # gateway gives nothing: fallback
        self.assertEqual(result, (filled, RULES['PROGRESS_CHECK_IN']['quick_reply_chips'], MIP_CHECK_IN_SOURCE_TEMPLATE))

    def test_saved_end_date_and_both_dates_fill_the_fallback(self):
        self.mip.start_date, self.mip.end_date = datetime.date(2026, 11, 5), datetime.date(2026, 12, 4)
        self.mip.status = 'COMPLETED'
        self.mip.save()
        self.bot.other_params = None   # no writer: the template is sent
        self.bot.save()
        rule = self.rule_from_file('REPORT_REMINDER')
        for template, expected in (
                ('You completed it on {end_date}.', 'You completed it on 4 December 2026.'),
                ('From {start_date} to {end_date}: how did {title} go?',
                 f'From 5 November 2026 to 4 December 2026: how did {self.mip.title} go?')):
            with self.subTest(template=template):
                rule.message_template = template
                result, gateway = self.compose(rule=rule)
                self.assertEqual((result.text, result.source), (expected, MIP_CHECK_IN_SOURCE_TEMPLATE))
                gateway.assert_not_called()

    def test_date_not_saved_leaves_it_to_the_writer(self):
        """{start_date} before a start date, {end_date} before completion: never 'You started on .'."""
        rule = self.progress_rule('You started on {start_date}. How is it going?')
        with self.assertLogs('django', level='WARNING') as logs:
            result, gateway = self.compose(written('Have you picked a day to begin?'), rule=rule)
        self.assertEqual(result, ('Have you picked a day to begin?', RULES['PROGRESS_CHECK_IN']['quick_reply_chips'],
                                  MIP_CHECK_IN_SOURCE_WRITER))
        text = self.sent_input(gateway)
        self.assertIn('- reference wording: \n', text)
        self.assertNotIn('started on .', text)
        self.assertTrue(any('names {start_date}' in line and 'template not used' in line for line in logs.output))

    def test_date_not_saved_and_no_writer_message_gives_no_text(self):
        self.start()   # a start date, but no end date
        rule = self.progress_rule('Your plan ended on {end_date}. How did it go?')
        for response, side_effect in ((None, None), (None, RuntimeError('boom')), (written('{end_date}?'), None)):
            with self.subTest(response=response, side_effect=side_effect), self.assertLogs('django', level='WARNING'):
                result, _ = self.compose(response, side_effect=side_effect, rule=rule)
                self.assertEqual((result.text, result.source), ('', MIP_CHECK_IN_SOURCE_TEMPLATE))

    # the completion-date question (ASK_END_DATE): a date-free question when its template can't be used

    END_DATE_TEMPLATE = 'Saved date: {end_date}. On which date did you complete your {title} MIP?'

    def claim(self):
        """Started, and the user said it is complete: no completion date can be saved before it is completed."""
        self.start()
        self.mip.completion_reported_on = datetime.date(2026, 12, 10)
        self.mip.save()

    def end_rule(self, template):
        rule = self.rule_from_file('ASK_END_DATE')
        rule.message_template = template
        return rule

    def date_free(self):
        return f'When did you complete your {self.mip.title} MIP? An approximate date is fine.'

    def test_date_free_question_text(self):
        self.assertEqual(MIP_MSG_CHECK_IN_END_DATE_QUESTION.format(title=self.mip.title), self.date_free())

    def test_completion_date_question_naming_end_date_without_a_writer_is_date_free(self):
        self.claim()
        self.bot.other_params = None   # template-only mode
        self.bot.save()
        with self.assertLogs('django', level='WARNING') as logs:
            result, gateway = self.compose(rule=self.end_rule(self.END_DATE_TEMPLATE))
        self.assertEqual(result, (self.date_free(), [], MIP_CHECK_IN_SOURCE_TEMPLATE))
        self.assertNotIn('{', result.text)
        self.assertNotIn('Saved date', result.text)
        gateway.assert_not_called()
        self.assertTrue(any('names {end_date}' in line for line in logs.output))
        self.assertTrue(any('date-free completion-date question used' in line for line in logs.output))

    def test_completion_date_question_with_a_writer_gets_the_date_free_reference(self):
        self.claim()
        with self.assertLogs('django', level='WARNING'):
            result, gateway = self.compose(written('Congratulations! On which day did you finish it?'),
                                           rule=self.end_rule(self.END_DATE_TEMPLATE))
        self.assertEqual(result, ('Congratulations! On which day did you finish it?', [], MIP_CHECK_IN_SOURCE_WRITER))
        text = self.sent_input(gateway)
        self.assertIn(f'- reference wording: {self.date_free()}\n', text)
        self.assertNotIn('Saved date', text)

    def test_completion_date_question_falls_back_to_the_date_free_question_when_the_writer_fails(self):
        self.claim()
        rule = self.end_rule(self.END_DATE_TEMPLATE)
        cases = {
            'no response': (None, None),
            'gateway raises': (None, RuntimeError('gateway down')),
            'placeholder left': (written('Did you finish on {end_date}?'), None),
            'too long': (written('x' * (MIP_CHECK_IN_MAX_CHARS + 1)), None),
            'no write_check_in call': (written('On which day?', name='other_tool'), None),
        }
        for name, (response, side_effect) in cases.items():
            with self.subTest(name), self.assertLogs('django', level='WARNING'):
                result, gateway = self.compose(response, side_effect=side_effect, rule=rule)
                self.assertEqual(result, (self.date_free(), [], MIP_CHECK_IN_SOURCE_TEMPLATE))
                gateway.assert_called_once()

    def test_completion_date_question_with_a_broken_or_empty_template_is_date_free(self):
        self.claim()
        self.bot.other_params = None
        self.bot.save()
        for template in ('On which date did you complete it? {end_date', '', '   '):
            with self.subTest(template=template), self.assertLogs('django', level='WARNING'):
                result, _ = self.compose(rule=self.end_rule(template))
                self.assertEqual((result.text, result.source), (self.date_free(), MIP_CHECK_IN_SOURCE_TEMPLATE))

    def test_shipped_completion_date_template_is_unchanged(self):
        self.claim()
        self.bot.other_params = None
        self.bot.save()
        result, _ = self.compose(rule=self.rule_from_file('ASK_END_DATE'))
        self.assertEqual(result, (RULES['ASK_END_DATE']['message_template'].format(title=self.mip.title), [],
                                  MIP_CHECK_IN_SOURCE_TEMPLATE))

    def test_other_rules_naming_a_date_not_saved_still_give_no_text(self):
        """Only the completion-date question gets the date-free question; the others behave as before."""
        self.bot.other_params = None
        self.bot.save()
        start_rule = self.rule_from_file(MIP_RULE_ASK_START_DATE)
        start_rule.message_template = 'You start on {start_date}. When would you like to start?'
        for rule in (start_rule, self.progress_rule('You completed it on {end_date}?')):
            with self.subTest(rule.code), self.assertLogs('django', level='WARNING'):
                result, _ = self.compose(rule=rule)
                self.assertEqual((result.text, result.source), ('', MIP_CHECK_IN_SOURCE_TEMPLATE))


class RuleTemplateRenderTests(SimpleTestCase):
    """creation.render_rule_message: {title}, and the MIP's saved start and completion dates written out."""

    def render(self, template, **fields):
        return render_rule_message(template, Mip(title='Reading, School A', **fields))

    def test_dates_are_written_out(self):
        for day, written_day in ((datetime.date(2027, 1, 1), '1 January 2027'),
                                 (datetime.date(2026, 12, 31), '31 December 2026'),
                                 (datetime.date(2028, 2, 29), '29 February 2028'),
                                 (datetime.date(2026, 9, 9), '9 September 2026')):
            with self.subTest(day=day):
                self.assertEqual(self.render('Started {start_date}, done {end_date}.', start_date=day, end_date=day),
                                 f'Started {written_day}, done {written_day}.')

    def test_end_date_is_the_completion_day_not_the_planned_end(self):
        with self.assertLogs('django', level='WARNING'):
            self.assertEqual(self.render('Done on {end_date}.', start_date=datetime.date(2026, 11, 5),
                                         planned_end_date=datetime.date(2026, 12, 2)), '')

    def test_a_date_not_saved_gives_no_text(self):
        for template, fields in (('You started on {start_date}. How is it going?', {}),
                                 ('{title}: {end_date}', {'start_date': datetime.date(2026, 11, 5)}),
                                 ('From {start_date} to {end_date}.', {'end_date': datetime.date(2026, 12, 4)})):
            with self.subTest(template=template), self.assertLogs('django', level='WARNING'):
                self.assertEqual(self.render(template, **fields), '')

    def test_templates_without_dates_are_unchanged(self):
        self.assertEqual(self.render('How is your MIP on {title} going?'),
                         'How is your MIP on Reading, School A going?')
        self.assertEqual(self.render('When would you like to start working on this MIP?'),
                         'When would you like to start working on this MIP?')
        self.assertEqual(render_rule_message('On {title}?', Mip(title=None)), 'On ?')
        self.assertEqual(self.render(None), '')

    def test_unknown_and_broken_placeholders_behave_as_before(self):
        self.assertEqual(self.render('Hi {name}, {title}'), 'Hi , Reading, School A')
        self.assertEqual(self.render('Started {start_date', start_date=datetime.date(2026, 11, 5)),
                         'Started {start_date')


# ── the first start-date question ───────────────────────────────────────────

HANDLER = 'chatbot.services.response_handlers.common_handler'
DELIVERY = 'chatbot.services.mip.delivery'   # translates, saves and sends the start-date question
MEDIA = 'chatbot.utils.media_preview.media_creation'


@override_settings(MIP_DEFAULT_MAX_PER_CHAT=1)
class StartDateQuestionSavedTests(TestCase):
    """
    The MIP is saved with its first question (ASK_START_DATE, due today), and that ask is claimed through
    the check-in engine right after creation (BE-03b), so the next question is ASK_START_DATE tomorrow.
    The question is then translated, saved, then sent, each step on its own: a failed live send must
    still leave it (and its MIP and indicator) in the chat.
    """

    def setUp(self):
        self.company = make_company()
        self.bot = make_bot(self.company)
        self.flow = Flow.objects.create(flow_name='saathi', flow_route=SAATHI_FLOW, bot=self.bot)
        spec = {k: v for k, v in RULES[MIP_RULE_ASK_START_DATE].items() if k != 'code'}
        MipCheckInRule.objects.create(flow=self.flow, code=MIP_RULE_ASK_START_DATE, **spec)
        self.ai, self.a, self.b = make_profiles()
        self.session = make_session(SESSION, self.a, self.bot, user_id=USERID_A)
        self.handler = CommonResponseHandler()

    def followup(self):
        return self.handler._save_mip_if_complete(
            arguments=COMPLETE_MIP_ARGUMENTS, chat_session=self.session, company_bot=self.bot,
            profile_id=self.a.id, flow_name=SAATHI_FLOW, session_id=SESSION, language='en',
        )

    def ask(self, followup, language='en'):
        self.handler._send_mip_start_date_question(followup, chat_session=self.session, company_bot=self.bot,
                                                   session_id=SESSION, channel_name='channel', language=language,
                                                   profile_id=self.a.id)

    def saved_question(self):
        return CompanyChat.objects.get(session=SESSION, **{f'other_params__{EXTRA_CONTENT_KEY}__has_key': MIP_CHECK_IN_KEY})

    def assert_saved_with_its_mip(self, row, followup):
        extra = row.other_params[EXTRA_CONTENT_KEY]
        self.assertEqual(extra[MIP_CHECK_IN_KEY], MIP_RULE_ASK_START_DATE)
        self.assertEqual(extra[MIP_IDS_KEY], [followup.mip.pk])
        self.assertEqual(extra[MIP_INDICATOR_KEY],
                         {MIP_INDICATOR_SESSION_KEY: SESSION, MIP_INDICATOR_TAG_KEY: MIP_TAG_GENERATED})
        self.assertEqual(check_in_messages.previous_check_ins(followup.mip)[0].code, MIP_RULE_ASK_START_DATE)

    def test_question_is_saved_as_an_ask_start_date_check_in_without_chips(self):
        followup = self.followup()
        self.assertEqual(followup.question, ('When would you like to start working on this MIP?', []))
        with mock.patch(f'{DELIVERY}.send_bot_message') as send:
            self.ask(followup)
        row = self.saved_question()
        extra = row.other_params[EXTRA_CONTENT_KEY]
        self.assertEqual(extra[QUICK_REPLY_CHIPS_KEY], [])
        self.assert_saved_with_its_mip(row, followup)
        self.assertIsNone(row.translated_message)
        # Tagged with its chat and profile, so a socket that has moved to another chat drops it.
        send.assert_called_once_with('channel', followup.question[0], FINISH_REASON_STOP,
                                     self.session.current_step, extra, session_id=SESSION, profile_id=self.a.id)

    def test_first_question_naming_a_date_not_saved_is_not_sent_or_claimed(self):
        """A new MIP has no start date: the chat-open sender asks it later, written by the writer."""
        MipCheckInRule.objects.filter(code=MIP_RULE_ASK_START_DATE).update(
            message_template='Your MIP starts on {start_date}. When would you like to start?')
        with self.assertLogs('django', level='WARNING') as logs:
            followup = self.followup()
        self.assertTrue(followup.created)
        self.assertIsNone(followup.question)
        mip = Mip.objects.get(pk=followup.mip.pk)
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count, mip.last_check_in_at),
                         (MIP_RULE_ASK_START_DATE, timezone.localdate(), 0, None))
        self.assertTrue(any('names {start_date}' in line for line in logs.output))
        self.assertTrue(any('has an empty message' in line for line in logs.output))

    def test_failed_send_still_saves_the_question(self):
        followup = self.followup()
        with mock.patch(f'{DELIVERY}.send_bot_message', side_effect=RuntimeError('channel full')), \
                self.assertLogs('django', level='ERROR') as logs:
            self.ask(followup)   # does not raise
        self.assert_saved_with_its_mip(self.saved_question(), followup)
        self.assertTrue(any('sending the start-date question' in line for line in logs.output))

    def test_failed_send_keeps_the_translation(self):
        followup = self.followup()
        translated = {'status': 200, 'content': 'आप इस MIP पर कब से काम शुरू करना चाहेंगे?'}
        with mock.patch('chatbot.celery_tasks.handle_message.text_translate_provider', return_value=translated), \
                mock.patch(f'{DELIVERY}.send_bot_message', side_effect=RuntimeError('channel full')), \
                self.assertLogs('django', level='ERROR'):
            self.ask(followup, language='hi')
        row = self.saved_question()
        self.assertEqual(row.message, followup.question[0])
        self.assertEqual(row.translated_message, translated['content'])
        self.assert_saved_with_its_mip(row, followup)

    def test_translated_question_is_sent_translated(self):
        followup = self.followup()
        translated = {'status': 200, 'content': 'हिंदी प्रश्न'}
        with mock.patch('chatbot.celery_tasks.handle_message.text_translate_provider', return_value=translated), \
                mock.patch(f'{DELIVERY}.send_bot_message') as send:
            self.ask(followup, language='hi')
        self.assertEqual(send.call_args.args[1], translated['content'])
        self.assertEqual(self.saved_question().translated_message, translated['content'])

    def test_failed_translation_saves_and_sends_english(self):
        followup = self.followup()
        with mock.patch(f'{DELIVERY}.translate_bot_message', side_effect=RuntimeError('db down')), \
                mock.patch(f'{DELIVERY}.send_bot_message') as send, \
                self.assertLogs('django', level='ERROR'):
            self.ask(followup, language='hi')
        row = self.saved_question()
        self.assertIsNone(row.translated_message)
        self.assert_saved_with_its_mip(row, followup)
        self.assertEqual(send.call_args.args[1], followup.question[0])

    def test_failed_save_still_sends(self):
        followup = self.followup()
        with mock.patch(f'{DELIVERY}.save_in_company_db', side_effect=RuntimeError('db down')), \
                mock.patch(f'{DELIVERY}.send_bot_message') as send, \
                self.assertLogs('django', level='ERROR') as logs:
            self.ask(followup)
        send.assert_called_once()
        self.assertTrue(any('saving the start-date question' in line for line in logs.output))

    # ── through the download_file tool ──

    def download(self):
        rendered = lambda url: {'success': True, 'media_url': url, 'file_name': 'plan'}  # noqa: E731
        response = {'function_call': {'name': 'download_file', 'arguments': json.dumps(
            {**COMPLETE_MIP_ARGUMENTS, 'filename': 'plan', 'bot_message': 'Your plan is ready.'})}}
        with mock.patch(f'{MEDIA}.render_template_to_pdf', return_value=rendered(MIP_FILES[MIP_FILE_PDF])), \
                mock.patch(f'{MEDIA}.render_docx_from_template', return_value=rendered(MIP_FILES[MIP_FILE_DOCX])), \
                mock.patch(f'{HANDLER}.translate_and_send_message', return_value=None) as send_download:
            reply = self.handler._handle_freeflow_function_call(
                response, self.session, None, company_bot=self.bot, session_id=SESSION, channel_name='channel',
                language='en', profile_id=self.a.id,
            )
        return reply, send_download

    def test_download_message_carries_the_mip_indicator(self):
        with mock.patch(f'{DELIVERY}.send_bot_message'):
            reply, send_download = self.download()
        self.assertEqual(reply, MIP_READY_MESSAGE)
        rows = list(CompanyChat.objects.filter(session=SESSION).order_by('created_at', 'id'))
        self.assertEqual(len(rows), 2)
        download_extra = rows[0].other_params[EXTRA_CONTENT_KEY]
        mip_pk = rows[1].other_params[EXTRA_CONTENT_KEY][MIP_IDS_KEY][0]
        self.assertEqual(download_extra['download']['pdf_url'], MIP_FILES[MIP_FILE_PDF])
        self.assertEqual(download_extra[MIP_IDS_KEY], [mip_pk])
        self.assertEqual(download_extra[MIP_INDICATOR_KEY],
                         {MIP_INDICATOR_SESSION_KEY: SESSION, MIP_INDICATOR_TAG_KEY: MIP_TAG_GENERATED})
        self.assertNotIn(MIP_CHECK_IN_KEY, download_extra)   # not counted as a check-in
        self.assertEqual(send_download.call_args.kwargs['extra_content'], download_extra)
        self.assertEqual(rows[1].other_params[EXTRA_CONTENT_KEY][MIP_CHECK_IN_KEY], MIP_RULE_ASK_START_DATE)

    def test_failed_question_send_after_download_leaves_question_and_indicator(self):
        """The issue's case: the download is saved, then the question's live send fails."""
        with mock.patch(f'{DELIVERY}.send_bot_message', side_effect=RuntimeError('channel full')), \
                self.assertLogs('django', level='ERROR'):
            reply, _ = self.download()
        self.assertEqual(reply, MIP_READY_MESSAGE)
        download_row, question_row = CompanyChat.objects.filter(session=SESSION).order_by('created_at', 'id')
        mip = Mip.objects.get(chat_session=self.session)
        download_extra = download_row.other_params[EXTRA_CONTENT_KEY]
        question_extra = question_row.other_params[EXTRA_CONTENT_KEY]
        self.assertEqual(download_extra[MIP_IDS_KEY], [mip.pk])
        self.assertEqual(download_extra[MIP_INDICATOR_KEY],
                         {MIP_INDICATOR_SESSION_KEY: SESSION, MIP_INDICATOR_TAG_KEY: MIP_TAG_GENERATED})
        self.assertEqual(question_extra[MIP_CHECK_IN_KEY], MIP_RULE_ASK_START_DATE)
        self.assertEqual(question_extra[MIP_IDS_KEY], [mip.pk])
        self.assertEqual(question_row.message, 'When would you like to start working on this MIP?')

    # ── BE-03b: the first question and its claimed ask ──

    def mip(self):
        return Mip.objects.select_related('next_check_in_rule').get(chat_session=self.session)

    def test_after_the_question_the_next_one_is_ask_start_date_tomorrow(self):
        with mock.patch(f'{DELIVERY}.send_bot_message'):
            self.ask(self.followup())
        mip = self.mip()
        self.assertEqual(mip.next_check_in_rule.code, MIP_RULE_ASK_START_DATE)
        self.assertEqual(mip.next_check_in_on, timezone.localdate() + datetime.timedelta(days=1))
        self.assertEqual(mip.check_in_count, 1)
        self.assertIsNotNone(mip.last_check_in_at)

    def test_history_shows_ask_start_date_was_set_first(self):
        with mock.patch(f'{DELIVERY}.send_bot_message'):
            self.ask(self.followup())
        first, second = self.mip().history.order_by('history_date', 'history_id')
        today = timezone.localdate()
        self.assertEqual((first.history_change_reason, first.next_check_in_rule.code, first.next_check_in_on),
                         (MIP_HISTORY_REASON_CREATED, MIP_RULE_ASK_START_DATE, today))
        self.assertEqual((second.history_change_reason, second.next_check_in_rule.code, second.next_check_in_on),
                         (MIP_HISTORY_REASON_CHECK_IN_ASKED, MIP_RULE_ASK_START_DATE,
                          today + datetime.timedelta(days=1)))

    def test_ask_is_claimed_before_anything_is_sent(self):
        order = []
        real_claim, real_save = check_in_engine.record_check_in_ask, save_in_company_db

        def claim(*args, **kwargs):
            order.append('claim')
            return real_claim(*args, **kwargs)

        def save(*args, **kwargs):
            extra = (kwargs.get('other_params') or {}).get(EXTRA_CONTENT_KEY) or {}
            order.append(f"save {extra.get(MIP_CHECK_IN_KEY, 'download')}")
            return real_save(*args, **kwargs)

        with mock.patch.object(check_in_engine, 'record_check_in_ask', side_effect=claim), \
                mock.patch(f'{HANDLER}.save_in_company_db', side_effect=save), \
                mock.patch(f'{DELIVERY}.save_in_company_db', side_effect=save), \
                mock.patch(f'{DELIVERY}.send_bot_message', side_effect=lambda *a, **k: order.append('send question')):
            self.download()
        self.assertEqual(order, ['claim', 'save download', f'save {MIP_RULE_ASK_START_DATE}', 'send question'])

    def test_failed_save_and_send_still_count_the_ask(self):
        followup = self.followup()
        with mock.patch(f'{DELIVERY}.save_in_company_db', side_effect=RuntimeError('db down')), \
                mock.patch(f'{DELIVERY}.send_bot_message', side_effect=RuntimeError('channel full')), \
                self.assertLogs('django', level='ERROR'):
            self.ask(followup)
        mip = self.mip()
        self.assertEqual((mip.check_in_count, mip.next_check_in_on),
                         (1, timezone.localdate() + datetime.timedelta(days=1)))

    def test_already_claimed_question_is_not_sent_again(self):
        with mock.patch.object(check_in_engine, 'record_check_in_ask', return_value=None), \
                mock.patch(f'{DELIVERY}.send_bot_message') as send:
            self.download()
        send.assert_not_called()
        self.assertEqual(CompanyChat.objects.filter(session=SESSION).count(), 1)   # the download message only

    def test_failed_claim_still_sends_the_question(self):
        with mock.patch.object(check_in_engine, 'record_check_in_ask', side_effect=RuntimeError('lock timeout')), \
                mock.patch(f'{DELIVERY}.send_bot_message') as send, \
                self.assertLogs('django', level='ERROR') as logs:
            self.download()
        send.assert_called_once()
        self.assertTrue(any('recording the start-date ask' in line for line in logs.output))
        mip = self.mip()
        self.assertEqual((mip.check_in_count, mip.next_check_in_on), (0, timezone.localdate()))   # still due today

    def test_second_claim_the_same_day_finds_nothing(self):
        followup = self.followup()
        self.assertIsNone(check_in_engine.record_check_in_ask(followup.mip.pk, MIP_RULE_ASK_START_DATE))

    def test_knowledge_and_partial_downloads_are_unchanged(self):
        partial = {k: v for k, v in COMPLETE_MIP_ARGUMENTS.items() if k != MIP_ARG_SUCCESS_INDICATORS}
        self.assertNotEqual(partial, COMPLETE_MIP_ARGUMENTS)
        knowledge = {'filename': 'notes', 'knowledge_content': 'Reading strategies'}
        for arguments in (knowledge, partial):
            with self.assertNumQueries(0):
                followup = self.handler._save_mip_if_complete(
                    arguments=arguments, chat_session=self.session, company_bot=self.bot, profile_id=self.a.id,
                    flow_name=SAATHI_FLOW, session_id=SESSION, language='en',
                )
            self.assertIsNone(followup)
        self.assertFalse(Mip.objects.exists())

    def test_without_the_rule_the_mip_has_no_question(self):
        MipCheckInRule.objects.filter(flow=self.flow).delete()
        with self.assertLogs('django', level='ERROR'):
            followup = self.followup()
        self.assertIsNone(followup.question)
        mip = self.mip()
        self.assertEqual((mip.next_check_in_rule, mip.next_check_in_on, mip.check_in_count), (None, None, 0))
