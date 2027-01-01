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

# ── MIP story (chatbot/models/mip_models.py MipStory) ───────────────────────
# Error when a story is started or created (IN_PROGRESS / GENERATED) for a MIP that isn't COMPLETED.
MSG_MIP_STORY_NEEDS_COMPLETED_MIP = 'A story can be created only for a completed MIP.'

# ── MIP admin: check-in rule form (chatbot/admin/mip_admin.py) ──────────────
ADMIN_MSG_MIP_RULE_SYNC_NOTE = (
    'Rules whose code is in chatbot/scripts/bot_setup/mip_check_in_rules.py are rewritten by the next '
    'sync_saathi_bot.py --apply, so change those there. A rule with any other code is kept as it is. '
    'The check-in engine schedules every active rule; a change applies from each MIP\'s next question or event.'
)

# ── MIP start date: replies the bot relays when a start date is refused (chatbot/services/mip/start_date.py) ──
MIP_MSG_START_DATE_COMPLETED = ("I understand you'd like to change the start date, but your improvement plan is already "
                                "completed, so its start date can't be changed now.")
# No example date and no ask: the bot asks again in its own words (MIP_TOOL_NEXT_START_DATE_REFUSED).
MIP_MSG_START_DATE_INVALID = "Sorry, I couldn't understand the date in your reply."
# A day before the creation day, at the first start date ({date_given}: the day the user gave, "15 November", with
# the year only when it differs from the creation year; {created_day_month}: "25 November"). It asks again itself.
# Once a start date is saved, the model writes this reply instead.
MIP_MSG_START_DATE_BEFORE_CREATION = ('Oh, it looks like {date_given} is before your improvement plan was created on '
                                      "{created_day_month}. Let's pick {created_day_month} or any day after that. Which "
                                      'day would you like as your start date?')
# ── MIP start date: the acknowledgement the bot relays once a start date is saved (chatbot/services/mip/tools.py) ──
# {title} is Mip.title, {start_date} the date written out ("9 December 2026").
MIP_MSG_START_DATE_SET = "Got it! Your improvement plan starts on {start_date}. I'll check in with you from here."
MIP_MSG_START_DATE_SET_PAST = "Got it! Your improvement plan started on {start_date}. I'll check in with you from here."
MIP_MSG_START_DATE_UNKNOWN = ("That's okay! Since you don't remember the exact date, we'll go with {start_date}, the "
                              "day you created your improvement plan, as the day you started. You can change this date "
                              "anytime before completing your improvement plan. I'll check in with you from here.")
# The one-time help note, its own message right after the first start-date acknowledgement (chatbot/services/mip/help_note.py).
MIP_MSG_HELP_NOTE = ("I'm here to help with your improvement plan anytime. If you face a challenge or have a doubt, "
                     "just ask me.")
# A saved start date is changed only after the user chose "Change it" and then gave a valid date.
MIP_MSG_START_DATE_CHANGED = "Updated! I’ve changed the start date of your improvement plan to **{start_date}**."
# While a start date is saved (given by the user or the creation-day default): an unreadable or impossible date keeps
# it (a real day before the creation day gets a reply the model writes, MIP_TOOL_NEXT_START_DATE_BEFORE_CREATION_*),
MIP_MSG_START_DATE_KEEP_EXISTING = ("I couldn't find a clear date in that, so we'll keep your current start date, "
                                    "**{start_date}**. If you'd like a different day, just tell me the date.")
# after "Change it", "can't remember the day" is no new date: the saved one stays,
MIP_MSG_START_DATE_UNKNOWN_KEEP_EXISTING = ("No problem if you can't remember the exact date. We'll keep your "
                                           "existing start date for now. You can change it later if you remember "
                                           "the date.")
# a valid new date is not saved yet: the user is asked first (chips "Keep it" / "Change it"),
MIP_MSG_START_DATE_CONFIRM_CHANGE = ("The start date of your improvement plan is already set to **{start_date}**. "
                                     "Would you like to change it?")
MIP_MSG_START_DATE_KEPT = "Okay! Your improvement plan will continue with the start date **{start_date}**."
MIP_MSG_START_DATE_ASK_NEW = "Sure! What date would you like to change it to?"
# a guessed new date (e.g. "early next month") is proposed first; only a yes to it saves it ({start_date}: the
# weekday and the day, e.g. "Monday, 4 January 2027"),
MIP_MSG_START_DATE_CONFIRM_GUESS = "Did you mean **{start_date}**?"
# a guessed new date kept on the "Would you like to change it?" question, or sent along with "Change it", is confirmed
# the same way, with this text instead ({start_date}: the day, e.g. "4 January 2027"),
MIP_MSG_START_DATE_CONFIRM_GUESSED_CHANGE = ("So you'd like to change the start date of your improvement plan to "
                                             "**{start_date}**. Is that correct?")
# a new date with no single day ("early January") is never guessed: the user is asked for an exact date ({example}:
# a date a week from today, never the saved one),
MIP_MSG_START_DATE_ASK_EXACT = "Could you share a specific date, such as **{example}**?"
# a day worked out from the user's words that is already the saved date asks for another date ({start_date}: the
# weekday and the day),
MIP_MSG_START_DATE_SAME_AS_SAVED = ("**{start_date}** is already the start date of your improvement plan. What other "
                                    "date would you like to change it to?")
# a date given right after a start-date question that the bot wrote itself (without the tool) is confirmed with the
# change named, never saved directly (tools._question_before_own_reply),
MIP_MSG_START_DATE_CONFIRM_CHANGE_TO = "Do you want to change the start date of your improvement plan to **{start_date}**?"
# and a change that fails to save keeps the old date ({start_date}).
MIP_MSG_START_DATE_UPDATE_FAILED = ("Sorry, I couldn’t update your start date just now. Your existing start date is still "
                                    "**{start_date}**. Please try again in a moment.")
# After the last allowed unusable reply, the creation day is saved as the start date. The MIP was made today:
MIP_MSG_START_DATE_DEFAULTED_TODAY = ("No worries! I still couldn't find a clear date, so I've set your improvement plan "
                                      "to start today (**{start_date}**). You can change it anytime before it's "
                                      "completed. I'll check in with you from here.")
# The same, when the MIP was made on an earlier day (the user came back later): the creation day is named.
MIP_MSG_START_DATE_DEFAULTED = ("No worries! I still couldn't find a clear date, so I've set your improvement plan to "
                                "start on **{start_date}**, the day it was made. You can change it anytime before "
                                "it's completed. I'll check in with you from here.")
# The same two, when the last unusable reply was a real day before the creation day: the real reason is named.
MIP_MSG_START_DATE_DEFAULTED_BEFORE_CREATION_TODAY = (
    "Your improvement plan was created today (**{start_date}**), so I've set today as its start date. You can change "
    "it anytime before it's completed. I'll check in with you from here.")
MIP_MSG_START_DATE_DEFAULTED_BEFORE_CREATION = (
    "Your improvement plan was created on **{start_date}**, so I've set that day as its start date. You can change "
    "it anytime before it's completed. I'll check in with you from here.")
# The same, once the user has said the MIP is complete: the completion date is asked next, so no check-in line.
MIP_MSG_START_DATE_SET_BEFORE_COMPLETION = 'Got it! Your improvement plan started on {start_date}.'
# ── MIP completion, close and step progress: replies the bot relays when a change is refused
# (chatbot/services/mip/completion.py). {end_date} / {start_date} are dates written out ("9 December 2026").
MIP_MSG_COMPLETION_COMPLETED = "Your improvement plan was already completed on {end_date}, so it can't be changed now."
MIP_MSG_COMPLETION_NO_START_DATE = ('Before I save the day you finished your improvement plan, I just need to know the day '
                                    'you started it.')
MIP_MSG_END_DATE_INVALID = "Sorry, I couldn't understand the date in your reply."
# A completion day after today. The user has already finished, so these ask again in plain words: the first when
# they told Saathi on their own, the second when they said it in reply to a check-in (picked in mip/tools.py).
MIP_MSG_END_DATE_FUTURE = ("Since you've already finished your improvement plan, the completion date needs to be today "
                           "or an earlier date. Which day did you finish?")
MIP_MSG_END_DATE_FUTURE_AFTER_CHECK_IN = ("No worries! The date you shared is after today. Since you've already completed "
                                          "your improvement plan, the day you finished would be today or a day before "
                                          "today. Which day did you finish it? An approximate date is fine too.")
MIP_MSG_END_DATE_BEFORE_START = 'It looks like that date is before {start_date}, the day your improvement plan started.'
MIP_MSG_END_DATE_BEFORE_CREATION = 'It looks like that date is before {created_on}, the day your improvement plan was made.'
MIP_MSG_CLOSE_ALREADY_CLOSED = 'Your improvement plan is already marked as not completed.'
MIP_MSG_CLOSE_NO_CHALLENGES = 'Before I close your improvement plan, could you share what got in the way?'
# The reply the bot relays once close_mip closed the MIP (not completed).
MIP_MSG_CLOSED = ("Thank you for letting me know. I understand that things can change, and I appreciate you sharing "
                  "the reason. I won't check in on your improvement plan anymore. If you decide to complete it later, "
                  'you can always come back and let me know.')
MIP_MSG_STEP_UNKNOWN = "Your improvement plan has no step {steps}. It has steps 1 to {count}."
MIP_MSG_COMPLETION_NOT_CLAIMED = "Your improvement plan isn't marked as complete yet."
# The congratulation the bot relays once complete_mip saved the completion date: the day the user gave, or (they
# don't remember it) the day they said it was complete.
MIP_MSG_COMPLETED = "Congratulations on completing your improvement plan on {end_date}! That's a great achievement."
MIP_MSG_COMPLETED_REPORTED_DAY = ("Thanks okay, no worries about the exact date! I've saved {end_date}, the day you told me it was "
                                  'complete, as its completion date. Congratulations on completing your improvement '
                                  'plan!')
# ── MIP check-ins: the completion-date question used when the rule's template can't be used, e.g. it names
# {end_date}, which is never saved while this is asked (chatbot/services/mip/check_in_messages.py) ──
MIP_MSG_CHECK_IN_END_DATE_QUESTION = 'When did you complete your improvement plan? An approximate date is fine.'
# ── MIP bot tools: results the bot gets when a tool can't run (chatbot/services/mip/tools.py) ──
MIP_MSG_TOOL_NOT_ALLOWED = "Sorry, I can't make that change from this chat."
MIP_MSG_TOOL_NO_MIP = "This chat doesn't have an improvement plan yet."
MIP_MSG_TOOL_FAILED = "The change couldn't be saved. Tell the user something went wrong and to try again later."
MIP_MSG_TOOL_NEEDS_USER_REPLY = "Not saved: this needs the user's own confirmation in their next message."
# ── Celebratory report in the chat (chatbot/services/mip/story_chat.py): message catalogue Phase 7 §12-§16,
# [focus area] is left out: like the other messages these say "your improvement plan", with no title and no "MIP".
# Written in English; the reply is translated. ──
# The report offer Saathi adds below the congratulation of the completion reply (§12). §12's opener ("You've
# completed your [title] MIP!") is left out: the congratulation just said it. _FIRST: the user has no report yet.
MIP_MSG_REPORT_OFFER = 'Would you like to create a celebratory report of your journey?'
MIP_MSG_REPORT_OFFER_FIRST = ("Would you like to share a few details about your improvement journey? We'll use them "
                              'to create a report that celebrates your efforts and can be shared to showcase your work.')
# The text above the report link (start_mip_story), one per action; AFTER_DECLINE: §16, a report asked for after
# the user declined it (the link comes at once).
MIP_MSG_STORY_LINK_START = 'Great! Tap the link below to start your celebratory report for your improvement plan.'
MIP_MSG_STORY_LINK_CONTINUE = 'Tap the link below to continue your celebratory report for your improvement plan.'
MIP_MSG_STORY_LINK_EDIT = 'Tap the link below to make changes to your celebratory report for your improvement plan.'
MIP_MSG_STORY_LINK_AFTER_DECLINE = ("Of course! Let's create your celebratory report for your improvement plan. "
                                    'Tap the link below to start.')
MIP_MSG_STORY_DOWNLOAD = ('Your celebratory report for your improvement plan is ready. You can download it '
                          'below.')
MIP_MSG_STORY_REPORT_EXISTS = ("You've already created a celebratory report for your improvement plan. Would you "
                               'like to make changes to it?')
MIP_MSG_STORY_DECLINED = ("That's completely fine. I won't remind you about the celebratory report for this "
                          'improvement plan again. If you change your mind, just ask me anytime.')
MIP_MSG_STORY_REPORT_OFF = "The celebratory report isn't available for your improvement plan right now."
# A refusal of a report that is already made: it stays (not in the message catalogue).
MIP_MSG_STORY_REPORT_KEPT = ("Your celebratory report for your improvement plan is already made, so it stays as it "
                             "is. I won't remind you about it.")
# The report card, posted by the story sync (story_sync.py) once Mitra's report has a PDF, and the line added below
# the chat when an edit in Mitra changed the card's downloads (not in the message catalogue; wording agreed with Vinod).
MIP_MSG_STORY_READY = 'Your celebratory report for your improvement plan is ready! You can download it below.'
MIP_MSG_STORY_UPDATED = ('Your celebratory report for your improvement plan has been updated. You can download the '
                         'latest version below.')
# Status lines the story sync posts before the card (story 2107 "leaving before a story exists"; "being prepared"
# is from the plan, not the message catalogue).
MIP_MSG_STORY_SAVED = ('Your answers are saved. You can continue your celebratory report for your improvement plan '
                       'whenever you like.')
MIP_MSG_STORY_PREPARING = ('Thank you for sharing your improvement journey! Your celebratory report for your '
                           "improvement plan is being prepared. It will appear here in this chat once it's ready.")
MIP_STORY_REPORT_FILE_NAME = '{title} - celebratory report'   # download file name (no extension), translated like the card
# Same words as MIP_CONTEXT_REPORT_NOT_YET_LINE in constants.py (the facts block until the MIP is completed).
MIP_MSG_STORY_NOT_COMPLETED = ("You can create the celebratory report once your improvement plan is completed. When "
                               "you've finished it, tell me here.")
ADMIN_MSG_MIP_RULE_BROKEN_PLACEHOLDER = 'The message has a broken placeholder: {error}.'
ADMIN_MSG_MIP_RULE_UNKNOWN_PLACEHOLDER = 'Placeholders {unknown} are not allowed. Use only {allowed}.'
ADMIN_MSG_MIP_RULE_CHIPS = 'Quick-reply chips must be a list of non-empty strings, e.g. ["Yes", "Not yet"].'
ADMIN_MSG_MIP_RULE_DAY_OFFSETS = 'Day offsets must be a list of whole numbers of 0 or more, e.g. [1, 2, 9].'
