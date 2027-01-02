"""
Bringing a MIP's celebratory report in from Mitra. Mitra never calls Saathi, so Saathi reads the user's Mitra session
(mitra_client.get_session, with the user's own login token) while the user is active; the chat-history API calls
sync_story when a chat opens, before the history and its due check-in are read.

sync_chat_stories(session_id, user_id, token) is what the chat-history API calls (first page of the caller's own
chat). It picks the chat's MIPs that can have a report in Mitra (COMPLETED, story with a Mitra session, the company's
report switch on) and syncs each one, at most once per MIP every MIP_STORY_SYNC_THROTTLE_SECONDS (a Redis cache key
holding only the MIP id; the frontend reloads the history after each reply) and with a short Mitra timeout
(MIP_STORY_SYNC_TIMEOUT_SECONDS), so that a slow Mitra delays the history by little. Not while the chat's newest
message is under MIP_STORY_SYNC_QUIET_SECONDS old: that load is the frontend's reload right after a reply, which
takes the newest bot row for the reply, so a report card posted then would be mistaken for it (and Mitra needn't be
asked mid-conversation; a return from Mitra always comes later). Without a token or Mitra's host, or when the
throttle's cache fails, Mitra isn't called. Never raises.

sync_story(mip_id, profile, token) reads Mitra and brings the MipStory and the chat up to date:
- Only the MIP's owner (is_session_owner, before the call and again under the lock), and only a story that has a
  Mitra session (made by the open-story endpoint, story_open.py). Without one, Mitra isn't called.
- Mitra's answer is read in one place (_read_mitra, Mitra's confirmed GET shape): the story is final when
  story.stage is COMPLETED, whatever the session_status (Mitra's advice). The PDF is the root story_pdf_url, else
  the newest application/pdf item of story.media that isn't story material (include_in_story false); a DOCX the
  same way, if Mitra ever sends one. The root URL is skipped when it is story material too (Mitra picks the newest
  PDF of any kind for it). Only http(s) URLs are used. session_status is passed back as Mitra sent it.
- A final story makes the MipStory GENERATED (also from DECLINED: the report exists, so it is shown), with its text,
  files {pdf, docx, source_updated_at}. Its language stays the one the session was created with (the report link
  sends it back to Mitra); Mitra's story.language is not read. The check-in engine then has nothing to ask (its report
  phase follows MipStory.status), so the reminders stop. pdf and docx can be empty: a final story may have no PDF yet.
- Before that nothing is written: the story's updated_at is the REPORT_CONTINUE clock while it is IN_PROGRESS.
- Edits in Mitra after that: Mitra's story.updated_at is kept in files.source_updated_at, so Mitra's time is only
  ever compared with Mitra's time. A later stamp, or a new PDF or DOCX URL, replaces the text and files (the first
  generated_at stays). An answer older than the saved one (two chats syncing at once) changes nothing, nor does an
  answer without a stamp unless its files are new. A file that is missing from Mitra's answer keeps its last URL.
- The report card: one chat message per MIP (extra_content.mip_report), posted once the report has a PDF, with
  the downloads. After an edit (a later stamp than the saved one) or when its download links change, one "report
  updated" line follows it, with the downloads again (extra_content.mip_report_update), so they are at the bottom of
  a long chat; changed links also change the card in place. Mitra can rebuild the PDF at the same URL, so the stamp
  alone counts as an edit.
- Status lines before the card (_post_status_line): "your answers are saved" once the user has left Mitra with answers
  (session_status IN_PROGRESS, PAUSED or RESUME, story not final), and "being prepared" while Mitra's chat is completed
  and the story isn't final, or the story is final but has no PDF yet. One chat message per change of state
  (extra_content.mip_report_status.line is compared with the newest one of the MIP); nothing for STARTED or a null
  status, a declined report, an error, or once the card has a PDF. The MipStory row is not written, so the
  REPORT_CONTINUE clock (its updated_at) is not restarted. Plain messages; while the line
  is BEING_PREPARED the frontend loads the history again for a while, so the card appears by itself.
- Mitra is called outside any lock, and the card's text is translated before the lock as well; the Mip row lock
  (common.locked_mip, as every MipStory writer takes) is held only for the writes. Everything is decided again on
  the locked rows: if they changed meanwhile, nothing is written.
- Nothing is sent to a socket: the caller reads the history after the sync, so a new or changed message is in it.
- Never raises for a Mitra failure, a bad answer or a database error: nothing is changed, and the result carries an
  error code (the next chat opening tries again). Never logged: the token and the file URLs.
"""
import logging
from datetime import timedelta
from typing import NamedTuple

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from chatbot.celery_tasks.common_chat_tasks import save_in_company_db
from chatbot.celery_tasks.handle_message import translate_bot_message
from chatbot.constants.constants import (
    DOWNLOAD_FILE_NAME_KEY, DOWNLOAD_KEY, EXTRA_CONTENT_KEY, INITIATED_BY_AI, LOGGER_NAME, MIP_FILE_DOCX,
    MIP_FILE_PDF, MIP_HISTORY_REASON_STORY_GENERATED, MIP_HISTORY_REASON_STORY_UPDATED, MIP_IDS_KEY, MIP_REPORT_KEY,
    MIP_REPORT_LINE_ANSWERS_SAVED, MIP_REPORT_LINE_BEING_PREPARED, MIP_REPORT_MIP_ID_KEY, MIP_REPORT_STATUS_KEY,
    MIP_REPORT_STATUS_LINE_KEY, MIP_REPORT_UPDATE_KEY, MIP_STORY_FILE_SOURCE_UPDATED_AT, MIP_STORY_SYNC_DECLINED, MIP_STORY_SYNC_ERROR_BAD_RESPONSE,
    MIP_STORY_SYNC_ERROR_DATABASE, MIP_STORY_SYNC_ERROR_FORBIDDEN, MIP_STORY_SYNC_ERROR_MIP_NOT_FOUND,
    MIP_STORY_SYNC_ERROR_NOT_CONFIGURED, MIP_STORY_SYNC_ERROR_NOT_FOUND, MIP_STORY_SYNC_ERROR_UNAUTHORIZED,
    MIP_STORY_SYNC_ERROR_UNAVAILABLE, MIP_STORY_SYNC_GENERATED, MIP_STORY_SYNC_IN_PROGRESS, MIP_STORY_SYNC_NONE,
    MIP_STORY_SYNC_CACHE_PREFIX, MIP_STORY_SYNC_PREPARING, MIP_STORY_SYNC_QUIET_SECONDS,
    MIP_STORY_SYNC_THROTTLE_SECONDS, MIP_STORY_SYNC_TIMEOUT_SECONDS, MIP_STORY_SYNC_UPDATED, MIP_STORY_URL_PREFIXES,
    MIP_TAG_STORY_GENERATED,
    MITRA_MEDIA_TYPE_DOCX, MITRA_MEDIA_TYPE_PDF, MITRA_SESSION_STATUS_COMPLETED, MITRA_SESSION_STATUSES_ANSWERED,
    MITRA_STORY_STAGE_COMPLETED, MITRA_STORY_STAGE_PENDING,
)
from chatbot.constants.messages import (
    MIP_MSG_STORY_PREPARING, MIP_MSG_STORY_READY, MIP_MSG_STORY_SAVED, MIP_MSG_STORY_UPDATED,
    MIP_STORY_REPORT_FILE_NAME,
)
from chatbot.models import ChatStatus, CompanyChat, Mip, MipStory, Profile
from chatbot.models.enums import MipStatus, MipStoryProvider, MipStoryStatus
from chatbot.services.mip import check_in_engine
from chatbot.services.mip.common import SCHEDULE_FIELDS, get_story_provider, locked_mip
from chatbot.services.mip.indicator import mip_indicator_extra
from chatbot.services.mip.mitra_client import (
    MitraBadResponse, MitraClientError, MitraError, MitraNotConfigured, MitraNotFound, MitraUnauthorized, get_session,
)
from chatbot.services.mip.story_open import story_language
from chatbot.services.session_ownership import is_session_owner

logger = logging.getLogger(LOGGER_NAME)

_STORY_FIELDS = ['status', 'story_text', 'files', 'generated_at', 'updated_at']
_CARD_FILTER = f'other_params__{EXTRA_CONTENT_KEY}__{MIP_REPORT_KEY}__{MIP_REPORT_MIP_ID_KEY}'
_STATUS_FILTER = f'other_params__{EXTRA_CONTENT_KEY}__{MIP_REPORT_STATUS_KEY}__{MIP_REPORT_MIP_ID_KEY}'
_STATUS_LINE_TEXTS = {MIP_REPORT_LINE_ANSWERS_SAVED: MIP_MSG_STORY_SAVED,
                      MIP_REPORT_LINE_BEING_PREPARED: MIP_MSG_STORY_PREPARING}
_STAGES = (MITRA_STORY_STAGE_PENDING, MITRA_STORY_STAGE_COMPLETED)

# What happens to a story under the lock (see _action).
_GENERATE = 'generate'
_UPDATE = 'update'


class StorySyncResult(NamedTuple):
    state: str                       # a MIP_STORY_SYNC_* state, after the sync
    mitra_status: str | None = None  # Mitra's session_status as Mitra sent it (None when Mitra wasn't read)
    has_pdf: bool = False            # the saved report has a PDF
    changed: bool = False            # the story or the chat was changed
    error: str | None = None         # a MIP_STORY_SYNC_ERROR_* code; nothing was changed
    session: str | None = None       # the Mitra session this answer was read for (None when Mitra wasn't read)


class MitraStory(NamedTuple):
    """What Saathi uses of Mitra's GET answer."""
    session_status: str | None
    stage: str | None        # None: Mitra has no story yet
    text: str | None
    updated_at: str | None   # story.updated_at, as Mitra wrote it
    pdf: str | None
    docx: str | None


def sync_chat_stories(session_id, user_id, token):
    """
    Sync the reports of chat `session_id`'s MIPs before its history is read: a list of the StorySyncResults of the
    MIPs that were synced (empty when none was). `user_id` and `token` are the caller's (the token is their login
    token, used only for Mitra's GET); the caller has checked that the chat is theirs, and sync_story checks again.
    Skipped without a call to Mitra: no token or no Mitra host, a chat whose newest message is under
    MIP_STORY_SYNC_QUIET_SECONDS old (a reply just came), a MIP that isn't the caller's or whose company has the
    report switched off, or one synced in the last MIP_STORY_SYNC_THROTTLE_SECONDS (or the throttle's cache
    failing). One MIP failing doesn't stop the others. Never raises.
    """
    if not token or not settings.MITRA_API_BASE_URL:
        return []
    try:
        mips = list(Mip.objects.select_related('chat_session__company_bot')
                    .filter(chat_session__session=session_id, status=MipStatus.COMPLETED,
                            story__provider=MipStoryProvider.MITRA, story__external_session_id__isnull=False)
                    .exclude(story__external_session_id='').order_by('pk'))
        if not mips or _just_written(session_id):
            return []
        profile = Profile.objects.only('id', 'userid').filter(userid=user_id).first()
    except DatabaseError:
        logger.exception('[mip] chat %s: finding the reports to sync failed; none synced', session_id)
        return []
    if profile is None:
        return []
    results = []
    for mip in mips:
        # Owner and switch first, so a MIP that won't be synced never takes the throttle's slot.
        if (not is_session_owner(mip.chat_session, profile) or get_story_provider(mip.chat_session.company_bot) is None
                or not _sync_slot_free(mip.pk)):
            continue
        try:
            results.append(sync_story(mip.pk, profile, token, timeout=MIP_STORY_SYNC_TIMEOUT_SECONDS))
        except Exception:
            logger.exception('[mip] MIP %s: the report sync failed; the history loads without it', mip.pk)
    return results


def _just_written(session_id):
    """True while the chat's newest message is under MIP_STORY_SYNC_QUIET_SECONDS old."""
    newest = (CompanyChat.objects.filter(session=session_id)
              .order_by('-created_at').values_list('created_at', flat=True).first())
    return newest is not None and newest > timezone.now() - timedelta(seconds=MIP_STORY_SYNC_QUIET_SECONDS)


def _sync_slot_free(mip_id):
    """True, once per MIP_STORY_SYNC_THROTTLE_SECONDS for a MIP (an atomic cache add): Mitra may be called now.
    False when it was called within that time, or the cache fails (then Mitra isn't called at all)."""
    try:
        return bool(cache.add(f'{MIP_STORY_SYNC_CACHE_PREFIX}{mip_id}', 1, MIP_STORY_SYNC_THROTTLE_SECONDS))
    except Exception:
        logger.exception('[mip] MIP %s: the report sync throttle (cache) failed; Mitra not called', mip_id)
        return False


def sync_story(mip_id, profile, token, timeout=None):
    """Bring `profile`'s report for MIP `mip_id` up to date with Mitra: a StorySyncResult. `token` is the caller's
    login token; `timeout` (seconds) limits Mitra's GET (default MITRA_TIMEOUT_SECONDS)."""
    try:
        result = _sync(mip_id, profile, token, timeout)
    except DatabaseError:   # a read before the lock; the writes have their own handler
        logger.exception('[mip] MIP %s: reading the report for the sync failed; nothing changed', mip_id)
        return StorySyncResult(MIP_STORY_SYNC_NONE, error=MIP_STORY_SYNC_ERROR_DATABASE)
    _post_status_line(mip_id, profile, result)
    return result


def _sync(mip_id, profile, token, timeout=None):
    mip = Mip.objects.select_related('chat_session', 'chat_session__company_bot').filter(pk=mip_id).first()
    if mip is None or not is_session_owner(mip.chat_session, profile):
        logger.info("[mip] MIP %s: report not synced: no such MIP, or not the caller's", mip_id)
        return StorySyncResult(MIP_STORY_SYNC_NONE, error=MIP_STORY_SYNC_ERROR_MIP_NOT_FOUND)
    story = _story(mip)
    if story is None or not story.external_session_id or story.provider != MipStoryProvider.MITRA:
        return _unchanged(story)

    session = story.external_session_id
    try:
        found = _read_mitra(get_session(token, session, timeout=timeout, mip_id=mip_id), session)
    except MitraError as error:
        code = _error_code(error)
        logger.warning('[mip] MIP %s: report not synced, session %s (%s, Mitra status %s)',
                       mip_id, session, code, error.status_code)
        return _unchanged(story, error=code)

    texts = _translated_texts(mip, story, found)
    try:
        with transaction.atomic():
            result = _apply_locked(mip_id, profile, story, found, texts)
    except DatabaseError:
        logger.exception('[mip] MIP %s: saving the report sync failed; nothing changed', mip_id)
        return _unchanged(story, found, error=MIP_STORY_SYNC_ERROR_DATABASE)
    if result.changed:
        logger.info('[mip] MIP %s: report synced, session %s: %s (Mitra %s, PDF %s)',
                    mip_id, session, result.state, result.mitra_status, result.has_pdf)
    return result._replace(session=session)


# ── Mitra's answer ───────────────────────────────────────────────────────────

def _read_mitra(data, session):
    """A MitraStory from Mitra's GET answer for `session`. Raises MitraBadResponse when it isn't in the agreed shape.
    Messages never hold a URL."""
    if data.get('session') != session:
        raise MitraBadResponse('[mitra] get_session: answer is for another session')
    status = _optional_str(data, 'session_status')
    story = data.get('story')
    if story is None:
        return MitraStory(status, None, None, None, None, None)
    if not isinstance(story, dict):
        raise MitraBadResponse('[mitra] get_session: story is not an object')
    stage = story.get('stage')
    stage = stage.strip().upper() if isinstance(stage, str) else stage
    if stage not in _STAGES:
        raise MitraBadResponse('[mitra] get_session: unknown story stage')
    media = story.get('media')
    if media is None:
        media = []
    if not isinstance(media, list) or not all(isinstance(item, dict) for item in media):
        raise MitraBadResponse('[mitra] get_session: story media is not a list of objects')
    pdf = _optional_str(data, 'story_pdf_url')
    if pdf and (not _is_http_url(pdf) or _is_story_material(media, pdf)):
        logger.warning('[mitra] get_session: story_pdf_url is not a report PDF; the media list is used instead')
        pdf = None
    return MitraStory(
        session_status=status,
        stage=stage,
        text=_optional_str(story, 'content'),
        updated_at=_optional_str(story, 'updated_at'),
        pdf=pdf or _newest_file(media, MITRA_MEDIA_TYPE_PDF),
        docx=_newest_file(media, MITRA_MEDIA_TYPE_DOCX),
    )


def _optional_str(data, key):
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise MitraBadResponse(f'[mitra] get_session: {key} is not a string')
    return value


def _newest_file(media, media_type):
    """The URL of the newest report file of this type in story.media (Mitra orders it by created_at), or None. Story
    material the user added (include_in_story true) is never a report file; an item without an http(s) URL is
    skipped."""
    for item in reversed(media):
        url = item.get('url')
        if item.get('media_type') == media_type and item.get('include_in_story') is False and _is_http_url(url):
            return url
    return None


def _is_story_material(media, url):
    return any(item.get('url') == url and item.get('include_in_story') is True for item in media)


def _is_http_url(value):
    return isinstance(value, str) and value.lower().startswith(MIP_STORY_URL_PREFIXES)


def _error_code(error):
    if isinstance(error, MitraNotConfigured):
        return MIP_STORY_SYNC_ERROR_NOT_CONFIGURED
    if isinstance(error, MitraUnauthorized):
        return MIP_STORY_SYNC_ERROR_UNAUTHORIZED
    if isinstance(error, MitraNotFound):
        return MIP_STORY_SYNC_ERROR_NOT_FOUND
    if isinstance(error, MitraClientError) and error.status_code == 403:
        return MIP_STORY_SYNC_ERROR_FORBIDDEN
    if isinstance(error, MitraBadResponse):
        return MIP_STORY_SYNC_ERROR_BAD_RESPONSE
    return MIP_STORY_SYNC_ERROR_UNAVAILABLE


# ── What changes ─────────────────────────────────────────────────────────────

def _action(story, found):
    """_GENERATE, _UPDATE or None (nothing to write) for this story and Mitra's answer."""
    if found.stage != MITRA_STORY_STAGE_COMPLETED:
        return None   # not final yet; a generated report keeps its last files
    if story.status != MipStoryStatus.GENERATED:
        return _GENERATE
    stored = story.files if isinstance(story.files, dict) else {}
    stamp = _compare_stamps(found.updated_at, stored.get(MIP_STORY_FILE_SOURCE_UPDATED_AT))
    if stamp == 'older':
        return None   # an older answer than the one saved
    if stamp == 'newer' or _links(_new_files(story, found)) != _links(stored):
        return _UPDATE
    return None


def _compare_stamps(new, old):
    """'newer', 'older' or 'same' for Mitra's stamp against the saved one; when they can't both be read as times,
    'newer' if they differ. An answer without a stamp is never newer."""
    if new == old or new is None:
        return 'same'
    new_time, old_time = _parse_time(new), _parse_time(old)
    if new_time is not None and old_time is not None:
        try:
            if new_time > old_time:
                return 'newer'
            return 'older' if new_time < old_time else 'same'
        except TypeError:   # one has a time zone, the other not
            pass
    return 'newer'


def _parse_time(value):
    try:
        return parse_datetime(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _is_edit(story, found):
    """Whether Mitra's answer is a later version of a report that is already saved. A report saved without a stamp
    can't tell, so only new links count for it."""
    stored = story.files if isinstance(story.files, dict) else {}
    saved = stored.get(MIP_STORY_FILE_SOURCE_UPDATED_AT)
    return story.status == MipStoryStatus.GENERATED and saved is not None \
        and _compare_stamps(found.updated_at, saved) == 'newer'


def _new_files(story, found):
    """MipStory.files after this answer: a file Mitra didn't send keeps its last URL."""
    stored = story.files if isinstance(story.files, dict) else {}
    return {
        MIP_FILE_PDF: found.pdf or stored.get(MIP_FILE_PDF) or None,
        MIP_FILE_DOCX: found.docx or stored.get(MIP_FILE_DOCX) or None,
        MIP_STORY_FILE_SOURCE_UPDATED_AT: found.updated_at,
    }


def _links(files):
    return files.get(MIP_FILE_PDF) or None, files.get(MIP_FILE_DOCX) or None


def _translated_texts(mip, story, found):
    """{English text: translation} for the chat message the sync will likely post, and for a new card's download file
    name, worked out before the lock (a translation is a network call). Under the lock, a text missing here is saved
    in English."""
    files = _new_files(story, found)
    if _action(story, found) is None or not files[MIP_FILE_PDF]:
        return {}
    if not _card_query(mip).exists():
        texts = (MIP_MSG_STORY_READY.format(title=mip.title), _english_file_name(mip))
        return {text: _translate(mip, text) for text in texts}
    elif _is_edit(story, found) or _links(files) != _links(story.files if isinstance(story.files, dict) else {}):
        message = MIP_MSG_STORY_UPDATED.format(title=mip.title)
    else:
        return {}   # neither an edit nor new links: nothing is posted
    return {message: _translate(mip, message)}


def _translate(mip, message):
    """`message` in the report's language, or None (English, or the translation failed: it is saved in English)."""
    try:
        translated, _ = translate_bot_message(message, story_language(mip), mip.chat_session.company_bot)
    except Exception:
        logger.exception('[mip] MIP %s: translating the report message failed; it is saved in English', mip.pk)
        return None
    return translated


# ── Under the lock ───────────────────────────────────────────────────────────

def _apply_locked(mip_id, profile, before, found, texts):
    """Apply Mitra's answer to the locked rows; runs in the transaction."""
    try:
        mip = locked_mip(mip_id)
    except Mip.DoesNotExist:   # deleted while Mitra was read
        return StorySyncResult(MIP_STORY_SYNC_NONE, found.session_status, error=MIP_STORY_SYNC_ERROR_MIP_NOT_FOUND)
    story = _story(mip)
    if not is_session_owner(mip.chat_session, profile) or mip.status != MipStatus.COMPLETED or story is None \
            or (story.provider, story.external_session_id) != (before.provider, before.external_session_id):
        logger.info('[mip] MIP %s: changed while Mitra was read (MIP %s, story %s); report sync not applied',
                    mip_id, mip.status, story.status if story else None)
        return _unchanged(story, found)
    action = _action(story, found)
    if action is None:
        return _unchanged(story, found)

    edited = _is_edit(story, found)   # before the saved stamp and status are replaced
    files = _new_files(story, found)
    story.files = files
    if found.text is not None or action == _GENERATE:
        story.story_text = found.text
    if action == _GENERATE:
        story.status = MipStoryStatus.GENERATED
        story.generated_at = story.generated_at or timezone.now()
        story._change_reason = MIP_HISTORY_REASON_STORY_GENERATED
    else:
        story._change_reason = MIP_HISTORY_REASON_STORY_UPDATED
    story.save(update_fields=_STORY_FIELDS)
    if action == _GENERATE and check_in_engine.update_next_check_in(mip):
        mip._change_reason = MIP_HISTORY_REASON_STORY_GENERATED
        mip.save(update_fields=SCHEDULE_FIELDS)

    if files[MIP_FILE_PDF]:
        _post_card(mip, files, texts, edited)
    state = MIP_STORY_SYNC_GENERATED if action == _GENERATE else MIP_STORY_SYNC_UPDATED
    return StorySyncResult(state, found.session_status, bool(files[MIP_FILE_PDF]), changed=True)


def _post_card(mip, files, texts, edited):
    """Post the report card, or change its downloads in place, and add the "report updated" line after an edit or when
    the links change."""
    card = _card_query(mip).select_for_update().order_by('created_at', 'pk').first()
    if card is None:
        extra = {
            DOWNLOAD_KEY: _download(files, texts.get(_english_file_name(mip)) or _english_file_name(mip)),
            MIP_IDS_KEY: [mip.pk],
            MIP_REPORT_KEY: {MIP_REPORT_MIP_ID_KEY: mip.pk},
            **mip_indicator_extra(mip.chat_session.session, MIP_TAG_STORY_GENERATED),
        }
        _save_message(mip, MIP_MSG_STORY_READY.format(title=mip.title), extra, texts)
        return
    other_params = dict(card.other_params or {})
    extra = dict(other_params.get(EXTRA_CONTENT_KEY) or {})
    old_download = extra.get(DOWNLOAD_KEY) if isinstance(extra.get(DOWNLOAD_KEY), dict) else {}
    download = _download(files, old_download.get(DOWNLOAD_FILE_NAME_KEY)
                         or _english_file_name(mip))
    if download != old_download:
        extra[DOWNLOAD_KEY] = download
        other_params[EXTRA_CONTENT_KEY] = extra
        card.other_params = other_params
        card.save(update_fields=['other_params', 'updated_at'])
    if edited or _download_links(download) != _download_links(old_download):
        update = {MIP_IDS_KEY: [mip.pk], DOWNLOAD_KEY: dict(download),
                  MIP_REPORT_UPDATE_KEY: {MIP_REPORT_MIP_ID_KEY: mip.pk}}
        _save_message(mip, MIP_MSG_STORY_UPDATED.format(title=mip.title), update, texts)


def _download_links(download):
    return download.get('pdf_url'), download.get('docx_url')


def report_download(mip, files):
    """The `download` block for a finished report's files (they hold a PDF), named as on its card."""
    card = _card_query(mip).order_by('created_at', 'pk').first()
    extra = (card.other_params or {}).get(EXTRA_CONTENT_KEY) if card else None
    old = (extra or {}).get(DOWNLOAD_KEY)
    name = old.get(DOWNLOAD_FILE_NAME_KEY) if isinstance(old, dict) else None
    return _download(files, name or _translate(mip, _english_file_name(mip)) or _english_file_name(mip))


def _english_file_name(mip):
    return MIP_STORY_REPORT_FILE_NAME.format(title=mip.title)


def _download(files, file_name):
    download = {'pdf_url': files[MIP_FILE_PDF]}
    if files.get(MIP_FILE_DOCX):
        download['docx_url'] = files[MIP_FILE_DOCX]
    download[DOWNLOAD_FILE_NAME_KEY] = file_name
    return download


def _save_message(mip, message, extra_content, texts):
    """Save a bot message in the MIP's chat. A database error is raised, so the whole sync is rolled back."""
    save_in_company_db(
        session_id=mip.chat_session.session,
        profile_id=mip.profile_id,
        initiated_by=INITIATED_BY_AI,
        message=message,
        chunks=None,
        status=ChatStatus.IN_PROGRESS,
        translated_message=texts.get(message),
        stage=None,
        other_params={EXTRA_CONTENT_KEY: extra_content},
    )


def _card_query(mip):
    return CompanyChat.objects.filter(session=mip.chat_session.session, **{_CARD_FILTER: mip.pk})


# ── Status lines before the card ─────────────────────────────────────────────

def _status_line(result):
    """The status line this sync result calls for (a MIP_REPORT_LINE_*), or None."""
    if result.error:
        return None
    if result.state == MIP_STORY_SYNC_IN_PROGRESS and result.mitra_status in MITRA_SESSION_STATUSES_ANSWERED:
        return MIP_REPORT_LINE_ANSWERS_SAVED
    if result.state == MIP_STORY_SYNC_PREPARING or (result.state == MIP_STORY_SYNC_GENERATED and not result.has_pdf):
        return MIP_REPORT_LINE_BEING_PREPARED
    return None


def _post_status_line(mip_id, profile, result):
    """
    Post the status line `result` calls for, once per change of state: when the newest line of this MIP isn't the
    same. Same order as the card: decide and translate before the lock, decide again on the locked rows. The
    MipStory isn't written. A database error is logged and nothing is posted (the next sync tries again).
    """
    line = _status_line(result)
    if line is None:
        return
    try:
        mip = Mip.objects.select_related('chat_session', 'chat_session__company_bot').filter(pk=mip_id).first()
        if mip is None or not _line_due(mip, _story(mip), profile, result, line):
            return
        message = _STATUS_LINE_TEXTS[line].format(title=mip.title)
        texts = {message: _translate(mip, message)}
        with transaction.atomic():
            try:
                mip = locked_mip(mip_id)
            except Mip.DoesNotExist:
                return
            if not _line_due(mip, _story(mip), profile, result, line):
                return
            extra = {MIP_IDS_KEY: [mip.pk], MIP_REPORT_STATUS_KEY: {MIP_REPORT_MIP_ID_KEY: mip.pk,
                                                                     MIP_REPORT_STATUS_LINE_KEY: line}}
            _save_message(mip, message, extra, texts)
        logger.info('[mip] MIP %s: report status line %s posted', mip_id, line)
    except DatabaseError:
        logger.exception('[mip] MIP %s: posting the report status line failed; nothing posted', mip_id)


def _line_due(mip, story, profile, result, line):
    """True when `line` should be posted for these rows: the caller's completed MIP, its story still as the sync
    left it (the session Mitra was read for; IN_PROGRESS, or GENERATED without a PDF), and the MIP's newest line a
    different one."""
    if not is_session_owner(mip.chat_session, profile) or mip.status != MipStatus.COMPLETED or story is None \
            or story.provider != MipStoryProvider.MITRA or not story.external_session_id:
        return False
    generated = result.state == MIP_STORY_SYNC_GENERATED
    if story.status != (MipStoryStatus.GENERATED if generated else MipStoryStatus.IN_PROGRESS):
        return False
    if story.external_session_id != result.session:
        return False   # another session since Mitra was read
    if generated and _links(story.files if isinstance(story.files, dict) else {})[0]:
        return False   # the PDF came meanwhile: the card says it
    return _last_status_line(mip) != line


def _last_status_line(mip):
    """The line the MIP's newest status message said, or None."""
    other_params = (CompanyChat.objects.filter(session=mip.chat_session.session, **{_STATUS_FILTER: mip.pk})
                    .order_by('-created_at', '-pk').values_list('other_params', flat=True).first())
    status = ((other_params or {}).get(EXTRA_CONTENT_KEY) or {}).get(MIP_REPORT_STATUS_KEY)
    return status.get(MIP_REPORT_STATUS_LINE_KEY) if isinstance(status, dict) else None


# ── Results ──────────────────────────────────────────────────────────────────

def _unchanged(story, found=None, *, error=None):
    """The result when nothing was written: the state the saved story is in (PREPARING while Mitra's chat is
    completed and the story isn't final yet)."""
    status = story.status if story is not None else None
    files = story.files if story is not None and isinstance(story.files, dict) else {}
    if status == MipStoryStatus.GENERATED:
        state = MIP_STORY_SYNC_GENERATED
    elif status == MipStoryStatus.DECLINED:
        state = MIP_STORY_SYNC_DECLINED
    elif status == MipStoryStatus.IN_PROGRESS:
        state = MIP_STORY_SYNC_PREPARING if found is not None \
            and found.session_status == MITRA_SESSION_STATUS_COMPLETED else MIP_STORY_SYNC_IN_PROGRESS
    else:
        state = MIP_STORY_SYNC_NONE
    return StorySyncResult(state, found.session_status if found is not None else None,
                           bool(files.get(MIP_FILE_PDF)), error=error)


def _story(mip):
    """The MIP's story, or None. Read through the relation so that the check-in engine sees the change."""
    try:
        return mip.story
    except ObjectDoesNotExist:
        return None
