"""Projects must not see each other's backups. No Joget server needed."""
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

FORM = {"className": "org.joget.apps.form.model.Form", "properties": {"id": "f1"}, "elements": []}


class ProjectIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def load(self, project_id):
        env = {"JOGET_BACKUP_DIR": str(self.root), "JOGET_PROJECT_ID": project_id}
        with mock.patch.dict(os.environ, env):
            import server
            return importlib.reload(server)

    def make_backup(self, server):
        folder = server.BACKUP_DIR / "app1"
        folder.mkdir(parents=True)
        (folder / "f1__v1__20260101-000000.json").write_text("{}")

    def test_projects_list_only_their_own_backups(self):
        self.make_backup(self.load("alpha"))
        self.assertNotIn("f1__", self.load("beta").list_backups())
        self.assertIn("f1__", self.load("alpha").list_backups())
        self.assertNotIn("f1__", self.load("").list_backups())

    def test_cannot_restore_another_projects_backup(self):
        self.make_backup(self.load("alpha"))
        name = "app1/f1__v1__20260101-000000.json"
        for project, path in (("beta", "../alpha/" + name), ("", "_projects/alpha/" + name)):
            with self.assertRaisesRegex(RuntimeError, "Backup not found"):
                self.load(project).preview_restore_backup(path)

    def test_single_project_keeps_old_backup_location(self):
        self.assertEqual(self.load("").BACKUP_DIR, self.root)

    def test_bad_project_id_is_refused(self):
        with self.assertRaises(SystemExit):
            self.load("../x")

    def test_ids_cannot_escape_the_backup_folder(self):
        server = self.load("alpha")
        for bad in ("..", "a/b", "_projects"):
            with self.assertRaisesRegex(RuntimeError, "Invalid"):
                server._register_change(bad, "1", "f1", FORM, FORM, "x")
        self.assertIn("change_id", server._register_change("app1", "1", "f1", FORM, FORM, "x"))


if __name__ == "__main__":
    unittest.main()
