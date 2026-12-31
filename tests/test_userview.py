"""Userview previews, save and restore against an in-memory Joget."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server


def menu(menu_id, label, **extra):
    return {"className": "org.joget.plugin.enterprise.CrudMenu",
            "properties": {"id": menu_id, "label": label, **extra}}


USERVIEW = {
    "className": server.USERVIEW_CLASS,
    "properties": {"id": "v", "name": "Portal"},
    "setting": {"properties": {}},
    "categories": [{"properties": {"label": "Login"},
                    "menus": [menu("m1", "Unsecured", datalistId="USLogin"),
                              menu("m2", "Secured", permission={"className": "Admin"})]}],
}


class Userview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stored = copy.deepcopy(USERVIEW)

        def save(kind, app_id, version, item_id, defn):
            self.assertEqual(kind, "userview")
            self.stored = copy.deepcopy(defn)

        for patcher in (
            mock.patch.object(server, "_load_definition", lambda *a: copy.deepcopy(self.stored)),
            mock.patch.object(server, "_post_save", save),
            mock.patch.object(server, "ALLOW_WRITE", True),
            mock.patch.object(server, "BACKUP_DIR", Path(tmp.name)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def change_id(self, preview):
        return preview.split("\n")[0].removeprefix("change_id: ")

    def test_rename_save_and_restore(self):
        preview = server.preview_set_menu_property("app", "1", "v", "m1", "label", "Unsecured Login")
        self.assertNotIn("WARNING", preview)
        self.assertEqual(self.stored, USERVIEW)  # previewing writes nothing
        result = json.loads(server.apply_change(self.change_id(preview)))
        self.assertTrue(result["verified_by_readback"])
        self.assertIn("userview.v__v1__", result["backup"])
        self.assertIn("userview.v__", server.list_backups(item_id="v"))
        undo = server.preview_restore_backup(result["backup"])
        server.apply_change(self.change_id(undo))
        self.assertEqual(self.stored, USERVIEW)

    def test_removing_a_menu_and_permissions_warn(self):
        new = copy.deepcopy(USERVIEW)
        del new["categories"][0]["menus"][1]
        preview = server._register_change("app", "1", "v", USERVIEW, new, "x", kind="userview")
        self.assertIn("REMOVED: m2", preview)
        self.assertIn("permission settings change", preview)

    def test_add_menu_needs_a_new_id(self):
        preview = server.preview_add_menu("app", "1", "v", "m1", json.dumps(menu("m3", "New")))
        self.assertNotIn("WARNING", preview)
        with self.assertRaisesRegex(RuntimeError, "unique"):
            server.preview_add_menu("app", "1", "v", "m1", json.dumps(menu("m2", "Copy")))

    def test_large_userviews_are_searched_not_dumped(self):
        self.stored["categories"][0]["menus"] = [menu(f"x{i}", f"Item {i}") for i in range(200)]
        summary = json.loads(server.list_userview_menus("app", "1", "v"))
        self.assertEqual((summary["menus"], summary["categories"]), (200, {"Login": 200}))
        self.assertEqual(json.loads(server.list_userview_menus("app", "1", "v", "item 199"))[0]["id"], "x199")

    def test_menus_are_listed(self):
        rows = json.loads(server.list_userview_menus("app", "1", "v"))
        self.assertEqual((rows[0]["id"], rows[0]["datalistId"], rows[0]["category"]), ("m1", "USLogin", "Login"))


if __name__ == "__main__":
    unittest.main()
