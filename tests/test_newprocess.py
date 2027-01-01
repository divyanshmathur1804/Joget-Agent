"""Creating a whole process against a fake Joget."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server

DESIGN = {"xpdl": {"Package": {
    "WorkflowProcesses": {"WorkflowProcess": {"-Id": "process1", "Activities": {}, "Transitions": {}}},
    "Participants": {"Participant": {"-Id": "participant1", "-Name": "Participant 1"}}}},
    "activityForms": {}, "activityPlugins": {}, "participants": {}}

STEPS = json.dumps([
    {"id": "submit", "name": "Submit", "role": "Maker", "form_id": "leave"},
    {"id": "approve", "name": "Approve", "role": "Checker", "form_id": "leave",
     "routes": [{"to": "submit", "when": "status === 'Sendback'"}, {"to": "end"}]}])
WHO = json.dumps({"Maker": {"type": "group", "value": "G_MAKER"}})


class NewProcess(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stored, self.deltas = copy.deepcopy(DESIGN), []

        def save(app_id, version, delta, new):
            self.deltas.append(delta)
            self.stored = copy.deepcopy(new)

        for patcher in (
            mock.patch.object(server, "_load_process", lambda *a: copy.deepcopy(self.stored)),
            mock.patch.object(server, "_post_process_save", save),
            mock.patch.object(server, "_all_items", lambda path: [{"id": "leave"}]),
            mock.patch.object(server, "ALLOW_WRITE", True),
            mock.patch.object(server, "BACKUP_DIR", Path(tmp.name)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def preview(self, **changes):
        args = dict(app_id="app", version="1", process_id="leave_flow", name="Leave", steps_json=STEPS,
                    assignees_json=WHO, start_form_id="leave", start_group="G_MAKER")
        return server.preview_create_process(**{**args, **changes})

    def test_create_then_restore(self):
        preview = self.preview()
        self.assertIn("REDEPLOYS", preview)
        self.assertIn("nobody is assigned to Checker", preview)
        self.assertEqual(self.deltas, [])
        result = json.loads(server.apply_change(preview.split("\n")[0].removeprefix("change_id: ")))
        self.assertTrue(result["verified_by_readback"])
        flow = server._flow(self.stored)["leave_flow"]
        self.assertEqual([(r[1], r[2], r[4]) for r in flow["routes"]], [
            ("submit", "approve", ""), ("approve", "submit", "CONDITION"), ("approve", "route_end", "OTHERWISE")])
        self.assertEqual(sorted(self.deltas[0]), ["activityForms", "participants", "xpdl"])
        self.assertIn("leave_flow::runProcess", self.stored["activityForms"])
        self.assertIn("leave_flow::processStartWhiteList", self.stored["participants"])
        server.apply_change(server.preview_restore_backup(result["backup"]).split("\n")[0].removeprefix("change_id: "))
        self.assertNotIn("leave_flow", server._flow(self.stored))

    def test_refuses_bad_plans(self):
        two = [{"id": "a", "name": "A", "role": "R"}, {"id": "b", "name": "B", "role": "R"}]
        for changes, message in (
            ({"process_id": "process1"}, "already exists"),
            ({"start_form_id": "nope"}, "No form"),
            ({"steps_json": json.dumps([{**two[0], "routes": [{"to": "zz"}]}]), "assignees_json": "{}"}, "unknown step"),
            ({"steps_json": json.dumps([{**two[0], "routes": [{"to": "end"}]}, two[1]]), "assignees_json": "{}",
              "start_form_id": ""}, "never be reached"),
            ({"steps_json": json.dumps([two[0], {**two[1], "routes": [{"to": "a"}]}]), "assignees_json": "{}",
              "start_form_id": ""}, "never end"),
        ):
            with self.assertRaisesRegex(RuntimeError, message):
                self.preview(**changes)


if __name__ == "__main__":
    unittest.main()
