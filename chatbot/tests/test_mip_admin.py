"""
MIP admin screens (chatbot/admin/mip_admin.py, chatbot/filter/mip_filters.py) and Mip.company
(set in chatbot/services/mip/creation.py, backfilled by migration 0111).

Three MIPs:
  mip1  company A, chat sess-a1, user A, STARTED   (start 2026-11-01), no story
  mip2  company A, chat sess-a2, user A, COMPLETED (2026-10-01 .. 2026-10-20), story GENERATED
  mip3  company B, chat sess-b,  user B, GENERATED, story DECLINED; unsafe text and links
"""
import importlib
import io
from datetime import date, datetime, timezone as dt_timezone

import openpyxl
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.forms import CheckboxInput, MultiWidget
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from chatbot.constants.constants import (
    ADMIN_DATE_OPTION_CLEAR, ADMIN_DATE_OPTION_LAST_30_DAYS, ADMIN_DATE_OPTION_LAST_7_DAYS,
    ADMIN_DATE_OPTION_LAST_MONTH, ADMIN_DATE_OPTION_LAST_WEEK, ADMIN_DATE_OPTION_ON_DATE,
    ADMIN_DATE_OPTION_SPECIFIC_DATES, ADMIN_DATE_OPTION_TODAY, ADMIN_DATE_OPTION_YESTERDAY,
    MIP_FILE_DOCX, MIP_FILE_PDF, MIP_FILTER_PARAM_EXTERNAL_SESSION_ID, MIP_FILTER_PARAM_MIP_ID,
    MIP_FILTER_PARAM_SESSION_ID, MIP_FILTER_PARAM_USER_ID,
    MIP_HISTORY_REASON_ADMIN_ADDED, MIP_HISTORY_REASON_ADMIN_EDITED, MIP_STEP_ACTION, MIP_STEP_STATUS,
    MIP_STEP_WEEK,
)
from chatbot.models import (
    ChatSession, Company, CompanyChat, Flow, Mip, MipCheckInRule, MipDetails, MipStory, Profile, ProfileType,
)
from chatbot.models.enums import (
    EntityStatus, MipCheckInSchedule, MipCheckInTrigger, MipStatus, MipStoryProvider, MipStoryStatus,
)
from chatbot.services.mip.creation import build_mip_content, create_mip_from_download
from chatbot.services.mip.due_check_ins import due_mips
from chatbot.tests.fixtures import (
    COMPLETE_MIP_ARGUMENTS, MIP_FILES, SAATHI_FLOW, USERID_A, USERID_B, make_bot, make_company, make_profiles,
    make_session,
)

MODERATOR_EMAIL = 'moderator-b@test.example'
MODERATOR_PROFILE_ID = 1010
UNSAFE_TEXT = '<script>alert(1)</script>'


def changelist(model):
    return reverse(f'admin:chatbot_{model._meta.model_name}_changelist')


def change_url(obj):
    return reverse(f'admin:chatbot_{obj._meta.model_name}_change', args=[obj.pk])


def _add_form_data(form, data):
    """A form's current values as POST data (split date-time widgets, checkboxes, JSON as text)."""
    for bound in form:
        widget = bound.field.widget
        widget = getattr(widget, 'widget', widget)   # unwrap the admin's related-object wrapper
        value = bound.value()
        if isinstance(widget, MultiWidget):
            for index, part in enumerate(widget.decompress(value)):
                data[f'{bound.html_name}_{index}'] = '' if part is None else part
        elif isinstance(widget, CheckboxInput):
            if value:
                data[bound.html_name] = 'on'
        else:
            data[bound.html_name] = '' if value is None else value
        if bound.field.show_hidden_initial:   # fields with a callable default, as the browser posts them
            data[bound.html_initial_name] = '' if value is None else value


def change_form_data(response):
    """POST data that saves an admin change page unchanged: main form plus every inline formset."""
    data = {}
    _add_form_data(response.context['adminform'].form, data)
    for inline in response.context['inline_admin_formsets']:
        _add_form_data(inline.formset.management_form, data)
        for form in inline.formset.forms:
            _add_form_data(form, data)
    return data


class MipAdminTestBase(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.company_a = make_company()
        cls.company_b = Company.objects.create(name='Other company', slug='other-company', status=EntityStatus.ACTIVE)
        cls.bot_a = make_bot(cls.company_a)
        cls.bot_b = make_bot(cls.company_b, route='/other-bot')
        cls.ai, cls.a, cls.b = make_profiles()
        cls.sess_a1 = make_session('sess-a1', cls.a, cls.bot_a, user_id=USERID_A)
        cls.sess_a2 = make_session('sess-a2', cls.a, cls.bot_a, user_id=USERID_A)
        cls.sess_b = make_session('sess-b', cls.b, cls.bot_b, user_id=USERID_B)

        # mip1 goes through the real creation path, so it also proves company is set there.
        content, reason = build_mip_content(COMPLETE_MIP_ARGUMENTS)
        assert reason is None, reason
        cls.mip1 = create_mip_from_download(chat_session=cls.sess_a1, profile_id=cls.a.id, company_bot=cls.bot_a,
                                            content=content, files=MIP_FILES, language='en')
        Mip.objects.filter(pk=cls.mip1.pk).update(status=MipStatus.STARTED, start_date=date(2026, 11, 1),
                                                  planned_end_date=date(2026, 11, 28))

        cls.mip2 = cls.make_mip(cls.sess_a2, cls.company_a, 'Attendance drive', status=MipStatus.COMPLETED,
                                start_date=date(2026, 10, 1), planned_end_date=date(2026, 10, 28),
                                end_date=date(2026, 10, 20))
        MipStory.objects.create(
            mip=cls.mip2, status=MipStoryStatus.GENERATED, provider=MipStoryProvider.MITRA,
            external_session_id='mitra-42', language='en', story_text='Attendance went up.',
            captured_elements={'impact': {'text': 'More children came', 'source': 'user'}},
            files={MIP_FILE_PDF: 'https://files.test/story.pdf'},
            generated_at=datetime(2026, 10, 22, 6, 30, tzinfo=dt_timezone.utc),
        )

        cls.mip3 = cls.make_mip(cls.sess_b, cls.company_b, 'Math club', action=UNSAFE_TEXT,
                                files={MIP_FILE_PDF: 'javascript:alert(1)', MIP_FILE_DOCX: 'https://files.test/b.docx'})
        MipStory.objects.create(mip=cls.mip3, status=MipStoryStatus.DECLINED, language='en')

        cls.flow_a = Flow.objects.create(flow_name='saathi', flow_route=SAATHI_FLOW, bot=cls.bot_a)
        cls.rule = MipCheckInRule.objects.create(
            flow=cls.flow_a, code='MIDPOINT_CHECK_IN', name='Midpoint progress check',
            trigger=MipCheckInTrigger.START_DATE_SET, schedule_type=MipCheckInSchedule.PERCENT_OF_TIMELINE,
            percent_of_timeline=50, message_template='How is {title} going?',
        )

        user_model = get_user_model()
        cls.superuser = user_model.objects.create_superuser('mip-admin', 'admin@test.example', 'x')
        cls.moderator = user_model.objects.create_user('mip-moderator', MODERATOR_EMAIL, 'x', is_staff=True)
        cls.moderator.user_permissions.set(Permission.objects.filter(
            content_type__app_label='chatbot',
            codename__in=['view_mip', 'view_mipdetails', 'view_mipstory', 'view_mipcheckinrule'],
        ))
        # Explicit id: the AI profile was created with id=1, so the id sequence would collide.
        Profile.objects.create(id=MODERATOR_PROFILE_ID, email=MODERATOR_EMAIL, profile_type=ProfileType.MODERATOR,
                               company=cls.company_b)
        cls.mip1.refresh_from_db()

    @classmethod
    def make_mip(cls, session, company, title, action='Plan the week', files=None, **fields):
        mip = Mip.objects.create(profile=session.profile, user_id=session.user_id, chat_session=session,
                                 company=company, title=title, **fields)
        MipDetails.objects.create(
            mip=mip, goal=f'Goal of {title}', objective=f'Objective of {title}', duration_days=28,
            action_steps=[{MIP_STEP_ACTION: action, MIP_STEP_WEEK: 'Week 1', MIP_STEP_STATUS: 'PENDING'}],
            success_indicators=[f'Indicator of {title}'], files=files or MIP_FILES, language='en',
        )
        return mip

    def setUp(self):
        self.client.force_login(self.superuser)

    def result_ids(self, model, **params):
        response = self.client.get(changelist(model), params)
        self.assertEqual(response.status_code, 200, response.content[:500])
        return {obj.pk for obj in response.context['cl'].result_list}


class MipCompanyTests(MipAdminTestBase):

    def test_creation_sets_company_from_the_chat_bot(self):
        self.assertEqual(self.mip1.company_id, self.company_a.id)

    def test_backfill_sets_company_from_chat_and_leaves_botless_chats_empty(self):
        backfill = importlib.import_module('chatbot.migrations.0111_mip_company_backfill').backfill_mip_company
        Mip.objects.update(company=None)
        type(self.sess_b).objects.filter(pk=self.sess_b.pk).update(company_bot=None)

        backfill(apps, None)
        backfill(apps, None)   # idempotent

        companies = dict(Mip.objects.values_list('pk', 'company_id'))
        self.assertEqual(companies, {self.mip1.pk: self.company_a.id, self.mip2.pk: self.company_a.id,
                                     self.mip3.pk: None})


class MipListFilterTests(MipAdminTestBase):

    def test_list_shows_all_mips_to_a_superuser(self):
        self.assertEqual(self.result_ids(Mip), {self.mip1.pk, self.mip2.pk, self.mip3.pk})

    def test_mip_list_and_page_show_the_session_id_linked_to_its_chat(self):
        session_link = f'<a href="{change_url(self.sess_a2)}">sess-a2</a>'
        response = self.client.get(changelist(Mip))
        headers = [str(header['text']) for header in response.context['result_headers']]
        self.assertIn('Session ID', headers)
        self.assertNotIn('Chat', headers)
        self.assertContains(response, session_link, html=True)
        response = self.client.get(change_url(self.mip2))
        self.assertContains(response, 'Session ID')
        self.assertContains(response, session_link, html=True)

    def test_mip_id_user_id_and_session_id_boxes(self):
        self.assertEqual(self.result_ids(Mip, **{MIP_FILTER_PARAM_MIP_ID: self.mip2.pk}), {self.mip2.pk})
        self.assertEqual(self.result_ids(Mip, **{MIP_FILTER_PARAM_MIP_ID: 'abc'}), set())
        self.assertEqual(self.result_ids(Mip, **{MIP_FILTER_PARAM_USER_ID: f'  {USERID_B} '}), {self.mip3.pk})
        self.assertEqual(self.result_ids(Mip, **{MIP_FILTER_PARAM_SESSION_ID: 'sess-a2'}), {self.mip2.pk})
        self.assertEqual(self.result_ids(Mip, **{MIP_FILTER_PARAM_SESSION_ID: 'sess-a'}), set())  # exact match
        self.assertEqual(self.result_ids(Mip, **{MIP_FILTER_PARAM_USER_ID: ''}),
                         {self.mip1.pk, self.mip2.pk, self.mip3.pk})

    def test_start_and_end_date_ranges(self):
        self.assertEqual(self.result_ids(Mip, start_date__gte='2026-10-15'), {self.mip1.pk})
        self.assertEqual(self.result_ids(Mip, start_date__lte='2026-10-15'), {self.mip2.pk})
        self.assertEqual(self.result_ids(Mip, start_date__gte='2026-10-01', start_date__lte='2026-11-01'),
                         {self.mip1.pk, self.mip2.pk})
        self.assertEqual(self.result_ids(Mip, end_date__gte='2026-10-20', end_date__lte='2026-10-20'),
                         {self.mip2.pk})
        self.assertEqual(self.result_ids(Mip, start_date__gte='', end_date__lte=''),
                         {self.mip1.pk, self.mip2.pk, self.mip3.pk})

    def test_invalid_date_shows_the_invalid_filter_page_not_an_error(self):
        response = self.client.get(changelist(Mip), {'start_date__gte': 'not-a-date'})
        self.assertEqual(response.status_code, 302)
        self.assertIn('e=1', response['Location'])

    def test_mip_status_company_and_tracking(self):
        self.assertEqual(self.result_ids(Mip, status__exact=MipStatus.COMPLETED), {self.mip2.pk})
        self.assertEqual(self.result_ids(Mip, status__exact=MipStatus.STARTED), {self.mip1.pk})
        self.assertEqual(self.result_ids(Mip, status__exact=MipStatus.GENERATED), {self.mip3.pk})
        self.assertEqual(self.result_ids(Mip, company=self.company_b.pk), {self.mip3.pk})
        self.assertEqual(self.result_ids(Mip, company='abc'), set())
        self.assertEqual(self.result_ids(Mip, is_tracking_declined__exact='0'),
                         {self.mip1.pk, self.mip2.pk, self.mip3.pk})

    def test_created_date_filter_still_applies(self):
        self.assertEqual(self.result_ids(Mip, created_at__gte='2000-01-01'), {self.mip1.pk, self.mip2.pk, self.mip3.pk})
        self.assertEqual(self.result_ids(Mip, created_at__lte='2000-01-01'), set())
        self.assertEqual(self.result_ids(MipStory, created_at__gte='2000-01-01'),
                         {self.mip2.story.pk, self.mip3.story.pk})
        self.assertEqual(self.result_ids(MipStory, created_at__lte='2000-01-01'), set())

    def test_search(self):
        self.assertEqual(self.result_ids(Mip, q=USERID_B), {self.mip3.pk})
        self.assertEqual(self.result_ids(Mip, q='sess-a1'), {self.mip1.pk})
        self.assertEqual(self.result_ids(Mip, q='Attendance'), {self.mip2.pk})
        self.assertIn(self.mip3.pk, self.result_ids(Mip, q=str(self.mip3.pk)))
        self.assertEqual(self.result_ids(Mip, q='no-such-thing'), set())

    def test_status_filter_is_the_mip_status_not_the_story_status(self):
        response = self.client.get(changelist(Mip))
        titles = [str(spec.title) for spec in response.context['cl'].filter_specs]
        self.assertIn('Status', titles)
        self.assertNotIn('MIP status', titles)
        self.assertNotIn('Story status', titles)
        status_spec = next(spec for spec in response.context['cl'].filter_specs if str(spec.title) == 'Status')
        self.assertEqual(status_spec.field.name, 'status')
        self.assertEqual([value for value, _ in status_spec.field.flatchoices], list(MipStatus.values))

    def test_created_date_dropdown_has_quick_ranges_only_on_the_mip_and_story_lists(self):
        kept = (ADMIN_DATE_OPTION_CLEAR, ADMIN_DATE_OPTION_TODAY, ADMIN_DATE_OPTION_LAST_7_DAYS,
                ADMIN_DATE_OPTION_LAST_30_DAYS)
        dropped = (ADMIN_DATE_OPTION_YESTERDAY, ADMIN_DATE_OPTION_LAST_WEEK, ADMIN_DATE_OPTION_LAST_MONTH,
                   ADMIN_DATE_OPTION_SPECIFIC_DATES, ADMIN_DATE_OPTION_ON_DATE)
        for model in (Mip, MipStory):
            with self.subTest(model=model.__name__):
                response = self.client.get(changelist(model))
                self.assertContains(response, '<option selected value="default_date">Created date</option>',
                                    html=True)
                for value in kept:
                    self.assertContains(response, f'<option value="{value}">', count=1)
                for value in dropped:
                    self.assertNotContains(response, f'<option value="{value}">')
                self.assertNotContains(response, '<option selected value="default_date">Date</option>', html=True)

        # The other screens sharing templates/admin/filter.html keep the full dropdown.
        response = self.client.get(changelist(MipDetails))
        self.assertContains(response, '<option selected value="default_date">Date</option>', html=True)
        for value in kept + dropped:
            self.assertContains(response, f'<option value="{value}">', count=1)

    def test_filter_boxes_render_with_their_values(self):
        response = self.client.get(changelist(Mip), {MIP_FILTER_PARAM_USER_ID: USERID_B,
                                                     'start_date__gte': '2026-10-15'})
        self.assertContains(response, f'name="{MIP_FILTER_PARAM_USER_ID}" value="{USERID_B}"')
        self.assertContains(response, 'name="start_date__gte" value="2026-10-15"')
        self.assertContains(response, f'name="{MIP_FILTER_PARAM_SESSION_ID}" value=""')

    def test_story_session_and_external_session_boxes(self):
        all_stories = {self.mip2.story.pk, self.mip3.story.pk}
        external = MIP_FILTER_PARAM_EXTERNAL_SESSION_ID
        self.assertEqual(self.result_ids(MipStory, **{external: 'mitra-42'}), {self.mip2.story.pk})
        self.assertEqual(self.result_ids(MipStory, **{external: '  mitra-42 '}), {self.mip2.story.pk})
        self.assertEqual(self.result_ids(MipStory, **{external: 'mitra-4'}), set())   # exact match
        self.assertEqual(self.result_ids(MipStory, **{external: 'sess-a2'}), set())   # not the Saathi session
        self.assertEqual(self.result_ids(MipStory, **{external: ''}), all_stories)
        self.assertEqual(self.result_ids(MipStory, **{MIP_FILTER_PARAM_SESSION_ID: 'sess-a2'}), {self.mip2.story.pk})
        self.assertEqual(self.result_ids(MipStory, **{MIP_FILTER_PARAM_SESSION_ID: 'sess-b'}), {self.mip3.story.pk})
        self.assertEqual(self.result_ids(MipStory, **{MIP_FILTER_PARAM_SESSION_ID: 'mitra-42'}), set())
        self.assertEqual(self.result_ids(MipStory, **{MIP_FILTER_PARAM_SESSION_ID: 'sess-a2', external: 'mitra-42'}),
                         {self.mip2.story.pk})
        self.assertEqual(self.result_ids(MipStory, **{MIP_FILTER_PARAM_SESSION_ID: 'sess-b', external: 'mitra-42'}),
                         set())

        response = self.client.get(changelist(MipStory), {external: 'mitra-42'})
        titles = [str(spec.title) for spec in response.context['cl'].filter_specs]
        self.assertIn('Session ID', titles)
        self.assertIn('External session ID', titles)
        self.assertNotIn('Chat session ID', titles)
        self.assertContains(response, f'name="{external}" value="mitra-42"')
        self.assertContains(response, f'name="{MIP_FILTER_PARAM_SESSION_ID}" value=""')

    def test_external_session_box_is_only_on_the_story_screen(self):
        for model in (Mip, MipDetails):
            response = self.client.get(changelist(model))
            titles = [str(spec.title) for spec in response.context['cl'].filter_specs]
            self.assertIn('Session ID', titles, model)
            self.assertNotIn('External session ID', titles, model)


class MipViewPageTests(MipAdminTestBase):

    def test_view_page_shows_mip_plan_and_story_on_one_page(self):
        response = self.client.get(change_url(self.mip2))
        self.assertEqual(response.status_code, 200)
        for text in ('Attendance drive', 'Goal of Attendance drive', 'Indicator of Attendance drive',
                     '<th>Action</th>', 'Plan the week', 'href="https://files.test/plan.pdf"',
                     'Attendance went up.', 'mitra-42', 'More children came', 'href="https://files.test/story.pdf"',
                     'sess-a2'):
            self.assertContains(response, text)

    def test_llm_text_is_escaped_and_unsafe_links_are_not_links(self):
        response = self.client.get(change_url(self.mip3))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')
        self.assertNotContains(response, UNSAFE_TEXT)
        self.assertNotContains(response, 'href="javascript:')
        self.assertContains(response, 'href="https://files.test/b.docx"')

    def test_mip_without_story_still_renders(self):
        self.assertEqual(self.client.get(change_url(self.mip1)).status_code, 200)

    def test_details_story_and_rule_screens(self):
        self.assertEqual(self.result_ids(MipDetails, **{MIP_FILTER_PARAM_SESSION_ID: 'sess-b'}),
                         {self.mip3.details.pk})
        self.assertEqual(self.result_ids(MipDetails, company=self.company_a.pk),
                         {self.mip1.details.pk, self.mip2.details.pk})
        self.assertEqual(self.result_ids(MipStory, **{MIP_FILTER_PARAM_USER_ID: USERID_A}), {self.mip2.story.pk})
        self.assertEqual(self.result_ids(MipStory, **{MIP_FILTER_PARAM_MIP_ID: self.mip3.pk}), {self.mip3.story.pk})
        self.assertEqual(self.result_ids(MipStory, status=MipStoryStatus.DECLINED), {self.mip3.story.pk})
        self.assertEqual(self.result_ids(MipStory, q='mitra-42'), {self.mip2.story.pk})
        self.assertEqual(self.result_ids(MipCheckInRule), {self.rule.pk})
        self.assertContains(self.client.get(changelist(MipCheckInRule)), '50% of timeline')
        for obj in (self.mip2.details, self.mip2.story, self.rule):
            self.assertEqual(self.client.get(change_url(obj)).status_code, 200, obj)


class MipReadOnlyTests(MipAdminTestBase):

    def test_superuser_adds_only_rules_and_deletes_nothing(self):
        for model, obj in ((Mip, self.mip2), (MipDetails, self.mip2.details), (MipStory, self.mip2.story),
                           (MipCheckInRule, self.rule)):
            name = model._meta.model_name
            expected_add = 200 if model is MipCheckInRule else 403
            self.assertEqual(self.client.get(reverse(f'admin:chatbot_{name}_add')).status_code, expected_add, name)
            self.assertEqual(self.client.get(reverse(f'admin:chatbot_{name}_delete', args=[obj.pk])).status_code,
                             403, name)

    def test_plan_stays_read_only(self):
        details = self.mip2.details
        self.assertEqual(self.client.post(change_url(details), {'goal': 'x'}).status_code, 403)
        self.assertNotContains(self.client.get(change_url(details)), 'name="_save"')
        details.refresh_from_db()
        self.assertEqual(details.goal, 'Goal of Attendance drive')

    def test_history_is_viewable_but_cannot_revert(self):
        mip = Mip.objects.get(pk=self.mip2.pk)
        mip.title = 'Renamed'
        mip.save()
        old_version = mip.history.order_by('history_date').first()
        self.assertEqual(self.client.get(reverse('admin:chatbot_mip_history', args=[mip.pk])).status_code, 200)
        version_url = reverse('admin:chatbot_mip_simple_history', args=[mip.pk, old_version.history_id])
        response = self.client.get(version_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'value="Revert"')   # editors get no Revert button either
        self.assertEqual(self.client.post(version_url, {}).status_code, 403)
        mip.refresh_from_db()
        self.assertEqual(mip.title, 'Renamed')


class MipEditTests(MipAdminTestBase):

    def edit(self, obj, **changes):
        url = change_url(obj)
        data = change_form_data(self.client.get(url))
        data.update(changes)
        return self.client.post(url, data)

    def test_superuser_edits_mip_tracking_fields_and_history_records_it(self):
        before = Mip.objects.get(pk=self.mip3.pk).status_changed_at
        response = self.edit(self.mip3, title='Math club v2', status=MipStatus.STARTED, start_date='2026-11-02',
                             user_id='someone-else', company=str(self.company_a.pk))   # locked: ignored
        self.assertEqual(response.status_code, 302, response.content[:500])
        mip = Mip.objects.get(pk=self.mip3.pk)
        self.assertEqual((mip.title, mip.status, mip.start_date), ('Math club v2', MipStatus.STARTED, date(2026, 11, 2)))
        self.assertEqual((mip.user_id, mip.company_id), (USERID_B, self.company_b.id))
        self.assertGreater(mip.status_changed_at, before)
        latest = mip.history.latest('history_date')
        self.assertEqual((latest.history_type, latest.history_user, latest.history_change_reason),
                         ('~', self.superuser, MIP_HISTORY_REASON_ADMIN_EDITED))

    def test_edit_that_breaks_a_model_rule_is_a_form_error_not_a_crash(self):
        response = self.edit(self.mip3, status=MipStatus.STARTED, start_date='')   # STARTED needs a start date
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['adminform'].form.errors)
        self.assertEqual(Mip.objects.get(pk=self.mip3.pk).status, MipStatus.GENERATED)

    def scheduled_mip1(self):
        """mip1 (STARTED) with its midpoint check-in stored for 11 Dec, as the engine left it."""
        Mip.objects.filter(pk=self.mip1.pk).update(next_check_in_rule=self.rule, next_check_in_on=date(2026, 12, 11))
        return Mip.objects.get(pk=self.mip1.pk)

    def test_pausing_clears_the_next_check_in_and_resuming_brings_it_back(self):
        mip = self.scheduled_mip1()
        self.assertEqual(self.edit(mip, status=MipStatus.PAUSED).status_code, 302)
        mip.refresh_from_db()
        self.assertEqual((mip.status, mip.next_check_in_rule, mip.next_check_in_on), (MipStatus.PAUSED, None, None))
        self.assertEqual(mip.history.latest('history_date').history_change_reason, MIP_HISTORY_REASON_ADMIN_EDITED)

        self.assertEqual(self.edit(mip, status=MipStatus.STARTED).status_code, 302)
        mip.refresh_from_db()
        self.assertEqual(mip.next_check_in_rule, self.rule)   # the missed midpoint is due again
        self.assertIsNotNone(mip.next_check_in_on)

    def test_closing_or_declining_tracking_clears_the_next_check_in(self):
        for name, change in {'closed': {'status': MipStatus.CLOSED}, 'declined': {'is_tracking_declined': 'on'}}.items():
            with self.subTest(name):
                mip = self.scheduled_mip1()
                Mip.objects.filter(pk=mip.pk).update(status=MipStatus.STARTED, is_tracking_declined=False)
                self.assertEqual(self.edit(mip, **change).status_code, 302)
                mip.refresh_from_db()
                self.assertEqual((mip.next_check_in_rule, mip.next_check_in_on), (None, None))

    def test_a_next_check_in_set_by_hand_in_the_same_save_is_kept(self):
        mip = self.scheduled_mip1()
        response = self.edit(mip, status=MipStatus.PAUSED, next_check_in_on='2026-12-20')
        self.assertEqual(response.status_code, 302)
        mip.refresh_from_db()
        self.assertEqual((mip.status, mip.next_check_in_rule, mip.next_check_in_on),
                         (MipStatus.PAUSED, self.rule, date(2026, 12, 20)))

    def test_a_next_check_in_cleared_in_admin_stays_cleared_when_the_chat_opens(self):
        mip = Mip.objects.get(pk=self.mip1.pk)
        mip.next_check_in_rule, mip.next_check_in_on = self.rule, date(2026, 12, 11)
        mip.save()   # saved as the engine saves it, so History records the scheduled question
        response = self.edit(mip, next_check_in_rule='', next_check_in_on='')
        self.assertEqual(response.status_code, 302, response.content[:500])
        rows = mip.history.count()
        for _ in range(2):   # opening the chat twice
            due_mips('sess-a1', timezone.localdate())
        mip.refresh_from_db()
        self.assertEqual((mip.next_check_in_rule, mip.next_check_in_on), (None, None))
        self.assertEqual(mip.history.count(), rows)
        self.assertEqual(mip.history.latest('history_date').history_change_reason, MIP_HISTORY_REASON_ADMIN_EDITED)

    def test_next_check_in_choices_are_the_mips_company_rules(self):
        response = self.client.get(change_url(self.mip1))
        choices = response.context['adminform'].form.fields['next_check_in_rule'].queryset
        self.assertEqual(list(choices), [self.rule])
        response = self.client.get(change_url(self.mip3))   # company B has no rules
        self.assertEqual(list(response.context['adminform'].form.fields['next_check_in_rule'].queryset), [])

    def test_saving_without_changes_writes_no_history_row(self):
        counts = (self.mip2.history.count(), self.mip2.story.history.count())
        self.assertEqual(self.edit(self.mip2).status_code, 302)
        self.assertEqual((self.mip2.history.count(), self.mip2.story.history.count()), counts)

    def test_story_edited_on_the_mip_page_is_saved_with_its_history(self):
        mip_rows = self.mip2.history.count()
        response = self.edit(self.mip2, **{'story-0-story_text': 'Attendance went way up.'})
        self.assertEqual(response.status_code, 302, response.content[:500])
        story = MipStory.objects.get(mip=self.mip2)
        self.assertEqual(story.story_text, 'Attendance went way up.')
        latest = story.history.latest('history_date')
        self.assertEqual((latest.history_user, latest.history_change_reason),
                         (self.superuser, MIP_HISTORY_REASON_ADMIN_EDITED))
        self.assertEqual(self.mip2.history.count(), mip_rows)   # only the story changed

    def test_story_screen_edit_and_its_model_rules(self):
        story = self.mip2.story
        response = self.edit(story, files='null')   # GENERATED needs a pdf
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['adminform'].form.errors)
        response = self.edit(story, external_session_id='mitra-43')
        self.assertEqual(response.status_code, 302, response.content[:500])
        story.refresh_from_db()
        self.assertEqual(story.external_session_id, 'mitra-43')

    def test_editors_see_json_boxes_viewers_see_rendered_story(self):
        self.assertContains(self.client.get(change_url(self.mip2.story)), 'name="captured_elements"')
        self.client.force_login(self.moderator)
        response = self.client.get(change_url(self.mip3.story))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="captured_elements"')
        self.assertNotContains(response, 'name="_save"')


class MipCheckInRuleEditTests(MipAdminTestBase):

    def rule_data(self, **overrides):
        data = {
            'flow': self.flow_a.pk, 'code': 'NEW_RULE', 'name': 'New rule', 'is_active': 'on',
            'trigger': MipCheckInTrigger.START_DATE_SET, 'schedule_type': MipCheckInSchedule.EVERY_N_DAYS,
            'day_offsets': '', 'every_n_days': '3', 'percent_of_timeline': '', 'max_asks': '', 'priority': '5',
            'message_template': 'How is {title} going since {start_date}?',
            'quick_reply_chips': '["Going well", "Need help"]',
        }
        data.update(overrides)
        return data

    def test_superuser_adds_a_rule_and_history_records_it(self):
        response = self.client.post(reverse('admin:chatbot_mipcheckinrule_add'), self.rule_data())
        self.assertEqual(response.status_code, 302, response.content[:500])
        rule = MipCheckInRule.objects.get(flow=self.flow_a, code='NEW_RULE')
        self.assertEqual((rule.every_n_days, rule.quick_reply_chips), (3, ['Going well', 'Need help']))
        latest = rule.history.latest('history_date')
        self.assertEqual((latest.history_type, latest.history_user, latest.history_change_reason),
                         ('+', self.superuser, MIP_HISTORY_REASON_ADMIN_ADDED))
        self.assertContains(self.client.get(change_url(rule)), 'mip_check_in_rules.py')   # the sync note

    def test_rule_form_refuses_what_the_sync_would_refuse(self):
        cases = {
            'unknown placeholder': dict(message_template='Hi {name}'),
            'broken placeholder': dict(message_template='Hi {title'),
            'empty chip': dict(quick_reply_chips='["Yes", " "]'),
            'chips not a list': dict(quick_reply_chips='"Yes"'),
            'negative day offset': dict(schedule_type=MipCheckInSchedule.DAY_OFFSETS, every_n_days='',
                                        day_offsets='[1, -2]'),
            'two schedule parameters': dict(percent_of_timeline='50'),
            'code already in the flow': dict(code=self.rule.code),
        }
        for case, overrides in cases.items():
            response = self.client.post(reverse('admin:chatbot_mipcheckinrule_add'), self.rule_data(**overrides))
            self.assertEqual(response.status_code, 200, case)
            self.assertTrue(response.context['adminform'].form.errors, case)
        self.assertEqual(MipCheckInRule.objects.count(), 1)

    def test_superuser_edits_an_existing_rule(self):
        url = change_url(self.rule)
        data = change_form_data(self.client.get(url))
        data['name'] = 'Midpoint check (edited)'
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.rule.refresh_from_db()
        self.assertEqual(self.rule.name, 'Midpoint check (edited)')


def history_url(obj):
    return reverse(f'admin:chatbot_{obj._meta.model_name}_history', args=[obj.pk])


def version_url(obj):
    return reverse(f'admin:chatbot_{obj._meta.model_name}_simple_history',
                   args=[obj.pk, obj.history.latest('history_date').history_id])


class MipHistoryTests(MipAdminTestBase):

    def test_mip_history_lists_mip_plan_and_story_changes_newest_first(self):
        details = MipDetails.objects.get(mip=self.mip2)
        details.goal = 'New goal'
        details.save()

        response = self.client.get(history_url(self.mip2))
        self.assertEqual(response.status_code, 200)
        records = list(response.context['page_obj'])
        self.assertEqual([(r.timeline_part, r.history_type) for r in records],
                         [('Plan', '~'), ('Story', '+'), ('Plan', '+'), ('MIP', '+')])
        # The plan change is diffed against the plan's previous version, not the story's.
        self.assertEqual([(c['old'], c['new']) for c in records[0].history_delta_changes],
                         [('Goal of Attendance drive', 'New goal')])
        self.assertContains(response, 'New goal')
        for record, model in ((records[0], 'mipdetails'), (records[1], 'mipstory'), (records[3], 'mip')):
            self.assertContains(response, 'href="{}"'.format(
                reverse(f'admin:chatbot_{model}_simple_history', args=[record.id, record.history_id])))
        self.assertNotContains(response, reverse('admin:chatbot_mip_simple_history',
                                                 args=[self.mip2.pk, records[0].history_id]))

    def test_every_list_has_a_history_link_per_row(self):
        for model, obj in ((Mip, self.mip2), (MipDetails, self.mip2.details), (MipStory, self.mip2.story),
                           (MipCheckInRule, self.rule)):
            self.assertContains(self.client.get(changelist(model)), f'href="{history_url(obj)}"', msg_prefix=str(obj))
            self.assertEqual(self.client.get(history_url(obj)).status_code, 200, obj)

    def test_history_page_for_a_non_numeric_id_is_not_found(self):
        self.assertEqual(self.client.get(reverse('admin:chatbot_mip_history', args=['abc'])).status_code, 404)
        self.assertEqual(self.client.get(reverse('admin:chatbot_mip_simple_history', args=['abc', 1])).status_code,
                         404)


class MipModeratorTests(MipAdminTestBase):

    def setUp(self):
        self.client.force_login(self.moderator)

    def test_moderator_views_but_cannot_edit_or_add(self):
        response = self.client.get(change_url(self.mip3))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="_save"')
        self.assertEqual(self.client.post(change_url(self.mip3), {'title': 'x'}).status_code, 403)
        self.assertEqual(self.client.post(change_url(self.mip3.story), {'story_text': 'x'}).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin:chatbot_mipcheckinrule_add')).status_code, 403)
        self.assertEqual(Mip.objects.get(pk=self.mip3.pk).title, 'Math club')

    def test_moderator_history_pages_show_only_their_company(self):
        own = (self.mip3, self.mip3.details, self.mip3.story)
        other = (self.mip2, self.mip2.details, self.mip2.story, self.rule)
        for obj in own:
            self.assertEqual(self.client.get(history_url(obj)).status_code, 200, obj)
            self.assertEqual(self.client.get(version_url(obj)).status_code, 200, obj)
        for obj in other:
            self.assertEqual(self.client.get(history_url(obj)).status_code, 404, obj)
            self.assertEqual(self.client.get(version_url(obj)).status_code, 404, obj)

    def test_plan_and_story_history_rows_are_text_without_their_view_permission(self):
        self.moderator.user_permissions.remove(*Permission.objects.filter(
            content_type__app_label='chatbot', codename__in=['view_mipdetails', 'view_mipstory']))
        response = self.client.get(history_url(self.mip3))
        self.assertEqual(response.status_code, 200)
        self.assertEqual({r.timeline_part for r in response.context['page_obj']}, {'MIP', 'Plan', 'Story'})
        self.assertContains(response, version_url(self.mip3))
        # Version links start with the row's history URL.
        self.assertNotContains(response, history_url(self.mip3.details))
        self.assertNotContains(response, history_url(self.mip3.story))

    def test_moderator_sees_only_their_company_on_every_screen(self):
        self.assertEqual(self.result_ids(Mip), {self.mip3.pk})
        self.assertEqual(self.result_ids(MipDetails), {self.mip3.details.pk})
        self.assertEqual(self.result_ids(MipStory), {self.mip3.story.pk})
        self.assertEqual(self.result_ids(MipCheckInRule), set())   # the rule's flow belongs to company A
        self.assertNotEqual(self.client.get(change_url(self.mip1)).status_code, 200)

    def test_moderator_company_filter_lists_only_their_company(self):
        response = self.client.get(changelist(Mip))
        spec = next(s for s in response.context['cl'].filter_specs if getattr(s, 'parameter_name', None) == 'company')
        self.assertEqual(spec.lookup_choices, [(self.company_b.id, self.company_b.name)])

    def test_moderator_sees_plan_and_story_on_their_mip_page(self):
        self.moderator.user_permissions.remove(*Permission.objects.filter(
            content_type__app_label='chatbot', codename__in=['view_mipdetails', 'view_mipstory']))
        response = self.client.get(change_url(self.mip3))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Goal of Math club')
        self.assertContains(response, 'Improvement story')

    def test_staff_without_moderator_profile_sees_nothing(self):
        other = get_user_model().objects.create_user('plain-staff', 'plain@test.example', 'x', is_staff=True)
        other.user_permissions.set(self.moderator.user_permissions.all())
        self.client.force_login(other)
        self.assertEqual(self.result_ids(Mip), set())


def export_url(model, ids):
    return f"{reverse(f'admin:chatbot_{model._meta.model_name}_export_all')}?ids={','.join(map(str, ids))}"


class MipExportTests(MipAdminTestBase):

    def sheet_rows(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertIn('spreadsheetml', response['Content-Type'])
        sheet = openpyxl.load_workbook(io.BytesIO(response.content)).active
        rows = list(sheet.iter_rows(values_only=True))
        return [dict(zip(rows[0], row)) for row in rows[1:]]

    def export_rows(self, ids):
        response = self.client.post(changelist(Mip), {'action': 'export_selected_records',
                                                      '_selected_action': [str(i) for i in ids]})
        self.assertEqual(response.status_code, 302, response.content[:300])
        return self.sheet_rows(self.client.get(response['Location']))

    def test_export_has_plan_story_and_company_columns(self):
        rows = {row['id']: row for row in self.export_rows([self.mip1.pk, self.mip2.pk, self.mip3.pk])}
        self.assertEqual(set(rows), {str(self.mip1.pk), str(self.mip2.pk), str(self.mip3.pk)})
        row = rows[str(self.mip2.pk)]
        self.assertEqual(row['company_name'], self.company_a.name)
        self.assertEqual(row['session_id'], 'sess-a2')
        self.assertEqual(row['plan_goal'], 'Goal of Attendance drive')
        self.assertEqual(row['plan_pdf'], MIP_FILES[MIP_FILE_PDF])
        self.assertEqual(row['story_status'], MipStoryStatus.GENERATED)
        self.assertEqual(row['story_pdf'], 'https://files.test/story.pdf')
        self.assertIn(rows[str(self.mip1.pk)]['story_status'], (None, ''))   # no story: empty cell

    def test_moderator_export_is_scoped_to_their_company(self):
        self.client.force_login(self.moderator)
        rows = self.export_rows([self.mip1.pk, self.mip2.pk, self.mip3.pk])
        self.assertEqual([row['id'] for row in rows], [str(self.mip3.pk)])

    def test_moderator_export_url_is_scoped_to_their_company(self):
        # The export URL opened directly, not through the list page's action.
        self.client.force_login(self.moderator)
        rows = self.sheet_rows(self.client.get(export_url(Mip, [self.mip1.pk, self.mip2.pk, self.mip3.pk])))
        self.assertEqual([row['id'] for row in rows], [str(self.mip3.pk)])

    def test_export_without_view_permission_is_denied(self):
        self.moderator.user_permissions.remove(*Permission.objects.filter(
            content_type__app_label='chatbot', codename='view_mip'))
        self.client.force_login(self.moderator)
        response = self.client.get(export_url(Mip, [self.mip1.pk, self.mip2.pk, self.mip3.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('spreadsheetml', response.get('Content-Type', ''))

    def test_chat_and_session_exports_need_their_view_permission(self):
        # Company chats and chat sessions use the same export view; the moderator has only MIP permissions.
        sessions = [self.sess_a1.pk, self.sess_a2.pk, self.sess_b.pk]
        self.client.force_login(self.moderator)
        self.assertEqual(self.client.get(export_url(CompanyChat, [])).status_code, 403)
        self.assertEqual(self.client.get(export_url(ChatSession, sessions)).status_code, 403)
        self.client.force_login(self.superuser)
        self.sheet_rows(self.client.get(export_url(CompanyChat, [])))
        self.assertEqual(len(self.sheet_rows(self.client.get(export_url(ChatSession, sessions)))), 3)

    def sheet_cells(self, response):
        """Each data row as {header: cell}, so a test can check the cell's type as well as its value."""
        self.assertEqual(response.status_code, 200)
        rows = list(openpyxl.load_workbook(io.BytesIO(response.content)).active.iter_rows())
        headers = [cell.value for cell in rows[0]]
        return [dict(zip(headers, row)) for row in rows[1:]]

    def assert_text_cell(self, cell, text):
        self.assertEqual((cell.data_type, cell.value), ('s', text))

    def test_export_keeps_formula_like_text_as_text(self):
        # Chat-generated text that starts with '=' (or is an error code) must not become a live formula.
        formula = '=HYPERLINK("https://evil.test","click")'
        Mip.objects.filter(pk=self.mip3.pk).update(title='=1+1')
        MipDetails.objects.filter(mip=self.mip3).update(goal=formula, objective='#N/A')
        cells = {row['id'].value: row for row in self.sheet_cells(self.client.get(export_url(Mip, [self.mip3.pk])))}
        row = cells[str(self.mip3.pk)]
        self.assert_text_cell(row['title'], '=1+1')
        self.assert_text_cell(row['plan_goal'], formula)
        self.assert_text_cell(row['plan_objective'], '#N/A')
        self.assertEqual(row['plan_duration_days'].value, 28)   # numbers stay numbers

    def test_chat_export_keeps_formula_like_messages_as_text(self):
        message = '=cmd|" /C calc"!A0'
        chat = CompanyChat.objects.create(session='sess-a1', sender=self.a, receiver=self.ai, message=message)
        [row] = self.sheet_cells(self.client.get(export_url(CompanyChat, [chat.pk])))
        self.assert_text_cell(row['message'], message)
