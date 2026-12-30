"""
Print the context Saathi would push to Mitra for a MIP, with a freshly written tracking summary.

Usage:
    python manage.py show_story_context <mip_id>

It runs the summary bot but calls no Mitra API and saves nothing, not even the call's token usage. Use it to
check the summary for a MIP before anyone opens the story, or for one whose open failed. What was actually
sent for a MIP is in MipStory.generated_summary (Django admin, MIP page).
"""
import json

from django.core.management.base import BaseCommand, CommandError

from chatbot.models import Mip
from chatbot.services.mip.story_context import build_story_context


class Command(BaseCommand):
    help = 'Print the Mitra story context (plan + tracking summary) for a MIP; sends and saves nothing.'

    def add_arguments(self, parser):
        parser.add_argument('mip_id', type=int, help='Mip id (the MIP ID shown in admin)')

    def handle(self, *args, **options):
        mip = Mip.objects.select_related('chat_session__company_bot', 'details').filter(pk=options['mip_id']).first()
        if mip is None:
            raise CommandError(f'No MIP with id {options["mip_id"]}')
        context = build_story_context(mip, track_usage=False)
        self.stdout.write(json.dumps(context, indent=2, ensure_ascii=False))
