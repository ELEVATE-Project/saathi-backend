from django.db import migrations


def mark_shown(apps, schema_editor):
    """MIPs with a start date had their first acknowledgement before the help note existed: never send them one."""
    Mip = apps.get_model('chatbot', 'Mip')
    Mip.objects.filter(start_date__isnull=False, help_note_shown=False).update(help_note_shown=True)


class Migration(migrations.Migration):

    dependencies = [
        ('chatbot', '0113_mip_completion_invalid_attempts'),
    ]

    operations = [
        migrations.RunPython(mark_shown, migrations.RunPython.noop),
    ]
