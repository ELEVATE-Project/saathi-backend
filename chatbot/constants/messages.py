"""
Messages for the chatbot app: text sent to users or returned in API responses.

New code defines such text here and imports it from this module. Other constant
values (keys, event names, codes) live in chatbot/constants/constants.py; log
messages stay inline where they are logged.

Like constants.py, this module imports nothing from chatbot or Django.
"""

# ── chat session ownership ───────────────────────────────────────────────────
# WebSocket system message (event WS_EVENT_SESSION_FORBIDDEN) when a session ID belongs to another user's chat.
WS_MSG_SESSION_FORBIDDEN = 'This chat is not available. Please start a new chat.'
# Sent instead of a bot reply if a chat request reaches the orchestrator for a chat the profile doesn't own.
CHAT_MSG_SESSION_FORBIDDEN = 'This chat is not available.'
# WebSocket system message (event WS_EVENT_BOT_NOT_AVAILABLE) when bot_route is not the main bot of an active flow.
WS_MSG_BOT_NOT_AVAILABLE = 'This chat is not available. Please reload the page and try again.'

# ── MIP download (chatbot/services/response_handlers/common_handler.py) ─────
# Download message of a MIP download when no file could be rendered (e.g. Gotenberg down and the DOCX upload failed).
# The MIP (or the edit of it) is saved anyway; a later download renders the files and saves them on it. When at
# least one file is rendered, the message is MIP_READY_MESSAGE or MSG_MIP_PLAN_UPDATED and a missing file is not
# mentioned.
MSG_MIP_DOWNLOAD_UNAVAILABLE = 'Download is not available right now. Please try again later.'
# Download message of a later download that changed the chat's saved MIP (creation.update_mip_from_download).
# The first download of a plan, and the unchanged plan downloaded again, get MIP_READY_MESSAGE (constants.py).
MSG_MIP_PLAN_UPDATED = 'Your plan is updated and ready to download.'

# ── MIP admin: file links (chatbot/admin/mip_admin.py _file_links) ──────────
# Shown for a MipDetails.files / MipStory.files entry whose file was not rendered (yet).
ADMIN_MSG_MIP_FILE_NOT_GENERATED = 'not generated'

# ── MIP admin: check-in rule form (chatbot/admin/mip_admin.py) ──────────────
ADMIN_MSG_MIP_RULE_SYNC_NOTE = (
    'Rules whose code is in chatbot/scripts/bot_setup/mip_check_in_rules.py are rewritten by the next '
    'sync_saathi_bot.py --apply, so change those there. A rule with any other code is kept as it is. '
    'The check-in engine schedules every active rule; a change applies from each MIP\'s next question or event.'
)

# ── MIP start date: replies the bot relays when a start date is refused (chatbot/services/mip/start_date.py) ──
MIP_MSG_START_DATE_COMPLETED = 'This MIP is already completed, so its start date can no longer be changed.'
MIP_MSG_START_DATE_INVALID = ("That doesn't look like a date I can use. Please share the start date, "
                              'for example 12 November 2026.')
MIP_MSG_START_DATE_BEFORE_CREATION = ("The start date can't be before {created_on}, the day this MIP was made. "
                                      'Please share a date on or after it.')
# ── MIP start date: the acknowledgement the bot relays once a start date is saved (chatbot/services/mip/tools.py) ──
# {title} is Mip.title, {start_date} the date written out ("9 December 2026").
MIP_MSG_START_DATE_SET = "Got it! Your {title} MIP starts {start_date}. I'll check in with you from here."
MIP_MSG_START_DATE_SET_PAST = "Got it! Your {title} MIP started {start_date}. I'll check in with you from here."
MIP_MSG_START_DATE_UNKNOWN = ("Got it! Your {title} MIP started {start_date}, the day it was made. "
                              "I'll check in with you from here.")
MIP_MSG_START_DATE_CHANGED = ("Got it! The start date of your {title} MIP is now {start_date}. "
                              "I'll check in with you from here.")
MIP_MSG_START_DATE_DEFAULTED = ("I couldn't get a start date I can use, so your {title} MIP starts {start_date}, "
                                "the day it was made. You can change it until the MIP is completed. "
                                "I'll check in with you from here.")
# ── MIP bot tools: results the bot gets when a tool can't run (chatbot/services/mip/tools.py) ──
MIP_MSG_TOOL_NOT_ALLOWED = "This chat can't change that MIP."
MIP_MSG_TOOL_NO_MIP = 'This chat has no MIP yet.'
MIP_MSG_TOOL_FAILED = "The change couldn't be saved. Tell the user something went wrong and to try again later."
ADMIN_MSG_MIP_RULE_BROKEN_PLACEHOLDER = 'The message has a broken placeholder: {error}.'
ADMIN_MSG_MIP_RULE_UNKNOWN_PLACEHOLDER = 'Placeholders {unknown} are not allowed. Use only {allowed}.'
ADMIN_MSG_MIP_RULE_CHIPS = 'Quick-reply chips must be a list of non-empty strings, e.g. ["Yes", "Not yet"].'
ADMIN_MSG_MIP_RULE_DAY_OFFSETS = 'Day offsets must be a list of whole numbers of 0 or more, e.g. [1, 2, 9].'
