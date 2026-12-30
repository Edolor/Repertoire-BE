"""Helpers shared by the apps' tests."""
import re
from unittest import mock


class FakeDrive:
    """Stands in for the Drive API client and records every search.

    Only the client is replaced, so the storage's own lookup code still
    runs and each search here is one network call in production.
    """

    def __init__(self):
        self.searches = []
        self.missing = set()
        self.version = 1

    def files(self):
        return self

    def list(self, q, fields):
        self.searches.append(q)
        self._q = q
        return self

    def execute(self):
        found = re.match(r"name = '([^']+)'", self._q)
        name = found.group(1) if found else None
        if name is None or name in self.missing:
            return {"files": []}
        return {"files": [{"name": name, "webContentLink": f"https://drive.test/{name}?v={self.version}"}]}

    def install(self, test_case, storage):
        """Use this in place of the storage's client until the test ends."""
        patcher = mock.patch.object(storage, "_drive_service", self)
        patcher.start()
        test_case.addCleanup(patcher.stop)
        return self
