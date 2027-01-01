"""
Constants for the chatbot app.

New code defines its constants here and imports them from this module; it
does not hardcode them or define them again elsewhere. Values that already
have a home are used from there instead of being copied here: model choices
in chatbot/models/enums.py (MipStatus, ChatStatus, VoiceType, ...) and
provider slugs in chatbot/constants/provider_slugs.py. The scripts under
chatbot/scripts/ keep their own constants.

This module imports nothing from chatbot or Django, so any module (models
and shikshalokam_mohini/settings.py included) can import it without a
circular import.
"""
import re

# ── logging ──────────────────────────────────────────────────────────────────
LOGGER_NAME = 'django'

# ── chat session ownership ───────────────────────────────────────────────────
# A chat (ChatSession) may only be used by the profile that owns it; see
# chatbot/services/session_ownership.py. The WebSocket answers a foreign session ID
# with this system event (message text: chatbot/constants/messages.py) and closes the socket.
WS_EVENT_SESSION_FORBIDDEN = 'session_forbidden'
# A client may only open the main bot of an active flow (chatbot/services/chat_bot_access.py).
# The WebSocket answers any other bot_route with this system event and closes the socket.
WS_EVENT_BOT_NOT_AVAILABLE = 'bot_not_available'
# ChatSession fields that decide whose chat it is; set at creation, never changed by a REST update.
CHAT_SESSION_OWNER_FIELDS = ('session', 'profile', 'user_id', 'company_bot')

# ── chat messages ────────────────────────────────────────────────────────────
INITIATED_BY_AI = 'AI'               # save_in_company_db(initiated_by=...) for a bot message
BOT_SENDER_PROFILE_ID = 1            # CompanyChat.sender of every bot message (save_in_company_db)
FINISH_REASON_STOP = 'stop'          # finish_reason of a complete bot message
DEFAULT_LANGUAGE_CODE = 'en'         # chat language when none is known

# ── Chat title (celery_tasks/title_tasks.py) ─────────────────────────────────
# The title bot writes 3–8 words. A much longer value is the model's raw reply copied into the
# title, so it is not saved. Room left for Indic scripts, where vowel signs count as characters.
SESSION_TITLE_MAX_CHARS = 150
# Surrounding quote marks removed from a title ('""' becomes empty, '"Foo"' becomes Foo).
SESSION_TITLE_QUOTE_CHARS = '"\'“”‘’'
# A title with any of these is JSON or tool-call markup, not a title.
SESSION_TITLE_REJECT_MARKERS = ('{', '}', '<', '>', 'generate_title')

# ── LLM chat message roles ───────────────────────────────────────────────────
LLM_ROLE_ASSISTANT = 'assistant'     # role of a bot turn in the messages sent to the LLM gateway
LLM_ROLE_USER = 'user'               # role of a user turn
LLM_ROLE_SYSTEM = 'system'           # role of the system prompt

# Keys of a bot message's extra_content (read by saathi-frontend).
EXTRA_CONTENT_KEY = 'extra_content'  # CompanyChat.other_params key that holds the extra_content
QUICK_REPLY_CHIPS_KEY = 'quick_reply_chips'
MIP_IDS_KEY = 'mip_ids'
DOWNLOAD_KEY = 'download'            # the files of a download message: {pdf_url, docx_url, file_name}
DOWNLOAD_FILE_NAME_KEY = 'file_name'  # name the browser saves the files as (without .pdf / .docx)
MIP_INDICATOR_KEY = 'mip_indicator'  # the chat's MIP tag in the sidebar: {session, tag}
MIP_INDICATOR_SESSION_KEY = 'session'
MIP_INDICATOR_TAG_KEY = 'tag'  # one of the MIP_TAG_* values below, or None (no tag)
# extra_content key of the one-time MIP help note (chatbot/services/mip/help_note.py): the MIP's id.
MIP_HELP_NOTE_KEY = 'mip_help_note'

# The chat's MIP tag in the sidebar (GET /api/chatsession/ mip_tag, and mip_indicator.tag).
# Which MIP state shows which tag: services/mip/indicator.py mip_tag().
MIP_TAG_GENERATED = 'GENERATED'
MIP_TAG_IN_PROGRESS = 'IN_PROGRESS'
MIP_TAG_COMPLETED = 'COMPLETED'
MIP_TAG_STORY_GENERATED = 'STORY_GENERATED'
# Queryset annotations behind mip_tag: the chat's latest MIP, its status and its story's status.
MIP_LATEST_ID_ANNOTATION = 'latest_mip_id'
MIP_LATEST_STATUS_ANNOTATION = 'latest_mip_status'
MIP_LATEST_STORY_STATUS_ANNOTATION = 'latest_mip_story_status'

# ── Model override (llm_gateway.get_effective_provider_model) ────────────────
# CompanyBot.other_params key: a model name that overrides gateway_model.
# It belongs to the bot's current provider; CompanyBot.save() clears it when the provider changes.
CUSTOM_MODEL_KEY = 'custom_model'

# ── First message of every chat sent to the model (chat_utils.get_guided_chat) ─
# The user message put before the bot's intro, because providers expect a chat to start with the user.
# The user never wrote it. CompanyBot.other_params can replace it, so the model doesn't take the user's own
# first "hello" for a second greeting. Set for /saathi-bot by chatbot/scripts/bot_setup/saathi_bot.py.
INTRO_USER_MESSAGE_PARAM = 'intro_user_message'
DEFAULT_INTRO_USER_MESSAGE = 'Hello'

# ── respond_to_user follow-up (base_response_handler) ───────────────────────
# CompanyBot.other_params flag: every reply of this bot must end with respond_to_user (chips). A reply that
# ends in text only then gets one follow-up call that asks for the chips. Set for /saathi-bot by
# chatbot/scripts/bot_setup/saathi_bot.py OTHER_PARAMS.
REQUIRE_RESPOND_TO_USER_PARAM = 'require_respond_to_user'
RESPOND_TO_USER_TOOL_NAME = 'respond_to_user'
# The follow-up call's last message (sent to the model, never shown to the user).
CHIPS_FOLLOW_UP_INSTRUCTION = (
    'Your reply above has been sent to the user. Now call respond_to_user with the chips for that reply. '
    'Do not write any more text and do not call any other tool.'
)

# ── Unexpected script in a reply (base_response_handler) ──────────────────────
# CJK letters (Han, Hiragana, Katakana, Hangul). The model writes in English (other chat languages are translated
# afterwards), so such a letter in its reply that the request never had is a sampling slip, e.g. "describe the方法"
# for "method". The non-stream call is then made once more; nothing is removed from a reply.
LLM_UNEXPECTED_SCRIPT_PATTERN = (r'[\u1100-\u11ff\u3040-\u30ff\u3130-\u318f\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af'
                                 r'\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003134f]')

# ── Web search tool (base_response_handler) ─────────────────────────────────
# The gateway runs web search as a server tool; the backend never executes it. These are the names the model
# sees for it: Anthropic's own tool, and OpenRouter's openrouter:web_search with a non-native engine (e.g. exa).
# With OpenRouter's native or auto engine the name the model sees is not known, so notes stay generic.
WEB_SEARCH_TOOL_NAME = 'web_search'
OPENROUTER_WEB_SEARCH_TOOL_NAME = 'openrouter_web_search'
WEB_SEARCH_ENGINES_UNKNOWN_NAME = ('native', 'auto')
# search_knowledge_base calls of one model response that are run (more are dropped).
MAX_PARALLEL_KB_CALLS = 3

# ── Source disclosure lines (base_response_handler) ─────────────────────────
# CompanyBot.other_params key, set for /saathi-bot by chatbot/scripts/bot_setup/saathi_bot.py OTHER_PARAMS:
# {"internet_line": str, "general_line": str, "new_plan_line": str, "once_per_chat": bool,
#  "search_before_general_line": bool}
SOURCE_DISCLOSURE_PARAM = 'source_disclosure'
SOURCE_DISCLOSURE_INTERNET_LINE = 'internet_line'
SOURCE_DISCLOSURE_GENERAL_LINE = 'general_line'
SOURCE_DISCLOSURE_NEW_PLAN_LINE = 'new_plan_line'                # a new plan starts here: earlier lines don't count
SOURCE_DISCLOSURE_ONCE_PER_CHAT = 'once_per_chat'                # drop a line already shown earlier in the plan
SOURCE_DISCLOSURE_SEARCH_FIRST = 'search_before_general_line'    # general line with no search → one retry
# The retry's message to the model after a draft that used the general line without searching (never shown to
# the user).
WEB_SEARCH_RETRY_INSTRUCTION = (
    'This reply was not sent to the user. It says the content is based on general good practice, but web search '
    'is available in this turn and you did not call it. Call the web search tool now, then write the full reply '
    'again, following the Source Attribution Rules: use the internet line if you use its results, or the general '
    'good practice line only if it returned nothing useful. Do not mention this check.'
)

# ── MIP: download_file tool arguments ────────────────────────────────────────
# The tool schema is in chatbot/scripts/bot_setup/saathi_bot.py (TOOL_CONTEXT).
MIP_ARG_TITLE = 'title'
MIP_ARG_GOAL = 'goal'
MIP_ARG_OBJECTIVE = 'objective'
MIP_ARG_DURATION = 'duration'
MIP_ARG_ACTION_PLAN = 'action_plan'
MIP_ARG_SUCCESS_INDICATORS = 'success_indicators'
# Arguments only a MIP download carries (a knowledge download carries none of them).
MIP_FIELDS = (MIP_ARG_GOAL, MIP_ARG_OBJECTIVE, MIP_ARG_DURATION, MIP_ARG_ACTION_PLAN, MIP_ARG_SUCCESS_INDICATORS)

# One action step, in the tool's action_plan and in MipDetails.action_steps.
MIP_STEP_ACTION = 'action'
MIP_STEP_WEEK = 'week'
MIP_STEP_STATUS = 'status'
MIP_STEP_STATUS_PENDING = 'PENDING'
MIP_STEP_STATUS_COMPLETED = 'COMPLETED'   # a done step (update_mip_progress, BE-07)

# MipDetails.files keys.
MIP_FILE_PDF = 'pdf'
MIP_FILE_DOCX = 'docx'

# CompanyBot.other_params['mip'] (set by chatbot/scripts/bot_setup/saathi_bot.py OTHER_PARAMS).
MIP_OTHER_PARAMS_KEY = 'mip'
MIP_MAX_PER_CHAT_KEY = 'max_per_chat'
MIP_STORY_PROVIDER_KEY = 'story_provider'           # per-company report switch: a MipStoryProvider value is on, empty is off
MIP_ON_LIMIT_KEY = 'on_limit'                     # what suggest_new_chat does when the chat already has its MIP
MIP_ON_LIMIT_NEW_CHAT_BUTTON = 'NEW_CHAT_BUTTON'  # the reply carries the "Start a new chat" action (default)
MIP_ON_LIMIT_MESSAGE = 'MESSAGE'                  # text only, no action

MIP_HISTORY_REASON_CREATED = 'MIP generated'            # simple_history change reason
MIP_HISTORY_REASON_ADMIN_EDITED = 'Edited in admin'      # change reason of a superuser's admin edit
MIP_HISTORY_REASON_ADMIN_ADDED = 'Added in admin'        # change reason of a check-in rule added in admin
MIP_HISTORY_REASON_CHECK_IN_ASKED = 'Check-in asked'                # check_in_engine.record_check_in_ask
# A completion-date check-in (trigger COMPLETION_CLAIMED) is counted only once its message is saved: its claim is
# recorded with CLAIMED, relabelled ASKED when the message is saved, or followed by RELEASED when it isn't.
MIP_HISTORY_REASON_CHECK_IN_CLAIMED = 'Check-in claimed, not delivered yet'
MIP_HISTORY_REASON_CHECK_IN_RELEASED = 'Check-in not delivered, claim released'
MIP_HISTORY_REASON_CHECK_INS_RECALCULATED = 'Check-ins recalculated'  # the next question's rule was switched off, or the MIP no longer takes it, or it was overdue and worked out again for today
MIP_HISTORY_REASON_CHECK_INS_SCHEDULED = 'Check-ins scheduled (MIP made before check-ins)'  # due_check_ins: a pre-upgrade MIP had no next question
MIP_HISTORY_REASON_START_DATE_SET = 'user set start date'           # start_date.save_start_date, first date
MIP_HISTORY_REASON_START_DATE_CHANGED = 'user changed start date'   # start_date.save_start_date, later changes
MIP_HISTORY_REASON_PLAN_EDITED = 'user edited plan'   # creation.update_mip_from_download (a later download that changed the plan)
# Mip fields the next check-in depends on: a writer that changes one calls check_in_engine.update_next_check_in.
MIP_SCHEDULE_INPUT_FIELDS = ('status', 'is_tracking_declined', 'start_date', 'planned_end_date', 'completion_reported_on')
MIP_NEXT_CHECK_IN_FIELDS = ('next_check_in_rule', 'next_check_in_on')   # the stored next check-in itself
MIP_HISTORY_REASON_FILES_SAVED = 'plan files saved'        # creation.save_mip_files, in the download that created or edited the MIP
MIP_HISTORY_REASON_PLAN_FILES = 'plan downloaded again'    # creation.save_mip_files, a later download of the unchanged plan
MIP_READY_MESSAGE = 'Your plan is ready to download.'   # download message of a new MIP, and of its unchanged plan downloaded again

# Plan length (MipDetails.duration_days).
MIP_DURATION_DAYS_MIN = 1
MIP_DURATION_DAYS_MAX = 32767        # PositiveSmallIntegerField upper bound
DAYS_PER_WEEK = 7
DAYS_PER_MONTH = 30
DURATION_UNIT_WEEK_PREFIX = 'w'      # "week", "wk", "w"
DURATION_UNIT_MONTH_PREFIX = 'mo'    # "month", "mo"
MIP_DURATION_RE = re.compile(r'(\d+)\s*-?\s*(days?|d|weeks?|wks?|w|months?|mo)\b', re.IGNORECASE)
# Text allowed between the parts of a compound duration ("5 weeks and 5 days", "1 month, 2 weeks").
MIP_DURATION_JOIN_RE = re.compile(r'[\s,]*(?:(?:and|plus|&|\+)\s*)?', re.IGNORECASE)
# A joiner that states a sum outright ("1 week plus 10 days", "10 days + 1 week"): the next part is always added.
MIP_DURATION_PLUS_JOIN_RE = re.compile(r'[\s,]*(?:plus|\+)\s*', re.IGNORECASE)
MIP_BARE_NUMBER_RE = re.compile(r'^\s*(\d+)\s*$')
MIP_NUMBER_RE = re.compile(r'\d+')
# A plan label at the start of a MIP title ("Improvement Plan — ", "Micro-Improvement Plan: ", "MIP for "),
# removed before the title is saved; the rest is the challenge (titles saved before saathi_bot.py NOTE 50 also
# name the school or organisation).
MIP_TITLE_LABEL_RE = re.compile(
    r'^\s*(?:(?:micro[\s-]*)?improvement\s+plan|mip)(?:\s*[—–:|-]\s*|\s+(?:for|on)\s+|\s*$)',
    re.IGNORECASE,
)

# ── MIP check-in rules (MipCheckInRule) ──────────────────────────────────────
# Rows are set up by chatbot/scripts/bot_setup/mip_check_in_rules.py.
MIP_RULE_ASK_START_DATE = 'ASK_START_DATE'
# Placeholders a rule's message_template may use.
MIP_RULE_PLACEHOLDER_TITLE = 'title'
MIP_RULE_PLACEHOLDER_START_DATE = 'start_date'
MIP_RULE_PLACEHOLDER_END_DATE = 'end_date'

# ── MIP start date (chatbot/services/mip/start_date.py) ──────────────────────
# Why a start date was refused; the bot's reply for each is in messages.py, except BEFORE_CREATION_DATE once a start
# date is saved: the model writes that reply from the tool result's dates (MIP_TOOL_NEXT_START_DATE_BEFORE_CREATION_*).
MIP_START_DATE_REFUSED_COMPLETED = 'MIP_COMPLETED'               # the MIP is completed: the start date is final
MIP_START_DATE_REFUSED_INVALID = 'INVALID_DATE'                  # no date, or not a real date
MIP_START_DATE_REFUSED_BEFORE_CREATION = 'BEFORE_CREATION_DATE'  # earlier than the day the MIP was generated
MIP_START_DATE_REFUSED_ALREADY_SET = 'START_DATE_ALREADY_SET'   # a saved date is replaced only after "Change it"
# Replies with no usable start date (refused as INVALID or BEFORE_CREATION) while none is saved; at this
# many, the creation date becomes the start date (scope 1.5.0, "two attempts").
MIP_START_DATE_MAX_INVALID_ATTEMPTS = 2
MIP_HISTORY_REASON_START_DATE_INVALID = 'no usable start date given'               # an attempt is counted
MIP_HISTORY_REASON_START_DATE_DEFAULTED = 'start date defaulted to creation date'  # after the last attempt

# ── MIP completion, close and step progress (chatbot/services/mip/completion.py) ──
# Why a change was refused; the bot's reply for each is in messages.py.
MIP_COMPLETION_REFUSED_COMPLETED = 'MIP_COMPLETED'              # the end date is given: nothing changes any more
MIP_COMPLETION_REFUSED_NO_START_DATE = 'NO_START_DATE'          # completing needs a start date first
MIP_COMPLETION_REFUSED_INVALID = 'INVALID_DATE'                 # no date, or not a real date
MIP_COMPLETION_REFUSED_FUTURE = 'FUTURE_DATE'                   # an end date after today
MIP_COMPLETION_REFUSED_BEFORE_START = 'BEFORE_START_DATE'       # an end date before the start date
MIP_COMPLETION_REFUSED_BEFORE_CREATION = 'BEFORE_CREATION_DATE' # an end date before the day the MIP was made
MIP_COMPLETION_REFUSED_CLOSED = 'MIP_CLOSED'                    # closing a MIP that is already closed
MIP_COMPLETION_REFUSED_NO_CHALLENGES = 'NO_CHALLENGES'          # closing needs the challenges the user described
MIP_COMPLETION_REFUSED_UNKNOWN_STEP = 'UNKNOWN_STEP'            # a step number the plan doesn't have
MIP_HISTORY_REASON_COMPLETION_CLAIMED = 'user said MIP is complete'
MIP_HISTORY_REASON_COMPLETION_WITHDRAWN = 'user said MIP is not complete yet'
MIP_HISTORY_REASON_COMPLETED = 'MIP completed'
# Replies with no usable completion date (unreadable, or refused as FUTURE, BEFORE_START or BEFORE_CREATION) once the
# user said the MIP is complete; at this many, the day they said it was complete becomes the completion date.
MIP_COMPLETION_MAX_INVALID_ATTEMPTS = 2
# A completion claim made on the day of a progress check-in, or up to this many days after it, answered that
# check-in (picks the wording of a refused future completion day; chatbot/services/mip/tools.py).
MIP_CHECK_IN_CLAIM_REPLY_DAYS = 1
MIP_HISTORY_REASON_COMPLETION_DATE_INVALID = 'no usable completion date given'                   # an attempt is counted
MIP_HISTORY_REASON_COMPLETION_DATE_DEFAULTED = 'completion date defaulted to the day it was reported'   # after the last
MIP_HISTORY_REASON_CLOSED = 'MIP closed, not completed'
MIP_HISTORY_REASON_STEPS_UPDATED = 'user updated step progress'   # on MipDetails
MIP_HISTORY_REASON_STORY_STARTED = 'user opened the report' # story_open.open_story, on Mip and MipStory
MIP_HISTORY_REASON_STORY_DECLINED = 'user declined the report'   # story_chat.start_story (decline), on Mip and MipStory
MIP_HISTORY_REASON_REPORT_OFFERED = 'report offered at completion'   # story_chat.record_offer: the first REPORT_REMINDER
MIP_HISTORY_REASON_STORY_GENERATED = 'report generated in Mitra'   # story_sync.sync_story, on Mip and MipStory
MIP_HISTORY_REASON_STORY_UPDATED = 'report updated in Mitra'       # story_sync.sync_story, on MipStory

# ── MIP bot tools (chatbot/services/mip/tools.py, run by base_response_handler's tool loop) ──
# Schemas: chatbot/scripts/bot_setup/saathi_bot.py TOOL_CONTEXT.
MIP_TOOL_SET_START_DATE = 'set_mip_start_date'
MIP_TOOL_CLAIM_COMPLETION = 'claim_mip_completion'
MIP_TOOL_COMPLETE = 'complete_mip'
MIP_TOOL_CLOSE = 'close_mip'
MIP_TOOL_UPDATE_PROGRESS = 'update_mip_progress'
MIP_TOOL_SUGGEST_NEW_CHAT = 'suggest_new_chat'
MIP_TOOL_START_STORY = 'start_mip_story'   # the celebratory report (chatbot/services/mip/story_chat.py)
MIP_TOOL_NAMES = frozenset({
    MIP_TOOL_SET_START_DATE, MIP_TOOL_CLAIM_COMPLETION, MIP_TOOL_COMPLETE, MIP_TOOL_CLOSE, MIP_TOOL_UPDATE_PROGRESS,
    MIP_TOOL_SUGGEST_NEW_CHAT, MIP_TOOL_START_STORY,
})
MIP_TOOL_ARG_MIP_ID = 'mip_id'
MIP_TOOL_ARG_START_DATE = 'start_date'                  # ISO date, YYYY-MM-DD
MIP_TOOL_ARG_START_DATE_UNKNOWN = 'start_date_unknown'  # already started, can't remember the day
MIP_TOOL_ARG_NO_USABLE_DATE = 'no_usable_date'          # replied to the question, but no date can be read
MIP_TOOL_ARG_START_DATE_GUESSED = 'start_date_guessed'  # the date is the model's guess: confirm it first
MIP_TOOL_ARG_START_DATE_VAGUE = 'start_date_vague'      # a new start date with no single day: ask for an exact one
MIP_TOOL_ARG_WITHDRAW = 'withdraw'                      # claim_mip_completion: not complete after all
MIP_TOOL_ARG_END_DATE = 'end_date'                      # complete_mip: ISO date, YYYY-MM-DD
MIP_TOOL_ARG_END_DATE_UNKNOWN = 'end_date_unknown'      # complete_mip: can't remember the day
MIP_TOOL_ARG_CHALLENGES = 'challenges'                  # close_mip: what got in the way, in the user's words
MIP_TOOL_ARG_STEP_NUMBERS = 'step_numbers'              # update_mip_progress: 1-based step numbers
MIP_TOOL_ARG_DONE = 'done'                              # update_mip_progress: true = done, false = not done
MIP_TOOL_ARG_NEW_CHALLENGE = 'new_challenge'            # suggest_new_chat: the new request, first person
MIP_TOOL_ARG_KNOWN_DETAILS = 'known_details'            # suggest_new_chat: details already given about it
MIP_TOOL_ARG_CHANGE_CHOICE = 'change_choice'            # set_mip_start_date: keep or change a saved start date
MIP_TOOL_ARG_DECLINE = 'decline'                        # start_mip_story: the user clearly refused the report
MIP_TOOL_ARG_MAKE_CHANGES = 'make_changes'              # start_mip_story: yes to "make changes?" on a generated report
MIP_TOOL_ARG_DOWNLOAD = 'download'                      # start_mip_story: the user asks for the finished report's file
MIP_START_DATE_CHOICE_KEEP = 'keep'                     # the user chose "Keep it"
MIP_START_DATE_CHOICE_CHANGE = 'change'                 # the user chose "Change it" (or said they want to change it)
# Chips of the question asked when a new date is given while a start date is saved (written in English, translated).
MIP_START_DATE_CHIP_KEEP = 'Keep it'
MIP_START_DATE_CHIP_CHANGE = 'Change it'
# Line in the MIP facts block (context.py) while a start date is saved: an unrelated question that comes instead of
# an answer to one of the two saved-date questions is answered first, then that question is asked again. The model
# can't see the chips of earlier messages, so the line names them.
MIP_CONTEXT_START_DATE_QUESTION_LINE = (
    '- if your last message asked about the start date ("already set ... Would you like to change it?" or "What date '
    'would you like to change it to?") and the user asks something unrelated instead of answering, answer it fully '
    'first, then in the same message ask that same question again, word for word as in your earlier message. For '
    f'the "change it?" question end with quick_reply_chips exactly ["{MIP_START_DATE_CHIP_KEEP}", "{MIP_START_DATE_CHIP_CHANGE}"], '
    'instead of the side-question closing. For "What date ...?" use no chips'
)
# The completion date of a completed MIP can't change. What the reply says when the user asks to change it: written
# by the model from the MIP's real title and completion day (MIP block line below and complete_mip's result).
MIP_COMPLETION_DATE_LOCKED_REPLY = (
    "reply in the style of this example, worded for what they asked, in plain everyday words (never \"locked\" or "
    "\"record\"): \"I understand you'd like to make a change. Since you've already completed your improvement plan on "
    "[completion day], the date can no longer be changed. Your progress is saved here. If you have any questions "
    "about your plan, I'm happy to help!\" ([completion day] written out, not bold)"
)
# Line in the MIP facts block (context.py) once a MIP has its end date: nothing in it can be changed. A request to
# change it is refused kindly, without offering a new plan here (one MIP per chat; a new one needs a new chat).
MIP_CONTEXT_COMPLETED_DATES_LINE = (
    '- it is completed, so nothing in it can be changed: not its goal, objective, action steps, success indicators, '
    'start date or completion date. If the user asks to change any of it, reply in the style of this example, worded '
    'for what they asked, in plain everyday words (never "locked" or "record"): "I understand you\'d like to make a '
    'change. Since you\'ve already completed your improvement plan, the details can no longer be changed. Your plan '
    'will remain saved here with the start date of [start day] and the completion date of [completion day]. If you '
    'have any questions about your plan, I\'m here to help!" ([start day] and [completion day]: the start date and '
    'the "completed on" day above, written out, not bold). '
    f'If they ask to change the completion date, {MIP_COMPLETION_DATE_LOCKED_REPLY} '
    '([completion day]: the "completed on" day above). Never offer to start a new or fresh plan: this chat holds one '
    'MIP. Only when the user asks for a new challenge or plan, follow the next line'
)
# Line in the MIP facts block (context.py) until a MIP is completed: a celebratory report (story) needs a completed
# MIP, so about a request for one (or for a template or draft of it) the bot says only this short reply. The rest of
# the message is handled as usual, and a completion reported in it comes first.
MIP_CONTEXT_REPORT_NOT_YET_LINE = (
    '- a celebratory report or story of this MIP can be made only after it is completed. If the user asks for one, '
    'handle the rest of their message as usual (a completion they report comes first: once complete_mip returns '
    '"saved", follow the completion rules instead of this line); about the report, say only this, in their language: '
    '"You can create the celebratory report once your improvement plan is completed. When you\'ve finished it, tell me '
    'here." Do not write, offer or outline that report or story, or a template, outline or draft of it'
)
# extra_content key on the bot message that asked for the new start date (change_choice "change"); its value is the
# MIP id. A saved start date is changed only by a date given in reply to that message (the chat's latest bot message).
MIP_START_DATE_NEW_DATE_ASKED_KEY = 'start_date_new_date_asked'
# extra_content key on the bot message that asked "Would you like to change it?" (chips Keep it / Change it); its value
# is the MIP id. While that question is open, change_choice "change" saves the new date it keeps
# (start_date_proposed) or asks for the new date.
MIP_START_DATE_CHANGE_ASKED_KEY = 'start_date_change_asked'
# extra_content key on the bot message that proposed a guessed new start date ("Did you mean ...?"); its value is that
# date (YYYY-MM-DD), for the MIP in start_date_new_date_asked. Only that exact date, sent without start_date_guessed
# while this message is the chat's latest bot message, is saved. On the "Would you like to change it?" message it is
# the new date the user gave before that question (or None): "Change it" saves it while that message is the chat's
# latest bot message (a guessed date is confirmed first, see start_date_proposed_guessed). Every other start-date
# reply sets it to None.
MIP_START_DATE_PROPOSED_KEY = 'start_date_proposed'
# extra_content key on the "Would you like to change it?" message: True when the date it keeps (start_date_proposed)
# was worked out by the model from the user's words (sent with start_date_guessed, e.g. "tomorrow"), else None. Then
# "Change it" asks the user to confirm that date instead of saving it. Every other start-date reply sets it to None.
MIP_START_DATE_PROPOSED_GUESSED_KEY = 'start_date_proposed_guessed'
# The tool result's "result" values (a JSON object the model reads).
MIP_TOOL_RESULT_SAVED = 'saved'
MIP_TOOL_RESULT_REFUSED = 'refused'
MIP_TOOL_RESULT_ERROR = 'error'
# set_mip_start_date while a start date is saved: nothing is saved in these.
MIP_TOOL_RESULT_CONFIRM_CHANGE = 'confirm_change'   # a new date was given: ask Keep it / Change it first
MIP_TOOL_RESULT_KEPT = 'kept'                       # the saved start date stays
MIP_TOOL_RESULT_ASK_NEW_DATE = 'ask_new_date'       # the user chose to change it: ask for the new date
MIP_TOOL_RESULT_CONFIRM_DATE = 'confirm_date'       # a guessed new date: ask the user to confirm it
MIP_TOOL_RESULT_ASK_EXACT_DATE = 'ask_exact_date'   # a new date with no single day: ask for an exact date
MIP_START_DATE_EXAMPLE_DAYS_AHEAD = 7   # the example in "Please provide a specific date": this many days from today
# Lines in the MIP facts block (context.py, from mip/tools.start_date_question_line) while one of the saved-date
# questions is open, read from the same extra_content markers the tool reads. Instructions only: the questions
# themselves come from the tool's results. {day}: weekday and date of a proposed date, {iso}: that date as YYYY-MM-DD.
MIP_CONTEXT_START_DATE_OPEN_CHANGE = (
    '- open start-date question: your last start-date message asked whether to change the saved start date (Keep it '
    '/ Change it). If the user answers it, call set_mip_start_date with change_choice before you reply; if their '
    'answer also gives a new date ("make it [date] instead"), send that date as start_date with change_choice '
    f'"{MIP_START_DATE_CHOICE_CHANGE}". The next message comes from its result. Never write that question yourself'
)
MIP_NEW_START_DATE_RULE = (
    'a calendar date the user wrote as start_date; a day worked out from today (today, tomorrow, a weekday, this or '
    'next weekday, in a number of days) as start_date with start_date_guessed true; a period with no single day '
    '(early or mid month, next week) or words that could mean more than one day, with start_date_vague true and no '
    'start_date'
)
MIP_CONTEXT_START_DATE_OPEN_DATE = (
    '- open start-date question: your last message asked for the new start date of this MIP. If the user answers it, '
    f'call set_mip_start_date before you reply: {MIP_NEW_START_DATE_RULE}. Never ask about the date yourself'
)
MIP_CONTEXT_START_DATE_OPEN_PROPOSAL = (
    '- open start-date question: your last message asked the user to confirm the new start date {day} ({iso}). If '
    'they say yes, call set_mip_start_date with start_date {iso} and without start_date_guessed; if they say no, call '
    'it with change_choice "change"; if they give another date, call it with that date ('
    + MIP_NEW_START_DATE_RULE.replace('{', '{{').replace('}', '}}') +
    '); if they want to keep the saved date, call it with change_choice "keep". Never ask about the date yourself'
)
# Line in the MIP facts block (context.py) while a start date is saved and none of the questions above is open: a
# typed request to change the start date goes to the tool first, which asks Keep it / Change it. Without this line
# the model sometimes asked for the new date itself, and the date the user gave started the change flow over.
MIP_CONTEXT_START_DATE_CHANGE_REQUEST = (
    '- if the user asks to change the start date without giving a new date, call set_mip_start_date with '
    f'change_choice "{MIP_START_DATE_CHOICE_CHANGE}" before you reply: its result has the question to ask. Never ask '
    'for the new start date yourself'
)
# The only MIP tools that may run in a turn holding retrieved text (KB chunks, web results), because they save
# nothing. Every other MIP tool is refused there, so a tool added later is refused until it is listed here.
# start_mip_story saves nothing when it gives the report button (the open-story endpoint checks the owner on the
# tap); its decline, which saves, is refused there by story_chat.start_story itself.
MIP_TOOLS_ALLOWED_WITH_RETRIEVED_TEXT = frozenset({MIP_TOOL_SUGGEST_NEW_CHAT, MIP_TOOL_START_STORY})
# The plan download tool: a complete plan creates or edits the chat's MIP (common_handler, services/mip/creation.py).
DOWNLOAD_FILE_TOOL_NAME = 'download_file'
# Internal extra_content key on a download_file call let through in a turn holding retrieved text: the download
# handler then checks again before it saves. Never sent to the client.
UNTRUSTED_TURN_KEY = '_untrusted_turn'
# Internal extra_content keys on a download_file call: the saved row of bot text that was streamed and whose chat
# bubble is still open, so the download closes that bubble with this row's id. Never sent to the client.
STREAMED_CHAT_ID_KEY = '_streamed_chat_id'        # text streamed with the download_file call itself
OPEN_BUBBLE_CHAT_ID_KEY = '_open_bubble_chat_id'  # text streamed with an earlier tool call of the same turn
# CompanyChat.other_params key: text the model sees in chat history after the row's message, never shown to the user
# (the download message of a download whose files went on the streamed text's row; chat_utils).
HISTORY_MESSAGE_KEY = 'history_message'
MIP_COMPLETION_REFUSED_NOT_CLAIMED = 'NOT_CLAIMED'   # completing needs the user's completion claim first
# Start or end tag of the marker around retrieved text (base_response_handler._wrap_retrieved_content), any case.
# Neutralised in untrusted text so it can't close the marker early or open a fake one.
RETRIEVED_CONTENT_TAG_PATTERN = r'</?retrieved_content'
# The tool result's "next" line: what the model does with it (sent to the model, never shown to the user).
MIP_TOOL_NEXT_START_DATE_SAVED = (
    "Reply with the acknowledgement as it is, in the chat's language. Add no schedule, no list of weeks and "
    'nothing about how often you will check in. If the same message also asked something else, answer that '
    'after the acknowledgement. Then call respond_to_user with quick_reply_chips [].'
)
MIP_TOOL_NEXT_START_DATE_REFUSED = (
    "Tell the user the message in the chat's language and ask again, in your own words, when they start; "
    'no chips (quick_reply_chips []).'
)
MIP_TOOL_NEXT_NOT_SAVED = "Tell the user the message in the chat's language. Nothing was saved."
MIP_TOOL_NEXT_START_DATE_CONFIRM_CHANGE = (
    "Nothing was changed. Ask the user the message as it is, in the chat's language (keep the MIP title and the "
    f'date exactly), then call respond_to_user with quick_reply_chips exactly ["{MIP_START_DATE_CHIP_KEEP}", '
    f'"{MIP_START_DATE_CHIP_CHANGE}"]. Their next message is the answer: call set_mip_start_date with '
    f'change_choice "{MIP_START_DATE_CHOICE_KEEP}" or "{MIP_START_DATE_CHOICE_CHANGE}" before you reply, and '
    'never write the question for the new date yourself.'
)
MIP_TOOL_NEXT_START_DATE_KEPT = (
    "The saved start date stays. Tell the user the message as it is, in the chat's language (keep the MIP title "
    'and the date exactly). Do not ask for a start date again. No chips (quick_reply_chips []).'
)
MIP_TOOL_NEXT_START_DATE_ASK_NEW = (
    "Nothing was changed yet. Ask the user the message as it is, in the chat's language (keep the MIP title "
    'exactly), and call no other MIP tool in this turn. No chips (quick_reply_chips []). When they reply with a '
    f'date, call set_mip_start_date with it: {MIP_NEW_START_DATE_RULE}.'
)
MIP_TOOL_NEXT_START_DATE_CONFIRM_DATE = (
    "Nothing was changed yet. Ask the user the message as it is, in the chat's language (keep the date exactly). "
    'No chips (quick_reply_chips []). Their next message is the answer: if they say yes, call set_mip_start_date '
    'with exactly this start_date and without start_date_guessed; if they say no without a date, call it with '
    f'change_choice "{MIP_START_DATE_CHOICE_CHANGE}"; if they give another date, call it with that date '
    f'({MIP_NEW_START_DATE_RULE}); if they want to keep the saved date, call it with change_choice '
    f'"{MIP_START_DATE_CHOICE_KEEP}".'
)
MIP_TOOL_NEXT_START_DATE_ASK_EXACT = (
    "Nothing was changed. Ask the user the message as it is, in the chat's language (keep the MIP title and the "
    'date exactly), and call no other MIP tool in this turn. No chips (quick_reply_chips []). When they reply, call '
    f'set_mip_start_date with their answer: {MIP_NEW_START_DATE_RULE}.'
)
# set_mip_start_date, a real day before the MIP's creation day: the result has no message, only the facts (date_given,
# plan_created_on, title; saved_start_date_text when a start date is saved). The model writes the reply in its own
# words, so it fits what the user said. No sample sentence: Haiku 5.5 copies examples.
MIP_START_DATE_BEFORE_CREATION_RULE = (
    'Nothing was saved. The date the user gave (date_given) is before the day this plan was created '
    "(plan_created_on), so it can't be the start date. Write this reply yourself, in the chat's language, as a "
    'friendly, conversational reply that fits this moment and what the user just said: open with a short, light '
    'reaction to their date, then say it looks like date_given is before the day their improvement plan was created, '
    'plan_created_on, and that a start date can be that day or any day after it, naming both dates exactly as given '
    "(the reason is the day the plan was created, not today's date). Don't tell them that nothing was saved or "
    'changed. Vary the wording: never repeat a sentence you already wrote in this chat. Keep it short and kind, never '
    'make the user feel they did something wrong, and use no technical words such as invalid, validation or creation '
    'date.'
)
# In reply to a start-date question (after "Change it", a proposal, or a question the bot wrote itself): ask again.
MIP_TOOL_NEXT_START_DATE_BEFORE_CREATION_ASK = (
    MIP_START_DATE_BEFORE_CREATION_RULE + ' Then ask them for a start date from that day onwards. Call no other MIP '
    'tool in this turn. No chips (quick_reply_chips []). When they reply with a date, call set_mip_start_date with '
    f'it: {MIP_NEW_START_DATE_RULE}.'
)
# Given unprompted while a start date is saved: ask whether to change it (chips Keep it / Change it).
MIP_TOOL_NEXT_START_DATE_BEFORE_CREATION_CONFIRM = (
    MIP_START_DATE_BEFORE_CREATION_RULE + ' Then name their current start date (saved_start_date_text) and ask '
    'whether they would like to change it; never ask for the new date yourself. Then call respond_to_user with '
    f'quick_reply_chips exactly ["{MIP_START_DATE_CHIP_KEEP}", "{MIP_START_DATE_CHIP_CHANGE}"]. Their next message is '
    f'the answer: call set_mip_start_date with change_choice "{MIP_START_DATE_CHOICE_KEEP}" or '
    f'"{MIP_START_DATE_CHOICE_CHANGE}" before you reply.'
)
# The first start date (counted as an unusable reply, as before): a fixed message (MIP_MSG_START_DATE_BEFORE_CREATION)
# that already asks again. No start_date_guessed / start_date_vague wording here: it made the model flag first dates.
MIP_TOOL_NEXT_START_DATE_BEFORE_CREATION_FIRST = (
    "Nothing was saved. Tell the user the message as it is, in the chat's language (keep the dates exactly). It "
    'already asks again, so add no other question. Call no other MIP tool in this turn. No chips '
    '(quick_reply_chips []).'
)
MIP_TOOL_NEXT_START_DATE_VAGUE_FIRST_TIME = (
    'Nothing was saved and nothing was counted. No start date is saved yet, so start_date_vague is not used here: '
    'follow the start date rules for a first start date in the prompt (for a period such as "next week", the "A '
    'period with no single day" rule: ask warmly which day they have in mind; never propose a day).'
)
MIP_TOOL_NEXT_START_DATE_GUESS_FIRST_TIME = (
    'Nothing was saved. No start date is saved yet, so start_date_guessed is not used here: ask the user yourself, '
    "in the chat's language, whether they meant that exact date, and call set_mip_start_date with it, without "
    'start_date_guessed, only after they say yes.'
)
MIP_TOOL_NEXT_START_DATE_NONE_SAVED = (
    'No start date is saved yet, so there is nothing to keep or change. Ask, in your own words, when they start; '
    'no chips (quick_reply_chips []).'
)
MIP_TOOL_NEXT_START_DATE_SAVED_BEFORE_COMPLETION = (
    "Reply with the acknowledgement as it is, in the chat's language. The user has said this MIP is complete: "
    'if they already gave the day they completed it, call complete_mip with that day now (it saves it, never ask '
    'them to confirm it). Otherwise, without congratulating them again, ask on which day they completed '
    'it, with the completion question wording in the prompt and one example day that fits this chat; no chips '
    '(quick_reply_chips []).'
)
MIP_TOOL_NEXT_CLAIM_ASK_START_DATE = (
    "Congratulate the user warmly, in your own words and in the chat's language, on completing the MIP. It has no "
    'start date yet: ask on which day they started it, before the day they completed it; no chips '
    '(quick_reply_chips []).'
)
MIP_TOOL_NEXT_CLAIM_ASK_END_DATE = (
    "Reply in the chat's language. If the user already gave the day they completed it, call complete_mip with "
    'that day now: it saves it (never ask them to confirm it). If they said they don\'t remember the day, call '
    'complete_mip with end_date_unknown true. Otherwise congratulate them and ask on which day they completed it, '
    'with the completion question wording in the prompt and one example day that fits this chat; no chips '
    '(quick_reply_chips []).'
)
MIP_TOOL_NEXT_CLAIM_WITHDRAWN = (
    "Reply briefly and warmly that you've noted it's still in progress. No chips unless you offer a choice."
)
MIP_TOOL_NEXT_COMPLETED = (
    "Saved. Your whole reply is the congratulation, word for word, in the chat's language, keeping its date "
    'exactly: add no sentence of your own. Ask no confirmation, add no schedule and nothing about check-ins or '
    'reports. Then call respond_to_user with quick_reply_chips [].'
)
MIP_TOOL_NEXT_CLOSED = (
    "Saved. Your whole reply is the closing_message, word for word, in the chat's language: add no sentence of "
    'your own. Then call respond_to_user with quick_reply_chips [].'
)
MIP_TOOL_NEXT_STEPS_SAVED = (
    "Reply briefly and warmly in the chat's language about the step progress. If all_done is true and the MIP "
    'is not completed, ask whether the whole MIP is complete, with quick_reply_chips ["Yes, it\'s complete", '
    '"Not yet"].'
)
MIP_TOOL_NEXT_NEW_CHAT_BUTTON = (
    "In the chat's language, say kindly that a new plan needs a new chat, and that tapping the Start a new chat "
    'button below this message opens it with their request and what they shared about it, so they won\'t need to '
    'repeat it. Offer to keep working on this chat\'s plan meanwhile. Never add a chip for starting a new chat '
    '(the button does that); other chips, such as one for refining this plan, are fine.'
)
MIP_TOOL_NEXT_NEW_CHAT_MESSAGE = (
    "In the chat's language, say kindly that a new plan needs a new chat: they can start one with New chat in the "
    "menu and describe the challenge there. Offer to keep working on this chat's plan meanwhile. Never add a chip "
    'for starting a new chat.'
)
MIP_TOOL_NEXT_REFUSED = (
    "Tell the user the message in the chat's language and, if a date is needed, ask for it again in your own "
    'words; no chips (quick_reply_chips []). Nothing was saved.'
)
# A refused future completion day: the message already asks for the day, so no question of the model's own.
MIP_TOOL_NEXT_END_DATE_FUTURE = (
    "Tell the user the message as it is, in the chat's language: it already asks for the day. Ask no "
    'other question and add no date of your own; no chips (quick_reply_chips []). Nothing was saved.'
)
# complete_mip on a MIP that already has its completion date: no fixed message, the model writes the reply from the
# result's title and end_date_text. Claim, close and step updates keep their fixed message.
MIP_TOOL_NEXT_END_DATE_COMPLETED = (
    "Nothing was saved: this MIP was saved as completed earlier, so you may say it is completed. In the chat's "
    f"language, {MIP_COMPLETION_DATE_LOCKED_REPLY}, using this result's end_date_text as the completion day. Ask for "
    "no date and no other question. No chips (quick_reply_chips [])."
)
MIP_TOOL_NEXT_CLAIM_FIRST = (
    'Nothing was saved. If the user said in this chat that the whole MIP is complete, call claim_mip_completion '
    'first, then complete_mip again. Otherwise ask them whether the whole MIP is complete, with quick_reply_chips '
    '["Yes, it\'s complete", "Not yet"].'
)
MIP_TOOL_NEXT_NEEDS_FRESH_REPLY = (
    "Nothing was saved: this turn used search results, and a MIP is changed only from the user's own reply. Don't "
    'call this tool again in this turn. Answer what they asked. Then, only if the user themselves told you about '
    'this change, ask them in your own words to confirm it in their next message, naming it exactly (the start '
    'date, the steps done, or whether they have completed the MIP or want to stop it), with chips. Never say it '
    'was saved.'
)
MIP_DOWNLOAD_NEXT_NEEDS_FRESH_REPLY = (
    "Nothing was saved and no file was made: this turn used search results, and a plan is saved only from the "
    "user's own reply. Don't call download_file again in this turn. Show the user the full plan or the changes you "
    'propose and ask them to confirm: for a plan that is ready to download, with chips "Download" and "Adjust '
    'plan"; for a change to their saved MIP, with chips to confirm it or not. Call download_file when they confirm '
    'in their next message. Never say the plan was saved, updated or is ready.'
)

# The "Start a new chat" action of a suggest_new_chat reply (extra_content.action, shown as a button by
# saathi-frontend, which sends carry_text as the new chat's first message).
MIP_ACTION_KEY = 'action'
MIP_ACTION_TYPE_KEY = 'type'
MIP_ACTION_LABEL_KEY = 'label'
MIP_ACTION_CARRY_TEXT_KEY = 'carry_text'
MIP_ACTION_NEW_CHAT = 'NEW_CHAT'
MIP_ACTION_LABEL_NEW_CHAT = 'Start a new chat'
MIP_NEW_CHAT_CARRY_MAX_CHARS = 2000
# Words ignored when checking whether suggest_new_chat's known_details add anything to new_challenge (details whose
# other words all appear in the request only restate it and are left out of carry_text): articles, pronouns,
# present-tense helper verbs (and their positive contractions, straight and curly apostrophe) and prepositions.
# Never numbers, negations (not, no, never, isn't, ...), words of amount, or past forms (was, had: "we had a
# library" means it is gone).
MIP_NEW_CHAT_CARRY_STOP_WORDS = frozenset({
    'a', 'an', 'the', 'and', 'or', 'but', 'so', 'as', 'at', 'by', 'for', 'from', 'in', 'into', 'of', 'on', 'onto',
    'to', 'with', 'about', 'there', 'this', 'that', 'these', 'those', 'it', 'its', 'is', 'are', 'be', 'been',
    'being', 'am', 'has', 'have', 'do', 'does', 'i', 'me', 'my', 'we', 'us', 'our', 'you', 'your', 'he', 'him',
    'his', 'she', 'her', 'they', 'them', 'their', 'which', 'who', 'what',
    "there's", "it's", "that's", "i'm", "we're", "they're", "you're", "he's", "she's",
    'there’s', 'it’s', 'that’s', 'i’m', 'we’re', 'they’re', 'you’re', 'he’s', 'she’s',
})
# Punctuation that is not trimmed from a word's ends for that check: it changes what a number means ("30%" is not
# "30"), so a word carrying it counts as its own word.
MIP_NEW_CHAT_CARRY_KEPT_MARKS = frozenset('%‰#')
# A chip whose (English) text contains this is dropped from a reply that carries the NEW_CHAT action: the button
# does it. Chips are written in English and translated afterwards, so one check covers every language.
MIP_NEW_CHAT_CHIP_MARKER = 'new chat'
# A chip whose (English) text contains one of these is dropped in a chat that has a MIP (any status): one MIP per
# chat, so it can't start another (a new one needs a new chat, through suggest_new_chat's button). A chip only
# sends its words into this chat, so a new-chat chip can't open one either.
MIP_NEW_PLAN_CHIP_MARKERS = ('new challenge', 'new plan', 'new chat')
# Offers of a new challenge or plan, in a chat that has a MIP (regexes on English text: lower case, spaces collapsed,
# the MIP's title replaced by MIP_NEW_PLAN_TITLE_PLACEHOLDER). A chip matching one is dropped; a reply sentence
# only if it also matches a cue below. Each needs a verb that takes up the challenge or a clearly new plan, so
# "you may face different challenges" or "create a plan for the parent meeting" are not offers.
_NEW_PLAN_DET = r"(?:a|an|any|another|new|different|other|next|fresh|some|one\s+more)"
_NEW_PLAN_VERB = (r"(?:work(?:ing)?\s+on|tackle|take\s+on|start|begin|pick|choose|share|tell\s+me\s+about|"
                  r"move\s+on\s+to|focus\s+on|solve)")
MIP_NEW_PLAN_OFFER_PATTERNS = (
    # "work on a (school) challenge", "share another challenge" (not "a challenge like chronic absence")
    rf"\b{_NEW_PLAN_VERB}\s+(?:\w+\s+){{0,2}}?{_NEW_PLAN_DET}\s+(?:\w+\s+){{0,2}}?challenges?\b"
    r"(?!\s+(?:like|such\s+as)\b)",
    # "a challenge in this area you'd like to work on"
    rf"\b{_NEW_PLAN_DET}\s+(?:\w+\s+){{0,2}}?challenges?\b[^.?!]*?\b(?:like|want|wish|ready)\s+to\s+"
    r"(?:work\s+on|tackle|take\s+on|focus\s+on|solve|start)\b",
    r"^(?:yes,?\s+)?work\s+on\s+challenges?$",                          # the chip "Work on challenge"
    # "a plan around it"
    r"\b(?:build|create|make|start|begin|put\s+together)\s+(?:a|an)\s+(?:new\s+|fresh\s+)?(?:improvement\s+)?plan\s+"
    r"(?:around|about)\s+(?:it|this|that)\b",
    # "a new plan", "another plan", "a new improvement plan"
    r"\b(?:build|create|make|start|begin|want|like|need|try)\s+(?:a\s+new|another|a\s+fresh|an\s+improvement|"
    r"a\s+micro-?improvement)\s+(?:improvement\s+)?(?:plan|mip)s?\b",
    # "if you have another challenge, I can help you build a plan for it"
    r"\b(?:another|new|different|other|next)\s+(?:\w+\s+){0,2}?challenges?\b[^.?!]*?\b(?:build|create|make|start)\s+"
    r"(?:a|an)\s+(?:\w+\s+)?plan\b",
    r"^(?:yes,?\s+)?build\s+(?:a|a\s+new)\s+plan$",                     # the chip "Yes, build a plan"
)
# A sentence that invites the user (would you like, you can, let's, if you have, ...) or starts with an offer verb.
MIP_NEW_PLAN_OFFER_CUE_PATTERNS = (
    r"\b(?:would you like|would you want|do you want|you'd like|you would like|you want to|you can|you could|"
    r"you may|you might|feel free|let'?s|let us|shall (?:we|i)|should we|i can help|i could help|happy to help|"
    r"i'd be glad|we can|we could|ready to|whenever you|if you have|if you've got|if there'?s|if there is|is there|"
    r"are there|do you have|have you got|tell me|share with me)\b",
    r"^(?:yes,?\s+|or\s+)?(?:want to|start|build|create|begin|work on|tackle|share|pick|choose|try)\b",
)
# Words about this chat's own MIP ("this step", "your plan", "your improvement plan", "step 2", its title): such a
# text is not a new offer.
MIP_NEW_PLAN_THIS_MIP_PATTERN = (r"\b(?:this|the|your|these|that|each|every)\s+(?:\d+\s+)?(?:steps?|"
                                 r"(?:improvement\s+)?plan|mip|week|actions?|objective|goal|check-?ins?)\b|"
                                 r"\b(?:step|week)\s+\d|\bthismip\b")
MIP_NEW_PLAN_TITLE_PLACEHOLDER = 'thismip'
# A reply that mentions a new chat is kept whole: it points to where a new plan goes (New chat in the menu).
MIP_NEW_PLAN_OFFER_KEEP_MARKER = 'new chat'

# ── MIP check-in messages (chatbot/services/mip/check_in_messages.py) ────────
# extra_content key of a saved check-in message: the rule code it asked (e.g. ASK_START_DATE).
MIP_CHECK_IN_KEY = 'check_in'
# CompanyBot.other_params.mip key: route of the bot that writes the check-in messages.
MIP_CHECK_IN_BOT_ROUTE_KEY = 'check_in_bot_route'
# The writer bot's tool and its argument (chatbot/scripts/bot_setup/mip_check_in_bot.py).
MIP_CHECK_IN_TOOL = 'write_check_in'
MIP_CHECK_IN_TOOL_MESSAGE = 'message'
MIP_CHECK_IN_CALL_KIND = 'mip_check_in'   # gateway metadata call_kind and usage log label
# Where a sent check-in's text came from.
MIP_CHECK_IN_SOURCE_WRITER = 'writer'
MIP_CHECK_IN_SOURCE_TEMPLATE = 'template'
MIP_CHECK_IN_MAX_CHARS = 400              # a longer writer message falls back to the rule template
MIP_CHECK_IN_PREVIOUS_LIMIT = 5           # earlier check-ins of the MIP shown to the writer
MIP_CHECK_IN_CONVERSATION_LIMIT = 12      # latest chat messages shown to the writer
MIP_CHECK_IN_MESSAGE_CHARS = 500          # each chat message is cut to this length
MIP_CHECK_IN_STEPS_LIMIT = 10             # action steps listed for the writer
MIP_CHECK_IN_STEP_CHARS = 200             # each action step is cut to this length

# ── Story context pushed to Mitra in the POST (chatbot/services/mip/story_context.py) ──
# The summary bot's tool and its four lists (chatbot/scripts/bot_setup/mip_summary_bot.py).
MIP_STORY_SUMMARY_TOOL = 'submit_tracking_summary'
MIP_STORY_SUMMARY_CALL_KIND = 'mip_story_summary'   # gateway metadata call_kind and usage log label
MIP_STORY_SUMMARY_TIMEOUT_SECONDS = 30               # the user waits on the loader while the bot runs
MIP_STORY_SUMMARY_ITEMS_LIMIT = 5                    # items kept per summary list (the bot's own contract)
MIP_STORY_CONVERSATION_LIMIT = 300                   # newest chat messages the summary bot reads
MIP_STORY_USER_MESSAGE_CHARS = 2000                  # the user's messages are cut to this length
MIP_STORY_SAATHI_MESSAGE_CHARS = 500                 # Saathi's replies are cut to this length
# Safety ceilings for the plan fields; far above real plans, they only stop a broken row from making a huge POST.
MIP_STORY_STEPS_LIMIT = 30
MIP_STORY_INDICATORS_LIMIT = 20
MIP_STORY_ITEM_CHARS = 500                           # each step text and success indicator
MIP_STORY_TEXT_CHARS = 2000                          # goal and objective
MIP_STORY_TITLE_CHARS = 255                          # Mip.title column length
MIP_STORY_REMOVED = '[removed]'                      # stands in for an email address or phone number
# Phone numbers differ in length by country, so no digit count is exact. A number with a "+" country prefix is always
# one; without it, a run needs this many digits (Indian mobiles have 10, landlines with the STD code 10-11).
MIP_STORY_PHONE_MIN_DIGITS = 7
MIP_STORY_PHONE_ALWAYS_DIGITS = 10                   # from this many digits a run is a phone number, however it is grouped
MIP_STORY_PHONE_MIN_DIGITS_WITH_PLUS = 5

# ── Open-story endpoint, POST /api/mip/<id>/story/open/ (chatbot/services/mip/story_open.py) ──
# The code of an error response; the frontend branches on it, so these are part of its contract.
MIP_STORY_OPEN_NOT_FOUND = 'MIP_NOT_FOUND'      # 404: no such MIP, or not the caller's
MIP_STORY_OPEN_NOT_COMPLETED = 'MIP_NOT_COMPLETED'      # 409: the report needs a completed MIP
MIP_STORY_OPEN_NOT_AVAILABLE = 'STORY_NOT_AVAILABLE'    # 409: report off for the company, or no session to reopen
MIP_STORY_OPEN_PROVIDER_DOWN = 'MITRA_UNAVAILABLE'      # 503: Mitra failed or isn't configured; nothing saved
MIP_STORY_OPEN_ERRORS = {   # code: (HTTP status, error text)
    MIP_STORY_OPEN_NOT_FOUND: (404, 'MIP not found.'),
    MIP_STORY_OPEN_NOT_COMPLETED: (409, 'The report is available once the MIP is completed.'),
    MIP_STORY_OPEN_NOT_AVAILABLE: (409, 'The report is not available for this MIP.'),
    MIP_STORY_OPEN_PROVIDER_DOWN: (503, 'The report service is not reachable right now. Please try again.'),
}

# ── Celebratory report in the chat (chatbot/services/mip/story_chat.py) ──
# extra_content.redirect of the bot message that carries the report button: {mip_id, provider, action}.
# saathi-frontend shows a "celebratory report" button for it, whose tap calls the open-story endpoint above. Same shape
# as the local dev-tools/post-story-link script, with mip_ids next to it.
MIP_REDIRECT_KEY = 'redirect'
MIP_REDIRECT_MIP_ID_KEY = 'mip_id'
MIP_REDIRECT_PROVIDER_KEY = 'provider'
MIP_REDIRECT_ACTION_KEY = 'action'
MIP_STORY_ACTION_START = 'START'         # no report yet (or the user declined it before)
MIP_STORY_ACTION_CONTINUE = 'CONTINUE'   # the report was started and left before it was generated
MIP_STORY_ACTION_EDIT = 'EDIT'           # the report is generated and the user wants to make changes
# Chips of the "make changes?" question about a generated report (written in English, translated).
MIP_STORY_CHIP_MAKE_CHANGES = 'Make changes'
MIP_STORY_CHIP_NO_THANKS = 'No, thanks'
# Internal extra_content key on the completion reply that offers the report: {mip_id, code, chips, text}. Set by
# complete_mip, read by common_handler (story_chat.apply_report_offer), which adds the text to the reply, tags the
# saved row with the rule code and counts the ask; never sent to the client or saved.
MIP_REPORT_OFFER_KEY = '_report_offer'

# ── Story sync: Mitra's GET → MipStory and the report card (chatbot/services/mip/story_sync.py) ──
# extra_content of the report card, the one chat message per MIP that holds the report's downloads:
# {download, mip_ids, mip_report: {mip_id}, mip_indicator}. saathi-frontend shows it as the report card.
MIP_REPORT_KEY = 'mip_report'
MIP_REPORT_MIP_ID_KEY = 'mip_id'
# extra_content of the "report updated" line that follows the card when its downloads change: {mip_ids, download,
# mip_report_update: {mip_id}}. It repeats the new downloads, so they are at the bottom of a long chat; it is not
# the card (no mip_report), and the plan's file name is never taken from it.
MIP_REPORT_UPDATE_KEY = 'mip_report_update'
MIP_REPORT_DOWNLOAD_KEY = 'mip_report_download'  # a reply that gives the report's files again, when asked
# extra_content of the status lines the sync posts before the report card exists: {mip_ids, mip_report_status:
# {mip_id, line}}. `line` is what was said, so the next sync posts a line only when the state changed. The frontend
# reads BEING_PREPARED (src/constants/dynamic-chat.js) to ask again until the card is there: keep the value the same.
MIP_REPORT_STATUS_KEY = 'mip_report_status'
MIP_REPORT_STATUS_LINE_KEY = 'line'
MIP_REPORT_LINE_ANSWERS_SAVED = 'ANSWERS_SAVED'    # the user left Mitra with answers saved (story 2107)
MIP_REPORT_LINE_BEING_PREPARED = 'BEING_PREPARED'  # Mitra's chat is done, the report (its PDF) isn't there yet
# MipStory.files key next to "pdf" / "docx": Mitra's story.updated_at for the saved story, compared with the next GET's.
MIP_STORY_FILE_SOURCE_UPDATED_AT = 'source_updated_at'
MIP_STORY_URL_PREFIXES = ('http://', 'https://')   # a file URL from Mitra is used only when it starts with one of these
# Values in Mitra's GET response (plan/mitra-api-structure, get-session-details).
MITRA_STORY_STAGE_PENDING = 'PENDING'
MITRA_STORY_STAGE_COMPLETED = 'COMPLETED'   # the story is final (Mitra: use this, not session_status)
MITRA_SESSION_STATUS_COMPLETED = 'COMPLETED'
# Mitra's session_status values that mean the user has answered something and left (STARTED and null mean nothing yet).
MITRA_SESSION_STATUSES_ANSWERED = ('IN_PROGRESS', 'PAUSED', 'RESUME')
MITRA_MEDIA_TYPE_PDF = 'application/pdf'
MITRA_MEDIA_TYPE_DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
# sync_story's state: what Saathi knows about the report after the sync.
MIP_STORY_SYNC_NONE = 'NONE'                 # no report started
MIP_STORY_SYNC_DECLINED = 'DECLINED'
MIP_STORY_SYNC_IN_PROGRESS = 'IN_PROGRESS'   # started; the story isn't final in Mitra
MIP_STORY_SYNC_PREPARING = 'PREPARING'       # the Mitra chat is completed, the story isn't final yet
MIP_STORY_SYNC_GENERATED = 'GENERATED'
MIP_STORY_SYNC_UPDATED = 'UPDATED'           # generated, and changed in Mitra since the last sync
# sync_story's error codes (nothing was changed).
MIP_STORY_SYNC_ERROR_MIP_NOT_FOUND = 'MIP_NOT_FOUND'   # no such MIP, or not the caller's: Mitra isn't called
MIP_STORY_SYNC_ERROR_NOT_CONFIGURED = 'NOT_CONFIGURED'   # a MITRA_* setting or the token is missing: no call made
MIP_STORY_SYNC_ERROR_UNAUTHORIZED = 'UNAUTHORIZED'       # Mitra 401
MIP_STORY_SYNC_ERROR_FORBIDDEN = 'FORBIDDEN'             # Mitra 403: the session is another user's
MIP_STORY_SYNC_ERROR_NOT_FOUND = 'NOT_FOUND'             # Mitra 404: no such session
MIP_STORY_SYNC_ERROR_UNAVAILABLE = 'UNAVAILABLE'         # timeout, no connection, 5xx or another 4xx
MIP_STORY_SYNC_ERROR_BAD_RESPONSE = 'BAD_RESPONSE'       # Mitra answered, but not in the agreed shape
MIP_STORY_SYNC_ERROR_DATABASE = 'DATABASE_ERROR'         # saving failed; everything was rolled back
# The sync when a chat's history loads (story_sync.sync_chat_stories).
MIP_STORY_SYNC_TIMEOUT_SECONDS = 2      # Mitra's GET on chat open; the frontend's "is a check-in due?" call waits 3 s
MIP_STORY_SYNC_THROTTLE_SECONDS = 10    # at most one Mitra GET per MIP in this time (the history loads after each reply)
MIP_STORY_SYNC_CACHE_PREFIX = 'mip:story_sync:'   # + the MIP id; the throttle's cache key
MIP_STORY_SYNC_QUIET_SECONDS = 5       # no sync while the chat's newest message is younger: the reload after a reply
# Mitra's failed calls are counted in the cache (chatbot/services/mip/mitra_client.py); the COUNT-th failure within the
# window writes one ERROR line (error.log, Sentry). 403 and 404 are one user's session: not counted.
MITRA_FAILURE_ALERT_COUNT = 5
MITRA_FAILURE_ALERT_WINDOW_SECONDS = 600
MITRA_FAILURE_CACHE_KEY = 'mitra:failures'
MITRA_FAILURE_UNCOUNTED_STATUSES = (403, 404)
# ── Mitra client (chatbot/services/mip/mitra_client.py) ──────────────────────
# Names fixed by Mitra's contract; a change here changes how the token and session are handed over.
MITRA_FLOW_PARAM = 'flow'
MITRA_ACCESS_TOKEN_PARAM = 'accToken'
MITRA_REFRESH_TOKEN_PARAM = 'refToken'
MITRA_LANGUAGE_PARAM = 'preferred_language'
MITRA_SESSION_PARAM = 'sessionId'
MITRA_MAX_ERROR_DETAIL_LENGTH = 200
# Anything shaped like a JWT in Mitra's error text is masked, even when it isn't this request's token.
MITRA_JWT_LIKE_RE = re.compile(r'eyJ[\w%+/=-]*\.[\w%+/=.-]*')
# start_mip_story's "result" values.
MIP_TOOL_RESULT_LINK = 'link'                      # the reply carries the report button
MIP_TOOL_RESULT_DECLINED = 'declined'              # saved: no more report reminders for this MIP
MIP_TOOL_RESULT_REPORT_EXISTS = 'report_exists'    # the report is generated: ask whether to make changes
MIP_TOOL_RESULT_REPORT_DOWNLOAD = 'report_download'  # the downloads of the finished report follow the reply
MIP_TOOL_RESULT_REPORT_PREPARING = 'report_preparing'  # the report is final but has no PDF yet
MIP_TOOL_RESULT_REPORT_OFF = 'report_off'          # the report is off for the company (other_params.mip.story_provider)
MIP_TOOL_RESULT_NOT_COMPLETED = 'not_completed'    # the report needs a completed MIP
MIP_TOOL_NEXT_STORY_LINK = (
    "Reply with the message word for word, in the chat's language, as your whole reply: the link Saathi shows "
    'below it opens the report. Add nothing about how or where the report is made. Then call respond_to_user with '
    'quick_reply_chips [].'
)
MIP_TOOL_NEXT_STORY_DECLINED = (
    "Saved: Saathi won't remind the user about this MIP's report any more. Reply with the message word for word, in "
    "the chat's language. Then call respond_to_user with quick_reply_chips []."
)
MIP_TOOL_NEXT_STORY_DOWNLOAD = (
    "Reply with the message word for word, in the chat's language, as your whole reply: Saathi shows the download "
    'below it. Never write a link or a file name.'
)
MIP_TOOL_NEXT_STORY_PREPARING = "Nothing to download yet. Reply with the message word for word, in the chat's language."
MIP_TOOL_NEXT_STORY_REPORT_EXISTS = (
    "Nothing changed: the report is already made. Reply with the message word for word, in the chat's language; "
    f'Saathi adds the chips "{MIP_STORY_CHIP_MAKE_CHANGES}" and "{MIP_STORY_CHIP_NO_THANKS}". If the user then '
    'wants changes, call start_mip_story with make_changes true; if not, reply briefly and warmly, with no tool.'
)
MIP_TOOL_NEXT_STORY_REPORT_KEPT = (
    "Nothing changed: the report is already made and can't be removed here. Reply with the message word for word, in "
    "the chat's language, and nothing else about the report. Then call respond_to_user with quick_reply_chips []."
)
MIP_TOOL_NEXT_STORY_REPORT_OFF = (
    "Nothing was offered: the report can't be made here. Reply with the message, in the chat's language, and offer "
    'only what the user can still do in this chat. Never promise the report for later. No chips about the report.'
)
MIP_TOOL_NEXT_STORY_NOT_COMPLETED = (
    "No report yet: it needs a completed MIP. Reply with the message word for word, in the chat's language. If the "
    'user says the MIP is complete, the Completion rules apply. Then call respond_to_user with quick_reply_chips [].'
)

# ── MIP check-ins sent when a chat opens (chatbot/services/mip/due_check_ins.py, BE-05) ──
# The chat-history API (GET /api/companychat/?session=) sends due check-ins only on its first page and
# only when the chat's latest message is older than this: the frontend also calls that API 0.6 s after
# every bot reply (to read the reply's id) and from the feedback modal, and must not get a check-in then.
CHAT_HISTORY_SESSION_PARAM = 'session'
MIP_DUE_CHECK_QUIET_SECONDS = 300
# The WebSocket consumer waits this long for the chat-open check-in task before it saves and answers the
# user's message, so the check-in comes first in the chat and in the LLM history.
MIP_DUE_CHECK_WAIT_SECONDS = 20
# A client that sends ?mip_check_ins=socket to the history API gets no check-in written there: the response says
# whether one is due (mip_check_in_due) and gives the chat's newest message id (latest_message_id), and the client
# opens the WebSocket, whose authenticate queues the check-in task. Without the parameter the API writes it (old
# clients).
CHAT_HISTORY_CHECK_INS_PARAM = 'mip_check_ins'
CHAT_HISTORY_CHECK_INS_SOCKET = 'socket'
CHAT_HISTORY_CHECK_IN_DUE_KEY = 'mip_check_in_due'
CHAT_HISTORY_LATEST_ID_KEY = 'latest_message_id'
# Sent to the socket when the check-in task ends (also when it sent nothing or failed), so the client stops showing
# that a check-in is coming: {"source": "system", "error": false, "event": ..., "count": n}. The task sends it
# through the channel layer with its own message type, handled by AsyncBaseConsumer.mip_check_ins_done.
WS_EVENT_MIP_CHECK_INS_DONE = 'mip_check_ins_done'
WS_CHANNEL_TYPE_MIP_CHECK_INS_DONE = 'mip.check_ins_done'
# The saved CompanyChat id of a bot message, in the `text` of its (last) WebSocket frame
WS_CHAT_ID_KEY = 'chat_id'
# Keys on a check-in's channel-layer event (next to "type", never sent to the client): the chat and profile it was
# written for. The socket drops it when it now serves another chat (AsyncBaseConsumer._check_in_is_for_this_chat).
WS_CHANNEL_SESSION_KEY = 'session_id'
WS_CHANNEL_PROFILE_KEY = 'profile_id'
# The check-in task logs a warning when it waited longer than this in the Celery queue, and sends nothing (claims
# nothing, so the check-in stays due for the next opening) when it waited longer than the max: by then the client
# has stopped waiting for it, and it would land in the conversation the user started meanwhile.
MIP_CHECK_IN_QUEUE_WAIT_WARN_SECONDS = 5
MIP_CHECK_IN_MAX_QUEUE_WAIT_SECONDS = 20
# A check-in claimed less than this long ago whose message is not saved yet is being written by another socket's task
# (a second tab, or the page before a reload). The history API then still says the chat is due, and that client's
# task waits for the message (checking every MIP_CHECK_IN_WRITING_POLL_SECONDS) and counts it in its done frame, so
# the client loads it. Long enough for the writer's timeout, the translation and the save.
MIP_CHECK_IN_WRITING_SECONDS = 25
MIP_CHECK_IN_WRITING_POLL_SECONDS = 0.5

# ── MIP admin (chatbot/admin/mip_admin.py, chatbot/filter/mip_filters.py) ────
MIP_ADMIN_EXPORT_FILENAME = 'mips.xlsx'
ADMIN_DATE_RANGE_FILTER_TEMPLATE = 'admin/filters/date_range_filter.html'
ADMIN_TEXT_INPUT_FILTER_TEMPLATE = 'admin/filters/text_input_filter.html'
# A stored file URL is shown as a link only when it starts with one of these.
ADMIN_SAFE_LINK_PREFIXES = ('http://', 'https://')
# Keys inside each MipStory.captured_elements item ({"text", "source", "original_text"?}).
MIP_STORY_ELEMENT_TEXT = 'text'
MIP_STORY_ELEMENT_SOURCE = 'source'
# Query parameters of the MIP list filters (ID boxes, company).
MIP_FILTER_PARAM_MIP_ID = 'mip_id'
MIP_FILTER_PARAM_USER_ID = 'user_id'
MIP_FILTER_PARAM_SESSION_ID = 'session_id'
MIP_FILTER_PARAM_EXTERNAL_SESSION_ID = 'external_session_id'
MIP_FILTER_PARAM_COMPANY = 'company'

# ── Admin created-date dropdown (chatbot/filter/custom_date_from_filter.py) ──
# Option values of the dropdown; the script in chatbot/templates/admin/filter.html acts on them.
ADMIN_DATE_OPTION_CLEAR = 'created_at'
ADMIN_DATE_OPTION_TODAY = 'today'
ADMIN_DATE_OPTION_YESTERDAY = 'yesterday'
ADMIN_DATE_OPTION_LAST_WEEK = 'last_week'
ADMIN_DATE_OPTION_LAST_7_DAYS = 'last_seven_days'
ADMIN_DATE_OPTION_LAST_30_DAYS = 'last_thirty_days'
ADMIN_DATE_OPTION_LAST_MONTH = 'last_month'
ADMIN_DATE_OPTION_SPECIFIC_DATES = 'select_date'
ADMIN_DATE_OPTION_ON_DATE = 'on_date'

# ── TTS pronunciations (chatbot/utils/audio_provider_utils.py apply_tts_pronunciations) ──
# Key in a TextToSpeech Voice row's other_params: {term: spoken form}, e.g. {"MIP": "M I P"}. Only the text
# sent to the TTS provider changes; the shown and saved message keeps the term as written.
TTS_PRONUNCIATIONS_KEY = 'tts_pronunciations'
# A term is 1 to this many ASCII letters or digits; longer or other terms are skipped.
TTS_PRONUNCIATION_TERM_MAX_LENGTH = 32
# Longest spoken form allowed; longer ones are skipped.
TTS_PRONUNCIATION_VALUE_MAX_LENGTH = 100
