"""Hidden secrets, new items, new branches and plugin files. No Joget needed."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import mask
import server
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_flow


def change_id(preview):
    return preview.split("\n")[0].removeprefix("change_id: ")


class Secrets(unittest.TestCase):
    DEFN = {"properties": {"id": "password", "dbPassword": "p@ss\"word1", "label": "Password",
                           "envRef": "x", "apiKey": "#envVariable.key#",
                           "headers": [{"name": "Authorization", "value": "abc123token"}],
                           "script": 'String token = "tk_live_998877"; h("x-api-key", "k-55667788");',
                           "url": "jdbc:mysql://root:s3cretpw@db/x"}}

    def setUp(self):
        mask._values.clear()

    def test_secrets_are_hidden_and_put_back(self):
        shown = mask.hide(json.dumps(self.DEFN))
        for secret in ("p@ss", "abc123token", "tk_live_998877", "k-55667788", "s3cretpw"):
            self.assertNotIn(secret, shown)
        for kept in ('"password"', '"Password"', "#envVariable.key#", "jdbc:mysql://root:"):
            self.assertIn(kept, shown)
        self.assertEqual(json.loads(mask.restore(shown)), self.DEFN)

    def test_a_field_called_password_does_not_hide_the_next_key(self):
        text = json.dumps({"id": "password", "className": "org.joget.TextField"})
        self.assertEqual(mask.hide(text), text)

    def test_diff_lines_are_hidden(self):
        self.assertNotIn("hunter22", mask.hide('change_id: ab\n-  "password": "hunter22",'))

    def test_tools_given_to_the_model_hide_and_restore(self):
        seen = []

        def preview_thing(definition: str) -> str:
            seen.append(definition)
            return definition

        guarded = mask.guard(preview_thing)
        shown = guarded('{"clientSecret": "zzz-999-yyy"}')
        self.assertNotIn("zzz-999", shown)
        guarded(shown)
        self.assertIn("zzz-999-yyy", seen[-1])
        with self.assertRaisesRegex(ValueError, "earlier session"):
            guarded('{"a": "__SECRET_0123456789__"}')

    def test_every_registered_tool_is_guarded(self):
        for tool in server.mcp._tool_manager.list_tools():
            self.assertTrue(hasattr(tool.fn, "__wrapped__"), tool.name)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for patcher in (mock.patch.object(server, "BACKUP_DIR", self.tmp / "b"),
                        mock.patch.object(server, "PLUGIN_DIR", self.tmp / "plugins"),
                        mock.patch.object(server, "BASE_URL", "http://joget/jw"),
                        mock.patch.object(server, "ALLOW_WRITE", True)):
            patcher.start()
            self.addCleanup(patcher.stop)


class Create(Base):
    def setUp(self):
        super().setUp()
        self.items, self.sent = {"apps": {"crm"}, "forms": set()}, []

        def ids(path):
            return self.items["forms" if "/forms" in path else "apps"]

        def send(client, url, page, headers, params=None, **kwargs):
            self.sent.append((url, kwargs["data"]))
            if not self.refuse:
                self.items["forms" if "/form/" in url else "apps"].add(kwargs["data"]["id"].lower())
            return mock.Mock(status_code=200)

        self.refuse = False
        for patcher in (mock.patch.object(server, "_ids", ids), mock.patch.object(server, "_send", send)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_form_is_created_and_checked(self):
        preview = server.preview_create("form", "lead", "Lead", "crm", "1", "lead")
        self.assertEqual(self.sent, [])
        result = json.loads(server.apply_change(change_id(preview), "Lead form created"))
        self.assertTrue(result["saved"] and result["verified_by_readback"])
        self.assertEqual(self.sent, [("http://joget/jw/web/console/app/crm/1/form/submit",
                                      {"id": "lead", "name": "Lead", "tableName": "lead"})])

    def test_an_app_is_created(self):
        server.apply_change(change_id(server.preview_create("app", "hr", "HR")))
        self.assertIn("hr", self.items["apps"])

    def test_success_is_only_what_can_be_read_back(self):
        self.refuse = True
        with self.assertRaisesRegex(RuntimeError, "not there"):
            server.apply_change(change_id(server.preview_create("app", "hr", "HR")))

    def test_bad_requests_are_refused(self):
        for args in (("app", "crm", "Exists"), ("app", "a b", "x"), ("app", "x" * 21, "x"),
                     ("form", "f", "F", "crm", "1", ""), ("table", "t", "T")):
            with self.assertRaises(RuntimeError):
                server.preview_create(*args)


class Branch(test_flow.Flow):
    def add(self, *args, **kw):
        return server.preview_add_branch("app", "1", "p", *args, **kw)

    def test_a_single_route_becomes_otherwise(self):
        result = self.apply(self.add("b", "a", "status == 'Reject'"))
        self.assertTrue(result["verified_by_readback"])
        flow = server._flow(self.stored)["p"]
        self.assertEqual({r[2]: r[4] for r in flow["routes"] if r[1] == "b"}, {"a": "CONDITION", "c": "OTHERWISE"})
        split = next(s for s in flow["splits"] if s[1] == "Split")
        self.assertEqual((split[0], split[2], split[3]), ("b", "XOR", ["transition3", "transition2"]))
        # a second branch is tried before "otherwise"
        self.apply(self.add("b", "b", "y == '1'", "again", "Again"))
        refs = next(s for s in server._flow(self.stored)["p"]["splits"] if s[1] == "Split")[3]
        self.assertEqual(refs[-1], "transition2")
        self.assertIn(("again", "b"), self.routes())

    def test_definition_keys_stay_in_order(self):
        self.apply(self.add("b", "a", "x"))
        steps = self.stored["xpdl"]["Package"]["WorkflowProcesses"]["WorkflowProcess"][0]["Activities"]["Activity"]
        self.assertEqual(list(steps[1])[-2:], ["TransitionRestrictions", "ExtendedAttributes"])

    def test_bad_branches_are_refused(self):
        for args in (("a", "b", "x"), ("a", "c", " "), ("a", "a", "x"), ("a", "zz", "x")):
            with self.assertRaises(RuntimeError):
                self.add(*args)


# Branch borrows the fake Joget, not the tests of its parent.
for name in [n for n in dir(test_flow.Flow) if n.startswith("test_")]:
    setattr(Branch, name, None)


class Plugin(Base):
    def test_written_only_after_apply(self):
        path = "src/main/java/com/example/Hello.java"
        preview = server.preview_plugin_file("hello", path, "class Hello {}\n" * 300)
        target = self.tmp / "plugins" / "hello" / path
        self.assertFalse(target.exists())
        self.assertNotIn("more diff lines", preview)
        self.assertTrue(json.loads(server.apply_change(change_id(preview)))["saved"])
        self.assertEqual(server.read_plugin_file("hello", path), "class Hello {}\n" * 300)
        self.assertEqual(json.loads(server.read_plugin_file("hello")), [path])

    def test_only_source_files_inside_the_folder(self):
        for plugin, path in (("p", "../x.java"), ("p", "/etc/x.java"), ("p", "a/../../x.java"),
                             ("..", "x.java"), ("p", "run.sh"), ("p", ".env")):
            with self.assertRaises(RuntimeError):
                server.preview_plugin_file(plugin, path, "x")


if __name__ == "__main__":
    unittest.main()
