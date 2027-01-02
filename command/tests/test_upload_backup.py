import hashlib
import io
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

SEALED = b"age-encryption.org/v1\nsealed"
PATH = "command.management.commands.upload_backup"


class UploadBackupTests(SimpleTestCase):
    def setUp(self):
        self.service = mock.MagicMock()
        self.files = self.service.files.return_value
        self.answer(folders=["folder"], old=[])
        self.files.create.return_value.execute.return_value = {
            "id": "new-folder", "md5Checksum": hashlib.md5(SEALED).hexdigest()}

    def answer(self, folders, old):
        self.files.list.return_value.execute.side_effect = [
            {"files": [{"id": i} for i in folders]}, {"files": [{"id": i} for i in old]}]

    def run_job(self, data=SEALED, **options):
        out = io.StringIO()
        with mock.patch(f"{PATH}.drive", return_value=self.service), \
                mock.patch(f"{PATH}.sys.stdin", mock.Mock(buffer=io.BytesIO(data))):
            call_command("upload_backup", stdout=out, **(options or {"name": "a.tar.age"}))
        return out.getvalue()

    def test_stores_it_in_the_folder_and_shares_it_with_nobody(self):
        self.assertIn("stored a.tar.age, 28 bytes", self.run_job())
        self.assertEqual(self.files.create.call_args.kwargs["body"],
                         {"name": "a.tar.age", "parents": ["folder"]})
        self.service.permissions.assert_not_called()

    def test_refuses_anything_not_encrypted(self):
        for data in (b"", b"PGDMP readable"):
            with self.subTest(data=data), self.assertRaises(CommandError):
                self.run_job(data)
        self.files.create.assert_not_called()

    def test_a_damaged_upload_fails_and_keeps_the_old_ones(self):
        self.answer(folders=["folder"], old=["last-month"])
        self.files.create.return_value.execute.return_value = {"md5Checksum": "other"}
        with self.assertRaises(CommandError):
            self.run_job()
        self.files.delete.assert_not_called()

    def test_deletes_only_what_the_age_search_in_the_folder_found(self):
        self.answer(folders=["folder"], old=["old-1", "old-2"])
        self.assertIn("deleted 2 old", self.run_job())
        query = self.files.list.call_args.kwargs["q"]
        self.assertIn("'folder' in parents", query)
        self.assertIn("createdTime < '", query)
        self.assertEqual([c.kwargs["fileId"] for c in self.files.delete.call_args_list], ["old-1", "old-2"])

    def test_share_makes_the_folder_once_and_lets_one_account_read(self):
        self.answer(folders=[], old=[])
        out = self.run_job(share="owner@example.com")
        self.assertEqual(out.strip(), "https://drive.google.com/drive/folders/new-folder")
        sent = self.service.permissions.return_value.create.call_args.kwargs
        self.assertEqual(sent["body"], {"type": "user", "role": "reader", "emailAddress": "owner@example.com"})
