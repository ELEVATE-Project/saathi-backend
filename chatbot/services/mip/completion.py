"""
MIP completion, close and step progress (Saathi 1.5.0 scope: "End Date and Completion Management",
"Tracking and Progress Check-ins"). The bot tools in chatbot/services/mip/tools.py read the LLM's
arguments, check that the chat and user own the MIP, and call these. Each function locks the MIP,
checks the change, saves once with its history reason and works out the next check-in
(check_in_engine.update_next_check_in).

- claim_completion: the user said the MIP is complete. completion_reported_on = that day (the first
  day is kept). The status doesn't change: a started MIP is then asked only its completion date
  (ASK_END_DATE, daily from the next day), a MIP with no start date its start date first, and a
  closed one nothing. `withdraw` (not complete after all) clears the day while no end date is given.
- complete_mip: the confirmed completion date. It must be today or earlier and not before the start
  date, and the MIP needs a start date first. "Don't remember" uses the day completion was reported
  (else today). COMPLETED + end_date: nothing about the MIP changes any more, and every tracking
  check-in stops (the next question is the report reminder, sent only when MIP_SEND_STORY_CHECK_INS
  is on). A closed MIP can still be completed; its closure notes are kept.
- close_mip: the user can't complete it. CLOSED + the challenges they described (closure_notes);
  no check-ins at all.
- update_steps: marks action steps done or not done (MipDetails.action_steps[i].status); a step's text
  never changes here. Refused once the end date is given.
- ask_completion_confirmation: step 1 of a completion. Runs complete_mip's checks (and needs the user's claim),
  then only records the day in Mip.pending_confirmation. The bot tool (tools.py) saves it with complete_mip only
  after the user's next message confirms it. complete_mip, close_mip and a withdrawn claim clear the pending day.
"""
import logging
from typing import NamedTuple

from django.db import transaction
from django.utils import timezone

from chatbot.constants.constants import (
    LOGGER_NAME, MIP_COMPLETION_REFUSED_BEFORE_START, MIP_COMPLETION_REFUSED_CLOSED,
    MIP_COMPLETION_REFUSED_COMPLETED, MIP_COMPLETION_REFUSED_FUTURE, MIP_COMPLETION_REFUSED_INVALID,
    MIP_COMPLETION_REFUSED_NO_CHALLENGES, MIP_COMPLETION_REFUSED_NO_START_DATE, MIP_COMPLETION_REFUSED_NOT_CLAIMED,
    MIP_COMPLETION_REFUSED_UNKNOWN_STEP, MIP_HISTORY_REASON_CLOSED, MIP_HISTORY_REASON_COMPLETED,
    MIP_HISTORY_REASON_COMPLETION_CLAIMED, MIP_HISTORY_REASON_COMPLETION_WITHDRAWN,
    MIP_HISTORY_REASON_CONFIRMATION_ASKED, MIP_HISTORY_REASON_STEPS_UPDATED, MIP_PENDING_ASKED_AT,
    MIP_PENDING_END_DATE, MIP_STEP_STATUS, MIP_STEP_STATUS_COMPLETED, MIP_STEP_STATUS_PENDING,
)
from chatbot.constants.messages import (
    MIP_MSG_CLOSE_ALREADY_CLOSED, MIP_MSG_CLOSE_NO_CHALLENGES, MIP_MSG_COMPLETION_COMPLETED,
    MIP_MSG_COMPLETION_NO_START_DATE, MIP_MSG_COMPLETION_NOT_CLAIMED, MIP_MSG_END_DATE_BEFORE_START, MIP_MSG_END_DATE_FUTURE, MIP_MSG_END_DATE_INVALID,
    MIP_MSG_STEP_UNKNOWN,
)
from chatbot.models import Mip
from chatbot.models.enums import MipStatus
from chatbot.services.mip import check_in_engine
from chatbot.services.mip.start_date import format_day, parse_start_date

logger = logging.getLogger(LOGGER_NAME)

_REFUSAL_MESSAGES = {
    MIP_COMPLETION_REFUSED_COMPLETED: MIP_MSG_COMPLETION_COMPLETED,
    MIP_COMPLETION_REFUSED_NO_START_DATE: MIP_MSG_COMPLETION_NO_START_DATE,
    MIP_COMPLETION_REFUSED_INVALID: MIP_MSG_END_DATE_INVALID,
    MIP_COMPLETION_REFUSED_FUTURE: MIP_MSG_END_DATE_FUTURE,
    MIP_COMPLETION_REFUSED_BEFORE_START: MIP_MSG_END_DATE_BEFORE_START,
    MIP_COMPLETION_REFUSED_CLOSED: MIP_MSG_CLOSE_ALREADY_CLOSED,
    MIP_COMPLETION_REFUSED_NO_CHALLENGES: MIP_MSG_CLOSE_NO_CHALLENGES,
    MIP_COMPLETION_REFUSED_UNKNOWN_STEP: MIP_MSG_STEP_UNKNOWN,
    MIP_COMPLETION_REFUSED_NOT_CLAIMED: MIP_MSG_COMPLETION_NOT_CLAIMED,
}


class CompletionResult(NamedTuple):
    """What a completion, claim or close did."""
    mip: Mip | None              # the MIP after the change (unchanged when nothing was to change); None when refused
    reason: str | None = None    # MIP_COMPLETION_REFUSED_* when refused
    message: str | None = None   # the English reply the bot relays for a refusal


class StepsResult(NamedTuple):
    """What a step-progress update did."""
    mip: Mip | None
    reason: str | None = None
    message: str | None = None
    done: int = 0                # steps done after the update
    total: int = 0               # steps in the plan


def _locked_mip(mip_id):
    return (Mip.objects.select_for_update(of=('self',))
            .select_related('chat_session', 'details', 'next_check_in_rule')
            .get(pk=mip_id))


def _refusal(reason, mip, action, **fields):
    """A refused change: logged, with the English reply for the bot."""
    logger.info('[mip] %s for MIP %s refused: %s', action, mip.pk, reason)
    message = _REFUSAL_MESSAGES[reason].format(
        end_date=format_day(mip.end_date) if mip.end_date else '',
        start_date=format_day(mip.start_date) if mip.start_date else '', **fields)
    return reason, message


def claim_completion(mip_id, *, withdraw=False, today=None):
    """Record that the user said the MIP is complete (or, with `withdraw`, that it isn't after all)."""
    today = today or timezone.localdate()
    with transaction.atomic():
        mip = _locked_mip(mip_id)
        if mip.end_date:
            return CompletionResult(None, *_refusal(MIP_COMPLETION_REFUSED_COMPLETED, mip, 'completion claim'))
        if withdraw:
            if mip.completion_reported_on is None and mip.pending_confirmation is None:
                return CompletionResult(mip)
            mip.completion_reported_on, history_reason = None, MIP_HISTORY_REASON_COMPLETION_WITHDRAWN
            mip.pending_confirmation = None   # a question waiting for a "yes" no longer applies
        else:
            if mip.completion_reported_on is not None:
                return CompletionResult(mip)   # the day the user first said it is kept
            mip.completion_reported_on, history_reason = today, MIP_HISTORY_REASON_COMPLETION_CLAIMED
        check_in_engine.update_next_check_in(mip, today=today)
        mip._change_reason = history_reason
        mip.save()

    logger.info('[mip] MIP %s: %s; next %s on %s', mip_id, history_reason,
                mip.next_check_in_rule.code if mip.next_check_in_rule else None, mip.next_check_in_on)
    return CompletionResult(mip)


def complete_mip(mip_id, *, end_date=None, end_date_unknown=False, today=None):
    """Complete the MIP with its confirmed end date (`end_date` ISO, or `end_date_unknown`)."""
    now = timezone.now()
    today = today or timezone.localdate()
    with transaction.atomic():
        mip = _locked_mip(mip_id)
        day, refusal = _check_end_date(mip, end_date, end_date_unknown, today)
        if refusal:
            return CompletionResult(None, *refusal)

        mip.status = MipStatus.COMPLETED
        mip.status_changed_at = now
        mip.end_date = day
        mip.pending_confirmation = None
        if mip.completion_reported_on is None:
            mip.completion_reported_on = today
        check_in_engine.update_next_check_in(mip, today=today)
        mip._change_reason = MIP_HISTORY_REASON_COMPLETED
        mip.save()

    logger.info('[mip] MIP %s completed, end date %s%s; next %s on %s', mip_id, day,
                ' (not remembered)' if end_date_unknown else '',
                mip.next_check_in_rule.code if mip.next_check_in_rule else None, mip.next_check_in_on)
    return CompletionResult(mip)


def _check_end_date(mip, end_date, end_date_unknown, today):
    """(end date to save, None), or (None, (reason, message)) when it is refused."""
    action = 'completion'
    if mip.end_date:
        return None, _refusal(MIP_COMPLETION_REFUSED_COMPLETED, mip, action)
    if mip.start_date is None:
        return None, _refusal(MIP_COMPLETION_REFUSED_NO_START_DATE, mip, action)
    if end_date_unknown:
        day = max(mip.completion_reported_on or today, mip.start_date)
    else:
        day = parse_start_date(end_date)   # any ISO date
        if day is None:
            return None, _refusal(MIP_COMPLETION_REFUSED_INVALID, mip, action)
    if day > today:
        return None, _refusal(MIP_COMPLETION_REFUSED_FUTURE, mip, action)
    if day < mip.start_date:
        return None, _refusal(MIP_COMPLETION_REFUSED_BEFORE_START, mip, action)
    return day, None


def resolve_end_date(mip, end_date, end_date_unknown, today=None):
    """The end date complete_mip would save for these arguments: (day, None), or (None, (reason, message))."""
    return _check_end_date(mip, end_date, end_date_unknown, today or timezone.localdate())


def ask_completion_confirmation(mip_id, *, end_date=None, end_date_unknown=False, today=None):
    """Step 1 of a completion: check it as complete_mip would (and that the user claimed it), then only record
    the day as waiting for the user's confirmation. Nothing else about the MIP changes.

    The pending day replaces any earlier one, with a new asked_at, so only the user's reply to this question can
    confirm it.
    """
    today = today or timezone.localdate()
    with transaction.atomic():
        mip = _locked_mip(mip_id)
        if mip.end_date:
            return CompletionResult(None, *_refusal(MIP_COMPLETION_REFUSED_COMPLETED, mip, 'completion'))
        if mip.completion_reported_on is None:
            return CompletionResult(None, *_refusal(MIP_COMPLETION_REFUSED_NOT_CLAIMED, mip, 'completion'))
        day, refusal = _check_end_date(mip, end_date, end_date_unknown, today)
        if refusal:
            return CompletionResult(None, *refusal)
        mip.pending_confirmation = {MIP_PENDING_END_DATE: day.isoformat(),
                                    MIP_PENDING_ASKED_AT: timezone.now().isoformat()}
        mip._change_reason = MIP_HISTORY_REASON_CONFIRMATION_ASKED
        mip.save()

    logger.info('[mip] MIP %s: completion on %s waiting for the user\'s confirmation', mip_id, day)
    return CompletionResult(mip)


def close_mip(mip_id, *, challenges, today=None):
    """Close the MIP as not completed, with the challenges the user described."""
    now = timezone.now()
    today = today or timezone.localdate()
    notes = str(challenges or '').strip()
    with transaction.atomic():
        mip = _locked_mip(mip_id)
        if mip.end_date:
            return CompletionResult(None, *_refusal(MIP_COMPLETION_REFUSED_COMPLETED, mip, 'close'))
        if mip.status == MipStatus.CLOSED:
            return CompletionResult(None, *_refusal(MIP_COMPLETION_REFUSED_CLOSED, mip, 'close'))
        if not notes:
            return CompletionResult(None, *_refusal(MIP_COMPLETION_REFUSED_NO_CHALLENGES, mip, 'close'))
        mip.status = MipStatus.CLOSED
        mip.status_changed_at = now
        mip.closure_notes = notes
        mip.pending_confirmation = None   # a completion question waiting for a "yes" no longer applies
        check_in_engine.update_next_check_in(mip, today=today)
        mip._change_reason = MIP_HISTORY_REASON_CLOSED
        mip.save()

    logger.info('[mip] MIP %s closed, not completed (%s characters of notes)', mip_id, len(notes))
    return CompletionResult(mip)


def update_steps(mip_id, *, step_numbers, done):
    """Mark action steps (1-based `step_numbers`) done or not done; only their status changes."""
    with transaction.atomic():
        mip = _locked_mip(mip_id)
        if mip.end_date:
            return StepsResult(None, *_refusal(MIP_COMPLETION_REFUSED_COMPLETED, mip, 'step update'))
        details = mip.details
        steps = details.action_steps if isinstance(details.action_steps, list) else []
        numbers = _step_numbers(step_numbers)
        unknown = [n for n in numbers if not 1 <= n <= len(steps) or not isinstance(steps[n - 1], dict)]
        if not numbers or unknown:
            shown = ', '.join(str(n) for n in unknown) if unknown else 'with that number'
            return StepsResult(None, *_refusal(MIP_COMPLETION_REFUSED_UNKNOWN_STEP, mip, 'step update',
                                               steps=shown, count=len(steps)))

        status = MIP_STEP_STATUS_COMPLETED if done else MIP_STEP_STATUS_PENDING
        updated = [dict(step) if isinstance(step, dict) else step for step in steps]
        changed = [n for n in numbers if updated[n - 1].get(MIP_STEP_STATUS) != status]
        for n in changed:
            updated[n - 1][MIP_STEP_STATUS] = status
        if changed:
            details.action_steps = updated
            details._change_reason = MIP_HISTORY_REASON_STEPS_UPDATED
            details.save(update_fields=['action_steps', 'updated_at'])
        done_count = sum(1 for step in updated
                         if isinstance(step, dict) and step.get(MIP_STEP_STATUS) == MIP_STEP_STATUS_COMPLETED)

    logger.info('[mip] MIP %s: steps %s marked %s (%s changed); %s of %s done', mip_id, numbers, status,
                changed, done_count, len(steps))
    return StepsResult(mip, done=done_count, total=len(steps))


def _step_numbers(value):
    """Distinct step numbers from the tool argument (a list, or one number), in the order given."""
    values = value if isinstance(value, (list, tuple)) else [value]
    numbers = []
    for item in values:
        if isinstance(item, bool):
            continue
        try:
            number = int(str(item).strip())
        except (TypeError, ValueError):
            continue
        if number not in numbers:
            numbers.append(number)
    return numbers
