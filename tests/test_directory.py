"""Users and groups against a fake Joget directory."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server


class Reply:
    def __init__(self, status):
        self.status_code = status


class Directory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.users = {"boss": [], "ravi": []}
        self.groups = {"CHECKER": "Checker"}
        self.posts = []

        def listing(what, **query):
            if what == "group":
                return [{"id": k, "name": v} for k, v in self.groups.items()]
            names = list(self.users)
            if query.get("roleId"):
                names = ["boss"] if query["roleId"] == "ROLE_ADMIN" else []
            if query.get("groupId"):
                names = [n for n in names if query["groupId"] in self.users[n]]
            if query.get("name"):
                names = [n for n in names if query["name"].lower() in n]
            return [{"id": n, "username": n, "email": f"{n}@x.test"} for n in names]

        def post(client, url, page, headers, data=None, **kwargs):
            path = url.split("/console/directory/")[1]
            self.posts.append((path, data))
            if path == "group/submit/create":
                self.groups[data["id"]] = data["name"]
            elif path == "user/submit/create":
                self.users[data["username"]] = []
            else:
                group = path.split("/")[1]
                for name in data["ids"].split(","):
                    if path.endswith("unassign"):
                        self.users[name].remove(group)
                    else:
                        self.users[name].append(group)
            return Reply(200)

        for patcher in (
            mock.patch.object(server, "_directory", listing),
            mock.patch.object(server, "_send", post),
            mock.patch.object(server, "BASE_URL", "https://joget.test/jw"),
            mock.patch.object(server, "ALLOW_WRITE", True),
            mock.patch.object(server, "ALLOW_USERS", True),
            mock.patch.object(server, "BACKUP_DIR", Path(tmp.name)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def apply(self, preview):
        return json.loads(server.apply_change(preview.split("\n")[0].removeprefix("change_id: ")))

    def test_group_user_and_membership(self):
        self.apply(server.preview_create_group("LEAVE", "Leave team"))
        preview = server.preview_create_user("neha", "Neha")
        self.assertIn("NO PASSWORD", preview)
        self.assertEqual(len(self.posts), 1)
        self.apply(preview)
        self.assertNotIn("password", self.posts[-1][1])
        self.assertEqual(self.posts[-1][1]["roles"], "ROLE_USER")
        self.apply(server.preview_group_members("LEAVE", "ravi, neha"))
        self.assertEqual(self.users["neha"], ["LEAVE"])
        self.apply(server.preview_group_members("LEAVE", "neha", "remove"))
        self.assertEqual(self.users["neha"], [])
        self.assertNotIn("x.test", server.list_users(query="ravi"))

    def test_refusals(self):
        with self.assertRaisesRegex(RuntimeError, "administrator"):
            server.preview_group_members("CHECKER", "boss")
        with self.assertRaisesRegex(RuntimeError, "No user"):
            server.preview_group_members("CHECKER", "ghost")
        with self.assertRaisesRegex(RuntimeError, "already exists"):
            server.preview_create_user("ravi", "Ravi")
        with mock.patch.object(server, "ALLOW_USERS", False):
            with self.assertRaisesRegex(RuntimeError, "turned off"):
                server.preview_create_group("G", "G")
        self.assertEqual(self.posts, [])


if __name__ == "__main__":
    unittest.main()
