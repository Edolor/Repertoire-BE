"""Remembered links for the banners on Google Drive.

Drive finds a file by name, so asking the storage for a URL is a network
search every time. A file's link does not change, so each one is looked up
once and kept.
"""
from hashlib import sha256

from django.core.cache import caches


def _key(name):
    # Hashed because a file name may hold spaces, which cache keys may not.
    return sha256(name.encode()).hexdigest()


def banner_urls(honours):
    """Map each banner's stored name to its URL, asking Drive only for new ones."""
    cache = caches["banner_urls"]
    banners = {h.banner.name: h.banner for h in honours if h.banner}
    known = cache.get_many([_key(name) for name in banners])
    urls = {}
    for name, banner in banners.items():
        url = known.get(_key(name))
        if url is None:
            url = banner.url
            # A file Drive cannot find is asked for again next time. Each URL
            # is kept as it arrives, so an error part way loses nothing.
            if url is not None:
                cache.set(_key(name), url)
        urls[name] = url
    return urls


def forget_banner_url(name):
    caches["banner_urls"].delete(_key(name))
