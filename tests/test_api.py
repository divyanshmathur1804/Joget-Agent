"""API Builder changes and plugin deployment. No Joget or Maven needed."""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import server
from test_build import Base, change_id

API = {"properties": {"id": "API-x", "name": "X", "description": ""},
       "elements": [{"className": "org.joget.api.lib.CallBackAPI", "properties": {"id": "e1", "ENABLED_PATHS": "a"}}]}


class Api(Base):
    def setUp(self):
        super().setUp()
        self.stored = copy.deepcopy(API)

        def save(kind, app_id, version, item_id, new):
            self.assertEqual((kind, item_id), ("api", "API-x"))
            self.stored = copy.deepcopy(new)

        def items(path):
            return [{"version": "1"}] if "version/list" in path else [{"id": "API-x", "name": "X"}]

        for patcher in (mock.patch.object(server, "_post_save", save),
                        mock.patch.object(server, "_all_items", items),
                        mock.patch.object(server, "_request",
                                          lambda *a: mock.Mock(json=lambda: copy.deepcopy(self.stored)))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def edit(self, **changes):
        new = copy.deepcopy(API)
        new["elements"][0]["properties"].update(changes)
        return server.preview_replace_api("app", "1", "API-x", json.dumps(new))

    def test_saved_verified_and_restorable(self):
        result = json.loads(server.apply_change(change_id(self.edit(ENABLED_PATHS="a;b"))))
        self.assertTrue(result["verified_by_readback"])
        self.assertEqual(self.stored["elements"][0]["properties"]["ENABLED_PATHS"], "a;b")
        server.apply_change(change_id(server.preview_restore_backup(result["backup"])))
        self.assertEqual(self.stored, API)

    def test_refusals(self):
        with self.assertRaisesRegex(RuntimeError, "no version 7"):
            server.list_apis("app", "7")
        with self.assertRaisesRegex(RuntimeError, "no change"):
            self.edit()
        with self.assertRaisesRegex(RuntimeError, "properties.id"):
            server.preview_replace_api("app", "1", "API-x", '{"properties": {"id": "other"}, "elements": []}')
        self.assertIn("removes: e1", server.preview_replace_api(
            "app", "1", "API-x", json.dumps({**API, "elements": []})))
        with self.assertRaisesRegex(RuntimeError, "already exists"):
            server.preview_create("api", "x", "X", "app", "1")


class Deploy(Base):
    def setUp(self):
        super().setUp()
        self.sent, self.reply = [], mock.Mock(status_code=302,
                                              headers={"location": "http://joget/jw/web/console/setting/plugin"})
        root = self.tmp / "plugins" / "hello"
        root.mkdir(parents=True)
        (root / "pom.xml").write_text("<project/>")
        # A stand-in for Maven: makes a jar, and records what it could see.
        mvn = self.tmp / "mvn"
        mvn.write_text('#!/bin/sh\nmkdir target && env > target/seen && cp target/seen target/hello.jar\n')
        mvn.chmod(0o755)

        def send(client, url, page, headers, params=None, **kwargs):
            self.sent.append((url, kwargs["files"]["pluginFile"]))
            return self.reply

        for patcher in (mock.patch.object(server, "ALLOW_DEPLOY", True),
                        mock.patch.object(server.shutil, "which", lambda name: str(mvn)),
                        mock.patch.object(server, "_send", send),
                        mock.patch.dict(server.os.environ, {"JOGET_PASSWORD": "pw-1234", "OPENAI_API_KEY": "sk-zzz"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_built_and_uploaded_only_after_apply_without_passwords(self):
        preview = server.preview_deploy_plugin("hello")
        self.assertIn("<project/>", preview)
        self.assertEqual(self.sent, [])
        self.assertTrue(json.loads(server.apply_change(change_id(preview)))["saved"])
        url, (name, data, _) = self.sent[0]
        self.assertTrue(url.endswith("/web/console/setting/plugin/upload/submit"))
        self.assertEqual(name, "hello.jar")
        self.assertNotIn(b"pw-1234", data)
        self.assertNotIn(b"sk-zzz", data)

    def test_changed_files_are_not_built(self):
        preview = server.preview_deploy_plugin("hello")
        (self.tmp / "plugins" / "hello" / "pom.xml").write_text("<project>x</project>")
        with self.assertRaisesRegex(RuntimeError, "changed after"):
            server.apply_change(change_id(preview))
        self.assertEqual(self.sent, [])

    def test_a_refused_upload_is_not_success(self):
        self.reply = mock.Mock(status_code=200, headers={})
        with self.assertRaisesRegex(RuntimeError, "did not install"):
            server.apply_change(change_id(server.preview_deploy_plugin("hello")))

    def test_off_by_default_and_needs_maven(self):
        with mock.patch.object(server, "ALLOW_DEPLOY", False), self.assertRaisesRegex(RuntimeError, "turned off"):
            server.preview_deploy_plugin("hello")
        with mock.patch.object(server.shutil, "which", lambda n: None), self.assertRaisesRegex(RuntimeError, "Maven"):
            server.preview_deploy_plugin("hello")


if __name__ == "__main__":
    unittest.main()
