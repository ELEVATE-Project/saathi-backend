"""
Run the backend test suite with shikshalokam_mohini.test_settings.

From the project directory (settings.py loads .env; the database user needs CREATEDB; with a
local Postgres without SSL, set PG_SSL_MODE=disable):
    uv run --frozen python scripts/run_tests.py                 # all of chatbot.tests
    uv run --frozen python scripts/run_tests.py chatbot.tests.test_mip_due_check_ins -v 2

.env sets DJANGO_SETTINGS_MODULE, and manage.py calls django.setup() before it reads
--settings, so neither the env var nor --settings can choose the test settings. This
script sets them before Django starts.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['DJANGO_SETTINGS_MODULE'] = 'shikshalokam_mohini.test_settings'

from django.core.management import execute_from_command_line  # noqa: E402

args = sys.argv[1:]
if not any(not a.startswith('-') for a in args):
    args = ['chatbot.tests', *args]
execute_from_command_line(['manage.py', 'test', '--noinput', *args])
