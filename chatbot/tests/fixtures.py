"""
Test data shared by the chatbot tests.

Profiles get explicit ids so fixtures never collide with the AI profile, which must
be id=1 (save_in_company_db does Profile.objects.get(id=1)).
"""
from chatbot.constants.constants import (
    MIP_ARG_ACTION_PLAN, MIP_ARG_DURATION, MIP_ARG_GOAL, MIP_ARG_OBJECTIVE, MIP_ARG_SUCCESS_INDICATORS,
    MIP_ARG_TITLE, MIP_FILE_DOCX, MIP_FILE_PDF, MIP_STEP_ACTION, MIP_STEP_WEEK,
)
from chatbot.models import ChatSession, ChatStatus, Company, CompanyBot, CompanyChat, Profile
from chatbot.models.company_models import Flow
from chatbot.models.enums import CompanyBotTypeChoices, EntityStatus

AI_PROFILE_ID = 1
PROFILE_A_ID = 1001
PROFILE_B_ID = 1002
PROFILE_A_DUPLICATE_ID = 1003

USERID_A = 'elevate-user-a'
USERID_B = 'elevate-user-b'

SAATHI_BOT_ROUTE = '/saathi-bot'
PROFILE_BOT_ROUTE = '/saathi-profile'
SAATHI_FLOW = 'saathi'
PROFILE_FLOW = 'saathi_profile'
# Helper bots the backend calls itself; never a flow's main bot.
TITLE_BOT_ROUTE = '/saathi-title'
MIP_SUMMARY_BOT_ROUTE = '/saathi-mip-summary'
MIP_CHECK_IN_BOT_ROUTE = '/saathi-mip-check-in'

MIP_FILES = {MIP_FILE_PDF: 'https://files.test/plan.pdf', MIP_FILE_DOCX: 'https://files.test/plan.docx'}

COMPLETE_MIP_ARGUMENTS = {
    MIP_ARG_TITLE: 'Improve reading',
    MIP_ARG_GOAL: 'Better reading outcomes',
    MIP_ARG_OBJECTIVE: 'Daily reading time in every class',
    MIP_ARG_DURATION: '4 weeks',
    MIP_ARG_ACTION_PLAN: [{MIP_STEP_ACTION: 'Start a reading corner', MIP_STEP_WEEK: 'Week 1-4'}],
    MIP_ARG_SUCCESS_INDICATORS: ['80% of students read daily'],
}


def make_company():
    return Company.objects.create(name='Test company', slug='shikshalokamstaging', status=EntityStatus.ACTIVE)


def make_bot(company, route=SAATHI_BOT_ROUTE, other_params=None):
    return CompanyBot.objects.create(
        name=f'bot {route}', company=company, context='test prompt', route=route,
        bot_type=CompanyBotTypeChoices.SIMPLE, other_params=other_params,
    )


def make_flow(bot, flow_route, active=True, **links):
    """A flow whose main bot is `bot`; `links` sets title_bot / story_bot etc."""
    return Flow.objects.create(
        flow_name=flow_route, flow_route=flow_route, bot=bot, active=active, **links,
    )


def make_profiles():
    """AI profile (id=1), user A and user B. Profiles from Elevate have a userid and no company."""
    ai = Profile.objects.create(id=AI_PROFILE_ID, userid='ai-profile', first_name='AI')
    a = Profile.objects.create(id=PROFILE_A_ID, userid=USERID_A)
    b = Profile.objects.create(id=PROFILE_B_ID, userid=USERID_B)
    return ai, a, b


def make_session(session, profile, bot, user_id=None, **extra):
    defaults = dict(
        session=session, profile=profile, company_bot=bot, language='en', current_step=1,
        session_status=ChatStatus.IN_PROGRESS, user_id=user_id, session_type=SAATHI_FLOW,
        other_params={'ip_address': '10.0.0.1'},
    )
    defaults.update(extra)
    return ChatSession.objects.create(**defaults)


def chat_row(session, sender, receiver, message='...'):
    """One chat message as the server saves it (CompanyChat): the user's (sender = their profile) or the bot's
    (sender = the AI profile, receiver = the user)."""
    return CompanyChat.objects.create(message=message, session=session.session, sender=sender, receiver=receiver,
                                      status=ChatStatus.IN_PROGRESS)
