"""Notes and cached name lists kept per project. No Joget needed."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import memory
import server


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patch = mock.patch.object(server, "BACKUP_DIR", self.root / "a")
        patch.start()
        self.addCleanup(patch.stop)


class Notes(Base):
    def test_saved_once_and_deleted(self):
        first = json.loads(server.remember("Loan form is  appForm\nin app LK"))
        server.remember("loan form is appForm in app LK")
        self.assertEqual(json.loads(server.recall())["notes"], [first])
        self.assertEqual(first["text"], "Loan form is appForm in app LK")
        self.assertEqual(json.loads(server.forget(first["id"])), {"deleted": True})
        self.assertEqual(json.loads(server.recall())["notes"], [])

    def test_limits(self):
        for bad in ("", "x" * (memory.MAX_CHARS + 1)):
            with self.assertRaises(ValueError):
                server.remember(bad)
        for i in range(memory.MAX_NOTES):
            server.remember(f"note {i}")
        with self.assertRaises(ValueError):
            server.remember("one too many")

    def test_projects_do_not_share(self):
        memory.add_note(self.root / "a", "only in a")
        self.assertEqual(memory.notes(self.root / "b"), [])

    def test_notes_are_not_listed_as_backups(self):
        server.remember("x")
        self.assertEqual(json.loads(server.list_backups()), [])

    def test_folder_matches_the_server(self):
        with mock.patch.dict(os.environ, {"JOGET_BACKUP_DIR": str(self.root)}):
            self.assertEqual(memory.folder("abc"), self.root / "_projects" / "abc")


class Cache(Base):
    def setUp(self):
        super().setUp()
        self.items = [{"id": "lead", "name": "Lead"}]
        self.loads = 0

        def every(path):
            self.loads += 1
            return list(self.items)

        patch = mock.patch.object(server, "_all_items", every)
        patch.start()
        self.addCleanup(patch.stop)

    def find(self, query, **kw):
        return json.loads(server.find_forms("app", "1", query, **kw))["matched"]

    def test_second_search_uses_the_saved_list(self):
        self.assertEqual((self.find("lead"), self.find("lead"), self.loads), (1, 1, 1))

    def test_a_new_form_is_found(self):
        self.find("lead")
        self.items.append({"id": "loan", "name": "Loan"})
        with mock.patch.object(memory.time, "time", return_value=memory.time.time() + 120):
            self.assertEqual((self.find("loan"), self.loads), (1, 2))

    def test_refresh_and_expiry(self):
        self.find("lead")
        self.find("lead", refresh=True)
        with mock.patch.object(memory.time, "time", return_value=memory.time.time() + memory.CACHE_SECONDS + 1):
            self.find("lead")
        self.assertEqual(self.loads, 3)

    def test_another_server_has_its_own_list(self):
        self.find("lead")
        with mock.patch.object(server, "BASE_URL", "http://other/jw"):
            self.find("lead")
        self.assertEqual(self.loads, 2)


if __name__ == "__main__":
    unittest.main()
