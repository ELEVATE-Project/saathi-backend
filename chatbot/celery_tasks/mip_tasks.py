"""
Celery tasks for MIP tracking (Saathi 1.5.0).

send_due_mip_messages (BE-05) is queued by the WebSocket consumer after the authenticate of an
existing chat (chatbot/consumers/async_consumer.py). It sends the chat's due MIP check-ins to that
socket in the chat language and saves them in the chat (chatbot/services/mip/due_check_ins.py). The
chat-history API runs the same check when the frontend loads a chat; the check-in engine's claim
makes sure only one of them sends a given question.
"""
from celery import shared_task

from chatbot.services.mip.due_check_ins import send_due_check_ins


@shared_task
def send_due_mip_messages(session_id, channel_name, language):
    """Send this chat's due MIP check-ins to its socket. Returns how many were saved."""
    return send_due_check_ins(session_id, language=language, channel_name=channel_name)
