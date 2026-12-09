"""
The "current MIP" facts the Saathi bot gets with every reply in a chat that has a MIP (BE-06).

ChatOrchestrator appends mip_context_block to the system prompt (after the bot's own prompt, so the
prompt cache prefix is unchanged). Chats without a MIP get nothing. The bot reads the mip_id for its
MIP tools here, and today's date in the server's time zone: the prompt's own "Today's date" comes from
the database session, which runs in UTC.
"""
import logging

from django.utils import timezone

from chatbot.constants.constants import LOGGER_NAME, MIP_START_DATE_MAX_INVALID_ATTEMPTS
from chatbot.models import Mip
from chatbot.services.mip.check_in_messages import (
    _STATUS_TEXT, _details, _relative, _step_lines, previous_check_ins,
)
from chatbot.services.mip.start_date import format_day

logger = logging.getLogger(LOGGER_NAME)

_HEADER = ('CURRENT MIP IN THIS CHAT (Saathi\'s saved record: use these facts and never guess them; '
           'work out every date from "today" below)')
_ONE_MIP_LINE = ('- this chat already has its MIP: a new challenge or a new plan needs a new chat '
                 '(the context of this chat does not carry over)')


def mip_context_block(session_id, *, today=None):
    """The facts block for this chat's MIPs, or '' when the chat has none. Never raises."""
    try:
        mips = list(Mip.objects.filter(chat_session__session=session_id)
                    .select_related('chat_session', 'details', 'next_check_in_rule')
                    .order_by('created_at', 'pk'))
        if not mips:
            return ''
        today = today or timezone.localdate()
        lines = [_HEADER, f'- today: {_day(today)} ({today:%A})']
        for mip in mips:
            lines += _mip_lines(mip, today)
        lines.append(_ONE_MIP_LINE)
        return '\n'.join(lines)
    except Exception:
        logger.exception('[mip] MIP context for session %s failed', session_id)
        return ''


def _mip_lines(mip, today):
    details = _details(mip)
    created = timezone.localtime(mip.created_at).date()
    lines = ['', f'- mip_id: {mip.pk}',
             f'- title: {mip.title}',
             f'- status: {_STATUS_TEXT.get(mip.status, mip.status)}',
             f'- made on: {_day(created)}, {_relative(created, today)}; a start date can\'t be earlier']
    if details is not None:
        lines.append(f'- duration: {details.duration_days} days')
    if mip.start_date:
        lines.append(f'- start date: {_day(mip.start_date)}, {_relative(mip.start_date, today)}')
    else:
        left = max(MIP_START_DATE_MAX_INVALID_ATTEMPTS - mip.start_date_invalid_attempts, 0)
        lines.append(f'- start date: not given yet ({left} more replies with no usable date, then the creation '
                     f'date is used)')
    if mip.planned_end_date:
        lines.append(f'- planned end date: {_day(mip.planned_end_date)}, {_relative(mip.planned_end_date, today)}')
    if mip.completion_reported_on:
        lines.append(f'- said it was complete on: {_day(mip.completion_reported_on)}')
    if mip.end_date:
        lines.append(f'- completed on: {_day(mip.end_date)}')
    last = previous_check_ins(mip, limit=1)
    if last:
        lines.append(f'- last check-in asked: {last[0].code}, {_relative(last[0].on, today)}')
    rule = mip.next_check_in_rule
    if rule and mip.next_check_in_on:
        lines.append(f'- next check-in: {rule.code}, due {_day(mip.next_check_in_on)}')
    lines += _step_lines(details)
    return lines


def _day(value):
    """'9 December 2026 (2026-12-09)': written out, plus the ISO date the MIP tools take."""
    return f'{format_day(value)} ({value.isoformat()})'
