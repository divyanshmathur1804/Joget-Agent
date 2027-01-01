"""Script changes are warned about and shown line by line."""
import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server

BSH = "org.joget.apps.form.lib.BeanShellFormBinder"
SCRIPT = "\n".join(f"line{i};" for i in range(400))
FORM = {"className": server.FORM_CLASS, "properties": {"id": "f", "tableName": "t"}, "elements": [
    {"className": "x.TextField", "properties": {
        "id": "branch", "loadBinder": {"className": BSH, "properties": {"script": SCRIPT}}}}]}


class Scripts(unittest.TestCase):
    def preview(self, path, value, element="branch"):
        with mock.patch.object(server, "_load_definition", lambda *a: copy.deepcopy(FORM)):
            return server.preview_set_form_property("a", "1", "f", element, path, value)

    def test_one_changed_line(self):
        out = self.preview("loadBinder.properties.script", SCRIPT.replace("line200;", "changed200;"))
        self.assertIn("WARNING: BeanShell script CHANGED at branch / loadBinder", out)
        self.assertIn("\n- line200;", out)
        self.assertIn("\n+ changed200;", out)
        self.assertNotIn("line100;", out)
        self.assertNotIn("\\n", out)
        self.assertLess(len(out.splitlines()), 30)

    def test_new_binder(self):
        out = self.preview("storeBinder", {"className": BSH, "properties": {"script": "a();\nreturn rows;"}}, "")
        self.assertIn("WARNING: BeanShell script ADDED at storeBinder", out)
        self.assertIn("\n+ a();\n+ return rows;", out)

    def test_other_changes_have_no_warning(self):
        self.assertNotIn("script", self.preview("label", "Branch"))


if __name__ == "__main__":
    unittest.main()
