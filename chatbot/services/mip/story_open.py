"""
Opening the celebratory report of a MIP: POST /api/mip/<id>/story/open/ (chatbot/views/mip_views.py).

open_story(mip_id, profile, token, refresh_token, origin) makes the user's Mitra session the first time and reuses it after
that, then returns a fresh Mitra login URL (/sso-mitra) for it. The URL is built at every tap and never stored, because
it carries the user's own login tokens (accToken, refToken); that is why the chat link keeps working for weeks.

How it behaves:
- Only the MIP's owner (is_session_owner on its chat, checked before the lock and again under it), only a
  COMPLETED MIP, and only while the company's report switch (common.get_story_provider) is on. A generated
  report without a session is never reopened.
- One session per MIP. The Mip row is locked (common.locked_mip) for the whole call, the summary and the PUT
  included, so a second tap waits and then reuses the first tap's session. This holds only because every
  MipStory writer locks the Mip first: keep it that way.
- A stored session is reused whatever the story's status; a DECLINED story goes back to IN_PROGRESS. With
  no session, the context is built (story_context) and Mitra's PUT runs, and the story is saved only after
  Mitra has accepted it, with the summary that was sent (MipStory.generated_summary).
- Any Mitra failure, or missing config (checked before the summary and the PUT), rolls everything back:
  nothing is saved and the answer is MITRA_UNAVAILABLE, so the user can retry. A PUT that timed out may
  still have made a session on Mitra's side; that one is never used.
- The story's updated_at is the REPORT_CONTINUE clock, so the story is saved only when it really changes,
  and the next check-in is worked out after that save.
- The summary call's usage is counted after the transaction: counting locks the chat row, which must not
  stay locked through the PUT.
- The refresh token comes from the caller (the X-refresh-token header) and is only put in the URL. A missing one
  doesn't stop the report: the URL then has an empty refToken and Mitra sends the user back if it can't log them in.
- preferred_language in the URL is the language stored on the story (what create-session was sent), so the two match.
- return_url (where Mitra sends the user back) is on the Saathi domain the user is on, since several frontend domains
  share this backend: _return_base_url. Mitra gets it only when the session is made, so a reused session keeps its first one.
- Never logged: the tokens and the URL.
"""
import logging
import time
from typing import NamedTuple

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction

from chatbot.constants.constants import (
    DEFAULT_LANGUAGE_CODE, LOGGER_NAME, MIP_HISTORY_REASON_STORY_STARTED, MIP_STORY_OPEN_NOT_AVAILABLE, MIP_STORY_OPEN_NOT_COMPLETED,
    MIP_STORY_OPEN_NOT_FOUND, MIP_STORY_OPEN_PROVIDER_DOWN, MIP_STORY_SUMMARY_CALL_KIND,
)
from chatbot.models import Mip, MipStory
from chatbot.models.enums import MipStatus, MipStoryStatus
from chatbot.services.mip import check_in_engine
from chatbot.services.mip.check_in_messages import _details
from chatbot.services.mip.common import SCHEDULE_FIELDS, get_story_provider, locked_mip
from chatbot.services.mip.mitra_client import (
    MitraBadResponse, MitraError, MitraNotConfigured, build_redirect_url, create_session, require_configured,
)
from chatbot.services.mip.story_context import CONTEXT_KEYS, build_story_context
from chatbot.services.session_ownership import is_session_owner
from chatbot.utils.usage_utils import track_session_usage

logger = logging.getLogger(LOGGER_NAME)

# Column lengths, read from the model so that a migration that widens a column needs no change here.
_LANGUAGE_MAX = MipStory._meta.get_field('language').max_length
_SESSION_ID_MAX = MipStory._meta.get_field('external_session_id').max_length


class StoryOpenResult(NamedTuple):
    url: str | None = None    # the Mitra login URL; holds the user's token
    code: str | None = None   # a MIP_STORY_OPEN_* error code when there is no url


def open_story(mip_id, profile, token, refresh_token=None, origin=None):
    """The Mitra URL for `profile`'s report on MIP `mip_id`, or an error code. `token` is the caller's login token,
    `refresh_token` their refresh token (None or empty is allowed), `origin` the request's Origin header."""
    started = time.monotonic()
    # Ownership is checked before the lock, so a caller can't make the owner's tap wait.
    mip = Mip.objects.select_related('chat_session').filter(pk=mip_id).first()
    if mip is None or not is_session_owner(mip.chat_session, profile):
        return _refused(MIP_STORY_OPEN_NOT_FOUND, mip_id, "no such MIP, or not the caller's")

    usage = []
    try:
        with transaction.atomic():
            session, language, outcome = _open_locked(mip_id, profile, token, usage, origin)
    except MitraError as error:
        # Raised inside the atomic block, so everything was rolled back.
        logger.warning('[mip] MIP %s: report not opened, nothing saved (%s, Mitra status %s)',
                       mip_id, type(error).__name__, error.status_code)
        return StoryOpenResult(code=MIP_STORY_OPEN_PROVIDER_DOWN)
    finally:
        for response in usage:
            track_session_usage(mip.chat_session.session, response, MIP_STORY_SUMMARY_CALL_KIND)

    if session is None:
        return StoryOpenResult(code=outcome)
    if not refresh_token:
        logger.info('[mip] MIP %s: report opened without a refresh token (refToken is empty)', mip_id)
    url = build_redirect_url(token, session, language, refresh_token)
    logger.info('[mip] MIP %s: report opened, session %s %s in %dms',
                mip_id, session, outcome, (time.monotonic() - started) * 1000)
    return StoryOpenResult(url=url)


def _open_locked(mip_id, profile, token, usage, origin):
    """(Mitra session id, its language, 'created' / 'reused' / 'reopened'), or (None, None, error code). Runs in the
    transaction."""
    mip = locked_mip(mip_id)
    # Checked again on the locked row: cheap, and safe even if a MIP or chat ever changes owner.
    if not is_session_owner(mip.chat_session, profile):
        return None, None, _refused(MIP_STORY_OPEN_NOT_FOUND, mip_id, "not the caller's once locked").code
    if mip.status != MipStatus.COMPLETED:
        return None, None, _refused(MIP_STORY_OPEN_NOT_COMPLETED, mip_id, f'MIP is {mip.status}').code
    provider = get_story_provider(mip.chat_session.company_bot)
    if provider is None:
        return None, None, _refused(MIP_STORY_OPEN_NOT_AVAILABLE, mip_id, 'the report is off for the company').code
    story = _story(mip)
    if story is not None and not story.external_session_id and story.status == MipStoryStatus.GENERATED:
        return None, None, _refused(MIP_STORY_OPEN_NOT_AVAILABLE, mip_id, 'generated report has no session').code

    # Before any write, summary or PUT, so missing config costs nothing and changes nothing.
    return_base_url = _return_base_url(origin)
    if not return_base_url:
        raise MitraNotConfigured('SAATHI_FE_BASE_URL is empty, so there is no return_url')
    require_configured(token)

    if story is not None and story.external_session_id:
        # The stored language is what the session was made with; a row without one falls back to the chat's.
        return story.external_session_id, story.language or story_language(mip), _reopen(mip, story)
    session, language = _create(mip, story, provider, token, usage, return_base_url)
    return session, language, 'created'


def _return_base_url(origin):
    """The Saathi address Mitra sends the user back to: the caller's own domain if it is a known frontend, else the
    default. An empty origin is never looked up: an empty CORS_ALLOWED_ORIGINS env is [''], which would match it."""
    if origin and origin in settings.CORS_ALLOWED_ORIGINS:
        return origin
    return settings.SAATHI_FE_BASE_URL


def _story(mip):
    """The MIP's story, or None. Read through the relation so that the check-in engine sees later changes."""
    try:
        return mip.story
    except ObjectDoesNotExist:
        return None


def _reopen(mip, story):
    """Reuse the stored session. Only a DECLINED story changes (back to IN_PROGRESS): any other save would
    restart the REPORT_CONTINUE clock."""
    if story.status != MipStoryStatus.DECLINED:
        return 'reused'
    story.status = MipStoryStatus.IN_PROGRESS
    story._change_reason = MIP_HISTORY_REASON_STORY_STARTED
    story.save(update_fields=['status', 'updated_at'])
    _reschedule(mip)
    return 'reopened'


def _create(mip, story, provider, token, usage, return_base_url):
    """Build the context, PUT it to Mitra and save the story; returns the new session id and its language."""
    return_url = f'{return_base_url}/common-chat/{mip.chat_session.session}'
    language = story_language(mip)
    context = build_story_context(mip, usage_responses=usage)
    session = create_session(token, context, language, return_url, mip_id=mip.pk)
    if len(session) > _SESSION_ID_MAX:
        logger.error('[mip] MIP %s: Mitra session id has %d characters (limit %d); orphan session on Mitra',
                     mip.pk, len(session), _SESSION_ID_MAX)
        raise MitraBadResponse('[mitra] create_session: session id too long to store')

    story = story or MipStory(mip=mip)
    story.status = MipStoryStatus.IN_PROGRESS
    story.provider = provider
    story.external_session_id = session
    story.language = language
    story.generated_summary = context.get(CONTEXT_KEYS['tracking_summary'])
    story._change_reason = MIP_HISTORY_REASON_STORY_STARTED
    try:
        story.save()
    except DatabaseError:
        logger.error('[mip] MIP %s: saving Mitra session %s failed; orphan session on Mitra', mip.pk, session)
        raise
    _reschedule(mip)
    return session, language


def story_language(mip):
    """The report's language: the chat's, else the plan's, else Mitra's default; a value too long for the column
    is skipped. Also used for a declined report (story_chat.py)."""
    for value in (mip.chat_session.language, getattr(_details(mip), 'language', None)):
        value = (value or '').strip()
        if value and len(value) <= _LANGUAGE_MAX:
            return value
    return DEFAULT_LANGUAGE_CODE


def _reschedule(mip):
    """Work out the next check-in from the story just saved (the report phase follows MipStory.status)."""
    if check_in_engine.update_next_check_in(mip):
        mip._change_reason = MIP_HISTORY_REASON_STORY_STARTED
        mip.save(update_fields=SCHEDULE_FIELDS)


def _refused(code, mip_id, reason):
    logger.info('[mip] MIP %s: report not opened (%s): %s', mip_id, code, reason)
    return StoryOpenResult(code=code)
