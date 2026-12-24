"""
Saathi's client for Mitra, which writes the celebratory report for a MIP.

Every Mitra call goes through this module:
- create_session(token, context, language, return_url, mip_id=None): POST the create-session API, returns Mitra's session id.
  Every call makes a new session, and a POST retried after a timeout can make a second one, so this
  module never retries; the caller decides.
- get_session(token, session, timeout=None, mip_id=None): GET the session API for the session's progress, returns Mitra's JSON as is
  (the caller maps it). `timeout` (seconds) replaces MITRA_TIMEOUT_SECONDS for this call, e.g. a shorter one on chat open.
- build_redirect_url(token, session, language, refresh_token=None): the Mitra login URL (/sso-mitra) that opens that session
  for the user.
- require_configured(token): raises MitraNotConfigured unless all three calls above could be made.

`token` is the user's own login token: it goes to Mitra as the x-auth-token header and, in the redirect URL, as the
accToken query parameter next to the refresh token (refToken). Neither is ever logged, and neither is the redirect URL
that carries them. Hosts, paths, flow route and timeout come from the MITRA_* settings.

Each call that reaches Mitra writes one log line: `[mitra] <operation> mip=<id> session=<id> status=<code> ms=<n> ok`
(INFO) or `... failed <MitraError class> (<Mitra's message>)` (WARNING). `mip_id` is only for that line. Failures are
counted in the cache; the MITRA_FAILURE_ALERT_COUNT-th within MITRA_FAILURE_ALERT_WINDOW_SECONDS writes one
`[mitra] ALERT` line at ERROR (error.log, Sentry). 403 and 404 are about one user's session and are not counted.

Every failure raises a MitraError subclass; .status_code is Mitra's HTTP status, or None without a response.
"""
import logging
import re
import time
from urllib.parse import quote, quote_plus, urlencode

import requests
from django.conf import settings
from django.core.cache import cache

from chatbot.constants.constants import (
    LOGGER_NAME, MITRA_FAILURE_ALERT_COUNT, MITRA_FAILURE_ALERT_WINDOW_SECONDS, MITRA_FAILURE_CACHE_KEY,
    MITRA_FAILURE_UNCOUNTED_STATUSES,
)

logger = logging.getLogger(LOGGER_NAME)

# Names fixed by Mitra's contract; a change here changes how the token and session are handed over.
TOKEN_HEADER = 'x-auth-token'
FLOW_PARAM = 'flow'
ACCESS_TOKEN_PARAM = 'accToken'
REFRESH_TOKEN_PARAM = 'refToken'
LANGUAGE_PARAM = 'preferred_language'
SESSION_PARAM = 'sessionId'
DEFAULT_LANGUAGE = 'en'

_MAX_DETAIL_LENGTH = 200
# Anything shaped like a JWT in Mitra's error text is masked, even when it isn't this request's token.
_JWT_LIKE = re.compile(r'eyJ[\w%+/=-]*\.[\w%+/=.-]*')


class MitraError(Exception):
    """Any failure talking to Mitra."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class MitraNotConfigured(MitraError):
    """A MITRA_* setting is empty, or there is no user token: no call was made."""


class MitraClientError(MitraError):
    """Mitra answered with a 4xx that has no class of its own (400 bad body, 403/409 not the user's session,
    ...); .status_code tells which."""


class MitraUnauthorized(MitraClientError):
    """401: the token is missing, invalid or expired."""


class MitraNotFound(MitraClientError):
    """404: unknown session, or the flow route is missing or inactive."""


class MitraServerError(MitraError):
    """Mitra answered with a 5xx."""


class MitraTimeout(MitraError):
    """The request was sent but no answer came within MITRA_TIMEOUT_SECONDS. A POST may still have created a
    session."""


class MitraConnectionError(MitraError):
    """The request never reached Mitra: DNS, refused connection, connect timeout, TLS and the like."""


class MitraBadResponse(MitraError):
    """Mitra answered, but not as agreed: another 2xx, a 3xx, invalid JSON or a missing field."""


_ERRORS_BY_STATUS = {
    401: MitraUnauthorized,
    404: MitraNotFound,
}


def create_session(token, context, language, return_url, mip_id=None):
    """Create a Mitra chat session and return its id. `mip_id` is only for the log line."""
    _require(token, 'MITRA_API_BASE_URL', 'MITRA_FLOW_ROUTE', 'MITRA_REFERENCE_FROM')
    body = {
        'flow_route': settings.MITRA_FLOW_ROUTE,
        'context': context,
        'return_url': return_url,
        'reference_from': settings.MITRA_REFERENCE_FROM,
        'language': language or DEFAULT_LANGUAGE,
    }
    url = _url(settings.MITRA_API_BASE_URL, settings.MITRA_CREATE_SESSION_API_PATH)
    data, elapsed_ms = _call('POST', url, token, 201, 'create_session', mip_id, json=body)
    session = data.get('session')
    if not isinstance(session, str) or not session.strip():  # a blank id would be stored and reused
        _failed('create_session', mip_id, None, 201, elapsed_ms, MitraBadResponse, ' (no session id)')
        raise MitraBadResponse('[mitra] create_session: response has no session id', 201)
    _succeeded('create_session', mip_id, session, 201, elapsed_ms)
    return session


def get_session(token, session, timeout=None, mip_id=None):
    """Mitra's progress for one session (session_status, story, ...), as Mitra sends it. `timeout` in seconds,
    default MITRA_TIMEOUT_SECONDS. `mip_id` is only for the log line."""
    _require(token, 'MITRA_API_BASE_URL')
    if not session:
        raise ValueError('session is required')
    url = _url(settings.MITRA_API_BASE_URL, settings.MITRA_SESSION_API_PATH, quote(str(session), safe=''))
    data, elapsed_ms = _call('GET', url, token, 200, 'get_session', mip_id, session, timeout=timeout)
    _succeeded('get_session', mip_id, session, 200, elapsed_ms)
    return data


def build_redirect_url(token, session, language, refresh_token=None):
    """The Mitra login URL for this session. It holds the user's tokens: never log or store it. A missing
    refresh token leaves refToken empty (Mitra sends the user back if it can't log them in without it)."""
    _require(token, 'MITRA_FE_BASE_URL', 'MITRA_FLOW_ROUTE')
    if not session:
        raise ValueError('session is required')
    query = urlencode({
        FLOW_PARAM: settings.MITRA_FLOW_ROUTE, ACCESS_TOKEN_PARAM: token, REFRESH_TOKEN_PARAM: refresh_token or '',
        LANGUAGE_PARAM: language or DEFAULT_LANGUAGE, SESSION_PARAM: session,
    })
    return f'{settings.MITRA_FE_BASE_URL.rstrip("/")}/{settings.MITRA_FE_LOGIN_PATH.strip("/")}?{query}'


def require_configured(token):
    """Raise MitraNotConfigured unless the token and every setting the calls above need are present."""
    _require(token, 'MITRA_API_BASE_URL', 'MITRA_FE_BASE_URL', 'MITRA_FLOW_ROUTE', 'MITRA_REFERENCE_FROM')


def _url(base, path, session=None):
    """base + path (+ session), each joined by one '/', ending in '/' as Mitra's API paths do."""
    parts = [base.rstrip('/'), path.strip('/')] + ([session] if session else [])
    return '/'.join(part for part in parts if part) + '/'


def _require(token, *setting_names):
    missing = [name for name in setting_names if not getattr(settings, name, '')]
    if missing:
        raise MitraNotConfigured(f'Mitra is not configured: {", ".join(missing)} empty')
    if not token:
        raise MitraNotConfigured('No user token for Mitra')


def _call(method, url, token, expected_status, operation, mip_id=None, session=None, json=None, timeout=None):
    """One request to Mitra: (the parsed JSON object, elapsed ms), or a MitraError. A failure is logged and counted
    here; the caller logs the success (create_session only knows the session id once it has read the answer).
    `timeout` in seconds (for the connect and for the answer each); None or 0 means MITRA_TIMEOUT_SECONDS.
    Redirects are not followed, since requests would carry the x-auth-token header to whatever host a
    redirect names."""
    label = f'[mitra] {operation}' + (f' {_one_line(session)}' if session else '')
    started = time.monotonic()
    try:
        response = requests.request(
            method, url, json=json, timeout=timeout or settings.MITRA_TIMEOUT_SECONDS, allow_redirects=False,
            headers={TOKEN_HEADER: token, 'Accept': 'application/json'},
        )
    except requests.ConnectTimeout:  # nothing was sent, unlike a read timeout
        _failed(operation, mip_id, session, None, _elapsed_ms(started), MitraConnectionError, ' (ConnectTimeout)')
        raise MitraConnectionError(f'{label}: no response (ConnectTimeout)') from None
    except requests.Timeout:
        _failed(operation, mip_id, session, None, _elapsed_ms(started), MitraTimeout)
        raise MitraTimeout(f'{label}: timed out') from None
    except requests.RequestException as e:
        # The exception's own text is left out: it carries the request, headers included.
        _failed(operation, mip_id, session, None, _elapsed_ms(started), MitraConnectionError, f' ({type(e).__name__})')
        raise MitraConnectionError(f'{label}: no response ({type(e).__name__})') from None

    status = response.status_code
    elapsed_ms = _elapsed_ms(started)
    if status != expected_status:
        detail = _error_detail(response, token)
        if 400 <= status < 500:
            error_class = _ERRORS_BY_STATUS.get(status, MitraClientError)
        elif status >= 500:
            error_class = MitraServerError
        else:
            error_class = MitraBadResponse
        _failed(operation, mip_id, session, status, elapsed_ms, error_class, detail)
        raise error_class(f'{label}: HTTP {status}{detail}', status)
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        _failed(operation, mip_id, session, status, elapsed_ms, MitraBadResponse, ' (body is not a JSON object)')
        raise MitraBadResponse(f'{label}: body is not a JSON object', status)
    return data, elapsed_ms


def _elapsed_ms(started):
    return int((time.monotonic() - started) * 1000)


def _one_line(value):
    """`value` as text that can't start a second log line (a session id comes from Mitra); '-' when empty."""
    if value is None or value == '':
        return '-'
    return str(value).replace('\r', '\\r').replace('\n', '\\n')


def _line(operation, mip_id, session, status, elapsed_ms):
    return '[mitra] %s mip=%s session=%s status=%s ms=%d' % (
        operation, _one_line(mip_id), _one_line(session), _one_line(status), elapsed_ms)


def _succeeded(operation, mip_id, session, status, elapsed_ms):
    logger.info('%s ok', _line(operation, mip_id, session, status, elapsed_ms))


def _failed(operation, mip_id, session, status, elapsed_ms, error_class, detail=''):
    """Log one failed call (WARNING) and count it towards the alert. `detail` is ' (text)' or ''."""
    logger.warning('%s failed %s%s', _line(operation, mip_id, session, status, elapsed_ms), error_class.__name__, detail)
    if status not in MITRA_FAILURE_UNCOUNTED_STATUSES:
        _count_failure(operation, status, error_class)


def _count_failure(operation, status, error_class):
    """Count a failed call in a fixed window that starts with its first failure; the call that reaches
    MITRA_FAILURE_ALERT_COUNT writes the one ERROR line for the window. The alert is best effort: a cache failure
    is logged and never changes what the caller sees."""
    count = None
    try:
        for _ in range(2):   # the window can end between the add and the incr: then start the next one
            cache.add(MITRA_FAILURE_CACHE_KEY, 0, MITRA_FAILURE_ALERT_WINDOW_SECONDS)   # only if absent
            try:
                count = cache.incr(MITRA_FAILURE_CACHE_KEY)
                break
            except ValueError:
                continue
    except Exception:
        logger.exception('[mitra] the failure counter (cache) failed; failed calls are still logged')
        return
    if count == MITRA_FAILURE_ALERT_COUNT:
        logger.error('[mitra] ALERT %d failed Mitra calls within %d min (last: %s status=%s %s)',
                     count, MITRA_FAILURE_ALERT_WINDOW_SECONDS // 60, operation, _one_line(status), error_class.__name__)


def _error_detail(response, token):
    """' (status: message)' from Mitra's error body, cut short and with the token masked (as sent, URL-encoded,
    or anything JWT-shaped); '' if none."""
    try:
        body = response.json()
    except ValueError:
        return ''
    if not isinstance(body, dict):
        return ''
    text = ': '.join(str(body[key]) for key in ('status', 'message') if body.get(key) is not None)
    if not text:
        return ''
    for form in {token, quote(token, safe=''), quote_plus(token)}:
        text = text.replace(form, '***')
    text = _JWT_LIKE.sub('***', text)[:_MAX_DETAIL_LENGTH]
    return f' ({_one_line(text)})'
