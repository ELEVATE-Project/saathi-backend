"""
The Saathi bot's MIP tools (BE-07), run by the tool loop in
chatbot/services/response_handlers/base_response_handler.py. Their schemas are in
chatbot/scripts/bot_setup/saathi_bot.py TOOL_CONTEXT.

- set_mip_start_date {mip_id, start_date | start_date_unknown | no_usable_date}: saves, changes or
  defaults the start date (start_date.save_start_date). The result gives the model a ready
  acknowledgement built from the MIP title and the saved date, so the reply states exactly what was saved.

Every tool checks first that the chat belongs to the signed-in profile and the MIP to the chat; the
model's mip_id is never trusted on its own. Without a mip_id, the chat's latest MIP is used (one MIP per
chat). A tool that changes the MIP's sidebar tag returns mip_indicator in `extra`, which the tool loop
adds to the turn's reply. A tool never raises: a failure is reported to the model as nothing saved.
"""
import json
import logging
from typing import NamedTuple

from django.utils import timezone

from chatbot.constants.constants import (
    LOGGER_NAME, MIP_TOOL_ARG_MIP_ID, MIP_TOOL_ARG_NO_USABLE_DATE, MIP_TOOL_ARG_START_DATE,
    MIP_TOOL_ARG_START_DATE_UNKNOWN, MIP_TOOL_NAMES, MIP_TOOL_NEXT_NOT_SAVED, MIP_TOOL_NEXT_START_DATE_REFUSED,
    MIP_TOOL_NEXT_START_DATE_SAVED, MIP_TOOL_RESULT_ERROR, MIP_TOOL_RESULT_REFUSED, MIP_TOOL_RESULT_SAVED,
    MIP_TOOL_SET_START_DATE,
)
from chatbot.constants.messages import (
    MIP_MSG_START_DATE_CHANGED, MIP_MSG_START_DATE_DEFAULTED, MIP_MSG_START_DATE_SET, MIP_MSG_START_DATE_SET_PAST,
    MIP_MSG_START_DATE_UNKNOWN, MIP_MSG_TOOL_FAILED, MIP_MSG_TOOL_NO_MIP, MIP_MSG_TOOL_NOT_ALLOWED,
)
from chatbot.models import ChatSession, Mip, Profile
from chatbot.services.mip.indicator import mip_indicator_extra, mip_tag
from chatbot.services.mip.start_date import format_day, refusal_message, save_start_date
from chatbot.services.session_ownership import is_session_owner

logger = logging.getLogger(LOGGER_NAME)

_TRUE_TEXT = ('true', 'yes', '1')


class MipToolResult(NamedTuple):
    text: str     # the tool result the model reads (a JSON object)
    extra: dict   # extra_content for the turn's reply (mip_indicator when the sidebar tag changed), or {}


def is_mip_tool(name):
    return name in MIP_TOOL_NAMES


def execute_mip_tool(name, arguments, *, session_id, profile_id, today=None):
    """Run one MIP tool call for this chat and profile; returns a MipToolResult."""
    arguments = arguments if isinstance(arguments, dict) else {}
    try:
        mip, problem = _mip_for_chat(session_id, profile_id, arguments.get(MIP_TOOL_ARG_MIP_ID))
        if mip is None:
            logger.warning('[mip] tool %s refused for session %s profile %s: %s', name, session_id, profile_id,
                           problem)
            return MipToolResult(_result(MIP_TOOL_RESULT_REFUSED, message=problem, next=MIP_TOOL_NEXT_NOT_SAVED), {})
        if name == MIP_TOOL_SET_START_DATE:
            return _set_start_date(mip, arguments, session_id, today or timezone.localdate())
        logger.error('[mip] unknown MIP tool %s', name)
    except Exception:
        logger.exception('[mip] tool %s failed for session %s', name, session_id)
    return MipToolResult(_result(MIP_TOOL_RESULT_ERROR, message=MIP_MSG_TOOL_FAILED, next=MIP_TOOL_NEXT_NOT_SAVED), {})


def _set_start_date(mip, arguments, session_id, today):
    status_before = mip.status
    unknown = _flag(arguments.get(MIP_TOOL_ARG_START_DATE_UNKNOWN))
    result = save_start_date(
        mip.pk, start_date=arguments.get(MIP_TOOL_ARG_START_DATE), start_date_unknown=unknown,
        no_usable_date=_flag(arguments.get(MIP_TOOL_ARG_NO_USABLE_DATE)), today=today,
    )
    if result.mip is None:
        created_on = timezone.localtime(mip.created_at).date()
        fields = {'mip_id': mip.pk, 'message': refusal_message(result.reason, created_on=created_on)}
        if result.attempts_left is not None:
            fields['attempts_left_before_creation_date_is_used'] = result.attempts_left
        return MipToolResult(_result(MIP_TOOL_RESULT_REFUSED, next=MIP_TOOL_NEXT_START_DATE_REFUSED, **fields), {})

    saved = result.mip
    text = _result(
        MIP_TOOL_RESULT_SAVED, mip_id=saved.pk, start_date=saved.start_date.isoformat(),
        start_date_text=format_day(saved.start_date), defaulted_to_creation_date=result.defaulted,
        acknowledgement=_acknowledgement(saved, result, unknown, today), next=MIP_TOOL_NEXT_START_DATE_SAVED,
    )
    extra = mip_indicator_extra(session_id, mip_tag(saved.status)) if saved.status != status_before else {}
    return MipToolResult(text, extra)


def _acknowledgement(mip, result, unknown, today):
    """The sentence the bot relays once a start date is saved."""
    if result.defaulted:
        template = MIP_MSG_START_DATE_DEFAULTED
    elif result.previous_start is not None and result.previous_start != mip.start_date:
        template = MIP_MSG_START_DATE_CHANGED
    elif unknown:
        template = MIP_MSG_START_DATE_UNKNOWN
    elif mip.start_date < today:
        template = MIP_MSG_START_DATE_SET_PAST
    else:
        template = MIP_MSG_START_DATE_SET
    return template.format(title=mip.title, start_date=format_day(mip.start_date))


def _mip_for_chat(session_id, profile_id, mip_id):
    """(mip, None) when this profile owns the chat and the MIP is in it, else (None, why)."""
    chat = ChatSession.objects.only('id', 'session', 'profile', 'user_id').filter(session=session_id).first()
    profile = Profile.objects.only('id', 'userid').filter(pk=profile_id).first() if profile_id else None
    if chat is None or not is_session_owner(chat, profile):
        return None, MIP_MSG_TOOL_NOT_ALLOWED
    mips = Mip.objects.filter(chat_session=chat).order_by('-created_at', '-pk')
    if mip_id in (None, ''):
        mip = mips.first()
        return (mip, None) if mip else (None, MIP_MSG_TOOL_NO_MIP)
    try:
        mip = mips.filter(pk=int(str(mip_id).strip())).first()
    except ValueError:
        mip = None
    return (mip, None) if mip else (None, MIP_MSG_TOOL_NOT_ALLOWED)


def _flag(value):
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_TEXT
    return value is True


def _result(result, **fields):
    return json.dumps({'result': result, **fields}, ensure_ascii=False)
