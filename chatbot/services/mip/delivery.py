"""
Save, then send, a bot message about a MIP (Saathi 1.5.0). Used for the start-date question sent
after a plan download (common_handler) and for the check-ins sent when a chat opens
(due_check_ins.py).

The steps are the two halves of handle_message.translate_and_send_message with the save in
between: translate the English text and its chips to the chat language (translate_bot_message),
save the bot message in the chat (save_in_company_db, other_params.extra_content), then send it to
the chat's socket (send_bot_message) when there is one. The message is saved first because the
chat shows saved messages when it is opened, so a failed send loses nothing. Each step fails on its
own without stopping the next one.
"""
import logging

from chatbot.celery_tasks.common_chat_tasks import save_in_company_db
from chatbot.celery_tasks.handle_message import send_bot_message, translate_bot_message
from chatbot.constants.constants import EXTRA_CONTENT_KEY, FINISH_REASON_STOP, INITIATED_BY_AI, LOGGER_NAME
from chatbot.models import ChatStatus

logger = logging.getLogger(LOGGER_NAME)


def save_and_send_bot_message(*, message, extra_content, session_id, profile_id, language, company_bot,
                              channel_name=None, step=None, what='MIP message'):
    """
    Translate, save and (with a channel_name) send one bot message. `message` is English;
    `extra_content` is saved and sent with it (its chips translated). `what` names the message in
    the logs. Returns True when the message was saved. Never raises.
    """
    translated_message = None
    try:
        translated_message, extra_content = translate_bot_message(message, language, company_bot, extra_content)
    except Exception:
        logger.exception('[mip] translating the %s failed; saving and sending it in English', what)

    saved = False
    try:
        save_in_company_db(
            session_id=session_id,
            profile_id=profile_id,
            initiated_by=INITIATED_BY_AI,
            message=message,
            chunks=None,
            status=ChatStatus.IN_PROGRESS,
            translated_message=translated_message,
            stage=None,
            other_params={EXTRA_CONTENT_KEY: extra_content},
        )
        saved = True
    except Exception:
        logger.exception('[mip] saving the %s failed', what)

    if channel_name:
        try:
            send_bot_message(channel_name, translated_message or message, FINISH_REASON_STOP, step, extra_content)
        except Exception:
            logger.exception('[mip] sending the %s failed; the chat shows the saved message when it is opened '
                             'again', what)
    return saved
