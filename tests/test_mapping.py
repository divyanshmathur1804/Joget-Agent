"""Process mapping changes against a fake Joget, including what is actually sent."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server
from tests.test_process import DESIGN

KEY = "loan::approve"


class Mapping(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stored = copy.deepcopy(DESIGN)
        self.stored["activityForms"] = {KEY: {"formId": "f1", "type": "SINGLE", "autoContinue": False}}
        self.original = copy.deepcopy(self.stored)
        self.sent = []

        def post(url, files, headers):
            design, delta = (json.loads(files[n][1]) for n in ("jsonFile", "diffFile"))
            self.sent.append((url, delta))
            self.stored = design
            return mock.Mock(status_code=200, json=lambda: {"success": True})

        client = mock.MagicMock()
        client.return_value.__enter__.return_value.post = post
        for patcher in (
            mock.patch.object(server, "_load_process", lambda *a: copy.deepcopy(self.stored)),
            mock.patch.object(server, "_all_items", lambda path: [{"id": "f1"}, {"id": "f2"}]),
            mock.patch.object(server.httpx, "Client", client),
            mock.patch.object(server, "ALLOW_WRITE", True),
            mock.patch.object(server, "BACKUP_DIR", Path(tmp.name)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def apply(self, preview):
        return json.loads(server.apply_change(preview.split("\n")[0].removeprefix("change_id: ")))

    def test_save_sends_mappings_only_and_can_be_undone(self):
        preview = server.preview_set_process_mapping("app", "1", "activityForms", KEY, "formId", "f2")
        self.assertIn('"f1" -> "f2"', preview)
        self.assertEqual(self.sent, [])
        result = self.apply(preview)
        self.assertTrue(result["verified_by_readback"])
        url, delta = self.sent[0]
        self.assertTrue(url.endswith("web/console/app/app/1/process/builder/save"))
        self.assertEqual(list(delta), ["activityForms"])
        self.apply(server.preview_restore_backup(result["backup"]))
        self.assertEqual(self.stored, self.original)

    def test_restore_removes_an_added_mapping_with_a_warning(self):
        added = server.preview_replace_process_mapping(
            "app", "1", "activityForms", "loan::start", '{"formId":"f2","type":"SINGLE"}')
        backup = self.apply(added)["backup"]
        undo = server.preview_restore_backup(backup)
        self.assertIn("REMOVED: loan::start", undo)
        self.apply(undo)
        self.assertEqual(self.sent[-1][1]["activityForms"]["loan::start"][1:], [0, 0])

    def test_text_true_becomes_a_real_boolean(self):
        preview = server.preview_set_process_mapping("app", "1", "activityForms", KEY, "autoContinue", "true")
        self.apply(preview)
        self.assertIs(self.stored["activityForms"][KEY]["autoContinue"], True)

    def test_bad_keys_and_flow_changes_are_refused(self):
        for key in ("nope::approve", "loan::nope"):
            with self.assertRaises(RuntimeError):
                server.preview_replace_process_mapping("app", "1", "activityForms", key, '{"type":"SINGLE"}')
        changed = copy.deepcopy(self.stored)
        changed["xpdl"] = {}
        with self.assertRaisesRegex(RuntimeError, "flow"):
            server._register_change("app", "1", "design", self.stored, changed, "x", kind="process")

    def test_unknown_form_and_plugin_changes_warn(self):
        preview = server.preview_set_process_mapping("app", "1", "activityForms", KEY, "formId", "zzz")
        self.assertIn("no form with id 'zzz'", preview)
        plugin = server.preview_replace_process_mapping("app", "1", "activityPlugins", KEY, '{"className":"x"}')
        self.assertIn("RUNS on the Joget server", plugin)


if __name__ == "__main__":
    unittest.main()
