"""
MIP check-in engine (chatbot/services/mip/check_in_engine.py, BE-04): which question Saathi owes a MIP
next, and when. The pure tests use the real rules data (chatbot/scripts/bot_setup/mip_check_in_rules.py);
the database tests cover update_next_check_in and record_check_in_ask (the claim made before a question
is sent).
"""
import dataclasses
import datetime

from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from chatbot.celery_tasks.common_chat_tasks import save_in_company_db
from chatbot.constants.constants import (
    EXTRA_CONTENT_KEY, INITIATED_BY_AI, MIP_FILE_DOCX, MIP_FILE_PDF, MIP_HISTORY_REASON_CHECK_IN_ASKED,
    MIP_HISTORY_REASON_CHECK_IN_CLAIMED, MIP_HISTORY_REASON_CHECK_IN_RELEASED, MIP_HISTORY_REASON_CHECK_INS_RECALCULATED,
    MIP_RULE_ASK_START_DATE,
)
from chatbot.models import ChatStatus, CompanyChat, Flow, Mip, MipCheckInRule, MipDetails
from chatbot.models.enums import MipStatus, MipStoryStatus
from chatbot.scripts.bot_setup import mip_check_in_rules
from chatbot.services.mip import check_in_engine
from chatbot.services.mip.check_in_engine import (
    MipState, RuleAsks, next_check_in, planned_end_date, record_check_in_ask, timeline_day, update_next_check_in,
)
from chatbot.services.mip.check_in_messages import check_in_extra_content
from chatbot.services.mip.completion import complete_mip
from chatbot.tests.fixtures import MIP_FILES, SAATHI_FLOW, USERID_A, make_bot, make_company, make_profiles, make_session

RULE_SPECS = {spec['code']: spec for spec in mip_check_in_rules.RULES}
ASK_START = MIP_RULE_ASK_START_DATE
PROGRESS = 'PROGRESS_CHECK_IN'
MIDPOINT = 'MIDPOINT_CHECK_IN'
END = 'END_CHECK_IN'
WEEKLY = 'WEEKLY_CHECK_IN'
ASK_END = 'ASK_END_DATE'
REPORT = 'REPORT_REMINDER'
REPORT_CONTINUE = 'REPORT_CONTINUE'


def nov(day):
    return datetime.date(2026, 11, day)


def dec(day):
    return datetime.date(2026, 12, day)


def make_rules(**overrides):
    """Unsaved rules from the real rules data; overrides: {code: {field: value}}."""
    rules = []
    for code, spec in RULE_SPECS.items():
        fields = {k: v for k, v in spec.items() if k != 'code'}
        fields.update(overrides.get(code, {}))
        rules.append(MipCheckInRule(code=code, **fields))
    return rules


RULES = make_rules()


def started(start=nov(5), duration=30, created=nov(1), **extra):
    return MipState(status=MipStatus.STARTED, created_on=created, start_date=start, duration_days=duration,
                    planned_end_date=planned_end_date(start, duration), **extra)


def generated(created=nov(1), **extra):
    return MipState(status=MipStatus.GENERATED, created_on=created, duration_days=30, **extra)


def asked(state, code, on):
    """The state after `code` was asked on `on`."""
    asks = dict(state.asks)
    previous = asks.get(code)
    asks[code] = RuleAsks((previous.count if previous else 0) + 1, on)
    return dataclasses.replace(state, asks=asks, last_check_in_on=on)


def walk(state, today, steps, rules=RULES):
    """Ask each next question on its due day, `steps` times: [(code, due_on), ...]."""
    seen = []
    for _ in range(steps):
        found = next_check_in(state, rules, today)
        if found is None:
            break
        seen.append((found.rule.code, found.due_on))
        today = found.due_on
        state = asked(state, found.rule.code, today)
    return seen


def code_on(found):
    return (found.rule.code, found.due_on) if found else None


class TimelineDayTests(SimpleTestCase):
    def test_planned_end_counts_the_start_day(self):
        self.assertEqual(planned_end_date(nov(5), 30), dec(4))

    def test_acceptance_midpoint_moves_with_the_start_date(self):
        self.assertEqual(timeline_day(nov(5), 30, 50), nov(19))
        self.assertEqual(timeline_day(nov(3), 30, 50), nov(17))

    def test_end_is_the_last_plan_day(self):
        self.assertEqual(timeline_day(nov(5), 30, 100), dec(4))


class TimelineCalendarTests(SimpleTestCase):
    """START_DATE_SET + TIMELINE_ENDED rules are one calendar (design 4.6, section 13)."""

    def test_30_day_plan_from_5_nov(self):
        self.assertEqual(walk(started(), nov(2), 7), [
            (PROGRESS, nov(12)), (MIDPOINT, nov(19)), (PROGRESS, nov(26)), (PROGRESS, dec(3)),
            (END, dec(4)), (WEEKLY, dec(7)), (WEEKLY, dec(10)),
        ])

    def test_progress_on_the_midpoint_day_is_skipped_not_moved(self):
        state = asked(started(), PROGRESS, nov(12))
        self.assertEqual(code_on(next_check_in(state, RULES, nov(12))), (MIDPOINT, nov(19)))
        state = asked(state, MIDPOINT, nov(19))
        self.assertEqual(code_on(next_check_in(state, RULES, nov(19))), (PROGRESS, nov(26)))

    def test_start_changed_to_3_nov(self):
        self.assertEqual(walk(started(start=nov(3)), nov(2), 2), [(PROGRESS, nov(10)), (MIDPOINT, nov(17))])

    def test_start_change_before_any_timeline_ask_recalculates(self):
        state = started(asks={ASK_START: RuleAsks(3, nov(4))}, last_check_in_on=nov(4))
        self.assertEqual(code_on(next_check_in(state, RULES, nov(8))), (PROGRESS, nov(12)))
        moved = dataclasses.replace(state, start_date=nov(3), planned_end_date=planned_end_date(nov(3), 30))
        self.assertEqual(code_on(next_check_in(moved, RULES, nov(8))), (PROGRESS, nov(10)))

    def test_every_2_days_rule(self):
        rules = make_rules(**{PROGRESS: {'every_n_days': 2}})
        self.assertEqual(code_on(next_check_in(started(), rules, nov(2))), (PROGRESS, nov(7)))

    def test_missed_midpoint_is_asked_now_then_the_calendar_continues(self):
        state = started(start=nov(1), asks={ASK_START: RuleAsks(19, nov(19))}, last_check_in_on=nov(19))
        found = next_check_in(state, RULES, nov(24))   # midpoint 15 Nov and progress 22 Nov both passed
        self.assertEqual(code_on(found), (MIDPOINT, nov(24)))
        state = asked(state, MIDPOINT, nov(24))
        self.assertEqual(code_on(next_check_in(state, RULES, nov(24))), (PROGRESS, nov(29)))

    def test_missed_progress_dates_are_not_made_up(self):
        state = asked(started(), PROGRESS, nov(12))
        state = asked(state, MIDPOINT, nov(19))
        found = next_check_in(state, RULES, dec(2))   # 26 Nov missed
        self.assertEqual(code_on(found), (PROGRESS, dec(2)))
        self.assertEqual(code_on(next_check_in(asked(state, PROGRESS, dec(2)), RULES, dec(2))), (PROGRESS, dec(3)))

    def test_asked_midpoint_is_not_asked_again_after_a_start_change(self):
        state = asked(asked(started(), PROGRESS, nov(12)), MIDPOINT, nov(19))
        moved = dataclasses.replace(state, start_date=nov(10), planned_end_date=planned_end_date(nov(10), 30))
        codes = [code for code, _ in walk(moved, nov(20), 8)]
        self.assertNotIn(MIDPOINT, codes)

    def test_max_asks_is_a_total_not_a_daily_count(self):
        state = asked(started(), MIDPOINT, nov(19))
        for today in (nov(20), dec(1), dec(20)):
            codes = [code for code, _ in walk(state, today, 6)]
            self.assertNotIn(MIDPOINT, codes)

    def test_end_wins_over_a_missed_follow_up(self):
        state = asked(started(start=nov(1)), PROGRESS, nov(29))   # end 30 Nov, first follow-up 3 Dec: both missed
        self.assertEqual(code_on(next_check_in(state, RULES, dec(5))), (END, dec(5)))
        self.assertEqual(code_on(next_check_in(asked(state, END, dec(5)), RULES, dec(5))), (WEEKLY, dec(6)))

    def test_plan_already_over_asks_the_latest_question_once(self):
        state = started(start=nov(1), duration=7, asks={ASK_START: RuleAsks(1, nov(1))}, last_check_in_on=nov(1))
        self.assertEqual(code_on(next_check_in(state, RULES, nov(9))), (END, nov(9)))


class StartDateQuestionTests(SimpleTestCase):
    """ASK_START_DATE: asked at once, then once a day until a start date is given."""

    def test_asked_on_the_creation_day_then_daily(self):
        self.assertEqual(walk(generated(), nov(1), 5),
                         [(ASK_START, nov(1)), (ASK_START, nov(2)), (ASK_START, nov(3)), (ASK_START, nov(4)),
                          (ASK_START, nov(5))])

    def test_no_second_ask_on_the_same_day(self):
        state = asked(generated(), ASK_START, nov(1))
        self.assertEqual(code_on(next_check_in(state, RULES, nov(1))), (ASK_START, nov(2)))

    def test_once_a_day_even_when_a_missed_date_is_owed(self):
        state = dataclasses.replace(generated(), last_check_in_on=nov(1))
        self.assertEqual(code_on(next_check_in(state, RULES, nov(1))), (ASK_START, nov(2)))

    def test_days_away_give_one_question_then_the_next_day(self):
        state = asked(asked(generated(), ASK_START, nov(1)), ASK_START, nov(2))
        self.assertEqual(code_on(next_check_in(state, RULES, nov(8))), (ASK_START, nov(8)))
        self.assertEqual(code_on(next_check_in(asked(state, ASK_START, nov(8)), RULES, nov(8))), (ASK_START, nov(9)))

    def test_never_asked_once_a_start_date_is_set(self):
        state = started(asks={ASK_START: RuleAsks(4, nov(4))}, last_check_in_on=nov(4))
        self.assertNotIn(ASK_START, [code for code, _ in walk(state, nov(4), 10)])

    def test_day_offsets_with_max_asks(self):
        rules = make_rules(**{ASK_START: {'schedule_type': 'DAY_OFFSETS', 'every_n_days': None,
                                          'day_offsets': [0, 1, 2, 9, 16], 'max_asks': 5}})
        self.assertEqual(walk(generated(), nov(1), 8, rules),
                         [(ASK_START, nov(1)), (ASK_START, nov(2)), (ASK_START, nov(3)), (ASK_START, nov(10)),
                          (ASK_START, nov(17))])

    def test_day_offsets_late_ask_skips_missed_dates(self):
        rules = make_rules(**{ASK_START: {'schedule_type': 'DAY_OFFSETS', 'every_n_days': None,
                                          'day_offsets': [0, 1, 2, 9, 16], 'max_asks': 5}})
        state = asked(asked(generated(), ASK_START, nov(1)), ASK_START, nov(2))
        self.assertEqual(code_on(next_check_in(state, rules, nov(6))), (ASK_START, nov(6)))
        self.assertEqual(code_on(next_check_in(asked(state, ASK_START, nov(6)), rules, nov(6))), (ASK_START, nov(10)))

    def test_inactive_rule_is_ignored(self):
        rules = make_rules(**{ASK_START: {'is_active': False}})
        self.assertIsNone(next_check_in(generated(), rules, nov(1)))


class RecalculationEventTests(SimpleTestCase):
    """Each event's caller changes the MIP's fields; the new state decides the next question (plan A2b)."""

    def test_paused_and_closed_ask_nothing(self):
        for status in (MipStatus.PAUSED, MipStatus.CLOSED):
            self.assertIsNone(next_check_in(dataclasses.replace(started(), status=status), RULES, nov(12)))

    def test_resume_asks_one_missed_question_then_the_next_date(self):
        state = asked(generated(), ASK_START, nov(2))
        self.assertEqual(code_on(next_check_in(state, RULES, nov(10))), (ASK_START, nov(10)))
        resumed = asked(asked(started(), PROGRESS, nov(12)), MIDPOINT, nov(19))
        self.assertEqual(code_on(next_check_in(resumed, RULES, dec(2))), (PROGRESS, dec(2)))

    def test_tracking_off_asks_nothing_and_on_recalculates(self):
        off = dataclasses.replace(generated(), tracking_declined=True)
        self.assertIsNone(next_check_in(off, RULES, nov(1)))
        on = dataclasses.replace(off, tracking_declined=False)
        self.assertEqual(code_on(next_check_in(on, RULES, nov(3))), (ASK_START, nov(3)))
        started_on = dataclasses.replace(started(), tracking_declined=False)
        self.assertEqual(code_on(next_check_in(started_on, RULES, nov(2))), (PROGRESS, nov(12)))

    def test_completed_offers_the_report_now_then_weekly(self):
        state = dataclasses.replace(started(), status=MipStatus.COMPLETED, completed_on=dec(2))
        self.assertEqual(code_on(next_check_in(state, RULES, dec(2))), (REPORT, dec(2)))
        self.assertEqual(code_on(next_check_in(asked(state, REPORT, dec(2)), RULES, dec(2))), (REPORT, dec(9)))

    def test_report_generated_or_declined_asks_nothing(self):
        for story in (MipStoryStatus.GENERATED, MipStoryStatus.DECLINED):
            state = dataclasses.replace(started(), status=MipStatus.COMPLETED, completed_on=dec(2), story_status=story)
            self.assertIsNone(next_check_in(state, RULES, dec(3)))

    def test_story_left_midway_asks_to_continue_a_week_later(self):
        state = dataclasses.replace(started(), status=MipStatus.COMPLETED, completed_on=dec(2),
                                    story_status=MipStoryStatus.IN_PROGRESS, story_left_on=dec(10))
        self.assertEqual(code_on(next_check_in(state, RULES, dec(10))), (REPORT_CONTINUE, dec(17)))

    def test_reopened_returns_to_the_calendar_without_repeats(self):
        state = started()
        for code, on in ((PROGRESS, nov(12)), (MIDPOINT, nov(19)), (PROGRESS, nov(26)), (PROGRESS, dec(3)),
                         (END, dec(4))):
            state = asked(state, code, on)
        self.assertEqual(code_on(next_check_in(state, RULES, dec(5))), (WEEKLY, dec(7)))

    def test_completion_claim_asks_the_end_date_daily_from_the_next_day(self):
        # Scope 1.5.0 "End date follow-up": daily from the claim, even before the planned end (4 Dec).
        claimed = dataclasses.replace(started(), completion_reported_on=nov(20))
        self.assertEqual(code_on(next_check_in(claimed, RULES, nov(20))), (ASK_END, nov(21)))
        self.assertEqual(walk(claimed, nov(20), 3), [(ASK_END, nov(21)), (ASK_END, nov(22)), (ASK_END, nov(23))])
        late = dataclasses.replace(started(), completion_reported_on=dec(10))
        self.assertEqual(code_on(next_check_in(late, RULES, dec(10))), (ASK_END, dec(11)))

    def test_completion_claim_without_a_start_date_keeps_asking_the_start_date(self):
        claimed = generated(completion_reported_on=nov(3), asks={ASK_START: RuleAsks(1, nov(1))},
                            last_check_in_on=nov(1))
        self.assertEqual(code_on(next_check_in(claimed, RULES, nov(3))), (ASK_START, nov(3)))

    def test_completion_claim_on_a_closed_mip_asks_nothing(self):
        claimed = dataclasses.replace(started(), status=MipStatus.CLOSED, completion_reported_on=nov(20))
        self.assertIsNone(next_check_in(claimed, RULES, nov(20)))


# ── database layer ──────────────────────────────────────────────────────────

class EngineDatabaseTests(TestCase):
    def setUp(self):
        company = make_company()
        self.bot = make_bot(company)
        self.flow = Flow.objects.create(flow_name='saathi', flow_route=SAATHI_FLOW, bot=self.bot)
        self.rules = {}
        for code, spec in RULE_SPECS.items():
            fields = {k: v for k, v in spec.items() if k != 'code'}
            self.rules[code] = MipCheckInRule.objects.create(flow=self.flow, code=code, **fields)
        _, self.profile, _ = make_profiles()
        self.session = make_session('engine-session', self.profile, self.bot, user_id=USERID_A)
        self.now = timezone.now()
        self.today = timezone.localdate()

    def make_mip(self, *, created=None, **fields):
        mip = Mip.objects.create(profile=self.profile, user_id=USERID_A, chat_session=self.session,
                                 company=self.bot.company, title='Reading, School A', **fields)
        MipDetails.objects.create(mip=mip, goal='g', objective='o', duration_days=30,
                                  action_steps=[{'action': 'a', 'week': '1', 'status': 'PENDING'}],
                                  success_indicators=[], language='en',
                                  files={MIP_FILE_PDF: MIP_FILES[MIP_FILE_PDF], MIP_FILE_DOCX: MIP_FILES[MIP_FILE_DOCX]})
        if created:
            Mip.objects.filter(pk=mip.pk).update(created_at=created)
            mip.refresh_from_db()
        return mip

    def save_check_in(self, mip, code):
        save_in_company_db(session_id=self.session.session, profile_id=self.profile.id, initiated_by=INITIATED_BY_AI,
                           message='question', chunks=None, status=ChatStatus.IN_PROGRESS, translated_message=None,
                           stage=None, other_params={EXTRA_CONTENT_KEY: check_in_extra_content(mip, code, [])})

    def test_unsaved_mip_gets_the_start_date_question_today(self):
        mip = Mip(profile=self.profile, user_id=USERID_A, chat_session=self.session, title='t',
                  status=MipStatus.GENERATED)
        self.assertTrue(update_next_check_in(mip, today=self.today, rules=check_in_engine.active_rules(self.flow)))
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count),
                         (ASK_START, self.today, 0))

    def test_rules_come_from_the_chat_flow(self):
        mip = self.make_mip()
        self.assertEqual({r.code for r in check_in_engine.rules_for_mip(mip)}, set(RULE_SPECS))

    def test_rules_fall_back_to_the_next_question_flow(self):
        self.session.session_type = None
        self.session.save()
        mip = self.make_mip(next_check_in_rule=self.rules[ASK_START], next_check_in_on=self.today)
        self.assertEqual({r.code for r in check_in_engine.rules_for_mip(mip)}, set(RULE_SPECS))

    def test_check_in_asks_counts_saved_check_ins(self):
        mip = self.make_mip()
        self.save_check_in(mip, ASK_START)
        self.save_check_in(mip, ASK_START)
        self.assertEqual(check_in_engine.check_in_asks(mip), {ASK_START: RuleAsks(2, self.today)})

    def test_record_ask_moves_to_tomorrow(self):
        mip = self.make_mip(next_check_in_rule=self.rules[ASK_START], next_check_in_on=self.today)
        result = record_check_in_ask(mip.pk, ASK_START, now=self.now)
        self.assertIsNotNone(result)
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count),
                         (ASK_START, self.today + datetime.timedelta(days=1), 1))
        self.assertEqual(mip.last_check_in_at, self.now)
        self.assertEqual(mip.history.first().history_change_reason, MIP_HISTORY_REASON_CHECK_IN_ASKED)

    def test_record_ask_for_another_question_changes_nothing(self):
        mip = self.make_mip(next_check_in_rule=self.rules[ASK_START], next_check_in_on=self.today)
        self.assertIsNone(record_check_in_ask(mip.pk, PROGRESS, now=self.now))
        mip.refresh_from_db()
        self.assertEqual((mip.check_in_count, mip.last_check_in_at, mip.next_check_in_on), (0, None, self.today))

    def test_second_claim_the_same_day_returns_none(self):
        mip = self.make_mip(next_check_in_rule=self.rules[ASK_START], next_check_in_on=self.today)
        self.assertIsNotNone(record_check_in_ask(mip.pk, ASK_START, now=self.now))
        history_rows = mip.history.count()
        self.assertIsNone(record_check_in_ask(mip.pk, ASK_START, now=self.now))
        mip.refresh_from_db()
        self.assertEqual((mip.check_in_count, mip.history.count()), (1, history_rows))

    def started_mip_due(self, code=PROGRESS):
        start = self.today - datetime.timedelta(days=7)
        return self.make_mip(status=MipStatus.STARTED, start_date=start,
                             planned_end_date=start + datetime.timedelta(days=29),
                             next_check_in_rule=self.rules[code], next_check_in_on=self.today)

    def test_claim_on_a_mip_that_no_longer_takes_the_question_records_nothing(self):
        """Paused, closed or tracking declined after the question was stored (an admin edit): no ask, schedule emptied."""
        stops = {'paused': {'status': MipStatus.PAUSED}, 'closed': {'status': MipStatus.CLOSED},
                 'tracking declined': {'is_tracking_declined': True}}
        for name, stop in stops.items():
            with self.subTest(name):
                mip = self.started_mip_due()
                Mip.objects.filter(pk=mip.pk).update(**stop)
                with self.assertLogs('django', level='WARNING'):
                    self.assertIsNone(record_check_in_ask(mip.pk, PROGRESS, now=self.now))
                mip.refresh_from_db()
                self.assertEqual((mip.check_in_count, mip.last_check_in_at), (0, None))
                self.assertEqual((mip.next_check_in_rule, mip.next_check_in_on), (None, None))
                self.assertEqual(mip.history.first().history_change_reason, MIP_HISTORY_REASON_CHECK_INS_RECALCULATED)

    def test_claim_of_a_progress_question_after_completion_moves_to_the_completed_phase(self):
        mip = self.started_mip_due()
        Mip.objects.filter(pk=mip.pk).update(status=MipStatus.COMPLETED, status_changed_at=self.now, end_date=self.today)
        with self.assertLogs('django', level='WARNING'):
            self.assertIsNone(record_check_in_ask(mip.pk, PROGRESS, now=self.now))
        mip.refresh_from_db()
        self.assertEqual((mip.check_in_count, mip.last_check_in_at), (0, None))
        self.assertEqual(mip.next_check_in_rule.trigger, RULE_SPECS[REPORT]['trigger'])   # the report offer, not progress

    def test_claim_on_a_mip_still_in_its_phase_is_recorded(self):
        mip = self.started_mip_due()
        self.assertIsNotNone(record_check_in_ask(mip.pk, PROGRESS, now=self.now))
        mip.refresh_from_db()
        self.assertEqual(mip.last_check_in_at, self.now)
        self.assertEqual(mip.history.first().history_change_reason, MIP_HISTORY_REASON_CHECK_IN_ASKED)

    def test_moving_to_a_new_rule_restarts_the_count(self):
        ask_day = timezone.make_aware(datetime.datetime(2026, 12, 4, 10, 0))
        mip = self.make_mip(created=timezone.make_aware(datetime.datetime(2026, 11, 1, 10, 0)),
                            status=MipStatus.STARTED, start_date=nov(5), planned_end_date=dec(4),
                            next_check_in_rule=self.rules[END], next_check_in_on=dec(4))
        record_check_in_ask(mip.pk, END, now=ask_day)
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count), (WEEKLY, dec(7), 0))

    def test_no_next_question_empties_both_fields(self):
        MipCheckInRule.objects.filter(pk=self.rules[ASK_START].pk).update(max_asks=1)
        mip = self.make_mip(next_check_in_rule=self.rules[ASK_START], next_check_in_on=self.today)
        record_check_in_ask(mip.pk, ASK_START, now=self.now)
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule, mip.next_check_in_on, mip.check_in_count), (None, None, 0))
        self.assertIsNotNone(mip.last_check_in_at)

    # ── the claim asks the question owed today, not a stale stored one ──

    def days(self, n):
        return self.today + datetime.timedelta(days=n)

    def started_on(self, start_days_ago, stored, *, last_asked_days_ago=1, **fields):
        """A started 30-day MIP (made on its start day) with `stored` due today, as picked on an earlier day."""
        start = self.days(-start_days_ago)
        return self.make_mip(created=self.now - datetime.timedelta(days=start_days_ago),
                             status=MipStatus.STARTED, start_date=start,
                             planned_end_date=start + datetime.timedelta(days=29),
                             next_check_in_rule=self.rules[stored], next_check_in_on=self.today,
                             last_check_in_at=self.now - datetime.timedelta(days=last_asked_days_ago), **fields)

    def history_since(self, mip, before):
        """(reason, next rule code) of the history rows written after `before` rows, oldest first."""
        rows = list(mip.history.order_by('history_id'))[before:]
        return [(h.history_change_reason, h.next_check_in_rule.code if h.next_check_in_rule else None) for h in rows]

    def test_a_stale_midpoint_on_the_end_day_asks_the_end_check_in(self):
        """Midpoint, progress and end all missed (no timeline ask yet): the end check-in is owed today."""
        mip = self.started_on(29, MIDPOINT)
        before = mip.history.count()
        with self.assertLogs('django', level='INFO') as logs:
            claim = check_in_engine.claim_check_in(mip.pk, MIDPOINT, now=self.now)
        self.assertEqual(claim.rule.code, END)
        self.assertTrue(any(f'owed today {END}' in line for line in logs.output), logs.output)
        mip.refresh_from_db()
        # END asked: the current-rule count restarts with WEEKLY (0); END's own ask is counted in the asks map.
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count), (WEEKLY, self.days(3), 0))
        self.assertEqual(mip.last_check_in_at, self.now)
        self.assertEqual(self.history_since(mip, before), [(MIP_HISTORY_REASON_CHECK_IN_ASKED, WEEKLY)])

    def test_a_stale_progress_with_a_missed_midpoint_asks_the_midpoint(self):
        mip = self.started_on(21, PROGRESS)   # progress due today, midpoint (day 15) missed
        claim = check_in_engine.claim_check_in(mip.pk, PROGRESS, now=self.now)
        self.assertEqual(claim.rule.code, MIDPOINT)
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count), (PROGRESS, self.days(7), 0))

    def test_a_correct_stored_question_is_asked_as_before(self):
        cases = {
            'progress date': (dict(start_days_ago=7, stored=PROGRESS), PROGRESS, (MIDPOINT, self.days(7), 0)),
            'end date': (dict(start_days_ago=29, stored=END, last_asked_days_ago=8), END, (WEEKLY, self.days(3), 0)),
            'end date after a claim': (dict(start_days_ago=20, stored=ASK_END,
                                            completion_reported_on=self.days(-3)), ASK_END, (ASK_END, self.days(1), 1)),
        }
        for name, (setup, asked, after) in cases.items():
            with self.subTest(name):
                Mip.objects.all().delete()
                if setup['stored'] == END:   # progress was asked on time on day 22: only the end is owed
                    mip = self.started_on(**setup)
                    self.save_check_in(mip, PROGRESS)
                    CompanyChat.objects.update(created_at=self.now - datetime.timedelta(days=8))
                else:
                    mip = self.started_on(**setup)
                claim = check_in_engine.claim_check_in(mip.pk, setup['stored'], now=self.now)
                self.assertEqual(claim.rule.code, asked)
                mip.refresh_from_db()
                self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count), after)
                CompanyChat.objects.all().delete()
        mip = self.make_mip(next_check_in_rule=self.rules[ASK_START], next_check_in_on=self.today)
        claim = check_in_engine.claim_check_in(mip.pk, ASK_START, now=self.now)
        self.assertEqual(claim.rule.code, ASK_START)
        self.assertEqual(claim.mip.check_in_count, 1)

    def test_nothing_owed_today_sends_nothing_and_recalculates(self):
        """The stored midpoint was already asked (max 1) and nothing else is due: no fallback to the stored rule."""
        mip = self.started_on(16, MIDPOINT, last_asked_days_ago=2)
        self.save_check_in(mip, MIDPOINT)
        CompanyChat.objects.update(created_at=self.now - datetime.timedelta(days=2))
        asked_at = mip.last_check_in_at
        with self.assertLogs('django', level='WARNING'):
            self.assertIsNone(check_in_engine.claim_check_in(mip.pk, MIDPOINT, now=self.now))
        mip.refresh_from_db()
        self.assertEqual((mip.last_check_in_at, mip.check_in_count), (asked_at, 0))
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on), (PROGRESS, self.days(5)))
        self.assertEqual(mip.history.first().history_change_reason, MIP_HISTORY_REASON_CHECK_INS_RECALCULATED)

    # ── a stored date moved earlier (e.g. in admin): asked as stored when the rules owe nothing today ──

    def test_a_date_moved_earlier_is_asked_as_stored_when_nothing_is_owed(self):
        """Day 5; the engine's first progress date is day 8; PROGRESS is stored for today."""
        mip = self.started_on(4, PROGRESS, last_asked_days_ago=4)
        before = mip.history.count()
        with self.assertLogs('django', level='INFO') as logs:
            claim = check_in_engine.claim_check_in(mip.pk, PROGRESS, now=self.now)
        self.assertEqual(claim.rule.code, PROGRESS)
        self.assertTrue(any('nothing owed by the rules today' in line for line in logs.output), logs.output)
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count), (PROGRESS, self.days(3), 1))
        self.assertEqual(mip.last_check_in_at, self.now)
        self.assertEqual(self.history_since(mip, before), [(MIP_HISTORY_REASON_CHECK_IN_ASKED, PROGRESS)])

    def test_a_date_moved_later_since_it_was_found_due_is_left_as_stored(self):
        mip = self.started_on(4, PROGRESS, last_asked_days_ago=4)
        Mip.objects.filter(pk=mip.pk).update(next_check_in_on=self.days(1))
        before = mip.history.count()
        self.assertIsNone(check_in_engine.claim_check_in(mip.pk, PROGRESS, now=self.now))
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count), (PROGRESS, self.days(1), 0))
        self.assertEqual(mip.history.count(), before)

    def test_a_date_moved_earlier_for_a_switched_off_rule_or_a_paused_mip_is_not_asked(self):
        for name, change in {'rule off': None, 'paused': {'status': MipStatus.PAUSED}}.items():
            with self.subTest(name):
                Mip.objects.all().delete()
                MipCheckInRule.objects.filter(pk=self.rules[PROGRESS].pk).update(is_active=change is not None)
                mip = self.started_on(4, PROGRESS, last_asked_days_ago=4)
                if change:
                    Mip.objects.filter(pk=mip.pk).update(**change)
                with self.assertLogs('django', level='WARNING'):
                    self.assertIsNone(check_in_engine.claim_check_in(mip.pk, PROGRESS, now=self.now))
                mip.refresh_from_db()
                self.assertEqual(mip.check_in_count, 0)
                self.assertNotEqual((mip.next_check_in_rule_id, mip.next_check_in_on), (self.rules[PROGRESS].pk, self.today))

    # ── the stored date is read under the MIP lock: a date later than today is never asked early ──

    def test_stored_date_today_or_overdue_is_asked_and_tomorrow_is_not(self):
        """A new MIP whose daily start-date question (owed today by the rules) is stored for each date."""
        for name, due_in, asked in (('today', 0, True), ('overdue', -1, True), ('tomorrow', 1, False)):
            with self.subTest(name):
                Mip.objects.all().delete()
                mip = self.make_mip(created=self.now - datetime.timedelta(days=3),
                                    next_check_in_rule=self.rules[ASK_START], next_check_in_on=self.days(due_in),
                                    last_check_in_at=self.now - datetime.timedelta(days=2))
                before = mip.history.count()
                claim = check_in_engine.claim_check_in(mip.pk, ASK_START, now=self.now)
                mip.refresh_from_db()
                if asked:
                    self.assertEqual(claim.rule.code, ASK_START)
                    self.assertEqual((mip.next_check_in_on, mip.check_in_count, mip.last_check_in_at),
                                     (self.days(1), 1, self.now))
                else:
                    self.assertIsNone(claim)
                    self.assertEqual((mip.next_check_in_on, mip.check_in_count, mip.history.count()),
                                     (self.days(1), 0, before))

    def test_a_next_rule_without_a_date_cannot_be_stored(self):
        """No None date to claim: the DB keeps the next rule and its date together (both or neither)."""
        mip = self.make_mip(next_check_in_rule=self.rules[ASK_START], next_check_in_on=self.today)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Mip.objects.filter(pk=mip.pk).update(next_check_in_on=None)
        Mip.objects.filter(pk=mip.pk).update(next_check_in_rule=None, next_check_in_on=None)
        self.assertIsNone(check_in_engine.claim_check_in(mip.pk, ASK_START, now=self.now))
        mip.refresh_from_db()
        self.assertEqual((mip.check_in_count, mip.last_check_in_at), (0, None))

    def test_a_date_moved_later_while_the_rules_owe_it_today_is_left_as_stored(self):
        """Day 8: PROGRESS is owed today, but its date was moved to tomorrow after the sender found it due."""
        mip = self.started_on(7, PROGRESS, last_asked_days_ago=7)
        Mip.objects.filter(pk=mip.pk).update(next_check_in_on=self.days(1))
        before = mip.history.count()
        with self.assertLogs('django', level='INFO') as logs:
            self.assertIsNone(check_in_engine.claim_check_in(mip.pk, PROGRESS, now=self.now))
        self.assertTrue(any('not asked today' in line for line in logs.output), logs.output)
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule.code, mip.next_check_in_on, mip.check_in_count, mip.history.count()),
                         (PROGRESS, self.days(1), 0, before))
        claim = check_in_engine.claim_check_in(mip.pk, PROGRESS, now=self.now + datetime.timedelta(days=1))
        self.assertEqual(claim.rule.code, PROGRESS)   # asked on its new date

    def test_a_claim_goes_by_the_saved_date_not_a_stale_instance(self):
        """The caller loaded the MIP before another write moved its date to tomorrow: nothing is asked."""
        mip = self.started_on(7, PROGRESS, last_asked_days_ago=7)   # PROGRESS owed today
        stale = Mip.objects.get(pk=mip.pk)
        Mip.objects.filter(pk=mip.pk).update(next_check_in_on=self.days(1))
        self.assertEqual(stale.next_check_in_on, self.today)
        before = mip.history.count()
        self.assertIsNone(check_in_engine.claim_check_in(stale.pk, stale.next_check_in_rule.code, now=self.now))
        self.assertIsNone(record_check_in_ask(stale.pk, stale.next_check_in_rule.code, now=self.now))
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_on, mip.check_in_count, mip.last_check_in_at, mip.history.count()),
                         (self.days(1), 0, stale.last_check_in_at, before))

    def test_a_date_moved_to_today_is_asked_although_a_stale_instance_says_tomorrow(self):
        """Day 7: the engine stored PROGRESS for day 8; another write moved it to today (pull-forward)."""
        mip = self.started_on(6, PROGRESS, last_asked_days_ago=6)
        Mip.objects.filter(pk=mip.pk).update(next_check_in_on=self.days(1))
        stale = Mip.objects.get(pk=mip.pk)
        Mip.objects.filter(pk=mip.pk).update(next_check_in_on=self.today)
        self.assertEqual(stale.next_check_in_on, self.days(1))
        claim = check_in_engine.claim_check_in(stale.pk, stale.next_check_in_rule.code, now=self.now)
        self.assertEqual(claim.rule.code, PROGRESS)
        mip.refresh_from_db()
        self.assertEqual((mip.check_in_count, mip.last_check_in_at), (1, self.now))

    def test_record_check_in_ask_still_returns_the_mip(self):
        mip = self.started_on(29, MIDPOINT)
        result = record_check_in_ask(mip.pk, MIDPOINT, now=self.now)
        self.assertIsInstance(result, Mip)
        self.assertEqual(result.next_check_in_rule.code, WEEKLY)

    def test_switched_off_rule_is_not_asked_and_is_recalculated(self):
        mip = self.make_mip(next_check_in_rule=self.rules[ASK_START], next_check_in_on=self.today)
        MipCheckInRule.objects.filter(pk=self.rules[ASK_START].pk).update(is_active=False)
        self.assertIsNone(record_check_in_ask(mip.pk, ASK_START, now=self.now))
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule, mip.next_check_in_on, mip.last_check_in_at), (None, None, None))
        self.assertEqual(mip.history.first().history_change_reason, MIP_HISTORY_REASON_CHECK_INS_RECALCULATED)


# ── the completion-date question counts only once its message is saved ─────────────────────────

class CompletionDateClaimTests(TestCase):
    """
    ASK_END_DATE (COMPLETION_CLAIMED, check_in_engine.COUNTED_ON_DELIVERY): its claim is recorded as "claimed, not
    delivered yet"; confirm_check_in_delivered relabels that History row "Check-in asked"; release_check_in_claim
    gives the claim back. Every other rule is recorded as asked at the claim and is never released.
    """
    setUp = EngineDatabaseTests.setUp
    make_mip = EngineDatabaseTests.make_mip
    days = EngineDatabaseTests.days
    started_on = EngineDatabaseTests.started_on
    history_since = EngineDatabaseTests.history_since

    def claimed_mip(self):
        """Started 20 days ago, said complete 3 days ago, last asked yesterday: ASK_END_DATE due today."""
        return self.started_on(20, ASK_END, completion_reported_on=self.days(-3))

    def fields(self, mip):
        mip.refresh_from_db()
        return (mip.last_check_in_at, mip.check_in_count,
                mip.next_check_in_rule.code if mip.next_check_in_rule else None, mip.next_check_in_on)

    def test_the_claim_is_recorded_as_claimed_not_asked(self):
        mip = self.claimed_mip()
        last_asked, before = mip.last_check_in_at, mip.history.count()
        claim = check_in_engine.claim_check_in(mip.pk, ASK_END, now=self.now)
        self.assertEqual(claim.rule.code, ASK_END)
        self.assertEqual(claim.previous_ask_at, last_asked)
        self.assertEqual(claim.history_id, mip.history.order_by('-history_id').first().history_id)
        self.assertEqual(self.history_since(mip, before), [(MIP_HISTORY_REASON_CHECK_IN_CLAIMED, ASK_END)])
        self.assertEqual(self.fields(mip), (self.now, 1, ASK_END, self.days(1)))

    def test_confirm_relabels_the_claims_row_and_writes_no_row(self):
        mip = self.claimed_mip()
        claim = check_in_engine.claim_check_in(mip.pk, ASK_END, now=self.now)
        rows = mip.history.count()
        self.assertTrue(check_in_engine.confirm_check_in_delivered(claim))
        self.assertEqual(mip.history.get(history_id=claim.history_id).history_change_reason,
                         MIP_HISTORY_REASON_CHECK_IN_ASKED)
        self.assertEqual(mip.history.count(), rows)
        self.assertFalse(check_in_engine.confirm_check_in_delivered(claim))   # already relabelled
        self.assertEqual(self.fields(mip), (self.now, 1, ASK_END, self.days(1)))   # the claim is kept

    def test_release_gives_the_claim_back_and_it_is_due_again(self):
        mip = self.claimed_mip()
        last_asked, before = mip.last_check_in_at, mip.history.count()
        claim = check_in_engine.claim_check_in(mip.pk, ASK_END, now=self.now)
        with self.assertLogs('django', level='WARNING') as logs:
            self.assertTrue(check_in_engine.release_check_in_claim(claim))
        self.assertTrue(any('ASK_END_DATE not delivered; claim released' in line for line in logs.output))
        self.assertEqual(self.fields(mip), (last_asked, 0, ASK_END, self.today))
        self.assertEqual(self.history_since(mip, before), [(MIP_HISTORY_REASON_CHECK_IN_CLAIMED, ASK_END),
                                                           (MIP_HISTORY_REASON_CHECK_IN_RELEASED, ASK_END)])
        later = self.now + datetime.timedelta(minutes=5)
        again = check_in_engine.claim_check_in(mip.pk, ASK_END, now=later)   # not refused as "asked today"
        self.assertIsNotNone(again)
        self.assertEqual(again.previous_ask_at, last_asked)
        self.assertEqual(self.fields(mip), (later, 1, ASK_END, self.days(1)))

    def test_release_is_skipped_when_the_mip_holds_another_ask(self):
        mip = self.claimed_mip()
        claim = check_in_engine.claim_check_in(mip.pk, ASK_END, now=self.now)
        other = self.now + datetime.timedelta(seconds=1)
        Mip.objects.filter(pk=mip.pk).update(last_check_in_at=other)
        rows = mip.history.count()
        with self.assertLogs('django', level='WARNING') as logs:
            self.assertFalse(check_in_engine.release_check_in_claim(claim))
        self.assertTrue(any('claim not released' in line for line in logs.output))
        self.assertEqual(self.fields(mip), (other, 1, ASK_END, self.days(1)))
        self.assertEqual(mip.history.count(), rows)

    def test_a_completion_saved_before_the_release_is_kept(self):
        mip = self.claimed_mip()
        claim = check_in_engine.claim_check_in(mip.pk, ASK_END, now=self.now)
        self.assertIsNotNone(complete_mip(mip.pk, end_date=self.today.isoformat(), require_claim=True,
                                          today=self.today).mip)
        with self.assertLogs('django', level='WARNING'):
            self.assertTrue(check_in_engine.release_check_in_claim(claim))
        mip.refresh_from_db()
        self.assertEqual((mip.status, mip.end_date, mip.next_check_in_rule.code),
                         (MipStatus.COMPLETED, self.today, REPORT))

    def test_other_rules_are_asked_at_the_claim_and_never_released(self):
        for start_days_ago, stored in ((7, PROGRESS), (29, END)):
            with self.subTest(stored):
                Mip.objects.all().delete()
                mip = self.started_on(start_days_ago, stored)
                before = mip.history.count()
                claim = check_in_engine.claim_check_in(mip.pk, stored, now=self.now)
                self.assertIsNone(claim.history_id)
                self.assertEqual(self.history_since(mip, before)[0][0], MIP_HISTORY_REASON_CHECK_IN_ASKED)
                after_claim = self.fields(mip)
                with self.assertLogs('django', level='WARNING') as logs:
                    self.assertFalse(check_in_engine.release_check_in_claim(claim))
                self.assertTrue(any('counts as asked when claimed' in line for line in logs.output))
                self.assertFalse(check_in_engine.confirm_check_in_delivered(claim))
                self.assertEqual(self.fields(mip), after_claim)
                self.assertEqual(len(self.history_since(mip, before)), 1)

    def test_a_saved_completion_date_always_completes_the_mip(self):
        """mip_completed_iff_end_date: a STARTED MIP can't hold an end date, so no completion-date question has one."""
        mip = self.claimed_mip()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Mip.objects.filter(pk=mip.pk).update(end_date=self.today)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Mip.objects.filter(pk=mip.pk).update(status=MipStatus.COMPLETED)

    def test_a_stored_completion_date_question_is_not_asked_once_completed(self):
        """Completed with its date behind the stored question's back: the claim refuses it and recalculates."""
        mip = self.claimed_mip()
        Mip.objects.filter(pk=mip.pk).update(status=MipStatus.COMPLETED, end_date=self.days(-1),
                                             status_changed_at=self.now)
        before = mip.history.count()
        with self.assertLogs('django', level='WARNING'):
            self.assertIsNone(check_in_engine.claim_check_in(mip.pk, ASK_END, now=self.now))
        mip.refresh_from_db()
        self.assertEqual(mip.next_check_in_rule.code, REPORT)
        self.assertEqual(self.history_since(mip, before), [(MIP_HISTORY_REASON_CHECK_INS_RECALCULATED, REPORT)])

    def test_the_completion_date_question_phase_needs_a_claim_on_a_started_mip(self):
        """Pure layer: owed daily while claimed and started; never once completed (a date was saved)."""
        start = nov(5)
        claimed = MipState(status=MipStatus.STARTED, created_on=start, start_date=start, duration_days=30,
                           planned_end_date=planned_end_date(start, 30), completion_reported_on=nov(20))
        self.assertEqual(next_check_in(claimed, RULES, nov(21)).rule.code, ASK_END)
        completed = dataclasses.replace(claimed, status=MipStatus.COMPLETED, completed_on=nov(21))
        self.assertNotEqual(next_check_in(completed, RULES, nov(22)).rule.code, ASK_END)
