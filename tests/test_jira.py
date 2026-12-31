"""Jira handling with Jira faked. No network."""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent
import jira
import store
import web
from tests import test_web
from tests.test_web import GOOD, FakeClient

ACCOUNT = {"url": "https://team.atlassian.net", "email": "me@x.test", "token": "jira-secret"}


def doc(text):
    return {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}


class Jira(unittest.TestCase):
    def test_only_atlassian_sites_and_real_keys(self):
        for bad in ("http://team.atlassian.net", "https://evil.test", "https://team.atlassian.net.evil.test",
                    "https://evil.test/.atlassian.net"):
            with self.assertRaises(ValueError):
                jira.check_site(bad)
        for bad in ("../x", "ABC", "ABC-1/comment"):
            with self.assertRaises(ValueError):
                jira.check_key(bad)
        self.assertEqual(jira.check_key(" abc-12 "), "ABC-12")

    def test_ticket_is_flattened(self):
        fields = {"summary": "S", "description": doc("broken label"),
                  "comment": {"comments": [{"body": doc("see form f1")}]}}
        with mock.patch.object(jira, "_call", mock.AsyncMock(return_value={"fields": fields})):
            ticket = asyncio.run(jira.get_ticket(ACCOUNT, "ABC-1"))
        self.assertEqual(ticket["text"], "broken label\n\nComment: see form f1")

    def test_move_only_to_the_named_status(self):
        reply = {"transitions": [{"id": "5", "to": {"name": "Done"}}]}
        call = mock.AsyncMock(return_value=reply)
        with mock.patch.object(jira, "_call", call):
            with self.assertRaisesRegex(ValueError, "Done"):
                asyncio.run(jira.move_to(ACCOUNT, "ABC-1", "In Review"))
        self.assertEqual(call.await_count, 1)

    def test_comment_states_only_real_saves(self):
        approvals = agent.Approvals()
        for response in ([{"type": "text", "text": json.dumps({"saved": True, "verified_by_readback": True,
                                                               "backup": "a/b.json"})}],
                         "Error: Writes are disabled"):
            asyncio.run(approvals.record_preview(
                {"tool_name": "mcp__joget__apply_change", "tool_response": response}))
        self.assertEqual(len(approvals.saves), 1)
        self.assertIn("a/b.json", web.draft_comment("Done.", approvals.saves))
        self.assertIn("No change was saved", web.draft_comment("Fixed it!", []))


class TicketFlow(unittest.TestCase):
    # Borrow the helpers without running the web tests a second time.
    setUp, user, add, socket = (test_web.Web.setUp, test_web.Web.user, test_web.Web.add, test_web.Web.socket)

    def test_ticket_gives_a_draft_and_posts_nothing_by_itself(self):
        client = self.user()
        project = self.add(client)
        store.set_jira(1, **ACCOUNT)
        self.assertNotIn(b"jira-secret", (self.data / "agent.db").read_bytes())
        self.assertNotIn("jira-secret", client.get("/api/jira", headers=GOOD).text)
        ticket = {"key": "ABC-1", "summary": "S", "text": "t", "cut_off": False}
        with mock.patch.object(jira, "get_ticket", mock.AsyncMock(return_value=ticket)), \
                mock.patch.object(jira, "add_comment", mock.AsyncMock()) as post, \
                mock.patch.object(web, "ClaudeSDKClient", Finishes):
            with self.socket(client) as ws:
                ws.send_json({"type": "connect", "project_id": project})
                ws.receive_json()
                ws.send_json({"type": "task", "ticket": "ABC-1", "text": ""})
                self.assertEqual(ws.receive_json()["type"], "ticket")
                draft = ws.receive_json()
                self.assertEqual((draft["type"], draft["saved"]), ("draft", 0))
            post.assert_not_awaited()
            month = web.sheets.datetime.now().strftime("%Y-%m")
            rows = client.get(f"/api/timesheet?month={month}", headers=GOOD).json()
            self.assertEqual([(r["task"], r["hours"]) for r in rows if r["hours"]], [("ABC-1 S", 8)])
            client.post("/api/jira/comment", json={"key": "ABC-1", "comment": "ok"}, headers=GOOD)
            post.assert_awaited_once()


class Finishes(FakeClient):
    async def receive_response(self):
        yield web.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                                num_turns=1, session_id="s")


if __name__ == "__main__":
    unittest.main()
