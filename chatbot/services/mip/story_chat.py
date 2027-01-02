"""
The celebratory report (story) in the Saathi chat: the report offer in the completion reply, and the
start_mip_story tool. Nothing here calls Mitra: the report button a reply carries (extra_content.redirect, shown by
saathi-frontend's MitraLink) calls POST /api/mip/<id>/story/open/ (story_open.py) when the user taps it.

The report offer (message catalogue Phase 7 §12) comes inside the reply that saves the completion date, not at the next
chat opening:
- offer_for(mip): after complete_mip saved the date (tools._complete), the offer for that MIP, or None. Offered only
  while MIP_SEND_STORY_CHECK_INS and the company's report switch (common.get_story_provider) are on, the MIP has no
  story yet, and its stored next question is the report reminder (trigger MIP_COMPLETED): the check-in engine has
  already ruled out tracking declined and a missing or switched-off rule. The tool loop adds the offer's chips and
  the internal MIP_REPORT_OFFER_KEY to the turn's reply.
- apply_report_offer(response, extra_content): run by common_handler on that reply before it is translated and sent.
  Saathi adds the offer's text below the model's congratulation itself, so the question is always there under its
  chips (the model is told to say nothing about reports there). An error reply gets no offer and no chips.
- The saved row (not the live frame) gets extra_content.check_in = the rule code. The engine counts asks from saved
  rows, so the offer is the first REPORT_REMINDER ask. The live frame has no check_in because saathi-frontend handles
  a live frame with check_in as a check-in pushed at chat opening (no sidebar tag update, no end of the reply).
- record_offer(offer): once that row is saved, the ask is recorded on the MIP as claim_check_in would, so the next
  reminder is due a week later (not the next day). It is recorded even when another check-in went out that day: this
  offer is the exception to "at most one ask per MIP per day" (product decision). If the reply isn't saved, nothing
  is recorded, and the reminder is still due at the next chat opening.

start_story(mip, ...) is the start_mip_story tool's work, for a MIP of the user's own chat (tools._mip_for_chat):
- a completed MIP only, and only while the report switch is on;
- the button's action follows the story: none or DECLINED gives START, IN_PROGRESS gives CONTINUE, and GENERATED gives
  EDIT only after the user said yes to "make changes?" (story 2104); before that the reply asks it;
- the story's status is never changed here (the open-story endpoint does that on the tap), except by decline;
- a request for a finished report's files (download) posts them again below the reply
  (extra_content.mip_report_download); before the report is finished the usual button is given;
- its reply clears a report offer complete_mip added earlier in the same turn: that reply already answers about the
  report, so the offer is neither added below it nor counted;
- decline stores a DECLINED story (no provider when the report was never opened) and works out the next check-in, so
  the report reminders stop; it works with the switch off too, so it holds if the switch comes back on. A turn that
  holds retrieved text can't decline. A generated report is never declined: it stays, and the reply says so.
Every MipStory writer locks the Mip first (story_open.py): decline does too.
"""
import logging
from typing import NamedTuple

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.utils import timezone

from chatbot.constants.constants import (
    DOWNLOAD_KEY, MIP_FILE_PDF, MIP_REPORT_DOWNLOAD_KEY, MIP_REPORT_MIP_ID_KEY, MIP_TOOL_NEXT_STORY_DOWNLOAD,
    MIP_TOOL_NEXT_STORY_PREPARING, MIP_TOOL_RESULT_REPORT_DOWNLOAD, MIP_TOOL_RESULT_REPORT_PREPARING,
    LOGGER_NAME, MIP_HISTORY_REASON_REPORT_OFFERED, MIP_HISTORY_REASON_STORY_DECLINED, MIP_IDS_KEY,
    MIP_REDIRECT_ACTION_KEY, MIP_REDIRECT_KEY, MIP_REDIRECT_MIP_ID_KEY, MIP_REDIRECT_PROVIDER_KEY,
    MIP_REPORT_OFFER_KEY, MIP_STORY_ACTION_CONTINUE, MIP_STORY_ACTION_EDIT, MIP_STORY_ACTION_START,
    MIP_STORY_CHIP_MAKE_CHANGES, MIP_STORY_CHIP_NO_THANKS, MIP_TOOL_NEXT_NEEDS_FRESH_REPLY,
    MIP_TOOL_NEXT_STORY_DECLINED, MIP_TOOL_NEXT_STORY_LINK, MIP_TOOL_NEXT_STORY_NOT_COMPLETED,
    MIP_TOOL_NEXT_STORY_REPORT_EXISTS, MIP_TOOL_NEXT_STORY_REPORT_KEPT, MIP_TOOL_NEXT_STORY_REPORT_OFF, MIP_TOOL_RESULT_DECLINED,
    MIP_TOOL_RESULT_LINK, MIP_TOOL_RESULT_NOT_COMPLETED, MIP_TOOL_RESULT_REFUSED, MIP_TOOL_RESULT_REPORT_EXISTS,
    MIP_TOOL_RESULT_REPORT_OFF, QUICK_REPLY_CHIPS_KEY,
)
from chatbot.constants.messages import (
    MIP_MSG_REPORT_OFFER, MIP_MSG_REPORT_OFFER_FIRST, MIP_MSG_STORY_DECLINED, MIP_MSG_STORY_LINK_AFTER_DECLINE,
    MIP_MSG_STORY_LINK_CONTINUE, MIP_MSG_STORY_LINK_EDIT, MIP_MSG_STORY_LINK_START, MIP_MSG_STORY_NOT_COMPLETED,
    MIP_MSG_STORY_DOWNLOAD, MIP_MSG_STORY_PREPARING, MIP_MSG_STORY_REPORT_EXISTS, MIP_MSG_STORY_REPORT_KEPT, MIP_MSG_STORY_REPORT_OFF, MIP_MSG_TOOL_NEEDS_USER_REPLY,
)
from chatbot.models import MipStory
from chatbot.models.enums import MipCheckInTrigger, MipStatus, MipStoryStatus
from chatbot.services.mip import check_in_engine
from chatbot.services.mip.check_in_messages import _made_report_before
from chatbot.services.mip.common import SCHEDULE_FIELDS, get_story_provider, locked_mip
from chatbot.services.mip.creation import rule_chips
from chatbot.services.mip.story_open import story_language
from chatbot.services.mip.story_sync import report_download

logger = logging.getLogger(LOGGER_NAME)

# The Mip fields an ask writes (as check_in_engine.claim_check_in).
_ASK_FIELDS = ['last_check_in_at', *SCHEDULE_FIELDS]

_LINK_TEXTS = {
    MIP_STORY_ACTION_START: MIP_MSG_STORY_LINK_START,
    MIP_STORY_ACTION_CONTINUE: MIP_MSG_STORY_LINK_CONTINUE,
    MIP_STORY_ACTION_EDIT: MIP_MSG_STORY_LINK_EDIT,
}
_MAKE_CHANGES_CHIPS = (MIP_STORY_CHIP_MAKE_CHANGES, MIP_STORY_CHIP_NO_THANKS)


class ReportOffer(NamedTuple):
    """The report offer of a completion reply."""
    mip_id: int
    code: str      # the report reminder rule's code (REPORT_REMINDER), saved as the reply's check_in
    chips: list    # the rule's chips (Share now / Later), in English
    text: str      # the question Saathi adds below the congratulation, in English


class StoryReply(NamedTuple):
    """start_mip_story's answer: what the tool result says to the model, and the reply's extra_content."""
    result: str         # a MIP_TOOL_RESULT_* value
    message: str        # what the bot says, in English, word for word
    next: str           # what the model does with it
    extra: dict         # extra_content for the turn's reply
    action: str | None = None   # START / CONTINUE / EDIT of a reply with the report button


# ── The report offer in the completion reply ─────────────────────────────────

def offer_for(mip):
    """The report offer for `mip`, just completed by complete_mip (with its next question worked out), or None.
    Reads only. Never raises."""
    try:
        if not settings.MIP_SEND_STORY_CHECK_INS:
            return None
        rule = mip.next_check_in_rule
        if mip.status != MipStatus.COMPLETED or rule is None or not rule.is_active \
                or rule.trigger != MipCheckInTrigger.MIP_COMPLETED:
            return None
        if get_story_provider(mip.chat_session.company_bot) is None:
            return None
        if MipStory.objects.filter(mip_id=mip.pk).exists():
            return None
        text = MIP_MSG_REPORT_OFFER if _made_report_before(mip) else MIP_MSG_REPORT_OFFER_FIRST
        return ReportOffer(mip.pk, rule.code, rule_chips(rule), text)
    except Exception:
        logger.exception('[mip] MIP %s: working out the report offer failed; no offer in the completion reply',
                         getattr(mip, 'pk', None))
        return None


def offer_extra(offer):
    """The completion reply's extra_content for `offer`: its chips (they replace the model's), the MIP, and the
    internal MIP_REPORT_OFFER_KEY for common_handler."""
    return {QUICK_REPLY_CHIPS_KEY: list(offer.chips), MIP_IDS_KEY: [offer.mip_id],
            MIP_REPORT_OFFER_KEY: offer._asdict()}


def apply_report_offer(response, extra_content, *, is_error=False):
    """
    (response, offer) for a reply about to be translated, sent and saved. Takes MIP_REPORT_OFFER_KEY out of
    `extra_content` (in place). With an offer, the offer's text is added below the model's reply, and the offer is
    returned so the caller saves the row with its check_in and then calls record_offer. An error reply (`is_error`) or
    a reply with no text gets no offer: its chips and mip_ids go too, and nothing is counted, so the report reminder
    is asked at the next chat opening. (response, None) when the reply has no offer.
    """
    raw = extra_content.pop(MIP_REPORT_OFFER_KEY, None) if isinstance(extra_content, dict) else None
    if raw is None:
        return response, None
    offer = _offer_from(raw)
    if offer is None or is_error or not isinstance(response, str) or not response.strip():
        _drop_offer_extra(extra_content, offer)
        logger.warning('[mip] MIP %s: report offer not added (%s); asked at the next chat opening instead',
                       offer.mip_id if offer else None,
                       'error reply' if is_error else 'no reply text' if offer else 'unreadable offer')
        return response, None
    return f'{response.rstrip()}\n\n{offer.text}', offer


def without_report_offer(extra_content):
    """A copy of a reply's extra_content without the report offer: for a reply whose text was already streamed, so
    the offer can't be added to it. The report reminder is then asked at the next chat opening."""
    if not isinstance(extra_content, dict) or MIP_REPORT_OFFER_KEY not in extra_content:
        return extra_content
    extra = dict(extra_content)
    raw = extra.pop(MIP_REPORT_OFFER_KEY)
    if raw is None:   # cleared by a start_mip_story reply of the same turn
        return extra
    offer = _offer_from(raw)
    _drop_offer_extra(extra, offer)
    logger.warning('[mip] MIP %s: streamed reply, report offer not added; asked at the next chat opening instead',
                   offer.mip_id if offer else None)
    return extra


def record_offer(offer, *, now=None):
    """
    Record the offer's ask on its MIP, once the reply that carries it is saved: as check_in_engine.claim_check_in
    does (count, time, the asks with today's, then the next question), but also when the MIP was already asked
    today. Returns True when recorded. Never raises: if it fails, the next question stays as stored, so the reminder
    may come again at the next chat opening.
    """
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    try:
        with transaction.atomic():
            mip = locked_mip(offer.mip_id)
            rule = mip.next_check_in_rule
            if mip.status != MipStatus.COMPLETED or rule is None or rule.code != offer.code:
                # Changed since the offer was made (e.g. switched off in admin): don't count it for another question.
                logger.warning('[mip] MIP %s (%s) owes %s now, not %s; report offer not recorded', mip.pk, mip.status,
                               rule.code if rule else None, offer.code)
                return False
            rules = check_in_engine.rules_for_mip(mip)
            asks = dict(check_in_engine.load_state(mip, today=today).asks)
            previous = asks.get(offer.code)
            if previous is None or previous.last_on != today:   # the saved row is normally counted already
                asks[offer.code] = check_in_engine.RuleAsks((previous.count if previous else 0) + 1, today)
            mip.check_in_count += 1
            mip.last_check_in_at = now
            check_in_engine.update_next_check_in(mip, today=today, rules=rules,
                                                 state=check_in_engine.load_state(mip, today=today, asks=asks))
            mip._change_reason = MIP_HISTORY_REASON_REPORT_OFFERED
            mip.save(update_fields=_ASK_FIELDS)
    except Exception:
        logger.exception('[mip] MIP %s: recording the report offer (%s) failed; the next question stays as stored',
                         offer.mip_id, offer.code)
        return False
    logger.info('[mip] MIP %s: report offered in the completion reply (%s); next %s on %s', mip.pk, offer.code,
                mip.next_check_in_rule.code if mip.next_check_in_rule else None, mip.next_check_in_on)
    return True


def _offer_from(raw):
    """A ReportOffer from the dict in MIP_REPORT_OFFER_KEY, or None when it isn't one (missing keys, or values of the
    wrong type), so a broken value never makes the reply fail."""
    try:
        offer = ReportOffer(**raw)
    except TypeError:
        return None
    if isinstance(offer.mip_id, int) and not isinstance(offer.mip_id, bool) and isinstance(offer.code, str) \
            and isinstance(offer.text, str) and offer.text.strip() and isinstance(offer.chips, list) \
            and all(isinstance(chip, str) for chip in offer.chips):
        return offer
    return None


def _drop_offer_extra(extra_content, offer):
    """Take the offer's chips and mip_ids out of `extra_content` (in place), only where they are still the offer's.
    The chips key goes (not []), so a streamed reply keeps the chips the model sent."""
    if offer is None or not isinstance(extra_content, dict):
        return
    if extra_content.get(QUICK_REPLY_CHIPS_KEY) == list(offer.chips):
        del extra_content[QUICK_REPLY_CHIPS_KEY]
    if extra_content.get(MIP_IDS_KEY) == [offer.mip_id]:
        del extra_content[MIP_IDS_KEY]


# ── start_mip_story ──────────────────────────────────────────────────────────

def start_story(mip, *, decline=False, make_changes=False, download=False, untrusted=False):
    """start_mip_story for `mip` (already checked to be in the user's own chat): a StoryReply. `untrusted`: the turn
    holds retrieved text, so a decline is refused. A database error is raised (the tool loop reports it)."""
    if mip.status != MipStatus.COMPLETED:
        return _reply(MIP_TOOL_RESULT_NOT_COMPLETED, MIP_MSG_STORY_NOT_COMPLETED, MIP_TOOL_NEXT_STORY_NOT_COMPLETED, mip)
    if decline:
        if untrusted:
            logger.warning('[mip] MIP %s: report decline refused, the turn holds retrieved text', mip.pk)
            return StoryReply(MIP_TOOL_RESULT_REFUSED, MIP_MSG_TOOL_NEEDS_USER_REPLY, MIP_TOOL_NEXT_NEEDS_FRESH_REPLY,
                              _extra({}))
        return _decline(mip.pk)
    if download and not make_changes:
        # A finished report's files are given even with the report switched off: its card is in the chat already.
        story = MipStory.objects.filter(mip_id=mip.pk).only('status', 'files').first()
        if story is not None and story.status == MipStoryStatus.GENERATED:
            return _report_files(mip, story.files)
    provider = get_story_provider(mip.chat_session.company_bot)
    if provider is None:
        logger.info('[mip] MIP %s: no report button, the report is off for the company', mip.pk)
        return _reply(MIP_TOOL_RESULT_REPORT_OFF, MIP_MSG_STORY_REPORT_OFF, MIP_TOOL_NEXT_STORY_REPORT_OFF, mip)
    story = MipStory.objects.filter(mip_id=mip.pk).only('status').first()
    status = story.status if story is not None else None
    if status == MipStoryStatus.GENERATED and not make_changes:
        return _report_exists(mip)
    action = {MipStoryStatus.GENERATED: MIP_STORY_ACTION_EDIT,
              MipStoryStatus.IN_PROGRESS: MIP_STORY_ACTION_CONTINUE}.get(status, MIP_STORY_ACTION_START)
    template = MIP_MSG_STORY_LINK_AFTER_DECLINE if status == MipStoryStatus.DECLINED else _LINK_TEXTS[action]
    extra = _extra({
        MIP_REDIRECT_KEY: {MIP_REDIRECT_MIP_ID_KEY: mip.pk, MIP_REDIRECT_PROVIDER_KEY: provider.value,
                           MIP_REDIRECT_ACTION_KEY: action},
        MIP_IDS_KEY: [mip.pk],
        QUICK_REPLY_CHIPS_KEY: [],
    })
    logger.info('[mip] MIP %s: report button %s (story %s)', mip.pk, action, status or 'none')
    return StoryReply(MIP_TOOL_RESULT_LINK, template.format(title=mip.title), MIP_TOOL_NEXT_STORY_LINK, extra, action)


def _decline(mip_id):
    """Store the user's refusal of the report and stop its reminders (under the Mip lock)."""
    with transaction.atomic():
        mip = locked_mip(mip_id)
        story = _story(mip)
        if story is not None and story.status == MipStoryStatus.GENERATED:
            # A report that is made is never declined: it stays, and nothing about it is asked again.
            return _reply(MIP_TOOL_RESULT_REPORT_EXISTS, MIP_MSG_STORY_REPORT_KEPT, MIP_TOOL_NEXT_STORY_REPORT_KEPT, mip)
        if story is None:
            # Never opened: no provider, no session.
            story = MipStory(mip=mip, status=MipStoryStatus.DECLINED, provider=None, language=story_language(mip))
            story._change_reason = MIP_HISTORY_REASON_STORY_DECLINED
            story.save()
        elif story.status != MipStoryStatus.DECLINED:
            # Started and left: the provider and session stay, so opening it again reuses that session.
            story.status = MipStoryStatus.DECLINED
            story._change_reason = MIP_HISTORY_REASON_STORY_DECLINED
            story.save(update_fields=['status', 'updated_at'])
        else:
            logger.info('[mip] MIP %s: report already declined', mip.pk)
            return _reply(MIP_TOOL_RESULT_DECLINED, MIP_MSG_STORY_DECLINED, MIP_TOOL_NEXT_STORY_DECLINED, mip)
        if check_in_engine.update_next_check_in(mip):
            mip._change_reason = MIP_HISTORY_REASON_STORY_DECLINED
            mip.save(update_fields=SCHEDULE_FIELDS)
    logger.info('[mip] MIP %s: report declined; next %s', mip.pk,
                mip.next_check_in_rule.code if mip.next_check_in_rule else None)
    return _reply(MIP_TOOL_RESULT_DECLINED, MIP_MSG_STORY_DECLINED, MIP_TOOL_NEXT_STORY_DECLINED, mip)


def _report_exists(mip):
    return _reply(MIP_TOOL_RESULT_REPORT_EXISTS, MIP_MSG_STORY_REPORT_EXISTS, MIP_TOOL_NEXT_STORY_REPORT_EXISTS, mip,
                  chips=list(_MAKE_CHANGES_CHIPS))


def _report_files(mip, files):
    """The finished report's downloads again, as a plan's download is; without a PDF yet, that it is being prepared."""
    if not (isinstance(files, dict) and files.get(MIP_FILE_PDF)):
        return _reply(MIP_TOOL_RESULT_REPORT_PREPARING, MIP_MSG_STORY_PREPARING, MIP_TOOL_NEXT_STORY_PREPARING, mip)
    extra = _extra({
        DOWNLOAD_KEY: report_download(mip, files),
        MIP_IDS_KEY: [mip.pk],
        MIP_REPORT_DOWNLOAD_KEY: {MIP_REPORT_MIP_ID_KEY: mip.pk},
        QUICK_REPLY_CHIPS_KEY: [],
    })
    logger.info('[mip] MIP %s: report files given again', mip.pk)
    return StoryReply(MIP_TOOL_RESULT_REPORT_DOWNLOAD, MIP_MSG_STORY_DOWNLOAD.format(title=mip.title),
                      MIP_TOOL_NEXT_STORY_DOWNLOAD, extra)


def _reply(result, template, next_line, mip, *, chips=()):
    """A reply with no report button; its chips are set here (they replace the model's)."""
    return StoryReply(result, template.format(title=mip.title), next_line, _extra({QUICK_REPLY_CHIPS_KEY: list(chips)}))


def _extra(fields):
    """extra_content of a start_mip_story reply. It clears a report offer that complete_mip added earlier in the same
    turn (MIP_REPORT_OFFER_KEY None): this reply already answers about the report, so the offer isn't added below it
    or counted; the report reminder stays due."""
    return {**fields, MIP_REPORT_OFFER_KEY: None}


def _story(mip):
    """The MIP's story, or None. Read through the relation so that the check-in engine sees the change."""
    try:
        return mip.story
    except ObjectDoesNotExist:
        return None
