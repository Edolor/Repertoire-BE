from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from .authentication import CloudflareAccessAuthentication


class ConsoleAPIView:
    """Mix into every console view, ahead of the DRF base class.

    Only the owner, signed in through Cloudflare Access, gets through.
    No throttling: Access already stands in front of these routes.
    """

    authentication_classes = [CloudflareAccessAuthentication]
    permission_classes = [IsAdminUser]
    throttle_classes = []


class WhoAmIView(ConsoleAPIView, APIView):
    def get(self, request):
        return Response({"email": request.user.email})
