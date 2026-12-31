"""Reading a process design. The shape follows what probe_process.py showed on DX."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import server

DESIGN = {
    "xpdl": {"Package": {"WorkflowProcesses": {"WorkflowProcess": {
        "-Id": "loan", "-Name": "Loan",
        "Activities": {"Activity": [{"-Id": "start"}, {"-Id": "approve", "-Name": "Approve"}]},
        "Transitions": {"Transition": {"-From": "start", "-To": "approve"}},
    }}}},
    "activityForms": {"loan::approve": {"formId": "f1"}, "loanTwo::x": {"formId": "f2"}},
}


class Process(unittest.TestCase):
    def test_summary(self):
        with mock.patch.object(server, "_request", return_value=mock.Mock(json=lambda: DESIGN)):
            listed = json.loads(server.get_process_design("app", "1"))
            out = json.loads(server.get_process_design("app", "1", "loan"))
            part = server.get_process_part("app", "1", "activityForms.loan::approve.formId")
        self.assertEqual(listed, [{"id": "loan", "name": "Loan", "activities": 2}])
        self.assertEqual([a["id"] for a in out["activities"]], ["start", "approve"])
        self.assertEqual(out["routes"][0]["to"], "approve")
        self.assertEqual(out["activityForms"]["loan::approve"]["formId"], "f1")
        self.assertEqual(part, '"f1"')
        self.assertEqual(list(out["activityForms"]), ["loan::approve"])

    def test_unexpected_reply_is_reported(self):
        with mock.patch.object(server, "_request", return_value=mock.Mock(json=lambda: {"error": "x"})):
            with self.assertRaisesRegex(RuntimeError, "error"):
                server.get_process_design("app", "1")


if __name__ == "__main__":
    unittest.main()
