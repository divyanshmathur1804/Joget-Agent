"""Accounts, project ownership and approval flow, with Claude and Joget faked."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import agent
import store
import web

HOST = "127.0.0.1:8000"
GOOD = {"host": HOST, "origin": f"http://{HOST}"}
PROJECT = {"name": "UAT", "url": "http://joget/jw/", "username": "u", "password": "joget-pass"}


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
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = mock.patch.dict(os.environ, {"JOGET_BACKUP_DIR": str(Path(tmp.name) / "backups")})
        folder.start()
        self.addCleanup(folder.stop)
        self.data = Path(tmp.name)
        for patcher in (
            mock.patch.dict(os.environ, {"AGENT_DATA_DIR": tmp.name, "APP_SECRET_KEY": ""}),
            mock.patch.object(web, "ClaudeSDKClient", FakeClient),
            mock.patch.object(web, "check_login", mock.AsyncMock()),
            mock.patch.object(web.agent, "load_settings", return_value={"ANTHROPIC_API_KEY": "k"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def user(self, email="a@x.test"):
        client = TestClient(web.app, base_url=f"http://{HOST}")
        reply = client.post("/api/signup", json={"email": email, "password": "long-enough"}, headers=GOOD)
        self.assertEqual(reply.status_code, 200, reply.text)
        return client

    def add(self, client):
        return client.post("/api/projects", json=PROJECT, headers=GOOD).json()["id"]

    def socket(self, client, origin=GOOD["origin"]):
        cookie = f"session={client.cookies.get('session')}"
        return client.websocket_connect("/ws", headers={"host": HOST, "origin": origin, "cookie": cookie})

    def test_save_needs_a_click(self):
        client = self.user()
        project = self.add(client)
        for ok, expected in ((True, "allow"), (False, "deny"), ("yes", "deny")):
            with self.socket(client) as ws:
                ws.send_json({"type": "connect", "project_id": project})
                self.assertFalse(ws.receive_json()["writes"])
                ws.send_json({"type": "task", "text": "change it"})
                ask = ws.receive_json()
                ws.send_json({"type": "answer", "id": ask["id"], "ok": ok})
                self.assertEqual(ws.receive_json()["behavior"], expected)

    def test_users_cannot_reach_each_others_projects(self):
        alice, bob = self.user("a@x.test"), self.user("b@x.test")
        project = self.add(alice)
        self.assertEqual(bob.get("/api/projects", headers=GOOD).json(), [])
        bob.request("DELETE", f"/api/projects/{project}", json={}, headers=GOOD)
        self.assertEqual(len(alice.get("/api/projects", headers=GOOD).json()), 1)
        with self.socket(bob) as ws:
            ws.send_json({"type": "connect", "project_id": project})
            self.assertEqual(ws.receive_json()["text"], "Project not found.")

    def test_passwords_are_not_stored_or_returned_as_text(self):
        client = self.user()
        self.add(client)
        raw = (self.data / "agent.db").read_bytes()
        self.assertNotIn(b"joget-pass", raw)
        self.assertNotIn(b"long-enough", raw)
        self.assertNotIn("password", client.get("/api/projects", headers=GOOD).text)

    def test_logged_out_and_foreign_requests_are_refused(self):
        client = self.user()
        evil = {"host": HOST, "origin": "http://evil.test"}
        self.assertEqual(client.post("/api/projects", json=PROJECT, headers=evil).status_code, 403)
        with self.assertRaises(WebSocketDisconnect):
            with self.socket(client, origin="http://evil.test") as ws:
                ws.receive_json()
        token = client.cookies.get("session")
        client.post("/api/logout", json={}, headers=GOOD)
        self.assertIsNone(store.user_for(token))
        self.assertEqual(client.get("/api/projects", headers=GOOD).status_code, 403)

    def test_only_the_owner_can_turn_saving_on(self):
        alice, bob = self.user("a@x.test"), self.user("b@x.test")
        url = f"/api/projects/{self.add(alice)}"
        saving = lambda: alice.get("/api/projects", headers=GOOD).json()[0]["allow_write"]
        bob.patch(url, json={"allow_write": True}, headers=GOOD)
        self.assertFalse(saving())
        alice.patch(url, json={"allow_write": True}, headers=GOOD)
        self.assertTrue(saving())

    def test_notes_belong_to_the_project_owner(self):
        alice, bob = self.user("a@x.test"), self.user("b@x.test")
        url = f"/api/projects/{self.add(alice)}/memory"
        notes = alice.post(url, json={"text": "loan form is appForm"}, headers=GOOD).json()
        self.assertEqual(alice.get(url, headers=GOOD).json(), notes)
        self.assertEqual(bob.get(url, headers=GOOD).status_code, 400)
        bob.request("DELETE", url, json={"id": notes[0]["id"]}, headers=GOOD)
        self.assertEqual(len(alice.get(url, headers=GOOD).json()), 1)
        left = alice.request("DELETE", url, json={"id": notes[0]["id"]}, headers=GOOD).json()
        self.assertEqual(left, [])

    def test_timesheet_shows_only_your_own_work(self):
        alice, bob = self.user("a@x.test"), self.user("b@x.test")
        project = self.add(alice)
        url = "/api/timesheet?month=2026-12"
        self.assertFalse(any(d["hours"] for d in alice.get(url, headers=GOOD).json()))
        self.assertEqual(bob.get(f"{url}&project={project}", headers=GOOD).status_code, 400)
        reply = alice.get(url + "&format=xlsx", headers=GOOD)
        self.assertIn("UNCIA_TIMESHEET_DECEMBER_2026.xlsx", reply.headers["content-disposition"])
        self.assertEqual(TestClient(web.app, base_url=f"http://{HOST}").get(url).status_code, 403)

    def test_wrong_password_and_duplicate_email(self):
        client = self.user()
        for path, password in (("/api/login", "wrong-password"), ("/api/signup", "long-enough")):
            reply = client.post(path, json={"email": "a@x.test", "password": password}, headers=GOOD)
            self.assertEqual(reply.status_code, 400)

    def test_joget_password_stays_out_of_the_command_line_config(self):
        options = agent.build_options(
            {"ANTHROPIC_API_KEY": "k", "JOGET_PASSWORD": "joget-pass", "JOGET_BASE_URL": "http://j"},
            agent.Approvals())
        self.assertNotIn("joget-pass", str(options.mcp_servers))
        self.assertEqual(options.env["JOGET_PASSWORD"], "joget-pass")


if __name__ == "__main__":
    unittest.main()
