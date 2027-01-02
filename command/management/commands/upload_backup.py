import hashlib
import io
import sys
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from gdstorage.storage import GoogleDriveStorage
from googleapiclient.http import MediaIoBaseUpload

FOLDER = "Site backups"
FOLDER_TYPE = "application/vnd.google-apps.folder"
KEEP = timedelta(days=30)


def drive():
    # Only the sign-in is borrowed. Saving through the storage class would
    # make the file readable by anyone with its link, as site images are.
    return GoogleDriveStorage()._drive_service


def folder_id(service):
    found = service.files().list(
        q=f"name = '{FOLDER}' and mimeType = '{FOLDER_TYPE}' and 'me' in owners and trashed = false",
        fields="files(id)",
    ).execute()["files"]
    if found:
        return found[0]["id"]
    return service.files().create(
        body={"name": FOLDER, "mimeType": FOLDER_TYPE}, fields="id"
    ).execute()["id"]


class Command(BaseCommand):
    help = (
        "Store an already encrypted backup, read from standard input, in "
        "Google Drive, and delete the ones older than 30 days. With --share, "
        "only let a Google account read the folder, and print its link."
    )

    def add_arguments(self, parser):
        what = parser.add_mutually_exclusive_group(required=True)
        what.add_argument("--name", help="File name to store it under.")
        what.add_argument("--share", metavar="EMAIL")

    def handle(self, *args, name, share, **opts):
        service = drive()
        if share:
            folder = folder_id(service)
            service.permissions().create(
                fileId=folder,
                body={"type": "user", "role": "reader", "emailAddress": share},
                sendNotificationEmail=False,
            ).execute()
            self.stdout.write(f"https://drive.google.com/drive/folders/{folder}")
            return

        data = sys.stdin.buffer.read()
        # The server holds visitors' messages and keys. Nothing readable leaves it.
        if not data.startswith(b"age-encryption.org/v1\n"):
            raise CommandError("not an encrypted backup, so not uploaded")
        folder = folder_id(service)
        stored = service.files().create(
            body={"name": name, "parents": [folder]},
            media_body=MediaIoBaseUpload(io.BytesIO(data), "application/octet-stream"),
            fields="md5Checksum",
        ).execute()
        if stored["md5Checksum"] != hashlib.md5(data).hexdigest():
            raise CommandError("Google Drive stored something else than was sent")

        # Only reached after a good upload, so old copies never run out.
        before = (timezone.now() - KEEP).strftime("%Y-%m-%dT%H:%M:%S")
        old = service.files().list(
            q=f"'{folder}' in parents and 'me' in owners and createdTime < '{before}'",
            fields="files(id)",
        ).execute()["files"]
        for item in old:
            service.files().delete(fileId=item["id"]).execute()
        self.stdout.write(f"stored {name}, {len(data)} bytes, deleted {len(old)} old")
