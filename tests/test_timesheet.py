"""The monthly timesheet built from the save and ticket records."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openpyxl import load_workbook

import timesheet


def save(folder, time, item, change="rename label", action="save_form", summary=""):
    folder.mkdir(parents=True, exist_ok=True)
    entry = {"time": time, "action": action, "app": "LK", "item": item, "change": change, "summary": summary,
             "backup": f"/x/LK/{item}__{time}.json"}
    with open(folder / "audit.jsonl", "a") as fh:
        fh.write(json.dumps(entry) + "\n")
    return entry


class Timesheet(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a = {"id": 1, "name": "UAT", "folder": Path(tmp.name) / "a"}
        self.b = {"id": 2, "name": "Cloud", "folder": Path(tmp.name) / "b"}

    def rows(self, **kw):
        return timesheet.rows([self.a, self.b], "2026-12", **kw)

    def test_a_day_is_split_in_half_hours_and_other_months_are_left_out(self):
        for item in ("f1", "f2", "f3"):
            save(self.a["folder"], "2026-12-04T10:00:00", item)
        save(self.a["folder"], "2026-11-30T10:00:00", "old")
        rows = self.rows()
        self.assertEqual([r["hours"] for r in rows], [3, 2.5, 2.5])
        self.assertEqual(rows[0]["task"], "rename label (form f1, app LK)")

    def test_two_projects_share_the_day_and_are_named(self):
        save(self.a["folder"], "2026-12-04T10:00:00", "f1")
        save(self.b["folder"], "2026-12-04T11:00:00", "f2")
        self.assertEqual(sum(r["hours"] for r in self.rows()), 8)
        self.assertTrue(self.rows()[0]["task"].startswith("UAT: "))
        self.assertEqual([r["hours"] for r in self.rows(only=2)], [4])

    def test_repeats_are_one_task_and_case_runs_are_not_counted(self):
        save(self.a["folder"], "2026-12-04T10:00:00", "f1")
        save(self.a["folder"], "2026-12-04T11:00:00", "f1", "add field")
        save(self.a["folder"], "2026-12-04T12:00:00", "c1", action="complete_task")
        self.assertEqual([r["hours"] for r in self.rows()], [8])
        self.assertIn("rename label; add field", self.rows()[0]["task"])

    def test_the_summary_is_used_and_joins_items(self):
        save(self.a["folder"], "2026-12-04T10:00:00", "f1", summary="Address: no special characters")
        save(self.a["folder"], "2026-12-04T11:00:00", "f2", summary="Address: no special characters")
        self.assertEqual([r["task"] for r in self.rows()], ["Address: no special characters (f1, f2)"])

    def test_saves_for_a_ticket_show_as_the_ticket(self):
        now = timesheet.datetime.now()
        entry = save(self.a["folder"], now.isoformat(timespec="seconds"), "f1")
        backup = "LK/" + Path(entry["backup"]).name
        timesheet.log_ticket(self.a["folder"], "ABC-1", "Wrong label", [{"backup": backup}])
        rows = timesheet.rows([self.a], now.strftime("%Y-%m"))
        self.assertEqual([(r["task"], r["hours"]) for r in rows], [("ABC-1 Wrong label", 8)])

    def test_the_month_has_every_day(self):
        save(self.a["folder"], "2026-12-05T10:00:00", "f1")  # a Saturday with work
        days = timesheet.calendar(self.rows(), "2026-12", "25")
        self.assertEqual(len(days), 31)
        self.assertEqual(days[4]["hours"], 8)
        self.assertEqual([days[i]["task"] for i in (5, 24, 0)], ["Week Off", "Holiday", ""])
        with self.assertRaises(ValueError):
            timesheet.calendar([], "2026-12", "32")

    def test_bad_month_is_refused(self):
        for month in ("", "2026-13", "../x"):
            with self.assertRaises(ValueError):
                timesheet.rows([], month)

    def test_excel_layout_totals_and_no_formulas_from_text(self):
        entry = lambda date, task, hours: {"date": date, "task": task, "hours": hours, "off": hours is None}
        data = timesheet.to_xlsx([entry("2026-12-04", "=HYPERLINK(1)", 4.0), entry("2026-12-04", "b", 4.0),
                                  entry("2026-12-05", "Week Off", None)], "Divyansh/")
        sheet = load_workbook(io.BytesIO(data)).active
        self.assertEqual(sheet.title, "DIVYANSH")
        self.assertEqual([c.value for c in sheet[1]], ["Date", "Task Details", "Hours", "Total"])
        self.assertEqual(sheet["B2"].data_type, "s")
        self.assertEqual(sorted(str(m) for m in sheet.merged_cells.ranges), ["A2:A3", "D2:D3"])
        self.assertEqual((sheet["D2"].value, sheet["D4"].value, sheet["B5"].value, sheet["D5"].value),
                         ("=SUM(C2:C3)", None, "Total", "=SUM(D2:D4)"))
        self.assertEqual(timesheet.filename("2026-12"), "UNCIA_TIMESHEET_DECEMBER_2026.xlsx")


if __name__ == "__main__":
    unittest.main()
