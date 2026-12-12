"""
MIP pending confirmation (Saathi 1.5.0): the completion day Saathi asked the user to confirm.

complete_mip first records the day here and asks the user; it is saved only when the user's next message
confirms it (chatbot/services/mip/tools.py). The model's tool call alone never completes a MIP.

Forward (additive only: one new nullable column per table, no data rewritten):
  - ALTER TABLE chatbot_mip ADD COLUMN pending_confirmation jsonb NULL
  - the same column on chatbot_historicalmip (simple_history)
Existing rows get NULL; nothing is backfilled.

Reverse (automatic): DROP COLUMN on both tables. Questions waiting for an answer are lost: the user is asked
again the next time they confirm.

Rollback:  python manage.py migrate chatbot 0112_mip_tracking_fields
"""
from django.db import migrations, models

HELP_TEXT = ("The completion day Saathi asked the user to confirm: {end_date, asked_at}. Saved only when the "
             "user's next message confirms it; cleared then, and when the MIP is closed or the claim withdrawn.")


class Migration(migrations.Migration):

    dependencies = [
        ('chatbot', '0112_mip_tracking_fields'),
    ]

    operations = [
        migrations.AddField(
            model_name='historicalmip',
            name='pending_confirmation',
            field=models.JSONField(blank=True, help_text=HELP_TEXT, null=True),
        ),
        migrations.AddField(
            model_name='mip',
            name='pending_confirmation',
            field=models.JSONField(blank=True, help_text=HELP_TEXT, null=True),
        ),
    ]
