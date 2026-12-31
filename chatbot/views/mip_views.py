"""MIP endpoints for the signed-in user (the logic lives in chatbot/services/mip/)."""
from rest_framework.response import Response
from rest_framework.views import APIView

from chatbot.chat_auth import IsVerifiedCaller, VerifiedTokenAuthentication
from chatbot.constants.constants import MIP_STORY_OPEN_ERRORS, MIP_STORY_OPEN_NOT_FOUND
from chatbot.models import Profile
from chatbot.services.mip.story_open import StoryOpenResult, open_story


class MipStoryOpenView(APIView):
    """
    POST /api/mip/<pk>/story/open/: the Mitra URL for the caller's report on this MIP, as {"url"}, or
    {"code", "error"} with 404 / 409 / 503 (constants.MIP_STORY_OPEN_ERRORS). No body is read. The caller's refresh
    token is read from the X-refresh-token header (optional; without it the URL has an empty refToken). The Origin header
    tells which Saathi domain Mitra sends the user back to. The URL holds both login tokens, so the response is never
    cached and the page sends no referrer.
    """
    authentication_classes = [VerifiedTokenAuthentication]
    permission_classes = [IsVerifiedCaller]

    def post(self, request, pk):
        profile = Profile.objects.only('id', 'userid').filter(userid=request.user.user_id).first()
        if profile is None:
            result = StoryOpenResult(code=MIP_STORY_OPEN_NOT_FOUND)
        else:
            refresh_token = (request.headers.get('X-refresh-token') or '').strip() or None
            result = open_story(pk, profile, request.auth, refresh_token, request.headers.get('Origin'))
        if result.url:
            response = Response({'url': result.url})
        else:
            http_status, error = MIP_STORY_OPEN_ERRORS[result.code]
            response = Response({'code': result.code, 'error': error}, status=http_status)
        response['Cache-Control'] = 'no-store'
        response['Referrer-Policy'] = 'no-referrer'
        return response
