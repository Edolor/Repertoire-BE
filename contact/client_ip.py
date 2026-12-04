"""Find the visitor's IP behind Cloudflare and nginx."""


def client_ip(request):
    """Return the address of the person making the request.

    Cloudflare sets CF-Connecting-IP to the real visitor. nginx forwards it,
    and REMOTE_ADDR is only the proxy, so it is the last resort.
    """
    meta = request.META
    for header in ("HTTP_CF_CONNECTING_IP", "HTTP_X_REAL_IP"):
        value = meta.get(header, "").strip()
        if value:
            return value[:64]
    return meta.get("REMOTE_ADDR", "")[:64] or None
