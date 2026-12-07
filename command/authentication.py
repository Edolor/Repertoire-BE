import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import APIException, AuthenticationFailed

from .access import AccessDenied, AccessIdentity, team_domain, verify_access_jwt

logger = logging.getLogger(__name__)


class ConsoleNotConfigured(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "console not configured"
    default_code = "console_not_configured"


class CloudflareAccessAuthentication(BaseAuthentication):
    """Signs in the user named by the Cloudflare Access token.

    Staff status is left to the view's IsAdminUser, so a known but
    non-staff account gets a 403 rather than a 401.
    """

    header = "HTTP_CF_ACCESS_JWT_ASSERTION"

    def authenticate(self, request):
        # Local development only: no Cloudflare in front, so trust the
        # configured email. Never honoured with DEBUG off.
        dev_email = settings.COMMAND_DEV_EMAIL if settings.DEBUG else ""
        if dev_email:
            return self._user_for(dev_email), AccessIdentity(email=dev_email, subject="dev")

        # Refuse outright rather than fall open when production is missing
        # its Access settings.
        if not (team_domain() and settings.CF_ACCESS_AUD):
            raise ConsoleNotConfigured()

        token = request.META.get(self.header)
        if not token:
            raise AuthenticationFailed("Cloudflare Access token missing.")
        try:
            identity = verify_access_jwt(token)
        except AccessDenied as exc:
            # The reason only, never the token or any text from it.
            # AccessDenied carries only our own wording or an error type.
            logger.warning("console sign-in refused: %s", exc)
            raise AuthenticationFailed("Cloudflare Access token rejected.")
        return self._user_for(identity.email), identity

    def authenticate_header(self, request):
        # Any value here makes DRF answer 401 instead of 403.
        return "CloudflareAccess"

    def _user_for(self, email):
        # Email uniqueness is case-sensitive in the database, so two rows can
        # differ only in case. Refuse that rather than pick one.
        users = list(
            get_user_model().objects.filter(email__iexact=email, is_active=True)[:2]
        )
        if len(users) != 1:
            raise AuthenticationFailed("No active account for this email.")
        return users[0]
