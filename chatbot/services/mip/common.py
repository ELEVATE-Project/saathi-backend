"""
Small helpers shared by the MIP services in this package: reading and writing out dates, the day a MIP was
made, and locking a MIP row. The rules of each MIP operation stay in that operation's own module
(start_date.py, completion.py, creation.py).
"""
import logging
from datetime import date, datetime

from django.utils import timezone

from chatbot.constants.constants import LOGGER_NAME, MIP_OTHER_PARAMS_KEY, MIP_STORY_PROVIDER_KEY
from chatbot.models import Mip
from chatbot.models.enums import MipStoryProvider

logger = logging.getLogger(LOGGER_NAME)

# The Mip fields update_next_check_in sets, for a save that only reschedules the next question.
SCHEDULE_FIELDS = ['check_in_count', 'next_check_in_rule', 'next_check_in_on', 'updated_at']


def parse_iso_date(value):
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


def format_day(value):
    """A date written out in full, e.g. '9 December 2026'."""
    return f'{value.day} {value:%B %Y}'


def created_day(mip):
    """The day the MIP was made, in the server's time zone (no start or completion date can be earlier)."""
    return timezone.localtime(mip.created_at).date()


def locked_mip(mip_id):
    """The MIP with its row locked until the transaction ends (call inside transaction.atomic)."""
    # mip.details is not joined here: it loads after the lock, in its own query. A joined row is read as it
    # was when this query started, so a change committed while it waited for the lock would be missed.
    return (Mip.objects.select_for_update(of=('self',))
            .select_related('chat_session', 'next_check_in_rule')
            .get(pk=mip_id))


def get_story_provider(company_bot):
    """
    The report switch of a company: CompanyBot.other_params.mip.story_provider as a MipStoryProvider value
    ("MITRA", any case, spaces ignored), or None when the report is off for the company. Empty or missing
    means off; a value that is not a provider also means off, with a warning. Reads the config only: it
    does not check the Mitra env. Never raises.
    """
    params = getattr(company_bot, 'other_params', None)
    mip_config = params.get(MIP_OTHER_PARAMS_KEY) if isinstance(params, dict) else None
    value = mip_config.get(MIP_STORY_PROVIDER_KEY) if isinstance(mip_config, dict) else None
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    provider = value.strip().upper() if isinstance(value, str) else None
    if provider not in MipStoryProvider.values:
        logger.warning('[mip] other_params.mip.story_provider is not a known provider; the report is off')
        return None
    return MipStoryProvider(provider)
