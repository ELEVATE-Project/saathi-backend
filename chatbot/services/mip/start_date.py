"""
Save a MIP's start date (Saathi 1.5.0). BE-07's set_mip_start_date bot tool reads the LLM's
arguments, checks the chat and user own the MIP, calls save_start_date and relays its answer.

The rules (decided 8 Dec):
- The start date must be a valid date on or after the day the MIP was generated
  (Mip.created_at, local date). Any such date is accepted, past or future.
- It can be changed as long as the MIP is not completed. Paused and closed MIPs can
  still change it; they keep their status and so are asked nothing.
- "Already started, can't remember the day" (start_date_unknown) saves the creation date.
- A missing, unreadable or too-early date is refused every time: nothing changes, so the
  start-date question keeps being asked once a day until a valid date is given. There is
  no "2 tries, then the creation date" fallback.

On a new date: planned_end_date = start + duration - 1, GENERATED becomes STARTED, and the
check-in engine picks the next question (the first timeline check-in, or one missed
question due today). One save, with the history reason "user set start date" (first) or
"user changed start date". The end date is never touched here.
"""
import logging
from datetime import date, datetime

from django.db import transaction
from django.utils import timezone

from chatbot.constants.constants import (
    LOGGER_NAME, MIP_HISTORY_REASON_START_DATE_CHANGED, MIP_HISTORY_REASON_START_DATE_SET,
    MIP_START_DATE_REFUSED_BEFORE_CREATION, MIP_START_DATE_REFUSED_COMPLETED, MIP_START_DATE_REFUSED_INVALID,
)
from chatbot.constants.messages import (
    MIP_MSG_START_DATE_BEFORE_CREATION, MIP_MSG_START_DATE_COMPLETED, MIP_MSG_START_DATE_INVALID,
)
from chatbot.models import Mip
from chatbot.models.enums import MipStatus
from chatbot.services.mip import check_in_engine

logger = logging.getLogger(LOGGER_NAME)

_REFUSAL_MESSAGES = {
    MIP_START_DATE_REFUSED_COMPLETED: MIP_MSG_START_DATE_COMPLETED,
    MIP_START_DATE_REFUSED_INVALID: MIP_MSG_START_DATE_INVALID,
    MIP_START_DATE_REFUSED_BEFORE_CREATION: MIP_MSG_START_DATE_BEFORE_CREATION,
}


def parse_start_date(value):
    """A date from a date or an ISO 'YYYY-MM-DD' string; None when it isn't one."""
    if isinstance(value, datetime):
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def check_start_date(*, status, start_date, start_date_unknown, created_on):
    """Why this start date is refused (a MIP_START_DATE_REFUSED_* code), or None when it is accepted."""
    if status == MipStatus.COMPLETED:
        return MIP_START_DATE_REFUSED_COMPLETED
    if start_date_unknown:
        return None
    day = parse_start_date(start_date)
    if day is None:
        return MIP_START_DATE_REFUSED_INVALID
    if day < created_on:
        return MIP_START_DATE_REFUSED_BEFORE_CREATION
    return None


def refusal_message(reason, *, created_on):
    """The English reply the bot relays for a refused start date."""
    return _REFUSAL_MESSAGES[reason].format(created_on=f'{created_on.day} {created_on:%B %Y}')


def save_start_date(mip_id, *, start_date=None, start_date_unknown=False, today=None):
    """
    Save the MIP's start date and work out its next question. Returns (mip, None), or
    (None, reason) when the date is refused (nothing is changed then).
    """
    now = timezone.now()
    today = today or timezone.localdate()
    with transaction.atomic():
        mip = (Mip.objects.select_for_update(of=('self',))
               .select_related('chat_session', 'details', 'next_check_in_rule')
               .get(pk=mip_id))
        created_on = timezone.localtime(mip.created_at).date()
        reason = check_start_date(status=mip.status, start_date=start_date,
                                  start_date_unknown=start_date_unknown, created_on=created_on)
        if reason:
            logger.info('[mip] start date %r for MIP %s refused: %s', start_date, mip_id, reason)
            return None, reason

        new_start = created_on if start_date_unknown else parse_start_date(start_date)
        if mip.start_date == new_start:
            return mip, None
        first = mip.start_date is None
        mip.start_date = new_start
        mip.planned_end_date = check_in_engine.planned_end_date(new_start, mip.details.duration_days)
        if mip.status == MipStatus.GENERATED:
            mip.status = MipStatus.STARTED
            mip.status_changed_at = now
        check_in_engine.update_next_check_in(mip, today=today)
        mip._change_reason = MIP_HISTORY_REASON_START_DATE_SET if first else MIP_HISTORY_REASON_START_DATE_CHANGED
        mip.save()

    logger.info('[mip] MIP %s start date %s (planned end %s); next %s on %s', mip_id, new_start,
                mip.planned_end_date, mip.next_check_in_rule.code if mip.next_check_in_rule else None,
                mip.next_check_in_on)
    return mip, None
