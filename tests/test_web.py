"""Web page safety and approval flow, with Claude and Joget faked."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import web

GOOD = {"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:8000"}
CONNECT = {"type": "connect", "url": "http://joget/jw/", "username": "u", "password": "p"}


class FakeClient:
    """Stands in for Claude: previews a change, then tries to apply it."""

    def __init__(self, options):
        self.approvals = options.can_use_tool.__self__

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def query(self, task):
        pass

    async def receive_response(self):
        await self.approvals.record_preview(
            {"tool_name": "mcp__joget__preview_replace_form", "tool_response": "change_id: ab\n+new"})
        result = await self.approvals.can_use_tool("mcp__joget__apply_change", {"change_id": "ab"})
        await self.approvals.send({"type": "result", "behavior": result.behavior})
        return
        yield


class Web(unittest.TestCase):
    def setUp(self):
        for patcher in (
            mock.patch.object(web, "ClaudeSDKClient", FakeClient),
            mock.patch.object(web, "check_login", mock.AsyncMock()),
            mock.patch.object(web.agent, "load_settings",
                              return_value={"ANTHROPIC_API_KEY": "k", "JOGET_PASSWORD": "from-env"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(web.app)

    def test_page_loads(self):
        self.assertIn("Joget Agent", self.client.get("/").text)

    def test_other_websites_are_refused(self):
        for headers in ({**GOOD, "origin": "http://evil.test"},
                        {"host": "evil.test:8000", "origin": "http://evil.test:8000"}):
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect("/ws", headers=headers) as ws:
                    ws.receive_json()

    def test_save_needs_a_click(self):
        for ok, expected in ((True, "allow"), (False, "deny"), ("yes", "deny")):
            with self.client.websocket_connect("/ws", headers=GOOD) as ws:
                ws.send_json(CONNECT)
                self.assertFalse(ws.receive_json()["writes"])
                ws.send_json({"type": "task", "text": "change it"})
                ask = ws.receive_json()
                self.assertEqual(ask["type"], "approve")
                ws.send_json({"type": "answer", "id": ask["id"], "ok": ok})
                self.assertEqual(ws.receive_json()["behavior"], expected)

    def test_env_login_is_not_reused(self):
        settings = web.project_settings({"JOGET_PASSWORD": "from-env", "JOGET_VERIFY_TLS": "false"}, CONNECT)
        self.assertEqual(settings["JOGET_PASSWORD"], "p")
        self.assertNotIn("JOGET_VERIFY_TLS", settings)
        self.assertEqual(settings["JOGET_BASE_URL"], "http://joget/jw")


if __name__ == "__main__":
    unittest.main()
