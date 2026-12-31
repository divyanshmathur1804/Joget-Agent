"""The agent must never save without a recorded diff and a typed yes. No API or Joget needed."""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent
import server

APPLY = "mcp__joget__apply_change"
PREVIEW = "change_id: ab12\ntarget: app v1 / form f1\n\n-old\n+new\x1b[2J"


class Approval(unittest.TestCase):
    def run_apply(self, answer, response, change_id="ab12", tool=APPLY):
        shown = []
        approvals = agent.Approvals(ask=lambda _: answer, show=shown.append)

        async def go():
            await approvals.record_preview(
                {"tool_name": "mcp__joget__preview_replace_form", "tool_response": response})
            return await approvals.can_use_tool(tool, {"change_id": change_id})

        return asyncio.run(go()).behavior, "".join(shown)

    def test_yes_saves_and_shows_the_diff(self):
        for response in (PREVIEW, [{"type": "text", "text": PREVIEW}], {"content": [{"text": PREVIEW}]}):
            behavior, shown = self.run_apply("yes", response)
            self.assertEqual(behavior, "allow")
            self.assertIn("+new", shown)
            self.assertNotIn("\x1b", shown)

    def test_anything_else_declines(self):
        for answer in ("", "y", "no"):
            self.assertEqual(self.run_apply(answer, PREVIEW)[0], "deny")

    def test_unknown_change_id_declines(self):
        self.assertEqual(self.run_apply("yes", PREVIEW, change_id="zzzz")[0], "deny")

    def test_other_tools_are_denied(self):
        self.assertEqual(self.run_apply("yes", PREVIEW, tool="Bash")[0], "deny")

    def test_tool_list_matches_the_server(self):
        real = {t.name for t in asyncio.run(server.mcp.list_tools())}
        self.assertEqual(set(agent.SAFE_TOOLS), real - {"apply_change", "run_case_action", "joget_get"})


if __name__ == "__main__":
    unittest.main()
