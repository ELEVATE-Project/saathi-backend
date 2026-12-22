"""
The one-time MIP help note (Saathi 1.5.0): "I'm here to help with this MIP anytime. ..." as its own bot message,
right after the reply of the turn that saved the MIP's first start date.

A MIP owes the note ("pending") while all of these hold: a start date is saved, help_note_shown is False, the MIP is
STARTED or PAUSED, and no completion claim waits for its date (completion_reported_on set, end_date empty: the
completion-date question comes next, so the note waits). base_response_handler.handle_response calls
send_pending_help_note at the end of every turn that saved a reply and showed no error message, after the reply and
its usage are saved. So the first start date gets the note after its acknowledgement, and a turn that saved the date
but then failed leaves it pending for the next good reply in that chat. MIPs that had a start date before this
feature are marked shown by migration 0114, so they never get it.

The note also waits (stays pending) when the reply it would follow has quick-reply chips or asks a start-date
question: the chat shows chips only under the newest bot message, and the start-date flow reads the newest bot
message to know which question is open, so a note after it would hide the chips or end the question.

Saved at most once per MIP:
1. Claim: one UPDATE sets help_note_shown only while every pending condition still holds, so of two turns (or a
   retried task) only one goes on, and a MIP completed or closed meanwhile gets nothing.
2. Translate, save, then send (delivery.save_and_send_bot_message with only_if_saved): sent live only once saved.
3. Save failed: the claim is released (help_note_shown back to False). Nothing was saved or sent, so the next good
   reply tries again without a duplicate. A send that fails after the save is not retried: the chat shows the saved
   note when it is opened again.
The note is lost when the save and the release both fail, or when the worker stops (deploy, crash, time limit)
between the claim and the save, which in a translated chat includes the translation call. Accepted for an
informational message: it is never sent twice.

Nothing else on the MIP changes: the claim writes help_note_shown alone (no status, date, check-in field, updated_at
or History row). The note's extra_content holds only MIP_HELP_NOTE_KEY, which no check-in or start-date code reads.

Known cases: a first start date set in the admin gets the note after the next reply in that chat. Turns of one chat
are not run one at a time, so another turn of that chat that ends between the date being saved and the
acknowledgement being sent (a second message, the same message delivered twice) can send the note first.
"""
import logging

from django.db.models import Q

from chatbot.constants.constants import (
    BOT_SENDER_PROFILE_ID, EXTRA_CONTENT_KEY, LOGGER_NAME, MIP_HELP_NOTE_KEY, MIP_START_DATE_CHANGE_ASKED_KEY,
    MIP_START_DATE_NEW_DATE_ASKED_KEY, QUICK_REPLY_CHIPS_KEY,
)
from chatbot.constants.messages import MIP_MSG_HELP_NOTE
from chatbot.models import CompanyChat, Mip
from chatbot.models.enums import MipStatus

logger = logging.getLogger(LOGGER_NAME)

# The MIPs that can owe the note: a start date is saved and the MIP is still open.
_STATUSES = (MipStatus.STARTED, MipStatus.PAUSED)

# A completion claim waiting for its date: the completion-date question comes first.
_CLAIM_WAITING = Q(completion_reported_on__isnull=False, end_date__isnull=True)


def _pending():
    return Mip.objects.filter(help_note_shown=False, start_date__isnull=False,
                              status__in=_STATUSES).exclude(_CLAIM_WAITING)


def pending_help_note_mip_id(session_id):
    """Id of this chat's MIP that owes the help note, or None."""
    return _pending().filter(chat_session__session=session_id).order_by('-created_at', '-pk') \
        .values_list('pk', flat=True).first()


def _reply_needs_to_stay_last(session_id):
    """True when the chat's newest bot message has quick-reply chips or asks a start-date question."""
    extra = (CompanyChat.objects.filter(session=session_id, sender_id=BOT_SENDER_PROFILE_ID).order_by('-id')
             .values_list(f'other_params__{EXTRA_CONTENT_KEY}', flat=True).first())
    if not isinstance(extra, dict):
        return False
    return bool(extra.get(QUICK_REPLY_CHIPS_KEY) or extra.get(MIP_START_DATE_NEW_DATE_ASKED_KEY)
                or extra.get(MIP_START_DATE_CHANGE_ASKED_KEY))


def send_pending_help_note(session_id, *, profile_id, language, company_bot, channel_name=None, step=None):
    """Save, then send, the help note of this chat's MIP if it owes one. Returns True when a note was saved.
    Never raises."""
    from chatbot.services.mip.delivery import save_and_send_bot_message

    try:
        mip_id = pending_help_note_mip_id(session_id)
    except Exception:
        logger.exception('[mip] help note: finding a pending note for session %s failed', session_id)
        return False
    if mip_id is None:
        return False
    try:
        if _reply_needs_to_stay_last(session_id):
            logger.info('[mip] help note for MIP %s waits: the last reply has chips or a start-date question', mip_id)
            return False
    except Exception:
        logger.exception('[mip] help note for MIP %s: reading the last reply failed; it waits', mip_id)
        return False
    try:
        claimed = _pending().filter(pk=mip_id).update(help_note_shown=True)
    except Exception:
        logger.exception('[mip] help note for MIP %s: the claim failed; nothing sent', mip_id)
        return False
    if not claimed:
        logger.info('[mip] help note for MIP %s not sent: already claimed or no longer pending', mip_id)
        return False
    logger.info('[mip] help note for MIP %s claimed (session %s)', mip_id, session_id)

    saved = save_and_send_bot_message(
        message=MIP_MSG_HELP_NOTE, extra_content={MIP_HELP_NOTE_KEY: mip_id}, session_id=session_id,
        profile_id=profile_id, language=language, company_bot=company_bot, channel_name=channel_name, step=step,
        what=f'help note for MIP {mip_id}', only_if_saved=True,
    )
    if saved:
        logger.info('[mip] help note for MIP %s saved', mip_id)
        return True
    try:
        Mip.objects.filter(pk=mip_id, help_note_shown=True).update(help_note_shown=False)
        logger.warning('[mip] help note for MIP %s not saved; claim released, it stays pending', mip_id)
    except Exception:
        logger.exception('[mip] help note for MIP %s not saved and its claim not released: it will not be sent',
                         mip_id)
    return False
