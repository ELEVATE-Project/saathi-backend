"""
Settings for the backend test suite.

Run from the project directory (see scripts/run_tests.py):
    uv run --frozen python scripts/run_tests.py

Differences from settings.py:
- Sentry is off (SENTRY_DSN is dropped before settings.py calls sentry_sdk.init), so test
  errors are never reported.
- Logs are discarded instead of written to logs/*.log (assertLogs still sees them).
- Channels uses the in-memory layer, so tests need no Redis.
- The POSTGRES_SCHEMAS schemas are created on the test database before migrations run.
  Some tables live outside `public` (e.g. shikshalokam."bot_vernacular"), and only the
  prepare_db / create_schemas commands create those schemas, not the migrations.
"""
import os

os.environ.pop('SENTRY_DSN', None)

from django.db.backends.signals import connection_created  # noqa: E402

from .settings import *  # noqa: F401,F403,E402

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {'null': {'class': 'logging.NullHandler'}},
    'loggers': {'django': {'handlers': ['null'], 'level': 'INFO', 'propagate': False}},
}

CHANNEL_LAYERS = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}

_TEST_SCHEMAS = [s.strip() for s in (os.getenv('POSTGRES_SCHEMAS') or 'shikshalokam').split(',') if s.strip()]


def _create_test_schemas(sender, connection, **kwargs):
    """Create the extra schemas, only ever on a test_* database."""
    if connection.vendor != 'postgresql' or not str(connection.settings_dict.get('NAME') or '').startswith('test_'):
        return
    with connection.cursor() as cursor:
        for schema in _TEST_SCHEMAS:
            cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')


connection_created.connect(_create_test_schemas, dispatch_uid='saathi_test_schemas')
