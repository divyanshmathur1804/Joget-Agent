"""Narrow process flow edits against a fake Joget."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server


def step(i, x, human=True):
    node = {"-Id": i, "-Name": i, "ExtendedAttributes": {"ExtendedAttribute": [
        {"-Name": "JaWE_GRAPH_PARTICIPANT_ID", "-Value": "lane"}, {"-Name": "JaWE_GRAPH_OFFSET", "-Value": f"{x},10"}]}}
    if human:
        node.update(Performer="lane", Implementation={"No": {}})
    return node


DESIGN = {"xpdl": {"Package": {"WorkflowProcesses": {"WorkflowProcess": [{
    "-Id": "p", "Activities": {"Activity": [step("a", 0), step("b", 100), step("c", 200)]},
    "Transitions": {"Transition": [
        {"-Id": "transition1", "-From": "a", "-To": "b", "Condition": {"-Type": "CONDITION", "#text": "x == '1'"}},
        {"-Id": "transition2", "-From": "b", "-To": "c"}]}}]}}},
    "activityForms": {}}


class Flow(unittest.TestCase):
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
            mock.patch.object(server, "ALLOW_WRITE", True),
            mock.patch.object(server, "BACKUP_DIR", Path(tmp.name)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def apply(self, preview):
        self.assertIn("REDEPLOYS", preview)
        return json.loads(server.apply_change(preview.split("\n")[0].removeprefix("change_id: ")))

    def routes(self):
        return [(r[1], r[2]) for r in server._flow(self.stored)["p"]["routes"]]

    def test_insert_then_remove_and_restore(self):
        result = self.apply(server.preview_insert_step("app", "1", "p", "transition1", "check", "Check"))
        self.assertTrue(result["verified_by_readback"])
        self.assertEqual(self.deltas[-1], {"xpdl": {}})
        self.assertEqual(sorted(self.routes()), [("a", "check"), ("b", "c"), ("check", "b")])
        self.apply(server.preview_restore_backup(result["backup"]))
        self.assertEqual(self.routes(), [("a", "b"), ("b", "c")])
        self.apply(server.preview_remove_step("app", "1", "p", "b"))
        self.assertEqual(self.routes(), [("a", "c")])

    def test_condition(self):
        self.apply(server.preview_set_route_condition("app", "1", "p", "transition1", "x == '2'"))
        self.assertEqual(server._flow(self.stored)["p"]["routes"][0][3], "x == '2'")
        with self.assertRaisesRegex(RuntimeError, "no condition"):
            server.preview_set_route_condition("app", "1", "p", "transition2", "y")

    def test_unsafe_edits_are_refused(self):
        with self.assertRaises(RuntimeError):
            server.preview_remove_step("app", "1", "p", "a")  # nothing leads into it
        with self.assertRaisesRegex(RuntimeError, "exists"):
            server.preview_insert_step("app", "1", "p", "transition1", "B", "dup")
        self.assertEqual(self.deltas, [])


if __name__ == "__main__":
    unittest.main()
