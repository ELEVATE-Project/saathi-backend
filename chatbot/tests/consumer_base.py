"""
Base class for WebSocket consumer tests: drives the real ws/common/ middleware stack
(cookies, sessions, auth, as in shikshalokam_mohini/asgi.py) with Elevate, the JWT
decode and Celery mocked.
"""
import asyncio
import json
from unittest.mock import AsyncMock, patch

from asgiref.sync import sync_to_async
from channels.auth import AuthMiddlewareStack
from channels.routing import URLRouter
from channels.sessions import CookieMiddleware, SessionMiddleware
from channels.testing import WebsocketCommunicator
from django.core.management import call_command
from django.test import TransactionTestCase

import chatbot.routing
from chatbot.consumers.async_consumer import AsyncSocketConsumer
from chatbot.models import ChatSession, CompanyChat
from chatbot.tests.fixtures import (
    PROFILE_BOT_ROUTE, PROFILE_FLOW, SAATHI_BOT_ROUTE, SAATHI_FLOW, make_bot, make_company, make_flow,
    make_profiles,
)

WS_PATH = '/ws/common/'
CLIENT_IP = '203.0.113.9'
TIMEOUT = 3


def ws_application():
    """The websocket branch of asgi.application (without the Origin check, which tests don't send)."""
    return AuthMiddlewareStack(
        CookieMiddleware(SessionMiddleware(URLRouter(chatbot.routing.websocket_urlpatterns)))
    )


class ConsumerTestCase(TransactionTestCase):
    """TransactionTestCase because the consumer's DB calls run through database_sync_to_async."""

    def _fixture_teardown(self):
        # Django's flush only lists tables it finds on the search path, so it misses
        # shikshalokam."bot_vernacular", whose foreign keys then block the TRUNCATE.
        # CASCADE empties it too.
        for db_name in self._databases_names(include_mirrors=False):
            call_command('flush', verbosity=0, interactive=False, database=db_name,
                         reset_sequences=False, allow_cascade=True, inhibit_post_migrate=False)

    def setUp(self):
        self.company = make_company()
        self.bot = make_bot(self.company, SAATHI_BOT_ROUTE)
        self.profile_bot = make_bot(self.company, PROFILE_BOT_ROUTE)
        # As in bot_setup: each chat bot is the main bot of its flow (only those may be opened).
        make_flow(self.bot, SAATHI_FLOW)
        make_flow(self.profile_bot, PROFILE_FLOW)
        self.ai, self.a, self.b = make_profiles()

        self.fetch_elevate = self._patch('chatbot.consumers.async_consumer.fetch_elevate_user',
                                         return_value={'userid': 'mocked'})
        self.upsert_elevate = self._patch('chatbot.consumers.async_consumer.upsert_elevate_profile')
        self.decode_token = self._patch_object(AsyncSocketConsumer, 'handle_access_token',
                                               new=AsyncMock(return_value=None))
        self.flow_task = self._patch('chatbot.consumers.async_consumer.get_flow_response')
        # BE-05: the chat-open MIP check-in task queued after authenticating an existing chat.
        self.mip_task = self._patch('chatbot.consumers.async_consumer.send_due_mip_messages')
        self.title_task = self._patch('chatbot.celery_tasks.title_tasks.generate_session_title')

    def _patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _patch_object(self, obj, name, **kwargs):
        patcher = patch.object(obj, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def login_as(self, profile):
        """The next authenticate is accepted by Elevate as this profile (and the JWT carries its userid)."""
        self.upsert_elevate.return_value = {'profileid': profile.id, 'ums_profile': {'state': 'Test'}}
        self.decode_token.return_value = profile.userid

    def elevate_rejects(self):
        self.upsert_elevate.return_value = {'error': 'unauthorized', 'status_code': 401}

    # ── socket helpers ──────────────────────────────────────────────────────
    async def open_socket(self, cookie_session=None):
        headers = [(b'cookie', f'sessionid={cookie_session}'.encode())] if cookie_session else []
        communicator = WebsocketCommunicator(ws_application(), WS_PATH, headers=headers)
        connected, _ = await communicator.connect()
        self.assertTrue(connected)
        return communicator

    async def authenticate(self, communicator, session_id, bot_route=SAATHI_BOT_ROUTE, flow_name=SAATHI_FLOW):
        await communicator.send_json_to({
            'type': 'authenticate', 'sessionid': session_id,
            'profileid': 999999,  # client-supplied; the server must use Elevate's profile instead
            'route': 'en', 'bot_route': bot_route, 'flow_name': flow_name,
            'address': CLIENT_IP, 'access_token': 'test-token',
        })

    async def send_text(self, communicator, text):
        await communicator.send_json_to({'type': 'message', 'text': text})

    async def next_output(self, communicator):
        """Next ASGI message from the consumer, or None if nothing comes within TIMEOUT."""
        try:
            return await communicator.receive_output(TIMEOUT)
        except asyncio.TimeoutError:
            return None

    async def next_json(self, communicator):
        """Next text frame as JSON, or None (no frame, or the socket was closed)."""
        output = await self.next_output(communicator)
        if not output or output.get('type') != 'websocket.send':
            return None
        return json.loads(output['text'])

    async def chat(self, communicator, text='hello'):
        """Send a message and wait for its echo, which the consumer sends only after it handled the message."""
        await self.send_text(communicator, text)
        return await self.next_json(communicator)

    async def close_socket(self, communicator):
        """Client goes away; runs the consumer's disconnect()."""
        await communicator.disconnect()

    # ── DB helpers (the ORM can't be called directly from async test code) ───
    @staticmethod
    async def get_session(session_id):
        return await sync_to_async(lambda: ChatSession.objects.filter(session=session_id).first())()

    @staticmethod
    async def chat_count(session_id):
        return await sync_to_async(lambda: CompanyChat.objects.filter(session=session_id).count())()

    @staticmethod
    def session_state(session):
        """The fields a foreign client must never change."""
        return {
            'profile_id': session.profile_id, 'user_id': session.user_id, 'language': session.language,
            'other_params': session.other_params, 'session_status': session.session_status,
            'current_step': session.current_step, 'company_bot_id': session.company_bot_id,
        }

    def title_queued_for(self, session_id):
        return any(call.args and call.args[0] == session_id for call in self.title_task.delay.call_args_list)
