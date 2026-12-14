"""
BE-05: MIP check-ins sent when a chat opens (chatbot/services/mip/due_check_ins.py).

Two deliveries, one sender:
- the WebSocket authenticate of an existing chat, which queues mip_tasks.send_due_mip_messages; the
  task sends the check-in (only when the chat is quiet and the task wasn't stale in the queue), then a
  mip_check_ins_done frame; the first message on that socket waits for it. The current frontend asks the
  history API with ?mip_check_ins=socket, which writes nothing and says whether one is due;
- the chat-history API without that parameter (older frontends: first page, chat quiet for a while),
  which writes it so it comes back as the latest message.

Each due question is claimed through the check-in engine, written, saved with
extra_content {quick_reply_chips, mip_ids, check_in} and (with a socket) sent; the engine then
moves the MIP to its next question. At most one ask per MIP per day. Report check-ins wait for
settings.MIP_SEND_STORY_CHECK_INS. No LLM is called: no writer bot is set, so the rule template is used.
"""
import asyncio
import datetime
import json
import os
import time
from unittest import mock

import jwt
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from chatbot.celery_tasks.common_chat_tasks import save_in_company_db
from chatbot.celery_tasks.mip_tasks import send_due_mip_messages
from chatbot.constants.constants import (
    CHAT_HISTORY_CHECK_IN_DUE_KEY, CHAT_HISTORY_CHECK_INS_PARAM, CHAT_HISTORY_CHECK_INS_SOCKET,
    CHAT_HISTORY_LATEST_ID_KEY, EXTRA_CONTENT_KEY, FINISH_REASON_STOP, INITIATED_BY_AI,
    MIP_CHECK_IN_MAX_QUEUE_WAIT_SECONDS, MIP_CHECK_IN_KEY, MIP_CHECK_IN_WRITING_SECONDS, MIP_FILE_DOCX, MIP_FILE_PDF,
    MIP_HISTORY_REASON_ADMIN_EDITED, MIP_HISTORY_REASON_CHECK_IN_ASKED, MIP_HISTORY_REASON_CHECK_INS_RECALCULATED,
    MIP_HISTORY_REASON_CHECK_INS_SCHEDULED, MIP_IDS_KEY, MIP_RULE_ASK_START_DATE, QUICK_REPLY_CHIPS_KEY,
    MIP_CHECK_IN_BOT_ROUTE_KEY, MIP_CHECK_IN_MAX_CHARS, MIP_CHECK_IN_SOURCE_TEMPLATE, MIP_HISTORY_REASON_CHECK_IN_CLAIMED,
    MIP_HISTORY_REASON_CHECK_IN_RELEASED, MIP_OTHER_PARAMS_KEY,
    WS_CHANNEL_PROFILE_KEY, WS_CHANNEL_SESSION_KEY, WS_CHANNEL_TYPE_MIP_CHECK_INS_DONE, WS_EVENT_MIP_CHECK_INS_DONE,
)
from chatbot.constants.messages import MIP_MSG_CHECK_IN_END_DATE_QUESTION
from chatbot.models import ChatStatus, CompanyChat, Flow, Mip, MipCheckInRule, MipDetails
from chatbot.models.enums import MipCheckInTrigger, MipStatus
from chatbot.scripts.bot_setup import mip_check_in_bot, mip_check_in_rules
from chatbot.services.mip import check_in_engine
from chatbot.services.mip.check_in_engine import RuleAsks, check_in_asks, counted_on_delivery, record_check_in_ask
from chatbot.services.mip.check_in_messages import CheckInMessage, check_in_extra_content
from chatbot.services.mip.completion import complete_mip
from chatbot.services.mip.creation import build_mip_content, create_mip_from_download
from chatbot.services.mip.delivery import send_check_ins_done
from chatbot.services.mip.due_check_ins import (
    chat_was_quiet, check_ins_being_written, due_mips, has_due_check_in, send_due_check_ins,
)
from chatbot.services.mip.start_date import format_day, save_start_date
from chatbot.services.response_handlers.common_handler import CommonResponseHandler
from chatbot.tests.consumer_base import ConsumerTestCase
from chatbot.tests.test_mip_admin import change_form_data, change_url
from chatbot.tests.test_mip_check_in_messages import written
from chatbot.tests.fixtures import (
    COMPLETE_MIP_ARGUMENTS, MIP_FILES, SAATHI_FLOW, USERID_A, USERID_B, make_bot, make_company, make_profiles, make_session,
)

SESSION = 'due-check-in-session'
OTHER_SESSION = 'due-check-in-other-session'
DELIVERY = 'chatbot.services.mip.delivery'
DUE = 'chatbot.services.mip.due_check_ins'
TASKS = 'chatbot.celery_tasks.mip_tasks'
CHANNEL = 'test-channel'
TRANSLATE = 'chatbot.celery_tasks.handle_message.text_translate_provider'
JWT_KEY = 'test-signing-key-for-be05-only-0123456789abcdef'
RULE_SPECS = {spec['code']: spec for spec in mip_check_in_rules.RULES}


def make_rules(flow):
    return {code: MipCheckInRule.objects.create(flow=flow, **spec) for code, spec in RULE_SPECS.items()}


def make_mip(session, profile, user_id, *, rule, due_on, last_asked=None, created=None, **fields):
    """A MIP in `session` whose next question is `rule`, due on `due_on`."""
    mip = Mip.objects.create(profile=profile, user_id=user_id, chat_session=session, company=session.company_bot.company,
                             title='Reading, School A', next_check_in_rule=rule, next_check_in_on=due_on,
                             last_check_in_at=last_asked, **fields)
    MipDetails.objects.create(mip=mip, goal='g', objective='o', duration_days=30,
                              action_steps=[{'action': 'a', 'week': '1', 'status': 'PENDING'}],
                              success_indicators=[], language='en',
                              files={MIP_FILE_PDF: MIP_FILES[MIP_FILE_PDF], MIP_FILE_DOCX: MIP_FILES[MIP_FILE_DOCX]})
    if created:
        Mip.objects.filter(pk=mip.pk).update(created_at=created)
        mip.refresh_from_db()
    return mip


def check_in_rows(session=SESSION):
    return CompanyChat.objects.filter(
        session=session, **{f'other_params__{EXTRA_CONTENT_KEY}__has_key': MIP_CHECK_IN_KEY}).order_by('id')


def save_check_in(mip, profile, code=MIP_RULE_ASK_START_DATE):
    """The check-in row another socket's task saves for `mip`."""
    save_in_company_db(session_id=mip.chat_session.session, profile_id=profile.id, initiated_by=INITIATED_BY_AI,
                       message='asked', chunks=None, status=ChatStatus.IN_PROGRESS, translated_message=None,
                       stage=None, other_params={EXTRA_CONTENT_KEY: check_in_extra_content(mip, code, [])})


class _DueMipMixin:
    """A Saathi chat of user A with the real check-in rules, and a MIP whose start-date question is due today."""

    def setUp(self):
        self.company = make_company()
        self.bot = make_bot(self.company)
        self.flow = Flow.objects.create(flow_name='saathi', flow_route=SAATHI_FLOW, bot=self.bot)
        self.rules = make_rules(self.flow)
        self.ai, self.a, self.b = make_profiles()
        self.session = make_session(SESSION, self.a, self.bot, user_id=USERID_A)
        self.now = timezone.now()
        self.today = timezone.localdate()
        self.yesterday = self.now - datetime.timedelta(days=1)

    def due_mip(self, code=MIP_RULE_ASK_START_DATE, session=None, profile=None, user_id=USERID_A, **fields):
        return make_mip(session or self.session, profile or self.a, user_id, rule=self.rules[code],
                        due_on=self.today, last_asked=self.yesterday, created=self.now - datetime.timedelta(days=3),
                        **fields)

    def started_fields(self, start_days_ago=7):
        start = self.today - datetime.timedelta(days=start_days_ago)
        return {'status': MipStatus.STARTED, 'start_date': start,
                'planned_end_date': start + datetime.timedelta(days=29)}


# ── the sender ──────────────────────────────────────────────────────────────

class SendDueCheckInsTests(_DueMipMixin, TestCase):

    def test_due_question_is_saved_once_and_the_schedule_moves_on(self):
        mip = self.due_mip()
        self.assertEqual(send_due_check_ins(SESSION), 1)

        row, = check_in_rows()
        rule = self.rules[MIP_RULE_ASK_START_DATE]
        self.assertEqual(row.message, rule.message_template)
        self.assertEqual(row.sender_id, self.ai.id)
        self.assertEqual(row.receiver_id, self.a.id)
        self.assertEqual(row.other_params[EXTRA_CONTENT_KEY],
                         {QUICK_REPLY_CHIPS_KEY: [], MIP_IDS_KEY: [mip.pk], MIP_CHECK_IN_KEY: MIP_RULE_ASK_START_DATE})

        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on),
                         (MIP_RULE_ASK_START_DATE, self.today + datetime.timedelta(days=1)))
        self.assertEqual(timezone.localtime(mip.last_check_in_at).date(), self.today)
        self.assertEqual(mip.check_in_count, 1)
        self.assertEqual(mip.history.first().history_change_reason, MIP_HISTORY_REASON_CHECK_IN_ASKED)

    def test_opening_the_chat_again_the_same_day_sends_nothing(self):
        self.due_mip()
        self.assertEqual(send_due_check_ins(SESSION), 1)
        self.assertEqual(send_due_check_ins(SESSION), 0)
        self.assertEqual(check_in_rows().count(), 1)

    def test_question_not_due_yet_is_not_sent(self):
        mip = make_mip(self.session, self.a, USERID_A, rule=self.rules[MIP_RULE_ASK_START_DATE],
                       due_on=self.today + datetime.timedelta(days=1), last_asked=self.now)
        self.assertEqual(send_due_check_ins(SESSION), 0)
        self.assertFalse(check_in_rows().exists())
        mip.refresh_from_db()
        self.assertEqual(mip.check_in_count, 0)

    def test_a_date_moved_later_after_the_mip_was_found_due_is_not_sent(self):
        """The sender found the MIP due; before its claim the date was moved to tomorrow (e.g. in admin)."""
        mip = self.due_mip()   # start-date question owed today by the daily rule

        def found_then_moved(session_id, today):
            mips = due_mips(session_id, today)
            Mip.objects.filter(pk=mip.pk).update(next_check_in_on=today + datetime.timedelta(days=1))
            return mips

        with mock.patch(f'{DUE}.due_mips', found_then_moved):
            self.assertEqual(send_due_check_ins(SESSION), 0)
        self.assertFalse(check_in_rows().exists())
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_on, mip.check_in_count, mip.last_check_in_at),
                         (self.today + datetime.timedelta(days=1), 0, self.yesterday))
        self.assertEqual(send_due_check_ins(SESSION, now=self.now + datetime.timedelta(days=1)), 1)   # on its new date

    def test_a_mip_of_another_chat_is_not_sent_here(self):
        other = make_session(OTHER_SESSION, self.b, self.bot, user_id=USERID_B)
        self.due_mip(session=other, profile=self.b, user_id=USERID_B)
        self.assertEqual(send_due_check_ins(SESSION), 0)
        self.assertFalse(CompanyChat.objects.exists())

    def test_a_check_in_already_saved_today_is_not_asked_again(self):
        """The claim at creation failed, so the MIP still looks due, but its question is in the chat today."""
        mip = self.due_mip()
        save_in_company_db(session_id=SESSION, profile_id=self.a.id, initiated_by=INITIATED_BY_AI, message='asked',
                           chunks=None, status=ChatStatus.IN_PROGRESS, translated_message=None, stage=None,
                           other_params={EXTRA_CONTENT_KEY: check_in_extra_content(mip, MIP_RULE_ASK_START_DATE, [])})
        self.assertEqual(send_due_check_ins(SESSION), 0)
        self.assertEqual(check_in_rows().count(), 1)
        mip.refresh_from_db()
        self.assertEqual(mip.next_check_in_on, self.today)   # not claimed

    def test_progress_check_in_carries_its_chips(self):
        mip = self.due_mip('PROGRESS_CHECK_IN', **self.started_fields())
        self.assertEqual(send_due_check_ins(SESSION), 1)
        extra = check_in_rows().get().other_params[EXTRA_CONTENT_KEY]
        self.assertEqual(extra[QUICK_REPLY_CHIPS_KEY], RULE_SPECS['PROGRESS_CHECK_IN']['quick_reply_chips'])
        self.assertEqual(extra[MIP_IDS_KEY], [mip.pk])
        self.assertEqual(extra[MIP_CHECK_IN_KEY], 'PROGRESS_CHECK_IN')

    def test_progress_check_in_fills_the_saved_start_date(self):
        fields = self.started_fields()
        self.set_template('PROGRESS_CHECK_IN', 'You started on {start_date}. How is it going?')
        self.due_mip('PROGRESS_CHECK_IN', **fields)
        self.assertEqual(send_due_check_ins(SESSION), 1)
        self.assertEqual(check_in_rows().get().message,
                         f'You started on {format_day(fields["start_date"])}. How is it going?')

    @override_settings(MIP_SEND_STORY_CHECK_INS=True)
    def test_report_check_in_fills_both_saved_dates(self):
        completed = {'status': MipStatus.COMPLETED, 'end_date': self.today, **{
            k: v for k, v in self.started_fields(30).items() if k != 'status'}}
        self.set_template('REPORT_REMINDER', 'You worked on {title} from {start_date} to {end_date}. A report?')
        self.due_mip('REPORT_REMINDER', **completed)
        self.assertEqual(send_due_check_ins(SESSION), 1)
        self.assertEqual(check_in_rows().get().message,
                         f'You worked on Reading, School A from {format_day(completed["start_date"])} '
                         f'to {format_day(self.today)}. A report?')

    def test_a_date_not_saved_and_no_writer_sends_nothing(self):
        """Never 'You completed it on .': with no writer message there is no text to send."""
        self.set_template('PROGRESS_CHECK_IN', 'You completed it on {end_date}?')
        self.due_mip('PROGRESS_CHECK_IN', **self.started_fields())
        with self.assertLogs('django', level='WARNING') as logs:
            self.assertEqual(send_due_check_ins(SESSION), 0)
        self.assertFalse(check_in_rows().exists())
        self.assertTrue(any('names {end_date}' in line for line in logs.output))
        self.assertTrue(any('has no text' in line for line in logs.output))

    def test_a_first_question_naming_a_date_not_saved_is_written_by_the_writer(self):
        self.set_template(MIP_RULE_ASK_START_DATE, 'Your MIP starts on {start_date}. When would you like to start?')
        self.due_mip()
        with mock.patch('chatbot.services.mip.check_in_messages._write',
                        return_value=('Have you picked a day to begin?', None)) as write, \
                self.assertLogs('django', level='WARNING'):
            self.assertEqual(send_due_check_ins(SESSION), 1)
        self.assertEqual(check_in_rows().get().message, 'Have you picked a day to begin?')
        self.assertEqual(write.call_args.args[3], '')   # the template it was given to rephrase: none

    def set_template(self, code, template):
        MipCheckInRule.objects.filter(pk=self.rules[code].pk).update(message_template=template)
        self.rules[code].refresh_from_db()

    def test_a_mip_paused_closed_or_declined_after_scheduling_gets_no_check_in(self):
        """An admin edit changes the MIP but leaves its due question stored: nothing is sent, the schedule empties."""
        stops = {'paused': {'status': MipStatus.PAUSED}, 'closed': {'status': MipStatus.CLOSED},
                 'tracking declined': {'is_tracking_declined': True}}
        for name, stop in stops.items():
            with self.subTest(name):
                mip = self.due_mip('PROGRESS_CHECK_IN', **self.started_fields())
                Mip.objects.filter(pk=mip.pk).update(**stop)   # as the admin saved it: schedule unchanged
                self.assertEqual(send_due_check_ins(SESSION), 0)
                self.assertFalse(check_in_rows().exists())
                mip.refresh_from_db()
                self.assertEqual((mip.next_check_in_rule, mip.next_check_in_on, mip.check_in_count), (None, None, 0))
                self.assertEqual(mip.last_check_in_at, self.yesterday)   # no ask recorded

    def test_the_writers_text_is_what_is_saved(self):
        self.due_mip()
        written = CheckInMessage('Have you picked a day to start your reading plan?', [], 'writer')
        with mock.patch('chatbot.services.mip.due_check_ins.compose_check_in', return_value=written) as compose:
            send_due_check_ins(SESSION)
        self.assertEqual(compose.call_args.kwargs['today'], self.today)
        self.assertEqual(check_in_rows().get().message, written.text)

    def test_question_and_chips_are_translated_to_the_chat_language(self):
        self.session.language = 'hi'
        self.session.save(update_fields=['language'])
        self.due_mip('PROGRESS_CHECK_IN', **self.started_fields())
        with mock.patch(TRANSLATE, side_effect=lambda **kw: {'status': 200, 'content': f"hi:{kw['message_body']}"}), \
                mock.patch('chatbot.celery_tasks.handle_message.Voice') as voice:   # chips need a provider row
            voice.objects.filter.return_value.first.return_value = object()
            send_due_check_ins(SESSION)
        row = check_in_rows().get()
        self.assertEqual(row.translated_message, f'hi:{row.message}')
        self.assertEqual(row.other_params[EXTRA_CONTENT_KEY][QUICK_REPLY_CHIPS_KEY],
                         [f'hi:{chip}' for chip in RULE_SPECS['PROGRESS_CHECK_IN']['quick_reply_chips']])

    def test_with_a_socket_it_is_also_sent_there(self):
        self.due_mip()
        with mock.patch(f'{DELIVERY}.send_bot_message') as send:
            send_due_check_ins(SESSION, language='en', channel_name='chat-channel')
        row = check_in_rows().get()
        send.assert_called_once_with('chat-channel', row.message, FINISH_REASON_STOP, self.session.current_step,
                                     row.other_params[EXTRA_CONTENT_KEY], session_id=SESSION, profile_id=self.a.id)

    def test_without_a_socket_nothing_is_sent(self):
        self.due_mip()
        with mock.patch(f'{DELIVERY}.send_bot_message') as send:
            send_due_check_ins(SESSION)
        send.assert_not_called()

    def test_failed_send_keeps_the_saved_check_in(self):
        self.due_mip()
        with mock.patch(f'{DELIVERY}.send_bot_message', side_effect=RuntimeError('channel full')), \
                self.assertLogs('django', level='ERROR'):
            self.assertEqual(send_due_check_ins(SESSION, channel_name='chat-channel'), 1)
        self.assertEqual(check_in_rows().count(), 1)

    def test_report_check_in_waits_for_the_story_flag(self):
        completed = {'status': MipStatus.COMPLETED, 'end_date': self.today, **{
            k: v for k, v in self.started_fields(30).items() if k != 'status'}}
        mip = self.due_mip('REPORT_REMINDER', **completed)
        self.assertEqual(send_due_check_ins(SESSION), 0)
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on), ('REPORT_REMINDER', self.today))
        with override_settings(MIP_SEND_STORY_CHECK_INS=True):
            self.assertEqual(send_due_check_ins(SESSION), 1)
        self.assertEqual(check_in_rows().get().other_params[EXTRA_CONTENT_KEY][MIP_CHECK_IN_KEY], 'REPORT_REMINDER')

    def test_a_failing_mip_does_not_stop_the_next(self):
        self.due_mip()
        second = self.due_mip()
        real = 'chatbot.services.mip.due_check_ins.claim_check_in'
        from chatbot.services.mip.check_in_engine import claim_check_in

        def claim(mip_id, code, **kwargs):
            if mip_id != second.pk:
                raise RuntimeError('lock timeout')
            return claim_check_in(mip_id, code, **kwargs)

        with mock.patch(real, side_effect=claim), self.assertLogs('django', level='ERROR'):
            self.assertEqual(send_due_check_ins(SESSION), 1)
        self.assertEqual(check_in_rows().get().other_params[EXTRA_CONTENT_KEY][MIP_IDS_KEY], [second.pk])


class ChatWasQuietTests(_DueMipMixin, TestCase):

    def add_message(self, at):
        row = CompanyChat.objects.create(session=SESSION, sender=self.a, receiver=self.ai, message='m')
        CompanyChat.objects.filter(pk=row.pk).update(created_at=at)

    def test_chat_without_messages_is_quiet(self):
        self.assertTrue(chat_was_quiet(SESSION))

    def test_message_just_now_is_not_quiet(self):
        self.add_message(self.now - datetime.timedelta(seconds=1))
        self.assertFalse(chat_was_quiet(SESSION, now=self.now))

    def test_message_ten_minutes_ago_is_quiet(self):
        self.add_message(self.now - datetime.timedelta(minutes=10))
        self.assertTrue(chat_was_quiet(SESSION, now=self.now))


# ── the chat-history API ─────────────────────────────────────────────────────

def make_token(user_id):
    return jwt.encode({'data': {'id': user_id, 'name': 'T'}, 'exp': int(time.time()) + 3600}, JWT_KEY,
                      algorithm='HS256')


class _HistoryClientMixin(_DueMipMixin):
    """User A's chat with one message from yesterday, read through the history API with a signed token."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {'JWT_PUBLIC_KEY': JWT_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = APIClient()
        self.old_message = CompanyChat.objects.create(session=SESSION, sender=self.a, receiver=self.ai, message='hi')
        CompanyChat.objects.filter(pk=self.old_message.pk).update(created_at=self.yesterday)

    def history_json(self, user_id=USERID_A, **params):
        response = self.client.get('/api/companychat/', {'session': SESSION, **params},
                                   HTTP_X_AUTH_TOKEN=make_token(user_id))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def history(self, user_id=USERID_A, **params):
        return self.history_json(user_id, **params)['results']


class HistoryApiSendsDueCheckInsTests(_HistoryClientMixin, TestCase):
    """Without ?mip_check_ins=socket (older frontends): the API writes the due check-in."""

    def test_the_response_has_no_check_in_keys(self):
        self.due_mip()
        body = self.history_json()
        self.assertNotIn(CHAT_HISTORY_CHECK_IN_DUE_KEY, body)
        self.assertNotIn(CHAT_HISTORY_LATEST_ID_KEY, body)

    def test_opening_the_chat_returns_the_due_question_last(self):
        mip = self.due_mip()
        results = self.history()
        self.assertEqual([r['message'] for r in results],
                         ['hi', self.rules[MIP_RULE_ASK_START_DATE].message_template])
        extra = results[-1]['other_params'][EXTRA_CONTENT_KEY]
        self.assertEqual((extra[MIP_IDS_KEY], extra[MIP_CHECK_IN_KEY]), ([mip.pk], MIP_RULE_ASK_START_DATE))

    def test_loading_it_again_does_not_repeat_it(self):
        self.due_mip()
        self.history()
        self.assertEqual(len(self.history()), 2)

    def test_right_after_a_reply_nothing_is_sent(self):
        """The frontend reads the history 0.6 s after each bot reply, to get the reply's id."""
        self.due_mip()
        CompanyChat.objects.create(session=SESSION, sender=self.ai, receiver=self.a, message='a reply')
        self.assertEqual([r['message'] for r in self.history()], ['hi', 'a reply'])
        self.assertFalse(check_in_rows().exists())

    def test_another_users_chat_is_not_touched(self):
        mip = self.due_mip()
        self.assertEqual(self.history(user_id=USERID_B), [])
        self.assertFalse(check_in_rows().exists())
        mip.refresh_from_db()
        self.assertEqual(mip.check_in_count, 0)

    def test_a_later_page_sends_nothing(self):
        self.due_mip()
        self.history(offset=100)
        self.assertFalse(check_in_rows().exists())

    def test_a_failing_sender_still_returns_the_history(self):
        self.due_mip()
        with mock.patch('chatbot.views.drf_views.send_due_check_ins', side_effect=RuntimeError('boom')), \
                self.assertLogs('django', level='ERROR'):
            self.assertEqual([r['message'] for r in self.history()], ['hi'])


class HistoryApiSocketCheckInsTests(_HistoryClientMixin, TestCase):
    """With ?mip_check_ins=socket (current frontend): nothing is written; the response says whether one is due."""

    def socket_history(self, user_id=USERID_A, **params):
        return self.history_json(user_id, **{CHAT_HISTORY_CHECK_INS_PARAM: CHAT_HISTORY_CHECK_INS_SOCKET, **params})

    def test_a_due_chat_says_due_and_nothing_is_written(self):
        mip = self.due_mip()
        body = self.socket_history()
        self.assertIs(body[CHAT_HISTORY_CHECK_IN_DUE_KEY], True)
        self.assertEqual([r['message'] for r in body['results']], ['hi'])
        self.assertFalse(check_in_rows().exists())
        mip.refresh_from_db()
        self.assertEqual((mip.check_in_count, mip.next_check_in_on), (0, self.today))   # not claimed

    def test_latest_message_id_is_the_newest_message(self):
        newer = CompanyChat.objects.create(session=SESSION, sender=self.ai, receiver=self.a, message='newer')
        CompanyChat.objects.filter(pk=newer.pk).update(created_at=self.yesterday)
        body = self.socket_history(limit=1)
        self.assertEqual(body[CHAT_HISTORY_LATEST_ID_KEY], newer.pk)
        self.assertEqual([r['message'] for r in body['results']], ['hi'])

    def test_nothing_due_says_not_due(self):
        body = self.socket_history()
        self.assertIs(body[CHAT_HISTORY_CHECK_IN_DUE_KEY], False)
        self.assertEqual(body[CHAT_HISTORY_LATEST_ID_KEY], self.old_message.pk)

    def test_right_after_a_reply_it_is_not_due(self):
        self.due_mip()
        CompanyChat.objects.create(session=SESSION, sender=self.ai, receiver=self.a, message='a reply')
        self.assertIs(self.socket_history()[CHAT_HISTORY_CHECK_IN_DUE_KEY], False)

    def test_a_check_in_saved_today_is_not_due(self):
        mip = self.due_mip()
        save_in_company_db(session_id=SESSION, profile_id=self.a.id, initiated_by=INITIATED_BY_AI, message='asked',
                           chunks=None, status=ChatStatus.IN_PROGRESS, translated_message=None, stage=None,
                           other_params={EXTRA_CONTENT_KEY: check_in_extra_content(mip, MIP_RULE_ASK_START_DATE, [])})
        with mock.patch(f'{DUE}.chat_was_quiet', return_value=True):   # only the saved-today test decides
            self.assertIs(self.socket_history()[CHAT_HISTORY_CHECK_IN_DUE_KEY], False)

    def test_another_users_chat_says_nothing(self):
        self.due_mip()
        body = self.socket_history(user_id=USERID_B)
        self.assertEqual(body['results'], [])
        self.assertIs(body[CHAT_HISTORY_CHECK_IN_DUE_KEY], False)
        self.assertNotIn(CHAT_HISTORY_LATEST_ID_KEY, body)

    def test_a_later_page_says_nothing(self):
        self.due_mip()
        body = self.socket_history(offset=100)
        self.assertIs(body[CHAT_HISTORY_CHECK_IN_DUE_KEY], False)
        self.assertNotIn(CHAT_HISTORY_LATEST_ID_KEY, body)

    def test_an_error_says_not_due_and_still_returns_the_history(self):
        self.due_mip()
        with mock.patch('chatbot.views.drf_views.has_due_check_in', side_effect=RuntimeError('boom')), \
                self.assertLogs('django', level='ERROR'):
            body = self.socket_history()
        self.assertIs(body[CHAT_HISTORY_CHECK_IN_DUE_KEY], False)
        self.assertEqual([r['message'] for r in body['results']], ['hi'])


# ── long chats: older frontends get the newest page (ChatHistoryPagination) ─────────────

class _LongChatMixin(_HistoryClientMixin):
    """User A's chat made `n` rows long, all from yesterday (the chat is quiet), read with real page links."""

    def set_rows(self, n):
        """Replace the chat's rows with `n` rows, one second apart. Returns their ids, oldest first."""
        CompanyChat.objects.filter(session=SESSION).delete()
        start = self.yesterday - datetime.timedelta(seconds=n)
        CompanyChat.objects.bulk_create([
            CompanyChat(session=SESSION, message=f'row {i}', created_at=start + datetime.timedelta(seconds=i),
                        sender=self.a if i % 2 else self.ai, receiver=self.ai if i % 2 else self.a)
            for i in range(n)])
        return self.all_ids()

    def all_ids(self):
        return list(CompanyChat.objects.filter(session=SESSION).order_by('created_at', 'id')
                    .values_list('id', flat=True))

    def follow(self, url):
        response = self.client.get(url, HTTP_X_AUTH_TOKEN=make_token(USERID_A))
        self.assertEqual(response.status_code, 200)
        return response.json()

    def walk(self, body, direction):
        """The pages reached from `body` by following its `direction` links, in the order fetched."""
        pages = []
        while body[direction]:
            body = self.follow(body[direction])
            pages.append(body)
        return pages

    def assert_covers(self, pages, msg=None):
        """The pages, in order, hold every row of the chat exactly once, oldest first: no gap, no overlap."""
        self.assertEqual([r['id'] for page in pages for r in page['results']], self.all_ids(), msg)

    @staticmethod
    def ids(body):
        return [r['id'] for r in body['results']]

    def mip_state(self, mip):
        mip.refresh_from_db()
        return (mip.check_in_count, mip.last_check_in_at, mip.next_check_in_rule_id, mip.next_check_in_on,
                mip.history.count())


class LegacyNewestPageTests(_LongChatMixin, TestCase):
    """Without ?mip_check_ins=socket, a plain ?session= load returns the chat's newest page (still oldest first),
    so the due check-in it saves is its last row, however long the chat is."""

    def assert_check_in_last(self, body, mip):
        extra = body['results'][-1]['other_params'][EXTRA_CONTENT_KEY]
        self.assertEqual((extra[MIP_IDS_KEY], extra[MIP_CHECK_IN_KEY]), ([mip.pk], MIP_RULE_ASK_START_DATE))
        self.assertEqual(self.ids(body)[-1], check_in_rows().get().pk)

    def test_99_rows_the_check_in_is_row_100_on_the_only_page(self):
        mip = self.due_mip()
        ids = self.set_rows(99)
        body = self.history_json()
        self.assertEqual((body['count'], body['next'], body['previous']), (100, None, None))
        self.assertEqual(self.ids(body)[:99], ids)
        self.assert_check_in_last(body, mip)

    def test_100_rows_the_check_in_is_last_and_row_1_is_on_the_previous_page(self):
        mip = self.due_mip()
        ids = self.set_rows(100)
        body = self.history_json()
        self.assertEqual((body['count'], body['next']), (101, None))
        self.assertEqual(self.ids(body)[:99], ids[1:])
        self.assert_check_in_last(body, mip)
        older = self.follow(body['previous'])
        self.assertEqual((self.ids(older), older['previous']), (ids[:1], None))
        self.assert_covers([older, body])

    def test_150_rows_the_newest_100_end_with_the_check_in(self):
        mip = self.due_mip()
        self.set_rows(150)
        body = self.history_json()
        self.assertEqual(body['count'], 151)
        self.assertEqual(self.ids(body), self.all_ids()[-100:])
        self.assert_check_in_last(body, mip)
        self.assert_covers(list(reversed(self.walk(body, 'previous'))) + [body])

    def test_150_rows_nothing_due_gives_the_newest_100_and_writes_nothing(self):
        mip = make_mip(self.session, self.a, USERID_A, rule=self.rules[MIP_RULE_ASK_START_DATE],
                       due_on=self.today + datetime.timedelta(days=1), last_asked=self.yesterday)
        ids = self.set_rows(150)
        before = self.mip_state(mip)
        self.assertEqual(self.ids(self.history_json()), ids[-100:])
        self.assertFalse(check_in_rows().exists())
        self.assertEqual(self.mip_state(mip), before)

    def test_opening_claims_the_question_it_shows(self):
        mip = self.due_mip()
        self.set_rows(150)
        body = self.history_json()
        self.assert_check_in_last(body, mip)
        mip.refresh_from_db()
        self.assertEqual(timezone.localtime(mip.last_check_in_at).date(), self.today)
        self.assertGreater(mip.next_check_in_on, self.today)   # not owed again today
        self.assertTrue(mip.history.filter(history_change_reason=MIP_HISTORY_REASON_CHECK_IN_ASKED).exists())

    def test_reopening_shows_the_same_page_and_sends_nothing_more(self):
        mip = self.due_mip()
        self.set_rows(150)
        first = self.history_json()
        after_first = self.mip_state(mip)
        self.assertEqual(self.ids(self.history_json()), self.ids(first))   # right away: the chat isn't quiet
        with mock.patch('chatbot.views.drf_views.chat_was_quiet', return_value=True):   # quiet again, same day
            self.assertEqual(self.ids(self.history_json()), self.ids(first))
        self.assertEqual(check_in_rows().count(), 1)
        self.assertEqual(self.mip_state(mip), after_first)

    def test_a_legacy_load_with_limit_or_offset_keeps_drf_offsets_and_writes_nothing(self):
        """Only the plain load sends check-ins: any other page could not show the one it saved."""
        mip = self.due_mip()
        ids = self.set_rows(150)
        before = self.mip_state(mip)
        for params, expected in (({'limit': 50}, ids[:50]), ({'offset': 0}, ids[:100]),
                                 ({'limit': 100, 'offset': 0}, ids[:100]), ({'offset': 100}, ids[100:])):
            with self.subTest(**params):
                self.assertEqual(self.ids(self.history_json(**params)), expected)
        self.assertFalse(check_in_rows().exists())
        self.assertEqual(self.mip_state(mip), before)

    def test_another_users_long_chat_is_empty_and_untouched(self):
        mip = self.due_mip()
        self.set_rows(150)
        before = self.mip_state(mip)
        body = self.history_json(user_id=USERID_B)
        self.assertEqual((body['count'], body['results']), (0, []))
        self.assertFalse(check_in_rows().exists())
        self.assertEqual(self.mip_state(mip), before)

    def test_without_session_the_oldest_page_is_returned(self):
        ids = self.set_rows(150)
        response = self.client.get('/api/companychat/', HTTP_X_AUTH_TOKEN=make_token(USERID_A))
        self.assertEqual(self.ids(response.json()), ids[:100])


class LegacyPagingWalkTests(_LongChatMixin, TestCase):
    """Older frontends' pages: from any page, following previous/next returns every row once, in order."""

    COUNTS = (0, 1, 99, 100, 101, 150, 199, 200, 201, 250)
    STARTS = ((30, 0), (30, 'end'), (100, 13), (100, 50), (7, 13), (101, 0), (1, 'last'))

    def test_walks_cover_every_row_exactly_once(self):
        for n in self.COUNTS:
            ids = self.set_rows(n)
            with self.subTest(rows=n, start='plain load'):
                plain = self.history_json()
                self.assertEqual(self.ids(plain), ids[-100:])
                backward = list(reversed(self.walk(plain, 'previous'))) + [plain]
                self.assert_covers(backward)
                self.assert_covers([backward[0]] + self.walk(backward[0], 'next'))
            for limit, offset in self.STARTS:
                if limit == 1 and n > 101:
                    continue
                offset = {'end': max(n - limit, 0), 'last': max(n - 1, 0)}.get(offset, offset)
                if n and offset >= n:
                    continue
                with self.subTest(rows=n, limit=limit, offset=offset):
                    start = self.history_json(limit=limit, offset=offset)
                    pages = list(reversed(self.walk(start, 'previous'))) + [start] + self.walk(start, 'next')
                    self.assert_covers(pages)
                    self.assertTrue(all(len(page['results']) <= limit for page in pages))
        self.assertFalse(check_in_rows().exists())


class SocketBranchUnchangedTests(_LongChatMixin, TestCase):
    """?mip_check_ins=socket (the current frontend) keeps DRF's own offsets and links on long chats."""

    def socket_params(self, **params):
        return {'session': SESSION, CHAT_HISTORY_CHECK_INS_PARAM: CHAT_HISTORY_CHECK_INS_SOCKET, **params}

    def test_default_page_is_still_the_oldest_and_nothing_is_written(self):
        mip = self.due_mip()
        ids = self.set_rows(150)
        body = self.history_json(**self.socket_params())
        self.assertEqual(self.ids(body), ids[:100])
        self.assertIs(body[CHAT_HISTORY_CHECK_IN_DUE_KEY], True)
        self.assertFalse(check_in_rows().exists())
        mip.refresh_from_db()
        self.assertEqual((mip.check_in_count, mip.next_check_in_on), (0, self.today))   # not claimed

    def test_the_one_row_probe_is_unchanged(self):
        ids = self.set_rows(150)
        body = self.history_json(**self.socket_params(limit=1))
        self.assertEqual((self.ids(body), body[CHAT_HISTORY_LATEST_ID_KEY]), (ids[:1], ids[-1]))

    def test_links_equal_stock_drf_links(self):
        from rest_framework.pagination import LimitOffsetPagination
        from rest_framework.request import Request
        from rest_framework.test import APIRequestFactory
        self.set_rows(150)
        for extra in ({}, {'limit': 100, 'offset': 13}, {'limit': 100, 'offset': 50}, {'limit': 30, 'offset': 0},
                      {'limit': 7, 'offset': 13}, {'offset': 120}):
            with self.subTest(**extra):
                params = self.socket_params(**extra)
                body = self.history_json(**params)
                stock = LimitOffsetPagination()
                stock.paginate_queryset(list(range(150)), Request(APIRequestFactory().get('/api/companychat/', params)))
                self.assertEqual((body['next'], body['previous']), (stock.get_next_link(), stock.get_previous_link()))


class HasDueCheckInTests(_DueMipMixin, TestCase):

    def test_a_due_mip_in_a_quiet_chat_is_due_and_nothing_is_claimed(self):
        mip = self.due_mip()
        self.assertTrue(has_due_check_in(SESSION))
        mip.refresh_from_db()
        self.assertEqual((mip.check_in_count, mip.next_check_in_on), (0, self.today))
        self.assertFalse(CompanyChat.objects.exists())

    def test_no_due_mip_is_not_due(self):
        make_mip(self.session, self.a, USERID_A, rule=self.rules[MIP_RULE_ASK_START_DATE],
                 due_on=self.today + datetime.timedelta(days=1), last_asked=self.now - datetime.timedelta(hours=1))
        self.assertFalse(has_due_check_in(SESSION))

    def test_a_busy_chat_is_not_due(self):
        self.due_mip()
        CompanyChat.objects.create(session=SESSION, sender=self.a, receiver=self.ai, message='just now')
        self.assertFalse(has_due_check_in(SESSION))

    def test_an_error_is_not_due(self):
        with mock.patch(f'{DUE}.due_mips', side_effect=RuntimeError('db down')), \
                self.assertLogs('django', level='ERROR'):
            self.assertFalse(has_due_check_in(SESSION))

    def test_a_check_in_another_socket_is_writing_is_due(self):
        """Claimed 2 s ago (a second tab, or the page before a reload), not saved yet: this client waits for it too."""
        mip = self.due_mip()
        self.assertIsNotNone(record_check_in_ask(mip.pk, MIP_RULE_ASK_START_DATE,
                                                 now=self.now - datetime.timedelta(seconds=2)))
        self.assertEqual(check_ins_being_written(SESSION), [mip])
        self.assertTrue(has_due_check_in(SESSION))

    def test_a_claim_older_than_the_writing_window_is_not_due(self):
        """The task that claimed it died before saving: that day's check-in is skipped, as on both paths before."""
        mip = self.due_mip()
        record_check_in_ask(mip.pk, MIP_RULE_ASK_START_DATE,
                            now=self.now - datetime.timedelta(seconds=MIP_CHECK_IN_WRITING_SECONDS + 5))
        self.assertEqual(check_ins_being_written(SESSION), [])
        self.assertFalse(has_due_check_in(SESSION))

    def test_a_saved_check_in_is_not_being_written(self):
        mip = self.due_mip()
        record_check_in_ask(mip.pk, MIP_RULE_ASK_START_DATE, now=self.now - datetime.timedelta(seconds=2))
        save_check_in(mip, self.ai)
        self.assertEqual(check_ins_being_written(SESSION), [])

    def test_the_callers_own_claim_is_left_out(self):
        mip = self.due_mip()
        claimed_at = self.now - datetime.timedelta(seconds=2)
        record_check_in_ask(mip.pk, MIP_RULE_ASK_START_DATE, now=claimed_at)
        self.assertEqual(check_ins_being_written(SESSION, own_claims_at=claimed_at), [])


# ── the socket task ──────────────────────────────────────────────────────────

class SendDueMipMessagesTaskTests(_DueMipMixin, TestCase):
    """mip_tasks.send_due_mip_messages, run directly (as the worker runs it)."""

    def setUp(self):
        super().setUp()
        self.events = []
        self.done_sessions = []   # the chat each done frame is tagged with

        def done(channel, count, session_id=None):
            self.events.append(('done', channel, count))
            self.done_sessions.append(session_id)

        self.done = self.patch(f'{TASKS}.send_check_ins_done', side_effect=done)
        self.send = self.patch(f'{DELIVERY}.send_bot_message',
                               side_effect=lambda channel, msg, *a, **kw: self.events.append(('check-in', channel)))

    def patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def run_task(self, queued_ago=0.1):
        return send_due_mip_messages(SESSION, CHANNEL, 'en', queued_at=time.time() - queued_ago)

    def test_sends_the_check_in_then_done(self):
        self.due_mip()
        self.assertEqual(self.run_task(), 1)
        self.assertEqual(self.events, [('check-in', CHANNEL), ('done', CHANNEL, 1)])
        self.assertEqual(check_in_rows().count(), 1)

    def test_a_busy_chat_gets_only_done(self):
        mip = self.due_mip()
        CompanyChat.objects.create(session=SESSION, sender=self.a, receiver=self.ai, message='just now')
        self.assertEqual(self.run_task(), 0)
        self.assertEqual(self.events, [('done', CHANNEL, 0)])
        mip.refresh_from_db()
        self.assertEqual(mip.check_in_count, 0)

    def test_nothing_due_gets_only_done(self):
        self.assertEqual(self.run_task(), 0)
        self.assertEqual(self.events, [('done', CHANNEL, 0)])

    def test_the_second_task_sends_nothing(self):
        self.due_mip()
        self.run_task()
        self.assertEqual(self.run_task(), 0)
        self.assertEqual(check_in_rows().count(), 1)
        self.assertEqual(self.events[-1], ('done', CHANNEL, 0))

    def test_two_tabs_at_once_write_one_check_in(self):
        """Both tasks pass the quiet test together; the saved-today test and the claim stop the second."""
        from chatbot.services.mip import check_in_messages
        self.due_mip()
        with mock.patch(f'{TASKS}.chat_was_quiet', return_value=True), \
                mock.patch(f'{DUE}.compose_check_in', wraps=check_in_messages.compose_check_in) as compose:
            self.assertEqual([self.run_task(), self.run_task()], [1, 0])
        self.assertEqual(compose.call_count, 1)
        self.assertEqual(check_in_rows().count(), 1)
        self.assertEqual([e for e in self.events if e[0] == 'done'], [('done', CHANNEL, 1), ('done', CHANNEL, 0)])

    def test_a_task_that_waited_too_long_claims_nothing(self):
        mip = self.due_mip()
        with mock.patch(f'{DUE}.compose_check_in') as compose, self.assertLogs('django', level='WARNING') as logs:
            self.assertEqual(self.run_task(queued_ago=MIP_CHECK_IN_MAX_QUEUE_WAIT_SECONDS + 5), 0)
        compose.assert_not_called()
        self.assertEqual(self.events, [('done', CHANNEL, 0)])
        self.assertFalse(check_in_rows().exists())
        mip.refresh_from_db()
        self.assertEqual((mip.check_in_count, mip.next_check_in_on), (0, self.today))   # still due
        self.assertTrue(any('skipped: queued' in line for line in logs.output))

    def test_a_failing_writer_falls_back_to_the_template(self):
        self.due_mip()
        with mock.patch('chatbot.services.mip.check_in_messages._write', side_effect=RuntimeError('llm down')), \
                self.assertLogs('django', level='ERROR'):
            self.assertEqual(self.run_task(), 1)
        self.assertEqual(check_in_rows().get().message, self.rules[MIP_RULE_ASK_START_DATE].message_template)
        self.assertEqual(self.events[-1], ('done', CHANNEL, 1))

    def test_a_failing_save_still_sends_done(self):
        """Its own claim is not taken for one another socket is writing: done at once, no wait."""
        self.due_mip()
        with mock.patch(f'{DELIVERY}.save_in_company_db', side_effect=RuntimeError('db down')), \
                mock.patch(f'{DUE}.time.sleep') as sleep, self.assertLogs('django', level='ERROR'):
            self.assertEqual(self.run_task(), 0)
        sleep.assert_not_called()
        self.assertEqual(self.events[-1], ('done', CHANNEL, 0))

    def test_a_check_in_another_socket_is_writing_is_waited_for_and_counted(self):
        """Second tab or reload: the other socket claimed it; this task waits for the row, then done(1) so the
        client loads it. No second writer call, no check-in frame on this socket."""
        mip = self.due_mip()
        record_check_in_ask(mip.pk, MIP_RULE_ASK_START_DATE)   # the other socket's claim
        with mock.patch(f'{DUE}.compose_check_in') as compose, \
                mock.patch(f'{DUE}.time.sleep', side_effect=lambda s: save_check_in(mip, self.ai)) as sleep, \
                mock.patch(f'{TASKS}.chat_was_quiet', return_value=True), \
                self.assertLogs('django', level='INFO') as logs:
            self.assertEqual(self.run_task(), 1)
        compose.assert_not_called()
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(self.events, [('done', CHANNEL, 1)])
        self.assertEqual(check_in_rows().count(), 1)
        self.assertTrue(any('another socket was writing, 1 saved' in line for line in logs.output))

    def test_a_check_in_that_is_never_saved_is_waited_for_only_until_the_window_ends(self):
        mip = self.due_mip()
        record_check_in_ask(mip.pk, MIP_RULE_ASK_START_DATE)
        started = time.monotonic()
        with mock.patch(f'{DUE}.MIP_CHECK_IN_WRITING_SECONDS', 1), \
                mock.patch(f'{DUE}.MIP_CHECK_IN_WRITING_POLL_SECONDS', 0.05), \
                mock.patch(f'{TASKS}.chat_was_quiet', return_value=True):
            self.assertEqual(self.run_task(), 0)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(self.events, [('done', CHANNEL, 0)])

    def test_a_failing_send_still_sends_done(self):
        self.due_mip()
        self.send.side_effect = RuntimeError('channel full')
        with self.assertLogs('django', level='ERROR'):
            self.assertEqual(self.run_task(), 1)
        self.assertEqual(self.events, [('done', CHANNEL, 1)])

    def test_an_error_in_the_task_still_sends_done(self):
        with mock.patch(f'{TASKS}.chat_was_quiet', side_effect=RuntimeError('boom')), \
                self.assertLogs('django', level='ERROR'):
            self.assertEqual(self.run_task(), 0)
        self.assertEqual(self.events, [('done', CHANNEL, 0)])

    def test_logs_the_queue_wait_and_warns_when_it_was_long(self):
        with self.assertLogs('django', level='INFO') as logs:
            self.run_task(queued_ago=1)
        line, = [r for r in logs.records if 'check-in task chat' in r.getMessage()]
        self.assertEqual(line.levelname, 'INFO')
        self.assertIn('queue wait 1.', line.getMessage())
        with self.assertLogs('django', level='INFO') as logs:
            self.run_task(queued_ago=8)
        line, = [r for r in logs.records if 'check-in task chat' in r.getMessage()]
        self.assertEqual(line.levelname, 'WARNING')

    def test_the_done_frame_names_the_tasks_chat(self):
        """So a socket that has since authenticated to another chat drops it."""
        self.due_mip()
        self.run_task()
        self.assertEqual(self.done_sessions, [SESSION])

    def test_an_older_caller_without_queued_at_still_works(self):
        self.due_mip()
        with self.assertLogs('django', level='INFO') as logs:
            self.assertEqual(send_due_mip_messages(SESSION, CHANNEL, 'en'), 1)
        self.assertTrue(any('queue wait unknown' in line for line in logs.output))


class SendCheckInsDoneTests(TestCase):

    def test_sends_its_own_channel_type_with_the_count(self):
        layer = mock.Mock()
        layer.send = mock.AsyncMock()
        with mock.patch(f'{DELIVERY}.get_channel_layer', return_value=layer):
            send_check_ins_done(CHANNEL, 2)
        layer.send.assert_awaited_once_with(CHANNEL, {'type': WS_CHANNEL_TYPE_MIP_CHECK_INS_DONE, 'count': 2})

    def test_with_a_session_the_event_names_it(self):
        layer = mock.Mock()
        layer.send = mock.AsyncMock()
        with mock.patch(f'{DELIVERY}.get_channel_layer', return_value=layer):
            send_check_ins_done(CHANNEL, 1, SESSION)
        layer.send.assert_awaited_once_with(CHANNEL, {'type': WS_CHANNEL_TYPE_MIP_CHECK_INS_DONE, 'count': 1,
                                                      WS_CHANNEL_SESSION_KEY: SESSION})

    def test_no_socket_sends_nothing(self):
        with mock.patch(f'{DELIVERY}.get_channel_layer') as layer:
            send_check_ins_done(None, 1)
        layer.assert_not_called()

    def test_a_failure_is_logged_not_raised(self):
        with mock.patch(f'{DELIVERY}.get_channel_layer', side_effect=RuntimeError('redis down')), \
                self.assertLogs('django', level='ERROR'):
            send_check_ins_done(CHANNEL, 1)


# ── the WebSocket authenticate ───────────────────────────────────────────────

class AuthenticateQueuesDueCheckInsTests(ConsumerTestCase):

    def setUp(self):
        super().setUp()
        self.session = make_session(SESSION, self.a, self.bot, user_id=USERID_A)
        self.login_as(self.a)

    async def test_existing_chat_queues_the_task_for_this_socket(self):
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        await self.chat(ws)
        self.mip_task.delay.assert_called_once()
        session_id, channel_name, language = self.mip_task.delay.call_args.args
        self.assertEqual((session_id, language), (SESSION, 'en'))
        self.assertTrue(channel_name)
        await self.close_socket(ws)

    async def test_new_chat_queues_nothing(self):
        ws = await self.open_socket()
        await self.authenticate(ws, 'a-brand-new-chat')
        await self.chat(ws)
        self.mip_task.delay.assert_not_called()
        await self.close_socket(ws)

    async def test_first_message_waits_for_the_task_before_it_is_saved(self):
        seen = []

        def wait(**kwargs):   # runs in a worker thread: close its DB connection, or the test DB can't be dropped
            from django.db import connection
            try:
                seen.append((kwargs, CompanyChat.objects.filter(session=SESSION).count()))
            finally:
                connection.close()

        self.mip_task.delay.return_value.get.side_effect = wait
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        await self.chat(ws, 'first')
        await self.chat(ws, 'second')
        self.assertEqual(len(seen), 1, 'only the first message waits')
        kwargs, saved_before = seen[0]
        self.assertEqual(saved_before, 0, "the user's message was saved before the check-in task finished")
        self.assertFalse(kwargs['propagate'])
        self.assertEqual(await self.chat_count(SESSION), 2)
        await self.close_socket(ws)

    async def test_a_slow_task_does_not_block_the_message(self):
        from celery.exceptions import TimeoutError as CeleryTimeoutError
        self.mip_task.delay.return_value.get.side_effect = CeleryTimeoutError('slow')
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        echo = await self.chat(ws, 'hello')
        self.assertEqual((echo or {}).get('text', {}).get('msg'), 'hello')
        self.assertEqual(await sync_to_async(lambda: CompanyChat.objects.filter(session=SESSION).count())(), 1)
        await self.close_socket(ws)

    async def test_the_task_gets_the_time_it_was_queued(self):
        before = time.time()
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        await self.chat(ws)
        queued_at = self.mip_task.delay.call_args.kwargs['queued_at']
        self.assertTrue(before <= queued_at <= time.time())
        await self.close_socket(ws)

    async def frames_until_done(self, ws):
        """Frames up to and including the first mip_check_ins_done (or until nothing more comes)."""
        frames = []
        while True:
            frame = await self.next_json(ws)
            if frame is None:
                return frames
            frames.append(frame)
            if frame.get('event') == WS_EVENT_MIP_CHECK_INS_DONE:
                return frames

    async def test_a_task_that_cannot_be_queued_tells_the_socket_at_once(self):
        self.mip_task.delay.side_effect = RuntimeError('broker down')
        ws = await self.open_socket()
        with self.assertLogs('django', level='ERROR'):
            await self.authenticate(ws, SESSION)
            frames = await self.frames_until_done(ws)
        self.assertEqual(frames[-1], {'source': 'system', 'error': False, 'event': WS_EVENT_MIP_CHECK_INS_DONE,
                                      'count': 0})
        await self.close_socket(ws)

    async def test_the_done_message_reaches_the_client_as_a_top_level_frame(self):
        """Not inside "text": older frontends act only on text frames, error frames and idle_timeout."""
        from channels.layers import get_channel_layer
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        await self.chat(ws)
        channel_name = self.mip_task.delay.call_args.args[1]
        await get_channel_layer().send(channel_name, {'type': WS_CHANNEL_TYPE_MIP_CHECK_INS_DONE, 'count': 1})
        frames = await self.frames_until_done(ws)
        self.assertEqual(frames[-1], {'source': 'system', 'error': False, 'event': WS_EVENT_MIP_CHECK_INS_DONE,
                                      'count': 1})
        self.assertNotIn('text', frames[-1])
        await self.close_socket(ws)


# ── a check-in stays in its chat when the socket authenticates again ─────────

B_SESSION = 'due-check-in-user-b-session'


def check_in_event(session, profile_id, msg='check-in', tagged=True):
    """The channel event the check-in task sends for `session` (tagged=False: as a worker on older code sends it)."""
    event = {'type': 'chat.message',
             'text': {'msg': msg, 'source': 'bot', 'finish_reason': FINISH_REASON_STOP, 'step': 1,
                      'extra_content': {MIP_CHECK_IN_KEY: MIP_RULE_ASK_START_DATE, QUICK_REPLY_CHIPS_KEY: []}}}
    if tagged:
        event[WS_CHANNEL_SESSION_KEY] = session
        event[WS_CHANNEL_PROFILE_KEY] = profile_id
    return event


def done_event(session, count, tagged=True):
    event = {'type': WS_CHANNEL_TYPE_MIP_CHECK_INS_DONE, 'count': count}
    if tagged:
        event[WS_CHANNEL_SESSION_KEY] = session
    return event


SENTINEL = {'type': 'chat.message', 'text': {'msg': 'sentinel', 'source': 'bot'}}


class CheckInIsForThisChatTests(TestCase):
    """AsyncBaseConsumer._check_in_is_for_this_chat on its own."""

    def consumer(self, session_id='chat-a', profile_id=1, served=('chat-a',)):
        from chatbot.consumers.async_consumer import AsyncSocketConsumer
        consumer = AsyncSocketConsumer()
        consumer.channel_name = 'test-channel'
        consumer.session_id, consumer.profile_id = session_id, profile_id
        consumer.served_session_ids = set(served)
        return consumer

    def allowed(self, consumer, event):
        with self.assertNoLogs('django', level='WARNING'):
            return consumer._check_in_is_for_this_chat(event, 'check-in')

    def dropped(self, consumer, event):
        with self.assertLogs('django', level='WARNING') as logs:
            result = consumer._check_in_is_for_this_chat(event, 'check-in')
        self.assertFalse(result)
        self.assertIn('not sent', logs.output[0])

    def test_its_own_chat_passes(self):
        self.assertTrue(self.allowed(self.consumer(), check_in_event('chat-a', 1)))

    def test_another_chat_is_dropped(self):
        self.dropped(self.consumer(session_id='chat-b', served=('chat-a', 'chat-b')), check_in_event('chat-a', 1))

    def test_same_chat_another_profile_is_dropped(self):
        self.dropped(self.consumer(profile_id=2), check_in_event('chat-a', 1))

    def test_ids_compare_as_text(self):
        self.assertTrue(self.allowed(self.consumer(session_id='123', profile_id='1', served=('123',)),
                                     check_in_event(123, 1)))

    def test_no_session_drops_everything(self):
        """A failed authenticate leaves the socket without a chat."""
        consumer = self.consumer(session_id=None, profile_id=None)
        self.dropped(consumer, check_in_event('chat-a', 1))
        self.dropped(consumer, check_in_event('chat-a', 1, tagged=False))

    def test_untagged_passes_on_a_socket_that_served_only_this_chat(self):
        self.assertTrue(self.allowed(self.consumer(), check_in_event('chat-a', 1, tagged=False)))

    def test_untagged_is_dropped_once_the_socket_served_another_chat(self):
        consumer = self.consumer(session_id='chat-b', served=('chat-a', 'chat-b'))
        self.dropped(consumer, check_in_event('chat-a', 1, tagged=False))
        self.dropped(consumer, done_event('chat-a', 1, tagged=False))

    def test_a_tagged_done_event_without_profile_checks_the_chat(self):
        self.assertTrue(self.allowed(self.consumer(), done_event('chat-a', 1)))
        self.dropped(self.consumer(session_id='chat-b', served=('chat-a', 'chat-b')), done_event('chat-a', 1))

    def test_is_check_in(self):
        from chatbot.consumers.async_base_consumer import AsyncBaseConsumer
        self.assertTrue(AsyncBaseConsumer._is_check_in(check_in_event('chat-a', 1)))
        self.assertTrue(AsyncBaseConsumer._is_check_in(check_in_event('chat-a', 1, tagged=False)))
        self.assertFalse(AsyncBaseConsumer._is_check_in(SENTINEL))
        self.assertFalse(AsyncBaseConsumer._is_check_in(
            {'type': 'chat.message', 'text': {'msg': 'x', 'source': 'bot', 'extra_content': None}}))


class _SocketSwitchMixin:
    """Chats A and other (user A) and B (user B), signed in as user A, and helpers to switch one socket between them."""

    def setUp(self):
        super().setUp()
        self.session = make_session(SESSION, self.a, self.bot, user_id=USERID_A)
        self.other_session = make_session(OTHER_SESSION, self.a, self.bot, user_id=USERID_A)
        self.b_session = make_session(B_SESSION, self.b, self.bot, user_id=USERID_B)
        self.login_as(self.a)

    # ── helpers ──
    async def task_queued(self, calls):
        """Wait until the consumer has queued its `calls`-th check-in task; return that task's channel."""
        for _ in range(100):
            if self.mip_task.delay.call_count >= calls:
                return self.mip_task.delay.call_args_list[calls - 1].args[1]
            await asyncio.sleep(0.05)
        self.fail(f'check-in task {calls} was never queued')

    async def frames_until_sentinel(self, ws, channel):
        """Every frame the client gets up to the sentinel sent now (events sent before it are handled first)."""
        from channels.layers import get_channel_layer
        await get_channel_layer().send(channel, SENTINEL)
        frames = []
        while True:
            frame = await self.next_json(ws)
            self.assertIsNotNone(frame, f'sentinel never came; got {frames}')
            if (frame.get('text') or {}).get('msg') == 'sentinel':
                return frames
            frames.append(frame)

    async def send_events(self, channel, *events):
        from channels.layers import get_channel_layer
        for event in events:
            await get_channel_layer().send(channel, event)

    @staticmethod
    def kinds(frames):
        out = []
        for frame in frames:
            if frame.get('event') == WS_EVENT_MIP_CHECK_INS_DONE:
                out.append(('done', frame['count']))
            elif ((frame.get('text') or {}).get('extra_content') or {}).get(MIP_CHECK_IN_KEY):
                out.append(('check-in', frame['text']['msg']))
            else:
                out.append(('text', (frame.get('text') or {}).get('msg')))
        return out

    async def switch(self, ws, session, profile=None):
        """Authenticate again on the same socket, and wait until it is done (the echo of a message comes after)."""
        if profile:
            self.login_as(profile)
        await self.authenticate(ws, session)
        echo = await self.chat(ws, f'hello {session}')
        self.assertEqual((echo or {}).get('text', {}).get('msg'), f'hello {session}')


class CheckInsStayInTheirChatTests(_SocketSwitchMixin, ConsumerTestCase):
    """
    One socket authenticates to chat A, then again (to another chat, or as another user) while chat A's check-in
    task is still running. Chat A's check-in and done frame must not reach the socket; the new chat's do. Events
    are injected into the socket's channel the way the task sends them.
    """

    # ── injected events ──
    async def test_another_user_on_the_same_socket_gets_none_of_chat_as_check_ins(self):
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        channel = await self.task_queued(1)
        await self.switch(ws, B_SESSION, profile=self.b)
        with self.assertLogs('django', level='WARNING') as logs:
            await self.send_events(channel, check_in_event(SESSION, self.a.id, 'for A'), done_event(SESSION, 1),
                                   check_in_event(B_SESSION, self.b.id, 'for B'), done_event(B_SESSION, 1))
            frames = await self.frames_until_sentinel(ws, channel)
        self.assertEqual(self.kinds(frames), [('check-in', 'for B'), ('done', 1)])
        self.assertEqual(sum('not sent' in line for line in logs.output), 2)
        await self.close_socket(ws)

    async def test_the_same_user_switching_chat_gets_only_the_new_chats_check_ins(self):
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        channel = await self.task_queued(1)
        await self.switch(ws, OTHER_SESSION)
        with self.assertLogs('django', level='WARNING'):
            await self.send_events(channel, check_in_event(SESSION, self.a.id, 'for A'), done_event(SESSION, 0),
                                   check_in_event(OTHER_SESSION, self.a.id, 'for other'),
                                   done_event(OTHER_SESSION, 1))
            frames = await self.frames_until_sentinel(ws, channel)
        self.assertEqual(self.kinds(frames), [('check-in', 'for other'), ('done', 1)])
        await self.close_socket(ws)

    async def test_authenticating_the_same_chat_again_keeps_its_check_ins_once(self):
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        channel = await self.task_queued(1)
        await self.switch(ws, SESSION)
        await self.send_events(channel, check_in_event(SESSION, self.a.id, 'for A'), done_event(SESSION, 1))
        frames = await self.frames_until_sentinel(ws, channel)
        self.assertEqual(self.kinds(frames), [('check-in', 'for A'), ('done', 1)])
        await self.close_socket(ws)

    async def test_an_event_that_arrives_during_the_authenticate_is_judged_by_the_new_chat(self):
        """Handlers run one at a time: the event waits until the authenticate has finished."""
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        channel = await self.task_queued(1)
        self.login_as(self.b)
        answer = self.upsert_elevate.return_value

        def slow_upsert(*args, **kwargs):
            time.sleep(1)
            return answer

        self.upsert_elevate.side_effect = slow_upsert
        await self.authenticate(ws, B_SESSION)
        await asyncio.sleep(0.3)   # the authenticate is waiting for Elevate now
        with self.assertLogs('django', level='WARNING'):
            await self.send_events(channel, check_in_event(SESSION, self.a.id, 'for A'), done_event(SESSION, 1))
            echo = await self.chat(ws, 'hello B')
            frames = await self.frames_until_sentinel(ws, channel)
        self.assertEqual((echo or {}).get('text', {}).get('msg'), 'hello B')
        self.assertEqual(self.kinds(frames), [])
        await self.close_socket(ws)

    async def test_the_new_chats_first_message_does_not_wait_for_the_old_chats_task(self):
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        await self.task_queued(1)
        old_task = self.mip_task.delay.return_value
        await self.switch(ws, 'a-brand-new-chat')   # a new chat queues no task of its own
        self.assertEqual(self.mip_task.delay.call_count, 1)
        old_task.get.assert_not_called()
        old_task.revoke.assert_not_called()   # the old task is left to finish in its own chat
        await self.close_socket(ws)

    async def test_untagged_events_from_an_older_worker(self):
        """During a deploy: delivered on a socket that served one chat, dropped once it served another."""
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        channel = await self.task_queued(1)
        await self.send_events(channel, check_in_event(SESSION, self.a.id, 'old worker', tagged=False),
                               done_event(SESSION, 1, tagged=False))
        frames = await self.frames_until_sentinel(ws, channel)
        self.assertEqual(self.kinds(frames), [('check-in', 'old worker'), ('done', 1)])

        await self.switch(ws, OTHER_SESSION)
        with self.assertLogs('django', level='WARNING'):
            await self.send_events(channel, check_in_event(SESSION, self.a.id, 'old worker', tagged=False),
                                   done_event(SESSION, 1, tagged=False))
            frames = await self.frames_until_sentinel(ws, channel)
        self.assertEqual(self.kinds(frames), [])
        await self.close_socket(ws)

    async def test_normal_replies_still_reach_the_client_after_a_switch(self):
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        channel = await self.task_queued(1)
        await self.switch(ws, OTHER_SESSION)   # the echo of the user's message comes back too
        chunk = {'type': 'chat.message', 'text': {'msg': 'a reply', 'source': 'bot', 'type': 'chunk',
                                                  'finish_reason': None}}
        await self.send_events(channel, chunk)
        frames = await self.frames_until_sentinel(ws, channel)
        self.assertEqual(frames, [{'text': chunk['text']}])
        await self.close_socket(ws)

    async def test_a_new_socket_never_gets_the_old_sockets_events(self):
        """A reconnect (here as another user) gets its own channel; the old channel's events go nowhere."""
        ws1 = await self.open_socket()
        await self.authenticate(ws1, SESSION)
        old_channel = await self.task_queued(1)
        await self.close_socket(ws1)
        self.login_as(self.b)
        ws2 = await self.open_socket()
        await self.authenticate(ws2, B_SESSION)
        new_channel = await self.task_queued(2)
        self.assertNotEqual(old_channel, new_channel)
        await self.send_events(old_channel, check_in_event(SESSION, self.a.id, 'for A'), done_event(SESSION, 1))
        self.assertEqual(self.kinds(await self.frames_until_sentinel(ws2, new_channel)), [])
        await self.close_socket(ws2)


@override_settings(MIP_SEND_STORY_CHECK_INS=False)
class RealCheckInTaskAfterASwitchTests(_SocketSwitchMixin, ConsumerTestCase):
    """The real check-in task (rule template, no LLM) finishing after its socket switched chat."""

    def setUp(self):
        super().setUp()
        flow = Flow.objects.get(bot=self.bot)
        self.rules = make_rules(flow)
        now = timezone.now()
        self.mip_a = make_mip(self.session, self.a, USERID_A, rule=self.rules[MIP_RULE_ASK_START_DATE],
                              due_on=timezone.localdate(), last_asked=now - datetime.timedelta(days=1),
                              created=now - datetime.timedelta(days=3))

    @staticmethod
    async def run_tasks(*args_list):
        """Run send_due_mip_messages as the worker does, each in its own thread, at the same time."""
        from django.db import connection

        def run(session_id, channel):
            try:
                return send_due_mip_messages(session_id, channel, 'en', queued_at=time.time())
            finally:
                connection.close()

        return await asyncio.gather(*(sync_to_async(run, thread_sensitive=False)(*args) for args in args_list))

    async def test_without_a_switch_the_check_in_and_done_arrive_once(self):
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        channel = await self.task_queued(1)
        self.assertEqual(await self.run_tasks((SESSION, channel)), [1])
        frames = await self.frames_until_sentinel(ws, channel)
        kinds = self.kinds(frames)
        self.assertEqual([k[0] for k in kinds], ['check-in', 'done'])
        self.assertEqual(kinds[1], ('done', 1))
        await self.close_socket(ws)

    async def test_chat_as_task_finishing_after_the_switch_reaches_only_chat_a(self):
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        channel = await self.task_queued(1)
        await self.switch(ws, OTHER_SESSION)
        with self.assertLogs('django', level='WARNING') as logs:
            self.assertEqual(await self.run_tasks((SESSION, channel)), [1])
            frames = await self.frames_until_sentinel(ws, channel)
        self.assertEqual(self.kinds(frames), [])
        self.assertEqual(sum('not sent' in line for line in logs.output), 2)
        # Dropping the frames changed nothing in the DB: the check-in is in chat A once, its MIP has moved on,
        # and chat B has only the user's message.
        rows_a = await sync_to_async(lambda: list(check_in_rows(SESSION)))()
        self.assertEqual(len(rows_a), 1)
        self.assertEqual(await sync_to_async(lambda: check_in_rows(OTHER_SESSION).count())(), 0)
        self.assertEqual(await self.chat_count(OTHER_SESSION), 1)
        mip = await sync_to_async(lambda: Mip.objects.get(pk=self.mip_a.pk))()
        self.assertEqual(timezone.localtime(mip.last_check_in_at).date(), timezone.localdate())
        await self.close_socket(ws)

    async def test_two_chats_tasks_at_once_only_the_current_chats_check_in_arrives(self):
        await sync_to_async(lambda: make_mip(
            self.other_session, self.a, USERID_A, rule=self.rules[MIP_RULE_ASK_START_DATE],
            due_on=timezone.localdate(), last_asked=timezone.now() - datetime.timedelta(days=1),
            created=timezone.now() - datetime.timedelta(days=2)))()
        ws = await self.open_socket()
        await self.authenticate(ws, SESSION)
        channel = await self.task_queued(1)
        await self.authenticate(ws, OTHER_SESSION)
        await self.task_queued(2)   # the switch is done (OTHER_SESSION is quiet: no message is sent)
        with self.assertLogs('django', level='WARNING'):
            saved = await self.run_tasks((SESSION, channel), (OTHER_SESSION, channel))
            frames = await self.frames_until_sentinel(ws, channel)
        self.assertEqual(saved, [1, 1])
        kinds = self.kinds(frames)
        self.assertEqual([k[0] for k in kinds], ['check-in', 'done'])
        self.assertEqual(kinds[1], ('done', 1))
        other_row = await sync_to_async(lambda: check_in_rows(OTHER_SESSION).get())()
        self.assertEqual(frames[0]['text']['msg'], other_row.message)
        self.assertEqual(await sync_to_async(lambda: check_in_rows(SESSION).count())(), 1)
        await self.close_socket(ws)


# ── MIPs made before check-ins (drop1): no next question stored ─────────────

class UnscheduledMipTests(_DueMipMixin, TestCase):
    """drop1 saved MIPs without a next question; opening the chat now schedules and asks the start date."""

    def old_mip(self, session=None, profile=None, user_id=USERID_A, **fields):
        """A GENERATED MIP made 10 days ago with no start date and no next question, as drop1 left it."""
        return make_mip(session or self.session, profile or self.a, user_id, rule=None, due_on=None,
                        created=self.now - datetime.timedelta(days=10), **fields)

    def test_opening_the_chat_asks_the_start_date_once(self):
        mip = self.old_mip()
        self.assertEqual(send_due_check_ins(SESSION), 1)
        row, = check_in_rows()
        self.assertEqual(row.other_params[EXTRA_CONTENT_KEY][MIP_CHECK_IN_KEY], MIP_RULE_ASK_START_DATE)
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count),
                         (MIP_RULE_ASK_START_DATE, self.today + datetime.timedelta(days=1), 1))
        reasons = list(mip.history.order_by('history_date').values_list('history_change_reason', flat=True))
        self.assertEqual(reasons[-2:], [MIP_HISTORY_REASON_CHECK_INS_SCHEDULED, MIP_HISTORY_REASON_CHECK_IN_ASKED])

    def test_same_day_again_sends_nothing_next_day_reminds(self):
        mip = self.old_mip()
        self.assertEqual(send_due_check_ins(SESSION), 1)
        self.assertEqual(send_due_check_ins(SESSION), 0)
        tomorrow = self.now + datetime.timedelta(days=1)
        self.assertEqual(send_due_check_ins(SESSION, now=tomorrow), 1)
        self.assertEqual(check_in_rows().count(), 2)
        mip.refresh_from_db()
        self.assertEqual(mip.next_check_in_on, timezone.localtime(tomorrow).date() + datetime.timedelta(days=1))

    def test_hint_says_due_and_writes_no_message(self):
        mip = self.old_mip()
        self.assertTrue(has_due_check_in(SESSION))
        self.assertFalse(check_in_rows().exists())
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count),
                         (MIP_RULE_ASK_START_DATE, self.today, 0))   # scheduled, not claimed
        self.assertEqual(send_due_check_ins(SESSION), 1)              # the socket task then sends it once
        self.assertEqual(send_due_check_ins(SESSION), 0)
        self.assertEqual(check_in_rows().count(), 1)

    def test_scheduling_twice_writes_one_history_row(self):
        mip = self.old_mip()
        due_mips(SESSION, self.today)
        due_mips(SESSION, self.today)
        reasons = list(mip.history.values_list('history_change_reason', flat=True))
        self.assertEqual(reasons.count(MIP_HISTORY_REASON_CHECK_INS_SCHEDULED), 1)

    def test_paused_closed_or_declined_mip_stays_unscheduled(self):
        mips = [self.old_mip(status=MipStatus.PAUSED), self.old_mip(status=MipStatus.CLOSED),
                self.old_mip(is_tracking_declined=True)]
        self.assertEqual(send_due_check_ins(SESSION), 0)
        for mip in mips:
            mip.refresh_from_db()
            self.assertIsNone(mip.next_check_in_rule)
        self.assertFalse(check_in_rows().exists())

    def test_flow_without_rules_saves_nothing_and_does_not_fail(self):
        MipCheckInRule.objects.filter(flow=self.flow).update(is_active=False)
        mip = self.old_mip()
        self.assertEqual(send_due_check_ins(SESSION), 0)
        mip.refresh_from_db()
        self.assertIsNone(mip.next_check_in_rule)
        self.assertEqual(mip.history.count(), 1)

    def test_a_scheduling_error_does_not_stop_due_check_ins(self):
        self.due_mip()
        self.old_mip()
        with mock.patch(f'{DUE}.update_next_check_in', side_effect=RuntimeError('boom')):
            self.assertEqual(send_due_check_ins(SESSION), 1)   # the already scheduled MIP is still asked

    def test_start_date_after_the_reminder_moves_to_the_timeline(self):
        mip = self.old_mip()
        send_due_check_ins(SESSION)
        result = save_start_date(mip.pk, start_date=self.today.isoformat())
        self.assertIsNotNone(result.mip)
        mip.refresh_from_db()
        self.assertEqual(mip.status, MipStatus.STARTED)
        self.assertEqual(mip.next_check_in_rule.code, 'PROGRESS_CHECK_IN')
        self.assertEqual(mip.next_check_in_on, self.today + datetime.timedelta(days=7))

    def test_only_this_chats_mips_are_scheduled(self):
        other = make_session(OTHER_SESSION, self.a, self.bot, user_id=USERID_A)
        theirs = self.old_mip(session=other)
        due_mips(SESSION, self.today)
        theirs.refresh_from_db()
        self.assertIsNone(theirs.next_check_in_rule)

    # A superuser clears both next check-in fields in admin: the MIP was scheduled once, so it stays cleared.

    def clear_in_admin(self, mip, **fields):
        """What MipAdmin.save_model saves when a superuser empties both next check-in fields."""
        mip.refresh_from_db()
        for name, value in {'next_check_in_rule': None, 'next_check_in_on': None, **fields}.items():
            setattr(mip, name, value)
        mip._change_reason = MIP_HISTORY_REASON_ADMIN_EDITED
        mip.save()

    def assert_stays_cleared(self, mip, opens=3):
        history_rows = mip.history.count()
        for _ in range(opens):
            self.assertEqual(send_due_check_ins(SESSION), 0)
            self.assertFalse(has_due_check_in(SESSION))
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule, mip.next_check_in_on, mip.check_in_count), (None, None, 0))
        self.assertFalse(check_in_rows().exists())
        self.assertEqual(mip.history.count(), history_rows)

    def test_cleared_while_waiting_for_the_start_date_stays_cleared(self):
        mip = self.old_mip()
        due_mips(SESSION, self.today)   # scheduled by the first chat opening
        self.clear_in_admin(mip)
        self.assert_stays_cleared(mip)

    def test_cleared_started_mip_stays_cleared(self):
        mip = self.due_mip(**self.started_fields())
        self.clear_in_admin(mip)
        self.assert_stays_cleared(mip)

    def test_cleared_after_a_check_in_was_asked_stays_cleared(self):
        mip = self.old_mip()
        self.assertEqual(send_due_check_ins(SESSION), 1)
        self.clear_in_admin(mip, check_in_count=0)
        Mip.objects.filter(pk=mip.pk).update(last_check_in_at=None)
        mip.refresh_from_db()
        self.assertEqual(send_due_check_ins(SESSION, now=self.now + datetime.timedelta(days=1)), 0)
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule, mip.next_check_in_on), (None, None))

    def test_admin_can_schedule_again_and_a_second_clear_sticks(self):
        mip = self.old_mip()
        due_mips(SESSION, self.today)
        self.clear_in_admin(mip)
        self.assert_stays_cleared(mip, opens=1)

        mip.refresh_from_db()
        mip.next_check_in_rule, mip.next_check_in_on = self.rules[MIP_RULE_ASK_START_DATE], self.today
        mip._change_reason = MIP_HISTORY_REASON_ADMIN_EDITED
        mip.save()
        self.assertEqual(send_due_check_ins(SESSION), 1)
        mip.refresh_from_db()
        self.assertEqual(mip.next_check_in_rule.code, MIP_RULE_ASK_START_DATE)   # the engine moves it on

        self.clear_in_admin(mip)
        Mip.objects.filter(pk=mip.pk).update(last_check_in_at=None)
        self.assertEqual(send_due_check_ins(SESSION, now=self.now + datetime.timedelta(days=1)), 0)
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule, mip.next_check_in_on), (None, None))

    def test_clearing_one_mip_does_not_stop_other_never_scheduled_mips(self):
        cleared = self.old_mip()
        due_mips(SESSION, self.today)
        self.clear_in_admin(cleared)
        other_chat = make_session(OTHER_SESSION, self.b, self.bot, user_id=USERID_B)
        theirs = self.old_mip(session=other_chat, profile=self.b, user_id=USERID_B)
        mine = self.old_mip()   # a second old MIP in the same chat
        due_mips(SESSION, self.today)
        due_mips(OTHER_SESSION, self.today)
        for mip, expected in ((cleared, None), (mine, MIP_RULE_ASK_START_DATE), (theirs, MIP_RULE_ASK_START_DATE)):
            mip.refresh_from_db()
            self.assertEqual(mip.next_check_in_rule.code if mip.next_check_in_rule else None, expected)

    def test_admin_edit_of_other_fields_does_not_count_as_scheduled(self):
        mip = self.old_mip()
        mip.title = 'Edited title'
        mip._change_reason = MIP_HISTORY_REASON_ADMIN_EDITED
        mip.save()
        self.assertEqual(send_due_check_ins(SESSION), 1)
        mip.refresh_from_db()
        self.assertEqual(mip.next_check_in_rule.code, MIP_RULE_ASK_START_DATE)

    def test_a_new_mip_is_scheduled_at_creation_and_left_alone(self):
        content, reason = build_mip_content(COMPLETE_MIP_ARGUMENTS)
        self.assertIsNone(reason)
        mip = create_mip_from_download(chat_session=self.session, profile_id=self.a.id, company_bot=self.bot,
                                       content=content, files=MIP_FILES, language='en', flow=self.flow)
        self.assertEqual(mip.next_check_in_rule.code, MIP_RULE_ASK_START_DATE)
        due_mips(SESSION, self.today)
        reasons = list(mip.history.values_list('history_change_reason', flat=True))
        self.assertNotIn(MIP_HISTORY_REASON_CHECK_INS_SCHEDULED, reasons)


# ── overdue questions: the question owed today, not the one stored on an earlier day ─────────────

PROGRESS, MIDPOINT, END, WEEKLY = 'PROGRESS_CHECK_IN', 'MIDPOINT_CHECK_IN', 'END_CHECK_IN', 'WEEKLY_CHECK_IN'


class OverdueCheckInTests(_DueMipMixin, TestCase):
    """
    The user stayed away, so the MIP's stored question was picked on an earlier day. The sender asks the
    question the engine owes today (one missed question, the highest priority), so a weekly progress
    question that waited never pushes out the midpoint or end check-in.
    """

    def stale_mip(self, start_days_ago, *, stored=PROGRESS, stored_days_ago=None, **fields):
        """
        A started 30-day MIP as the start-date save left it: `stored` due on the first progress date
        (start + 7) unless `stored_days_ago` says otherwise, last asked on the start day.
        """
        start = self.today - datetime.timedelta(days=start_days_ago)
        due = (self.today - datetime.timedelta(days=stored_days_ago) if stored_days_ago is not None
               else start + datetime.timedelta(days=7))
        started_at = self.now - datetime.timedelta(days=start_days_ago)
        fields = {'status': MipStatus.STARTED, 'start_date': start,
                  'planned_end_date': start + datetime.timedelta(days=29), **fields}
        return make_mip(self.session, self.a, USERID_A, rule=self.rules[stored], due_on=due, last_asked=started_at,
                        created=started_at - datetime.timedelta(days=1), **fields)

    def open_chat(self, days_later=0):
        """Open the chat `days_later` days from now; the check-in it saves is dated that day. Returns its code or None."""
        when = self.now + datetime.timedelta(days=days_later)
        if not send_due_check_ins(SESSION, now=when):
            return None
        row = check_in_rows().last()
        CompanyChat.objects.filter(pk=row.pk).update(created_at=when)
        return row.other_params[EXTRA_CONTENT_KEY][MIP_CHECK_IN_KEY]

    def next_question(self, mip):
        mip.refresh_from_db()
        return (mip.next_check_in_rule.code if mip.next_check_in_rule else None), mip.next_check_in_on

    def reasons(self, mip):
        return [h.history_change_reason for h in mip.history.all()]

    def days(self, n):
        return self.today + datetime.timedelta(days=n)

    def test_on_the_progress_date_progress_is_asked(self):
        mip = self.stale_mip(7, stored_days_ago=0)
        self.assertEqual(self.open_chat(), PROGRESS)
        self.assertEqual(self.next_question(mip), (MIDPOINT, self.days(7)))   # day 15: midpoint beats progress

    def test_days_after_the_progress_date_the_same_question_is_asked_without_a_recalculation(self):
        mip = self.stale_mip(10)   # progress was due 3 days ago; nothing else is due yet
        self.assertEqual(self.open_chat(), PROGRESS)
        self.assertNotIn(MIP_HISTORY_REASON_CHECK_INS_RECALCULATED, self.reasons(mip))
        self.assertEqual(self.next_question(mip), (MIDPOINT, self.days(4)))   # midpoint beats progress on day 15

    def test_after_the_midpoint_the_midpoint_is_asked(self):
        mip = self.stale_mip(16)   # progress (day 8) waited; midpoint and progress (day 15) passed since
        self.assertEqual(self.open_chat(), MIDPOINT)
        self.assertEqual(self.next_question(mip), (PROGRESS, self.days(5)))

    def test_on_the_end_date_the_end_check_in_is_asked_not_the_waiting_progress(self):
        mip = self.stale_mip(29)   # planned end today; progress stored for day 8
        self.assertEqual(self.open_chat(), END)
        extra = check_in_rows().get().other_params[EXTRA_CONTENT_KEY]
        self.assertEqual(extra[QUICK_REPLY_CHIPS_KEY], RULE_SPECS[END]['quick_reply_chips'])
        self.assertEqual(self.next_question(mip), (WEEKLY, self.days(3)))
        self.assertEqual(self.reasons(mip)[:2], [MIP_HISTORY_REASON_CHECK_IN_ASKED, MIP_HISTORY_REASON_CHECK_INS_RECALCULATED])
        later = [self.open_chat(day) for day in range(1, 10)]
        self.assertEqual(later, [None, None, WEEKLY, None, None, WEEKLY, None, None, WEEKLY])

    def test_a_day_or_two_after_the_end_the_end_check_in_is_asked(self):
        for days_after in (1, 2):
            with self.subTest(days_after=days_after):
                CompanyChat.objects.all().delete()
                Mip.objects.all().delete()
                mip = self.stale_mip(29 + days_after)
                self.assertEqual(self.open_chat(), END)
                self.assertEqual(self.next_question(mip), (WEEKLY, self.days(3 - days_after)))

    def test_when_the_end_and_a_follow_up_are_both_missed_the_end_check_in_comes_first(self):
        mip = self.stale_mip(35)   # end 6 days ago, first follow-up 3 days ago
        self.assertEqual(self.open_chat(), END)
        self.assertEqual(self.next_question(mip), (WEEKLY, self.days(3)))
        self.assertEqual(self.open_chat(3), WEEKLY)

    def test_opening_again_the_same_day_or_the_next_day_sends_nothing_more(self):
        mip = self.stale_mip(29)
        self.assertEqual(self.open_chat(), END)
        self.assertIsNone(self.open_chat())
        self.assertFalse(has_due_check_in(SESSION, now=self.now + datetime.timedelta(days=1)))
        self.assertIsNone(self.open_chat(1))
        self.assertEqual(check_in_rows().count(), 1)
        self.assertEqual(self.next_question(mip), (WEEKLY, self.days(3)))

    def test_progress_asked_on_time_still_leaves_the_end_check_in(self):
        mip = self.stale_mip(29, stored=MIDPOINT, stored_days_ago=15)   # as the on-time progress ask left it
        save_check_in(mip, self.a, PROGRESS)
        CompanyChat.objects.filter(pk=check_in_rows().last().pk).update(
            created_at=self.now - datetime.timedelta(days=22))
        Mip.objects.filter(pk=mip.pk).update(last_check_in_at=self.now - datetime.timedelta(days=22))
        self.assertEqual(self.open_chat(), END)
        self.assertEqual(self.next_question(mip), (WEEKLY, self.days(3)))

    def test_a_claimed_completion_keeps_asking_the_end_date(self):
        mip = self.stale_mip(20, stored='ASK_END_DATE', stored_days_ago=4,
                             completion_reported_on=self.today - datetime.timedelta(days=5))
        self.assertEqual(self.open_chat(), 'ASK_END_DATE')
        self.assertNotIn(MIP_HISTORY_REASON_CHECK_INS_RECALCULATED, self.reasons(mip))
        self.assertEqual(self.next_question(mip), ('ASK_END_DATE', self.days(1)))

    def test_a_waiting_report_check_in_is_left_alone_while_the_story_flag_is_off(self):
        mip = self.stale_mip(40, stored='REPORT_REMINDER', stored_days_ago=3, status=MipStatus.COMPLETED,
                             end_date=self.today - datetime.timedelta(days=10),
                             status_changed_at=self.now - datetime.timedelta(days=10))
        self.assertIsNone(self.open_chat())
        self.assertEqual(self.next_question(mip), ('REPORT_REMINDER', self.days(-3)))
        self.assertNotIn(MIP_HISTORY_REASON_CHECK_INS_RECALCULATED, self.reasons(mip))

    def test_an_overdue_mip_paused_in_admin_is_not_due_and_its_schedule_empties(self):
        mip = self.stale_mip(29)
        Mip.objects.filter(pk=mip.pk).update(status=MipStatus.PAUSED)   # as the admin saved it
        self.assertFalse(has_due_check_in(SESSION))
        self.assertEqual(self.next_question(mip), (None, None))
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_INS_RECALCULATED)
        self.assertIsNone(self.open_chat())
        self.assertFalse(check_in_rows().exists())

    def test_an_overdue_mip_is_due_and_nothing_is_claimed(self):
        mip = self.stale_mip(29)
        self.assertTrue(has_due_check_in(SESSION))
        self.assertFalse(check_in_rows().exists())
        self.assertEqual(self.next_question(mip), (END, self.today))
        self.assertEqual(mip.check_in_count, 0)
        self.assertEqual(mip.last_check_in_at.date(), (self.now - datetime.timedelta(days=29)).date())

    # ── a stale question due today, or a failed recalculation: the claim asks what is owed today ──

    def test_a_start_date_given_the_day_before_the_end_gets_the_end_check_in_on_the_end_day(self):
        """
        The start-date question was asked daily for 28 days. Today the user says they started on the day the
        MIP was made, so the plan ends tomorrow. The question picked today (midpoint) moves to tomorrow (one
        ask a day), but tomorrow the end check-in is owed: it is asked, and the midpoint is not.
        """
        mip = make_mip(self.session, self.a, USERID_A, rule=self.rules[MIP_RULE_ASK_START_DATE], due_on=self.today,
                       last_asked=self.yesterday, created=self.now - datetime.timedelta(days=28))
        self.assertEqual(self.open_chat(), MIP_RULE_ASK_START_DATE)
        save_start_date(mip.pk, start_date_unknown=True, today=self.today)
        mip.refresh_from_db()
        self.assertEqual(mip.planned_end_date, self.days(1))
        self.assertEqual(self.next_question(mip), (MIDPOINT, self.days(1)))   # stored today, stale tomorrow
        before = mip.history.count()

        self.assertEqual(self.open_chat(1), END)
        row = check_in_rows().last()
        self.assertEqual(row.other_params[EXTRA_CONTENT_KEY][QUICK_REPLY_CHIPS_KEY], RULE_SPECS[END]['quick_reply_chips'])
        self.assertFalse(check_in_rows().filter(**{f'other_params__{EXTRA_CONTENT_KEY}__{MIP_CHECK_IN_KEY}': MIDPOINT}).exists())
        self.assertEqual(check_in_asks(mip), {MIP_RULE_ASK_START_DATE: RuleAsks(1, self.today), END: RuleAsks(1, self.days(1))})
        self.assertEqual(self.next_question(mip), (WEEKLY, self.days(4)))
        self.assertEqual(mip.check_in_count, 0)
        new_rows = list(mip.history.order_by('history_id'))[before:]
        self.assertEqual([(h.history_change_reason, h.next_check_in_rule.code) for h in new_rows],
                         [(MIP_HISTORY_REASON_CHECK_IN_ASKED, WEEKLY)])

        self.assertIsNone(self.open_chat(1))   # opened again on the end day
        later = [self.open_chat(day) for day in range(2, 12)]
        self.assertEqual(later, [None, None, WEEKLY, None, None, WEEKLY, None, None, WEEKLY, None])
        self.assertEqual(check_in_asks(mip)[END].count, 1)   # max one ask, never scheduled again

    def test_an_overdue_progress_still_gets_the_end_check_in_when_the_recalculation_fails(self):
        mip = self.stale_mip(29)   # planned end today; progress stored for day 8
        with mock.patch(f'{DUE}.update_next_check_in', side_effect=RuntimeError('db hiccup')), \
                self.assertLogs('django', level='ERROR'):
            self.assertEqual(self.open_chat(), END)
        self.assertEqual(self.next_question(mip), (WEEKLY, self.days(3)))
        self.assertEqual(list(check_in_asks(mip)), [END])

    def test_after_the_end_check_in_completion_stops_the_timeline_questions(self):
        mip = self.stale_mip(29)
        self.assertEqual(self.open_chat(), END)
        result = complete_mip(mip.pk, end_date=self.today.isoformat(), today=self.today)
        self.assertIsNotNone(result.mip)
        rule, _ = self.next_question(mip)
        self.assertEqual(rule, 'REPORT_REMINDER')
        self.assertEqual([self.open_chat(day) for day in range(1, 11)], [None] * 10)   # story check-ins are off
        self.assertEqual(list(check_in_asks(mip)), [END])



# ── a next check-in date moved in admin: asked on that date, the rules still come first ─────────

class FirstCheckInDueLaterTests(_DueMipMixin, TestCase):
    """
    A flow whose first rule waits: ASK_START_DATE once, 3 days after the plan download (DAY_OFFSETS [3],
    max_asks 1). Nothing goes with the download or on days 1 and 2, one check-in on day 3, never again.
    """
    open_chat = OverdueCheckInTests.open_chat
    next_question = OverdueCheckInTests.next_question
    days = OverdueCheckInTests.days

    def setUp(self):
        super().setUp()
        MipCheckInRule.objects.filter(pk=self.rules[MIP_RULE_ASK_START_DATE].pk).update(
            schedule_type='DAY_OFFSETS', every_n_days=None, day_offsets=[3], max_asks=1)

    def download(self):
        return CommonResponseHandler()._save_mip_if_complete(
            arguments=dict(COMPLETE_MIP_ARGUMENTS), chat_session=self.session, company_bot=self.bot,
            profile_id=self.a.id, flow_name=SAATHI_FLOW, session_id=SESSION, language='en',
        )

    def test_not_sent_on_days_0_to_2_sent_once_on_day_3_never_again(self):
        followup = self.download()
        self.assertIsNone(followup.question)
        mip = followup.mip
        self.assertEqual(self.next_question(mip), (MIP_RULE_ASK_START_DATE, self.days(3)))
        self.assertEqual([self.open_chat(day) for day in (0, 1, 2)], [None, None, None])
        mip.refresh_from_db()
        self.assertEqual((mip.check_in_count, mip.last_check_in_at), (0, None))

        self.assertEqual(self.open_chat(3), MIP_RULE_ASK_START_DATE)
        self.assertIsNone(self.open_chat(3))   # once a day
        self.assertEqual([self.open_chat(day) for day in (4, 5, 10)], [None, None, None])   # lifetime max_asks
        self.assertEqual(check_in_rows().count(), 1)
        self.assertEqual(check_in_asks(mip), {MIP_RULE_ASK_START_DATE: RuleAsks(1, self.days(3))})
        self.assertEqual(self.next_question(mip), (None, None))


class AdminMovedCheckInTests(_DueMipMixin, TestCase):
    """
    An admin moves a MIP's next check-in date (and maybe its rule) in Django admin. On that date the rules
    still decide first: a question they owe today is asked (highest priority). When they owe nothing today,
    the stored question is asked as stored, if its rule is on, the MIP's phase takes it and it is under its
    max asks. Then the normal schedule goes on. Real admin POST, real rules data, simulated days (open_chat).
    A 30-day plan that started on day 1: PROGRESS weekly on days 8, 15, 22, 29; MIDPOINT day 15; END day 30.
    """
    stale_mip = OverdueCheckInTests.stale_mip
    open_chat = OverdueCheckInTests.open_chat
    next_question = OverdueCheckInTests.next_question
    reasons = OverdueCheckInTests.reasons
    days = OverdueCheckInTests.days

    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_superuser('mip-admin', 'admin@test.example', 'x'))

    def admin_edit(self, mip, **changes):
        """Save the MIP's admin page with `changes`, as an admin does in the browser."""
        url = change_url(mip)
        data = change_form_data(self.client.get(url))
        data.update(changes)
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302, response.content[:500])
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_ADMIN_EDITED)

    def saved_row(self, mip):
        """The MIP's schedule columns and History length, to prove an opening changed nothing."""
        mip.refresh_from_db()
        return (mip.next_check_in_rule_id, mip.next_check_in_on, mip.last_check_in_at, mip.check_in_count,
                mip.history.count())

    def codes(self):
        return [row.other_params[EXTRA_CONTENT_KEY][MIP_CHECK_IN_KEY] for row in check_in_rows()]

    def day_5_mip(self):
        mip = self.stale_mip(4)   # started 4 days ago, so today is day 5
        self.assertEqual(self.next_question(mip), (PROGRESS, self.days(3)))   # the engine's day 8
        return mip

    def test_moved_from_day_8_to_today_is_sent_once_then_the_weekly_check_in_on_day_8(self):
        """The reported case: before the fix nothing was sent and the date went back to day 8."""
        mip = self.day_5_mip()
        self.admin_edit(mip, next_check_in_on=self.today.isoformat())
        self.assertEqual(self.next_question(mip), (PROGRESS, self.today))

        # Day 5: sent once, then the engine's own date (day 8) is stored again.
        self.assertTrue(has_due_check_in(SESSION, now=self.now))
        self.assertEqual(self.open_chat(), PROGRESS)
        self.assertEqual(self.next_question(mip), (PROGRESS, self.days(3)))
        self.assertEqual((mip.last_check_in_at, mip.check_in_count), (self.now, 1))
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_IN_ASKED)
        self.assertNotIn(MIP_HISTORY_REASON_CHECK_INS_RECALCULATED, self.reasons(mip))
        self.assertIsNone(self.open_chat())
        self.assertEqual(check_in_rows().count(), 1)

        # Days 6 and 7, two openings each: nothing due, nothing sent, the MIP row untouched.
        before = self.saved_row(mip)
        for days_later in (1, 1, 2, 2):
            self.assertFalse(has_due_check_in(SESSION, now=self.now + datetime.timedelta(days=days_later)))
            self.assertIsNone(self.open_chat(days_later))
            self.assertEqual(self.saved_row(mip), before)
        self.assertEqual(check_in_rows().count(), 1)

        # Day 8: the weekly check-in, then the midpoint on day 15.
        self.assertTrue(has_due_check_in(SESSION, now=self.now + datetime.timedelta(days=3)))
        self.assertEqual(self.open_chat(3), PROGRESS)
        self.assertEqual(self.next_question(mip), (MIDPOINT, self.days(10)))
        self.assertIsNone(self.open_chat(3))
        self.assertEqual(self.codes(), [PROGRESS, PROGRESS])

    def test_moved_to_today_but_first_opened_the_next_day_is_still_sent(self):
        mip = self.day_5_mip()
        self.admin_edit(mip, next_check_in_on=self.today.isoformat())
        self.assertEqual(self.open_chat(1), PROGRESS)   # day 6: overdue, not moved back to day 8
        self.assertNotIn(MIP_HISTORY_REASON_CHECK_INS_RECALCULATED, self.reasons(mip))
        self.assertEqual(self.next_question(mip), (PROGRESS, self.days(3)))
        self.assertEqual([self.open_chat(1), self.open_chat(2)], [None, None])
        self.assertEqual(self.open_chat(3), PROGRESS)   # day 8
        self.assertEqual(self.codes(), [PROGRESS, PROGRESS])

    def test_moved_to_tomorrow_is_not_sent_today(self):
        mip = self.day_5_mip()
        self.admin_edit(mip, next_check_in_on=self.days(1).isoformat())
        before = self.saved_row(mip)
        self.assertFalse(has_due_check_in(SESSION, now=self.now))
        self.assertIsNone(self.open_chat())
        self.assertEqual(self.saved_row(mip), before)
        self.assertEqual(self.open_chat(1), PROGRESS)   # day 6
        self.assertEqual(self.open_chat(3), PROGRESS)   # day 8
        self.assertEqual(self.codes(), [PROGRESS, PROGRESS])

    def test_moved_later_than_the_engine_waits_for_that_date(self):
        mip = self.day_5_mip()
        self.admin_edit(mip, next_check_in_on=self.days(5).isoformat())   # day 10
        self.assertEqual([self.open_chat(3), self.open_chat(4)], [None, None])   # days 8, 9
        self.assertEqual(self.open_chat(5), PROGRESS)
        self.assertEqual(self.next_question(mip), (MIDPOINT, self.days(10)))
        self.assertEqual(self.codes(), [PROGRESS])

    def test_a_higher_priority_question_owed_that_day_is_asked_instead(self):
        """Plan's end day: admin stores PROGRESS for today; END (priority 19) is owed, so END is asked."""
        mip = self.stale_mip(29)
        self.admin_edit(mip, next_check_in_rule=str(self.rules[PROGRESS].pk), next_check_in_on=self.today.isoformat())
        self.assertEqual(self.next_question(mip), (PROGRESS, self.today))
        self.assertEqual(self.open_chat(), END)
        self.assertEqual(self.next_question(mip), (WEEKLY, self.days(3)))
        self.assertEqual(self.codes(), [END])

    def test_a_rule_past_its_max_asks_is_not_sent(self):
        """Day 17, the midpoint (max 1) was asked on day 15; admin stores MIDPOINT for today."""
        mip = self.stale_mip(16, stored_days_ago=-5)   # the engine's PROGRESS on day 22
        save_check_in(mip, self.a, MIDPOINT)
        two_days_ago = self.now - datetime.timedelta(days=2)
        CompanyChat.objects.update(created_at=two_days_ago)
        Mip.objects.filter(pk=mip.pk).update(last_check_in_at=two_days_ago)
        self.admin_edit(mip, next_check_in_rule=str(self.rules[MIDPOINT].pk), next_check_in_on=self.today.isoformat())
        self.assertIsNone(self.open_chat())
        self.assertEqual(self.next_question(mip), (PROGRESS, self.days(5)))
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_INS_RECALCULATED)
        self.assertEqual(self.codes(), [MIDPOINT])

    def test_paused_in_the_same_admin_save_is_not_sent(self):
        mip = self.day_5_mip()
        self.admin_edit(mip, status=MipStatus.PAUSED, next_check_in_on=self.today.isoformat())
        self.assertIsNone(self.open_chat())
        self.assertEqual(self.next_question(mip), (None, None))
        self.assertEqual(self.codes(), [])

    def test_a_completed_mip_does_not_take_a_progress_question_set_in_admin(self):
        mip = self.stale_mip(40, stored='REPORT_REMINDER', stored_days_ago=0, status=MipStatus.COMPLETED,
                             end_date=self.today - datetime.timedelta(days=1),
                             status_changed_at=self.now - datetime.timedelta(days=1))
        self.admin_edit(mip, next_check_in_rule=str(self.rules[PROGRESS].pk), next_check_in_on=self.today.isoformat())
        self.assertIsNone(self.open_chat())
        self.assertEqual(self.next_question(mip)[0], 'REPORT_REMINDER')   # story check-ins are off
        self.assertEqual(self.codes(), [])

    def test_already_asked_today_waits_for_tomorrow(self):
        """A GENERATED MIP got its start-date question today; admin moves tomorrow's ask to today."""
        mip = make_mip(self.session, self.a, USERID_A, rule=self.rules[MIP_RULE_ASK_START_DATE], due_on=self.days(1),
                       last_asked=self.now - datetime.timedelta(minutes=30), created=self.now - datetime.timedelta(days=3))
        self.admin_edit(mip, next_check_in_on=self.today.isoformat())
        self.assertIsNone(self.open_chat())
        self.assertEqual(self.open_chat(1), MIP_RULE_ASK_START_DATE)
        self.assertIsNone(self.open_chat(1))
        self.assertEqual(self.codes(), [MIP_RULE_ASK_START_DATE])

    def test_a_failed_save_uses_up_the_moved_date_like_any_check_in(self):
        mip = self.day_5_mip()
        self.admin_edit(mip, next_check_in_on=self.today.isoformat())
        with mock.patch(f'{DELIVERY}.save_in_company_db', side_effect=RuntimeError('db down')), \
                self.assertLogs('django', level='ERROR'):
            self.assertIsNone(self.open_chat())
        self.assertEqual(self.next_question(mip), (PROGRESS, self.days(3)))
        self.assertEqual(mip.last_check_in_at, self.now)   # claimed, so no second try today
        self.assertEqual([self.open_chat(), self.open_chat(1), self.open_chat(2)], [None, None, None])
        self.assertEqual(self.open_chat(3), PROGRESS)
        self.assertEqual(self.codes(), [PROGRESS])

    def test_a_date_stored_before_a_rule_edit_is_asked_on_that_date(self):
        """No admin MIP edit: PROGRESS stored for today (day 8), then the rule changed to every 10 days. Dates
        already stored are not moved (check_in_engine docstring): asked today, then on the rule's day 11."""
        mip = self.stale_mip(7, stored_days_ago=0)
        MipCheckInRule.objects.filter(pk=self.rules[PROGRESS].pk).update(every_n_days=10)
        self.assertEqual(self.open_chat(), PROGRESS)
        self.assertEqual(self.next_question(mip), (PROGRESS, self.days(3)))


# ── the completion-date question: asked only while the date is missing, counted only when delivered ─────

ASK_END, REPORT = 'ASK_END_DATE', 'REPORT_REMINDER'
END_DATE_TEMPLATE = 'Saved date: {end_date}. On which date did you complete your {title} MIP?'
DATE_FREE = MIP_MSG_CHECK_IN_END_DATE_QUESTION.format(title='Reading, School A')
GATEWAY = 'chatbot.services.mip.check_in_messages.call_llm_gateway'


class _CompletionDateMixin(_DueMipMixin):
    """
    A started 30-day MIP the user said is complete, its completion date not given: ASK_END_DATE (COMPLETION_CLAIMED)
    is due daily from the day after the claim. Its rule template names {end_date}, which is never saved while it is
    asked (a saved date completes the MIP). No writer bot unless a test sets one. Simulated days: open_chat.
    """
    stale_mip = OverdueCheckInTests.stale_mip
    open_chat = OverdueCheckInTests.open_chat
    next_question = OverdueCheckInTests.next_question
    reasons = OverdueCheckInTests.reasons
    days = OverdueCheckInTests.days

    def setUp(self):
        super().setUp()
        MipCheckInRule.objects.filter(pk=self.rules[ASK_END].pk).update(message_template=END_DATE_TEMPLATE)

    def claimed_mip(self, claimed_days_ago=1):
        return self.stale_mip(20, stored=ASK_END, stored_days_ago=0,
                              completion_reported_on=self.days(-claimed_days_ago))

    def claim_fields(self, mip):
        """(last_check_in_at, check_in_count, next rule code, next date)."""
        code, on = self.next_question(mip)
        return mip.last_check_in_at, mip.check_in_count, code, on

    def end_rows(self):
        return check_in_rows().filter(**{f'other_params__{EXTRA_CONTENT_KEY}__{MIP_CHECK_IN_KEY}': ASK_END})

    def with_writer(self):
        writer = make_bot(self.company, mip_check_in_bot.ROUTE)
        writer.context = 'writer prompt'
        writer.tool_context = json.dumps(mip_check_in_bot.TOOL_CONTEXT)
        writer.save()
        self.bot.other_params = {MIP_OTHER_PARAMS_KEY: {MIP_CHECK_IN_BOT_ROUTE_KEY: mip_check_in_bot.ROUTE}}
        self.bot.save()

    def fresh(self):
        Mip.objects.all().delete()
        CompanyChat.objects.all().delete()


class CompletionDateLifecycleTests(_CompletionDateMixin, TestCase):

    def test_asked_daily_with_the_date_free_question_until_the_date_is_saved(self):
        """No writer; the user skips the question for two days, then gives the date."""
        mip = self.claimed_mip()
        self.assertTrue(has_due_check_in(SESSION, now=self.now))
        with self.assertLogs('django', level='WARNING'):
            self.assertEqual(self.open_chat(), ASK_END)
        row = self.end_rows().get()
        self.assertEqual(row.message, DATE_FREE)
        self.assertEqual(row.other_params[EXTRA_CONTENT_KEY][QUICK_REPLY_CHIPS_KEY], [])
        self.assertEqual(self.claim_fields(mip), (self.now, 1, ASK_END, self.days(1)))
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_IN_ASKED)
        self.assertIsNone(self.open_chat())   # reopened the same day: at most one ask per day

        with self.assertLogs('django', level='WARNING'):
            self.assertEqual([self.open_chat(1), self.open_chat(1), self.open_chat(2)], [ASK_END, None, ASK_END])
        rows = list(self.end_rows())
        self.assertEqual([r.message for r in rows], [DATE_FREE] * 3)
        self.assertEqual([timezone.localtime(r.created_at).date() for r in rows],
                         [self.today, self.days(1), self.days(2)])
        self.assertFalse([r.message for r in check_in_rows() if '{' in r.message or not r.message.strip()])
        reasons = self.reasons(mip)
        self.assertEqual(reasons.count(MIP_HISTORY_REASON_CHECK_IN_ASKED), 3)
        self.assertNotIn(MIP_HISTORY_REASON_CHECK_IN_CLAIMED, reasons)
        self.assertNotIn(MIP_HISTORY_REASON_CHECK_IN_RELEASED, reasons)

        # Day 2: the user gives the date; the question stops.
        result = complete_mip(mip.pk, end_date=self.days(1).isoformat(), require_claim=True, today=self.days(2))
        self.assertIsNone(result.reason)
        self.assertEqual(self.next_question(mip)[0], REPORT)
        self.assertEqual([self.open_chat(day) for day in range(3, 8)], [None] * 5)
        self.assertFalse(has_due_check_in(SESSION, now=self.now + datetime.timedelta(days=4)))
        self.assertEqual(self.end_rows().count(), 3)

    def test_dont_remember_saves_the_claim_day_and_stops_the_question(self):
        mip = self.claimed_mip(claimed_days_ago=2)
        with self.assertLogs('django', level='WARNING'):
            self.assertEqual(self.open_chat(), ASK_END)
        self.assertIsNone(complete_mip(mip.pk, end_date_unknown=True, require_claim=True, today=self.today).reason)
        mip.refresh_from_db()
        self.assertEqual((mip.status, mip.end_date), (MipStatus.COMPLETED, self.days(-2)))
        self.assertEqual([self.open_chat(day) for day in range(1, 5)], [None] * 4)
        self.assertEqual(self.end_rows().count(), 1)

    def test_a_refused_completion_date_keeps_asking(self):
        mip = self.claimed_mip()
        for end_date in ('not a date', self.days(1).isoformat(), self.days(-30).isoformat()):
            with self.subTest(end_date):
                self.assertIsNotNone(complete_mip(mip.pk, end_date=end_date, require_claim=True,
                                                  today=self.today).reason)
        mip.refresh_from_db()
        self.assertEqual((mip.status, mip.end_date, mip.completion_reported_on),
                         (MipStatus.STARTED, None, self.days(-1)))
        with self.assertLogs('django', level='WARNING'):
            self.assertEqual(self.open_chat(), ASK_END)
        self.assertEqual(self.end_rows().get().message, DATE_FREE)

    def test_the_shipped_template_is_sent_as_it_is(self):
        MipCheckInRule.objects.filter(pk=self.rules[ASK_END].pk).update(
            message_template=RULE_SPECS[ASK_END]['message_template'])
        mip = self.claimed_mip()
        self.assertEqual(self.open_chat(), ASK_END)
        self.assertEqual(self.end_rows().get().message,
                         RULE_SPECS[ASK_END]['message_template'].format(title='Reading, School A'))
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_IN_ASKED)


class CompletionDateAdminTests(_CompletionDateMixin, TestCase):
    """Real admin POST: a completion date can only be saved together with COMPLETED, which stops the question."""

    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_superuser('mip-admin', 'admin@test.example', 'x'))

    def admin_post(self, mip, **changes):
        url = change_url(mip)
        data = change_form_data(self.client.get(url))
        data.update(changes)
        return self.client.post(url, data)

    def test_a_completion_date_on_a_started_mip_is_refused(self):
        mip = self.claimed_mip()
        before = mip.history.count()
        response = self.admin_post(mip, end_date=self.today.isoformat())
        self.assertEqual(response.status_code, 200)   # the form comes back with the error
        self.assertContains(response, 'mip_completed_iff_end_date')
        mip.refresh_from_db()
        self.assertEqual((mip.status, mip.end_date, mip.history.count()), (MipStatus.STARTED, None, before))
        with self.assertLogs('django', level='WARNING'):
            self.assertEqual(self.open_chat(), ASK_END)   # still missing, so still asked
        self.assertEqual(self.end_rows().get().message, DATE_FREE)

    def test_completing_with_a_date_in_admin_stops_the_question(self):
        mip = self.claimed_mip()
        with self.assertLogs('django', level='WARNING'):
            self.assertEqual(self.open_chat(), ASK_END)
        response = self.admin_post(mip, status=MipStatus.COMPLETED, end_date=self.today.isoformat())
        self.assertEqual(response.status_code, 302, response.content[:500])
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_ADMIN_EDITED)
        self.assertEqual(self.next_question(mip)[0], REPORT)
        self.assertEqual([self.open_chat(day) for day in range(1, 5)], [None] * 4)
        self.assertEqual(self.end_rows().count(), 1)


class CompletionDateDeliveryTests(_CompletionDateMixin, TestCase):
    """Delivered (writer or date-free question): the claim is kept. Nothing saved: the claim is given back."""

    def test_a_writer_question_is_sent_and_kept(self):
        self.with_writer()
        mip = self.claimed_mip()
        with mock.patch(GATEWAY, return_value=written('Well done! On which day did you finish it?')) as gateway, \
                self.assertLogs('django', level='WARNING'):
            self.assertEqual(self.open_chat(), ASK_END)
        self.assertEqual(self.end_rows().get().message, 'Well done! On which day did you finish it?')
        self.assertIn(f'- reference wording: {DATE_FREE}\n', gateway.call_args.kwargs['messages'][-1]['content'])
        self.assertEqual(self.claim_fields(mip), (self.now, 1, ASK_END, self.days(1)))
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_IN_ASKED)

    def test_when_the_writer_fails_the_date_free_question_is_sent_and_kept(self):
        self.with_writer()
        cases = {
            'no response': dict(return_value=None),
            'gateway raises': dict(side_effect=RuntimeError('gateway down')),
            'placeholder left': dict(return_value=written('Did you finish on {end_date}?')),
            'too long': dict(return_value=written('x' * (MIP_CHECK_IN_MAX_CHARS + 1))),
            'no write_check_in call': dict(return_value=written('On which day?', name='other_tool')),
        }
        for name, gateway in cases.items():
            with self.subTest(name):
                self.fresh()
                mip = self.claimed_mip()
                with mock.patch(GATEWAY, **gateway), self.assertLogs('django', level='WARNING'):
                    self.assertEqual(self.open_chat(), ASK_END)
                self.assertEqual(self.end_rows().get().message, DATE_FREE)
                self.assertEqual(self.claim_fields(mip), (self.now, 1, ASK_END, self.days(1)))
                self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_IN_ASKED)

    def test_not_delivered_releases_the_claim_and_the_next_opening_sends_it(self):
        failures = {
            'save raises': lambda: mock.patch(f'{DELIVERY}.save_in_company_db', side_effect=RuntimeError('db down')),
            'save returns False': lambda: mock.patch(f'{DUE}.save_and_send_bot_message', return_value=False),
            'no text': lambda: mock.patch(f'{DUE}.compose_check_in',
                                          return_value=CheckInMessage('', [], MIP_CHECK_IN_SOURCE_TEMPLATE)),
            'compose raises': lambda: mock.patch(f'{DUE}.compose_check_in', side_effect=RuntimeError('boom')),
        }
        for name, failure in failures.items():
            with self.subTest(name):
                self.fresh()
                mip = self.claimed_mip()
                last_asked = mip.last_check_in_at
                with failure(), self.assertLogs('django', level='WARNING') as logs:
                    self.assertEqual(send_due_check_ins(SESSION, now=self.now), 0)
                self.assertTrue(any('claim released' in line for line in logs.output))
                self.assertFalse(self.end_rows().exists())
                self.assertEqual(self.claim_fields(mip), (last_asked, 0, ASK_END, self.today))
                self.assertEqual(self.reasons(mip)[:2], [MIP_HISTORY_REASON_CHECK_IN_RELEASED,
                                                         MIP_HISTORY_REASON_CHECK_IN_CLAIMED])
                self.assertTrue(has_due_check_in(SESSION, now=self.now))   # still due today

                with self.assertLogs('django', level='WARNING'):
                    self.assertEqual(self.open_chat(), ASK_END)   # the next opening, the same day
                self.assertEqual(self.end_rows().get().message, DATE_FREE)
                self.assertEqual(self.claim_fields(mip), (self.now, 1, ASK_END, self.days(1)))
                self.assertEqual(self.reasons(mip)[:3], [MIP_HISTORY_REASON_CHECK_IN_ASKED,
                                                         MIP_HISTORY_REASON_CHECK_IN_RELEASED,
                                                         MIP_HISTORY_REASON_CHECK_IN_CLAIMED])
                self.assertIsNone(self.open_chat())   # and only once that day


class CompletionDateHistoryApiTests(_CompletionDateMixin, _HistoryClientMixin, TestCase):
    """Older frontends: the history API writes the due check-in before it returns the history."""

    def test_the_date_free_question_comes_back_last(self):
        mip = self.due_mip(ASK_END, **self.started_fields(20),
                           completion_reported_on=self.today - datetime.timedelta(days=1))
        with self.assertLogs('django', level='WARNING'):
            results = self.history()
        self.assertEqual([r['message'] for r in results], ['hi', DATE_FREE])
        extra = results[-1]['other_params'][EXTRA_CONTENT_KEY]
        self.assertEqual((extra[MIP_IDS_KEY], extra[MIP_CHECK_IN_KEY]), ([mip.pk], ASK_END))
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_IN_ASKED)


class OtherCheckInFailureTests(_DueMipMixin, TestCase):
    """Only the completion-date question is given back: any other check-in whose message isn't saved stays claimed."""
    stale_mip = OverdueCheckInTests.stale_mip
    open_chat = OverdueCheckInTests.open_chat
    next_question = OverdueCheckInTests.next_question
    days = OverdueCheckInTests.days

    def save_fails(self):
        return mock.patch(f'{DELIVERY}.save_in_company_db', side_effect=RuntimeError('db down'))

    def assert_claimed_not_sent(self, mip, before, asked_at, count, next_question):
        self.assertFalse(check_in_rows().filter(created_at__gte=asked_at).exists())
        code, on = self.next_question(mip)
        self.assertEqual((mip.last_check_in_at, mip.check_in_count, code, on), (asked_at, count, *next_question))
        new = [h.history_change_reason for h in mip.history.order_by('history_id')][before:]
        self.assertEqual(new, [MIP_HISTORY_REASON_CHECK_IN_ASKED])
        self.assertEqual(send_due_check_ins(SESSION, now=asked_at), 0)   # the same day: nothing
        self.assertEqual(mip.history.count(), before + 1)

    def test_progress_naming_end_date_without_a_writer(self):
        MipCheckInRule.objects.filter(pk=self.rules[PROGRESS].pk).update(message_template='Done on {end_date}?')
        mip = self.stale_mip(7, stored_days_ago=0)
        before = mip.history.count()
        with self.assertLogs('django', level='WARNING'):
            self.assertIsNone(self.open_chat())
        self.assert_claimed_not_sent(mip, before, self.now, 0, (MIDPOINT, self.days(7)))

    def test_progress_save_failure(self):
        mip = self.stale_mip(7, stored_days_ago=0)
        before = mip.history.count()
        with self.save_fails(), self.assertLogs('django', level='ERROR'):
            self.assertIsNone(self.open_chat())
        self.assert_claimed_not_sent(mip, before, self.now, 0, (MIDPOINT, self.days(7)))

    def test_start_date_question_save_failure(self):
        mip = self.due_mip()
        before = mip.history.count()
        with self.save_fails(), self.assertLogs('django', level='ERROR'):
            self.assertIsNone(self.open_chat())
        self.assert_claimed_not_sent(mip, before, self.now, 1, (MIP_RULE_ASK_START_DATE, self.days(1)))

    def test_completion_follow_up_save_failure(self):
        mip = self.stale_mip(29)   # the plan ends today: the end check-in, then WEEKLY every 3 days
        self.assertEqual(self.open_chat(), END)
        before = mip.history.count()
        with self.save_fails(), self.assertLogs('django', level='ERROR'):
            self.assertIsNone(self.open_chat(3))
        self.assert_claimed_not_sent(mip, before, self.now + datetime.timedelta(days=3), 1, (WEEKLY, self.days(6)))


class CompletionDateSocketTests(_CompletionDateMixin, TestCase):
    """
    With a socket open, through the Celery task: the save and the socket send fail separately. Not saved: the
    completion-date question is not sent either, and its claim is given back. Saved but not sent: the claim is kept,
    because the chat loads the saved message. Every other check-in is still sent when its save fails.
    """
    patch = SendDueMipMessagesTaskTests.patch

    def setUp(self):
        super().setUp()
        self.sent = []    # (channel, text) of each check-in sent to the socket
        self.done = []    # count of each done frame
        self.send = self.patch(f'{DELIVERY}.send_bot_message',
                               side_effect=lambda channel, msg, *a, **kw: self.sent.append((channel, msg)))
        self.patch(f'{TASKS}.send_check_ins_done', side_effect=lambda channel, count, session_id=None:
                   self.done.append(count))
        self.patch(f'{TASKS}.chat_was_quiet', return_value=True)   # every opening reaches the claim

    def run_task(self):
        return send_due_mip_messages(SESSION, CHANNEL, 'en', queued_at=time.time())

    def save_fails(self):
        return mock.patch(f'{DELIVERY}.save_in_company_db', side_effect=RuntimeError('db down'))

    def asked_today(self, mip):
        """Claim kept: (asked today, count, next question, next date)."""
        code, on = self.next_question(mip)
        return timezone.localtime(mip.last_check_in_at).date() == self.today, mip.check_in_count, code, on

    def test_saved_and_sent_once(self):
        mip = self.claimed_mip()
        with self.assertLogs('django', level='WARNING'):
            self.assertEqual(self.run_task(), 1)
        self.assertEqual(self.run_task(), 0)   # opened again the same day
        self.assertEqual((self.sent, self.done), ([(CHANNEL, DATE_FREE)], [1, 0]))
        self.assertEqual(self.end_rows().get().message, DATE_FREE)
        self.assertEqual(self.asked_today(mip), (True, 1, ASK_END, self.days(1)))
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_IN_ASKED)

    def test_not_saved_is_not_sent_and_the_next_opening_sends_it_once(self):
        mip = self.claimed_mip()
        last_asked = mip.last_check_in_at
        with self.save_fails(), self.assertLogs('django', level='WARNING'):
            self.assertEqual(self.run_task(), 0)
        self.assertEqual((self.sent, self.done), ([], [0]))
        self.assertFalse(self.end_rows().exists())
        self.assertEqual(self.claim_fields(mip), (last_asked, 0, ASK_END, self.today))
        self.assertEqual(self.reasons(mip)[:2], [MIP_HISTORY_REASON_CHECK_IN_RELEASED,
                                                 MIP_HISTORY_REASON_CHECK_IN_CLAIMED])

        with self.assertLogs('django', level='WARNING'):
            self.assertEqual(self.run_task(), 1)
        self.assertEqual(self.run_task(), 0)
        self.assertEqual((self.sent, self.done), ([(CHANNEL, DATE_FREE)], [0, 1, 0]))
        self.assertEqual(self.end_rows().get().message, DATE_FREE)

    def test_saved_but_not_sent_keeps_the_claim(self):
        mip = self.claimed_mip()
        self.send.side_effect = RuntimeError('channel full')
        with self.assertLogs('django', level='ERROR') as logs:
            self.assertEqual(self.run_task(), 1)
        self.assertTrue(any('sending the ASK_END_DATE check-in' in line for line in logs.output))
        self.assertEqual(self.done, [1])   # one more than the client received: it loads the saved message
        self.assertEqual(self.end_rows().get().message, DATE_FREE)
        self.assertEqual(self.asked_today(mip), (True, 1, ASK_END, self.days(1)))
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_IN_ASKED)
        self.assertNotIn(MIP_HISTORY_REASON_CHECK_IN_RELEASED, self.reasons(mip))
        self.assertEqual(self.run_task(), 0)
        self.assertEqual(self.end_rows().count(), 1)

    def test_a_failed_release_is_logged_with_its_claim_and_asked_again_the_next_day(self):
        mip = self.claimed_mip()
        last_asked = mip.last_check_in_at
        real, calls = check_in_engine.update_next_check_in, []

        def fails_on_release(*args, **kwargs):   # the first call is the claim's, the second the release's
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError('db still down')
            return real(*args, **kwargs)

        with self.save_fails(), mock.patch('chatbot.services.mip.check_in_engine.update_next_check_in', fails_on_release), \
                self.assertLogs('django', level='ERROR') as logs:
            self.assertEqual(self.run_task(), 0)
        self.assertEqual((self.sent, self.done), ([], [0]))
        self.assertEqual(self.asked_today(mip), (True, 1, ASK_END, self.days(1)))   # the claim stays used
        self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_IN_CLAIMED)   # never "asked"
        line, = [line for line in logs.output if 'releasing the ASK_END_DATE claim failed' in line]
        self.assertTrue(line.startswith('ERROR:'))
        for detail in (f'MIP {mip.pk}', SESSION, str(mip.last_check_in_at), str(last_asked),
                       str(mip.history.first().history_id), str(self.days(1)), 'db still down'):
            self.assertIn(detail, line)

        with self.assertLogs('django', level='WARNING'):
            self.assertEqual(send_due_check_ins(SESSION, now=self.now + datetime.timedelta(days=1)), 1)

    def test_only_the_completion_date_question_counts_on_delivery(self):
        """Every trigger there is, so a new one is covered too."""
        counted = {trigger for trigger in MipCheckInTrigger.values if counted_on_delivery(MipCheckInRule(trigger=trigger))}
        self.assertEqual(counted, {MipCheckInTrigger.COMPLETION_CLAIMED})

    def test_other_check_ins_are_still_sent_and_stay_claimed_when_the_save_fails(self):
        cases = {
            PROGRESS: (lambda: self.stale_mip(7, stored_days_ago=0), MIDPOINT, self.days(7)),
            MIP_RULE_ASK_START_DATE: (self.due_mip, MIP_RULE_ASK_START_DATE, self.days(1)),
        }
        for code, (make, next_code, next_on) in cases.items():
            with self.subTest(code):
                self.fresh()
                self.sent.clear()
                mip = make()
                with self.save_fails(), self.assertLogs('django', level='ERROR'):
                    self.assertEqual(self.run_task(), 0)
                self.assertEqual([channel for channel, _ in self.sent], [CHANNEL])
                self.assertEqual(self.asked_today(mip)[0::2], (True, next_code))
                self.assertEqual(mip.next_check_in_on, next_on)
                self.assertEqual(self.reasons(mip)[0], MIP_HISTORY_REASON_CHECK_IN_ASKED)
                self.assertNotIn(MIP_HISTORY_REASON_CHECK_IN_RELEASED, self.reasons(mip))
