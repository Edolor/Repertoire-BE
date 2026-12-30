"""Remembered links for the images on Google Drive.

Drive finds a file by name, so asking the storage for a URL is a network
search every time. A file's link does not change, so each one is looked up
once and kept.
"""
from hashlib import sha256

from django.core.cache import caches
from rest_framework import serializers


def _key(name):
    # Hashed because a file name may hold spaces, which cache keys may not.
    return sha256(name.encode()).hexdigest()


def drive_urls(files):
    """Map each file's stored name to its URL, asking Drive only for new ones."""
    cache = caches["drive_links"]
    files = {file.name: file for file in files if file}
    known = cache.get_many([_key(name) for name in files])
    urls = {}
    for name, file in files.items():
        url = known.get(_key(name))
        if url is None:
            url = file.url
            # A file Drive cannot find is asked for again next time. Each URL
            # is kept as it arrives, so an error part way loses nothing.
            if url is not None:
                cache.set(_key(name), url)
        urls[name] = url
    return urls


def drive_url(file):
    return drive_urls([file]).get(file.name)


def forget_drive_url(file):
    """Call when a row is saved: that is how a file replaced on Drive under
    the same name gets its new link."""
    if file:
        caches["drive_links"].delete(_key(file.name))


class DriveImageField(serializers.ImageField):
    """An image field that answers with the remembered link."""

    def to_representation(self, value):
        return drive_url(value)
