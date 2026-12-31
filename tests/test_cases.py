"""Starting cases and completing tasks against a fake Joget."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent
import server


class Cases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.posts, self.mine = [], [{"activityId": "a1"}]
        self.stored = "approved"

        def request(path, query=None):
            if "assignment/view" in path:
                body = {"processId": "p1", "processName": "Loan", "activityName": "Approve"}
            elif "assignment/list" in path:
                body = {"data": self.mine, "total": len(self.mine)}
            else:
                body = {"processId": "p1", "variable": [{"other": "x"}, {"status": self.stored}]}
            return mock.Mock(json=lambda: body)

        def post(path, params):
            self.posts.append((path, params))
            return {"processId": "p1"}

        for patcher in (
            mock.patch.object(server, "_request", request),
            mock.patch.object(server, "_post", post),
            mock.patch.object(server, "ALLOW_RUN", True),
            mock.patch.object(server, "BACKUP_DIR", Path(tmp.name)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def action_id(self, preview):
        return preview.split("\n")[0].removeprefix("action_id: ")

    def test_complete_runs_once_with_variables(self):
        preview = server.preview_complete_task("a1", '{"status":"approved"}')
        self.assertIn("CANNOT be undone", preview)
        self.assertEqual(self.posts, [])
        result = json.loads(server.run_case_action(self.action_id(preview)))
        self.assertEqual(result["variables_not_confirmed"], [])
        self.assertEqual(self.posts, [("web/json/workflow/assignment/completeWithVariable/a1",
                                       {"var_status": "approved"})])
        with self.assertRaisesRegex(RuntimeError, "Unknown"):
            server.run_case_action(self.action_id(preview))

    def test_unconfirmed_variable_is_reported(self):
        self.stored = ""
        preview = server.preview_complete_task("a1", '{"status":"approved"}')
        result = json.loads(server.run_case_action(self.action_id(preview)))
        self.assertEqual(result["variables_not_confirmed"], ["status"])

    def test_someone_elses_task_is_refused_even_after_preview(self):
        preview = server.preview_complete_task("a1")
        self.mine = []
        with self.assertRaisesRegex(RuntimeError, "not assigned"):
            server.run_case_action(self.action_id(preview))
        self.assertEqual(self.posts, [])

    def test_switched_off(self):
        preview = server.preview_start_case("app", "loan")
        with mock.patch.object(server, "ALLOW_RUN", False):
            with self.assertRaisesRegex(RuntimeError, "turned off"):
                server.run_case_action(self.action_id(preview))
        self.assertEqual(self.posts, [])

    def test_start_url_and_bad_ids(self):
        server.run_case_action(self.action_id(server.preview_start_case("app", "loan", "r1")))
        self.assertEqual(self.posts[0], ("web/json/workflow/process/start/app:latest:loan", {"recordId": "r1"}))
        with self.assertRaises(RuntimeError):
            server.preview_start_case("app", "../x")

    def test_agent_asks_before_running(self):
        shown, approvals = [], agent.Approvals(ask=lambda q: shown.append(q) or "no", show=lambda _: None)

        async def go():
            await approvals.record_preview({"tool_name": "mcp__joget__preview_complete_task",
                                            "tool_response": server.preview_complete_task("a1")})
            (key,) = approvals.previews
            wrong = await approvals.can_use_tool("mcp__joget__apply_change", {"change_id": key})
            right = await approvals.can_use_tool("mcp__joget__run_case_action", {"action_id": key})
            return wrong.behavior, right.behavior

        self.assertEqual(asyncio.run(go()), ("deny", "deny"))
        self.assertEqual(len(shown), 1)
        self.assertIn("cannot be undone", shown[0])


if __name__ == "__main__":
    unittest.main()
