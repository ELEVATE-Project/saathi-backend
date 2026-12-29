"""
Endpoint paths of external services, each with the env variable that overrides it. Hosts stay in
shikshalokam_mohini/settings.py, which imports these names so that code reads them as settings.<NAME>. Holds Mitra's paths so far; other services' paths are still in their own modules.

The env is read when this module is first imported, so .env must be loaded by then (settings.py loads it first).
It imports nothing from chatbot or Django.
"""
import os

# Mitra (chatbot/services/mip/mitra_client.py). The defaults are Mitra's agreed paths.
MITRA_CREATE_SESSION_API_PATH = (os.getenv('MITRA_CREATE_SESSION_API_PATH') or '').strip() or '/api/external/create-chat-session/'
MITRA_SESSION_API_PATH = (os.getenv('MITRA_SESSION_API_PATH') or '').strip() or '/api/external/chat-session/'
# The Mitra web app's login page, where the user is sent (not an API).
MITRA_FE_LOGIN_PATH = (os.getenv('MITRA_FE_LOGIN_PATH') or '').strip() or '/sso-mitra'
