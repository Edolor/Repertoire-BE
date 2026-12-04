from rest_framework.throttling import ScopedRateThrottle

from .client_ip import client_ip


class ContactThrottle(ScopedRateThrottle):
    """Count contact messages per visitor, not per proxy.

    The default identity is REMOTE_ADDR or the raw X-Forwarded-For header.
    Behind Cloudflare the first is the proxy, so every visitor shared one
    daily limit, and the second can be changed by the sender to skip it.
    """

    def get_ident(self, request):
        return client_ip(request) or super().get_ident(request)
