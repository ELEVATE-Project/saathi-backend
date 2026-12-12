"""
The Saathi bot's MIP tools (BE-07), run by the tool loop in
chatbot/services/response_handlers/base_response_handler.py. Their schemas are in
chatbot/scripts/bot_setup/saathi_bot.py TOOL_CONTEXT.

- set_mip_start_date {mip_id, start_date | start_date_unknown | no_usable_date}: saves, changes or
  defaults the start date (start_date.save_start_date). The result gives the model a ready
  acknowledgement built from the MIP title and the saved date, so the reply states exactly what was saved.
- claim_mip_completion {mip_id, withdraw?}: the user said the MIP is complete (or not, after all);
  completion.claim_completion. The result says whether the start date is still needed.
- complete_mip {mip_id, end_date | end_date_unknown}: the completion date, in two steps (below);
  completion.complete_mip. The tag becomes Completed.
- close_mip {mip_id, challenges}: the user can't complete it; completion.close_mip. The tag goes.
- update_mip_progress {mip_id, step_numbers, done}: marks steps done or not done; completion.update_steps.
- suggest_new_chat {new_challenge, known_details?}: the user wants a new challenge or plan in a chat that
  already has its MIP. Nothing is saved. With other_params.mip.on_limit NEW_CHAT_BUTTON (the default) the reply
  gets extra_content.action {type: NEW_CHAT, label, carry_text}: saathi-frontend shows a "Start a new chat"
  button that opens a new chat and sends carry_text (the request plus those details) as its first message.

complete_mip never saves on the model's call alone. Step 1 records the day in Mip.pending_confirmation
(completion.ask_completion_confirmation) and returns result "confirm" with the fixed question the user is asked
once ("So you completed your [title] MIP on [day]? ..."). Step 2, the same call in a later turn, saves only when
the server's own chat records show that Saathi's reply (with the question) came after it was recorded and that
the user's current message is their first message since then: their answer to that question
(_answered_question). Anything else asks again.
claim_mip_completion, complete_mip and close_mip are refused in a turn that holds retrieved text (KB chunks,
web results: `untrusted_context`), so text from a document or web page can't start or confirm any of them.

Every tool checks first that the chat belongs to the signed-in profile and the MIP to the chat; the
model's mip_id is never trusted on its own. Without a mip_id, the chat's latest MIP is used (one MIP per
chat). A tool that changes the MIP's sidebar tag returns mip_indicator in `extra`, which the tool loop
adds to the turn's reply. A tool never raises: a failure is reported to the model as nothing saved.
"""
import datetime
import json
import logging
from typing import NamedTuple

from django.utils import timezone

from chatbot.constants.constants import (
    LOGGER_NAME, MIP_ACTION_CARRY_TEXT_KEY, MIP_ACTION_KEY, MIP_ACTION_LABEL_KEY, MIP_ACTION_LABEL_NEW_CHAT,
    MIP_ACTION_NEW_CHAT, MIP_ACTION_TYPE_KEY, MIP_NEW_CHAT_CARRY_MAX_CHARS, MIP_ON_LIMIT_MESSAGE,
    MIP_TOOL_ARG_CHALLENGES, MIP_TOOL_ARG_DONE, MIP_TOOL_ARG_END_DATE, MIP_TOOL_ARG_END_DATE_UNKNOWN,
    MIP_TOOL_ARG_MIP_ID, MIP_TOOL_ARG_NO_USABLE_DATE, MIP_TOOL_ARG_START_DATE, MIP_TOOL_ARG_START_DATE_UNKNOWN,
    MIP_TOOL_ARG_KNOWN_DETAILS, MIP_TOOL_ARG_NEW_CHALLENGE, MIP_TOOL_ARG_STEP_NUMBERS, MIP_TOOL_ARG_WITHDRAW, MIP_TOOL_CLAIM_COMPLETION, MIP_TOOL_CLOSE, MIP_TOOL_COMPLETE,
    MIP_COMPLETION_REFUSED_NOT_CLAIMED, MIP_PENDING_ASKED_AT, MIP_PENDING_END_DATE, MIP_TOOLS_NEED_CLEAN_TURN,
    MIP_TOOL_NAMES, MIP_TOOL_NEXT_CLAIM_ASK_END_DATE, MIP_TOOL_NEXT_CLAIM_ASK_START_DATE, MIP_TOOL_NEXT_CLAIM_FIRST,
    MIP_TOOL_NEXT_CLAIM_WITHDRAWN, MIP_TOOL_NEXT_CLOSED, MIP_TOOL_NEXT_COMPLETED,
    MIP_TOOL_NEXT_CONFIRM_COMPLETION, MIP_TOOL_NEXT_NEEDS_FRESH_REPLY, MIP_TOOL_NEXT_NEW_CHAT_BUTTON,
    MIP_TOOL_NEXT_NEW_CHAT_MESSAGE, MIP_TOOL_NEXT_NOT_SAVED,
    MIP_TOOL_NEXT_REFUSED, MIP_TOOL_NEXT_START_DATE_REFUSED, MIP_TOOL_NEXT_START_DATE_SAVED,
    MIP_TOOL_NEXT_START_DATE_SAVED_BEFORE_COMPLETION, MIP_TOOL_NEXT_STEPS_SAVED, MIP_TOOL_RESULT_CONFIRM,
    MIP_TOOL_RESULT_ERROR, MIP_TOOL_RESULT_REFUSED, MIP_TOOL_RESULT_SAVED, MIP_TOOL_SET_START_DATE,
    MIP_TOOL_SUGGEST_NEW_CHAT, MIP_TOOL_UPDATE_PROGRESS,
)
from chatbot.constants.messages import (
    MIP_MSG_START_DATE_CHANGED, MIP_MSG_START_DATE_DEFAULTED, MIP_MSG_START_DATE_SET,
    MIP_MSG_START_DATE_SET_BEFORE_COMPLETION, MIP_MSG_START_DATE_SET_PAST, MIP_MSG_START_DATE_UNKNOWN,
    MIP_MSG_CONFIRM_COMPLETION, MIP_MSG_TOOL_FAILED, MIP_MSG_TOOL_NEEDS_USER_REPLY,
    MIP_MSG_TOOL_NO_MIP, MIP_MSG_TOOL_NOT_ALLOWED,
)
from chatbot.models import ChatSession, CompanyChat, Mip, Profile
from chatbot.models.enums import MipStatus
from chatbot.services.mip import completion
from chatbot.services.mip.indicator import mip_indicator_extra, mip_tag
from chatbot.services.mip.start_date import format_day, refusal_message, save_start_date
from chatbot.services.session_ownership import is_session_owner

logger = logging.getLogger(LOGGER_NAME)

_TRUE_TEXT = ('true', 'yes', '1')


class MipToolResult(NamedTuple):
    text: str     # the tool result the model reads (a JSON object)
    extra: dict   # extra_content for the turn's reply (mip_indicator when the sidebar tag changed), or {}


class _Call(NamedTuple):
    """Who and when, from the turn (never from the model's arguments)."""
    session_id: str
    profile_id: int
    today: datetime.date
    untrusted_context: bool   # the turn already holds retrieved text (KB chunks, web results)


def is_mip_tool(name):
    return name in MIP_TOOL_NAMES


def execute_mip_tool(name, arguments, *, session_id, profile_id, today=None, on_limit=None, untrusted_context=False):
    """Run one MIP tool call for this chat and profile; returns a MipToolResult.

    `on_limit` is the bot's other_params.mip.on_limit, read by suggest_new_chat only. `untrusted_context`: the
    turn already holds retrieved text, so claim_mip_completion, complete_mip and close_mip are refused.
    """
    arguments = arguments if isinstance(arguments, dict) else {}
    try:
        mip, problem = _mip_for_chat(session_id, profile_id, arguments.get(MIP_TOOL_ARG_MIP_ID))
        if mip is None:
            logger.warning('[mip] tool %s refused for session %s profile %s: %s', name, session_id, profile_id,
                           problem)
            return MipToolResult(_result(MIP_TOOL_RESULT_REFUSED, message=problem, next=MIP_TOOL_NEXT_NOT_SAVED), {})
        if untrusted_context and name in MIP_TOOLS_NEED_CLEAN_TURN \
                and not (name == MIP_TOOL_CLAIM_COMPLETION and _flag(arguments.get(MIP_TOOL_ARG_WITHDRAW))):
            logger.warning('[mip] tool %s refused for session %s MIP %s: the turn holds retrieved text', name,
                           session_id, mip.pk)
            return MipToolResult(_result(MIP_TOOL_RESULT_REFUSED, mip_id=mip.pk, message=MIP_MSG_TOOL_NEEDS_USER_REPLY,
                                         next=MIP_TOOL_NEXT_NEEDS_FRESH_REPLY), {})
        if name == MIP_TOOL_SUGGEST_NEW_CHAT:
            return _suggest_new_chat(mip, arguments, on_limit)
        handler = _HANDLERS.get(name)
        if handler is not None:
            call = _Call(session_id, profile_id, today or timezone.localdate(), untrusted_context)
            return handler(mip, arguments, call)
        logger.error('[mip] unknown MIP tool %s', name)
    except Exception:
        logger.exception('[mip] tool %s failed for session %s', name, session_id)
    return MipToolResult(_result(MIP_TOOL_RESULT_ERROR, message=MIP_MSG_TOOL_FAILED, next=MIP_TOOL_NEXT_NOT_SAVED), {})


def _set_start_date(mip, arguments, call):
    session_id, today = call.session_id, call.today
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
    claimed = saved.completion_reported_on is not None and saved.end_date is None
    text = _result(
        MIP_TOOL_RESULT_SAVED, mip_id=saved.pk, start_date=saved.start_date.isoformat(),
        start_date_text=format_day(saved.start_date), defaulted_to_creation_date=result.defaulted,
        acknowledgement=_acknowledgement(saved, result, unknown, today),
        next=MIP_TOOL_NEXT_START_DATE_SAVED_BEFORE_COMPLETION if claimed else MIP_TOOL_NEXT_START_DATE_SAVED,
    )
    extra = mip_indicator_extra(session_id, mip_tag(saved.status)) if saved.status != status_before else {}
    return MipToolResult(text, extra)


def _acknowledgement(mip, result, unknown, today):
    """The sentence the bot relays once a start date is saved."""
    if mip.completion_reported_on is not None and mip.end_date is None:
        # The user said it is complete: the completion date is asked next, so no check-in line.
        template = MIP_MSG_START_DATE_SET_BEFORE_COMPLETION
    elif result.defaulted:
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


def _claim_completion(mip, arguments, call):
    today = call.today
    withdraw = _flag(arguments.get(MIP_TOOL_ARG_WITHDRAW))
    result = completion.claim_completion(mip.pk, withdraw=withdraw, today=today)
    if result.mip is None:
        return _refused(mip, result)
    saved = result.mip
    if withdraw:
        next_line = MIP_TOOL_NEXT_CLAIM_WITHDRAWN
    elif saved.start_date is None:
        next_line = MIP_TOOL_NEXT_CLAIM_ASK_START_DATE
    else:
        next_line = MIP_TOOL_NEXT_CLAIM_ASK_END_DATE
    reported = saved.completion_reported_on
    return MipToolResult(_result(
        MIP_TOOL_RESULT_SAVED, mip_id=saved.pk,
        said_complete_on=reported.isoformat() if reported else None,
        said_complete_on_text=format_day(reported) if reported else None,
        start_date_needed=saved.start_date is None, next=next_line,
    ), {})


def _complete(mip, arguments, call):
    """Step 2 (save) when the user just answered the question for this same day; otherwise step 1 (ask)."""
    status_before = mip.status
    end_date, unknown = arguments.get(MIP_TOOL_ARG_END_DATE), _flag(arguments.get(MIP_TOOL_ARG_END_DATE_UNKNOWN))
    day, _ = completion.resolve_end_date(mip, end_date, unknown, call.today)
    pending = mip.pending_confirmation if isinstance(mip.pending_confirmation, dict) else None
    if day is None or pending is None or pending.get(MIP_PENDING_END_DATE) != day.isoformat() \
            or not _answered_question(mip, call.profile_id, pending):
        result = completion.ask_completion_confirmation(mip.pk, end_date=end_date, end_date_unknown=unknown,
                                                        today=call.today)
        if result.mip is None:
            if result.reason == MIP_COMPLETION_REFUSED_NOT_CLAIMED:
                return MipToolResult(_result(MIP_TOOL_RESULT_REFUSED, mip_id=mip.pk, message=result.message,
                                             next=MIP_TOOL_NEXT_CLAIM_FIRST), {})
            return _refused(mip, result)
        asked = datetime.date.fromisoformat(result.mip.pending_confirmation[MIP_PENDING_END_DATE])
        question = MIP_MSG_CONFIRM_COMPLETION.format(title=mip.title, end_date=format_day(asked))
        return MipToolResult(_result(MIP_TOOL_RESULT_CONFIRM, mip_id=mip.pk, end_date=asked.isoformat(),
                                     end_date_text=format_day(asked), confirm_question=question,
                                     next=MIP_TOOL_NEXT_CONFIRM_COMPLETION), {})

    result = completion.complete_mip(mip.pk, end_date=day.isoformat(), today=call.today)
    if result.mip is None:
        return _refused(mip, result)
    saved = result.mip
    logger.info('[mip] MIP %s completed after the user confirmed %s (session %s)', mip.pk, day, call.session_id)
    text = _result(MIP_TOOL_RESULT_SAVED, mip_id=saved.pk, title=saved.title, end_date=saved.end_date.isoformat(),
                   end_date_text=format_day(saved.end_date), next=MIP_TOOL_NEXT_COMPLETED)
    return MipToolResult(text, _tag_extra(call.session_id, status_before, saved.status))


def _close(mip, arguments, call):
    status_before = mip.status
    result = completion.close_mip(mip.pk, challenges=arguments.get(MIP_TOOL_ARG_CHALLENGES), today=call.today)
    if result.mip is None:
        return _refused(mip, result)
    text = _result(MIP_TOOL_RESULT_SAVED, mip_id=result.mip.pk, next=MIP_TOOL_NEXT_CLOSED)
    return MipToolResult(text, _tag_extra(call.session_id, status_before, result.mip.status))


def _answered_question(mip, profile_id, pending):
    """True when the user's current message is their direct answer to the question recorded in `pending`.

    From CompanyChat rows the server wrote, in this MIP's chat: Saathi's reply to this user (the one that asked
    the question) came after the question was recorded, and exactly one user message came after that time, after
    that reply. That one message is the one this turn answers (the consumer saves it before the turn runs).
    None in the same turn (no user message yet), none after more user messages (stale), none in another chat.
    """
    try:
        asked_at = datetime.datetime.fromisoformat(pending[MIP_PENDING_ASKED_AT])
    except (KeyError, TypeError, ValueError):
        return False
    session = mip.chat_session.session
    reply_at = (CompanyChat.objects.filter(session=session, receiver_id=profile_id, created_at__gt=asked_at)
                .order_by('created_at').values_list('created_at', flat=True).first())
    if reply_at is None:
        return False
    user_messages = list(CompanyChat.objects.filter(session=session, sender_id=profile_id, created_at__gt=asked_at)
                         .values_list('created_at', flat=True)[:2])
    return len(user_messages) == 1 and user_messages[0] > reply_at


def _update_progress(mip, arguments, call):
    done = arguments.get(MIP_TOOL_ARG_DONE)
    result = completion.update_steps(mip.pk, step_numbers=arguments.get(MIP_TOOL_ARG_STEP_NUMBERS),
                                     done=True if done is None else _flag(done))
    if result.mip is None:
        return _refused(mip, result)
    return MipToolResult(_result(
        MIP_TOOL_RESULT_SAVED, mip_id=result.mip.pk, steps_done=result.done, steps_total=result.total,
        all_done=result.total > 0 and result.done == result.total,
        mip_completed=result.mip.status == MipStatus.COMPLETED, next=MIP_TOOL_NEXT_STEPS_SAVED,
    ), {})


def _suggest_new_chat(mip, arguments, on_limit):
    """The one-MIP-per-chat reply: nothing is saved; the reply carries the NEW_CHAT action unless on_limit is
    MESSAGE or there is no request to carry."""
    carry_text = _carry_text(arguments.get(MIP_TOOL_ARG_NEW_CHALLENGE), arguments.get(MIP_TOOL_ARG_KNOWN_DETAILS))
    if on_limit == MIP_ON_LIMIT_MESSAGE or not carry_text:
        return MipToolResult(_result(MIP_TOOL_RESULT_SAVED, mip_id=mip.pk, new_chat_button=False,
                                     next=MIP_TOOL_NEXT_NEW_CHAT_MESSAGE), {})
    action = {
        MIP_ACTION_TYPE_KEY: MIP_ACTION_NEW_CHAT,
        MIP_ACTION_LABEL_KEY: MIP_ACTION_LABEL_NEW_CHAT,
        MIP_ACTION_CARRY_TEXT_KEY: carry_text,
    }
    return MipToolResult(_result(MIP_TOOL_RESULT_SAVED, mip_id=mip.pk, new_chat_button=True,
                                 next=MIP_TOOL_NEXT_NEW_CHAT_BUTTON), {MIP_ACTION_KEY: action})


def _carry_text(new_challenge, known_details):
    """The new chat's first message: the request, then a blank line and the details (blank parts dropped)."""
    request = new_challenge.strip() if isinstance(new_challenge, str) else ''
    if not request:
        return ''
    details = known_details.strip() if isinstance(known_details, str) else ''
    if details and _plain(details) in _plain(request):
        details = ''   # the model already put the details in the request: don't repeat them
    text = f'{request}\n\n{details}' if details else request
    return text[:MIP_NEW_CHAT_CARRY_MAX_CHARS].strip()


def _plain(text):
    return ' '.join(text.split()).casefold()


def _refused(mip, result):
    return MipToolResult(_result(MIP_TOOL_RESULT_REFUSED, mip_id=mip.pk, message=result.message,
                                 next=MIP_TOOL_NEXT_REFUSED), {})


def _tag_extra(session_id, status_before, status_after):
    """The mip_indicator entry when the MIP's status (and so its sidebar tag) changed, else {}."""
    if status_after == status_before:
        return {}
    return mip_indicator_extra(session_id, mip_tag(status_after))


_HANDLERS = {
    MIP_TOOL_SET_START_DATE: _set_start_date,
    MIP_TOOL_CLAIM_COMPLETION: _claim_completion,
    MIP_TOOL_COMPLETE: _complete,
    MIP_TOOL_CLOSE: _close,
    MIP_TOOL_UPDATE_PROGRESS: _update_progress,
}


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
