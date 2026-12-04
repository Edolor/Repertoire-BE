"""Find the visitor's IP behind Cloudflare and nginx."""
import ipaddress


def _valid(value):
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def client_ip(request):
    """Return the address of the person making the request.

    Cloudflare sets CF-Connecting-IP to the real visitor and overwrites any
    copy the visitor sends. REMOTE_ADDR is only the proxy, so it is the
    fallback. Anything that is not an IP address is ignored.
    """
    meta = request.META
    return _valid(meta.get("HTTP_CF_CONNECTING_IP", "")) or _valid(meta.get("REMOTE_ADDR", ""))
