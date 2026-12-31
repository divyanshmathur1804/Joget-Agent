"""A developer's monthly timesheet in the company layout, built from the agent's records.

Two records per project folder: audit.jsonl (every save, written by the server) and
worklog.jsonl (every Jira ticket worked on, written by the web app). Each day with
work gets DAY_HOURS, split across that day's tasks in all projects.
"""

import io
import json
import re
from calendar import monthrange
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

DAY_HOURS = 8
FILE_PREFIX = "UNCIA_TIMESHEET"


def _lines(path: Path) -> list[dict]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def _backup_name(path) -> str:
    return "/".join(Path(str(path or "")).parts[-2:])


def log_ticket(directory: Path, key: str, summary: str, saves: list[dict]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    entry = {"time": datetime.now().isoformat(timespec="seconds"), "ticket": key, "summary": summary,
             "backups": [_backup_name(s.get("backup")) for s in saves if s.get("backup")]}
    with open(directory / "worklog.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def _tasks(directory: Path, month: str) -> dict:
    """{(day, what it is): description}. Repeated work on one thing in a day is one task."""
    tasks: dict = {}
    under_ticket = set()
    for entry in _lines(directory / "worklog.jsonl"):
        under_ticket.update(entry.get("backups") or [])
        day = str(entry.get("time", ""))[:10]
        if day.startswith(month) and entry.get("ticket"):
            tasks[day, "ticket", entry["ticket"]] = f"{entry['ticket']} {entry.get('summary', '')}".strip()
    items: dict = {}
    for entry in _lines(directory / "audit.jsonl"):
        day, action = str(entry.get("time", ""))[:10], str(entry.get("action", ""))
        if not day.startswith(month) or not action.startswith("save_"):
            continue  # case runs are not changes
        if _backup_name(entry.get("backup")) in under_ticket:
            continue  # already counted under its ticket
        key = (day, action[5:], str(entry.get("app")), str(entry.get("item")))
        summaries, notes = items.setdefault(key, ([], []))
        for kept, text in ((summaries, entry.get("summary")), (notes, entry.get("change"))):
            if text and str(text) not in kept:
                kept.append(str(text))
    # Items changed for the same described reason on a day make one line.
    lines: dict = {}
    for (day, kind, app, item), (summaries, notes) in items.items():
        if summaries:
            lines.setdefault((day, "; ".join(summaries)), []).append(item)
        else:
            tasks[day, kind, app, item] = f"{'; '.join(notes) or 'change'} ({kind} {item}, app {app})"
    for (day, text), names in lines.items():
        tasks[day, "saved", text] = f"{text} ({', '.join(names)})"
    return tasks


def _split(count: int) -> list[float]:
    """DAY_HOURS in half hours, or in hundredths on a day with more tasks than half hours."""
    step = 50 if count <= DAY_HOURS * 2 else 1
    base, extra = divmod(DAY_HOURS * 100 // step, count)
    return [(base + (i < extra)) * step / 100 for i in range(count)]


def rows(projects: list[dict], month: str, only=None) -> list[dict]:
    """The days with recorded work. projects: [{id, name, folder}]. `only` limits what is
    shown to one project id, but hours are still split across all of them, so a day never
    adds up to more than DAY_HOURS."""
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(month)):
        raise ValueError("Choose a month.")
    days: dict = {}
    seen = set()
    for project in projects:
        if project["folder"] in seen:  # the same connection added twice
            continue
        seen.add(project["folder"])
        for (day, *_), text in sorted(_tasks(project["folder"], month).items()):
            days.setdefault(day, []).append((project, text))
    shown = []
    for day in sorted(days):
        for (project, text), hours in zip(days[day], _split(len(days[day]))):
            if only is None or project["id"] == only:
                shown.append((day, project["name"], text, hours))
    several = len({name for _, name, _, _ in shown}) > 1  # name the project only if it matters
    return [{"date": day, "task": f"{name}: {text}" if several else text, "hours": hours, "off": False}
            for day, name, text, hours in shown]


def calendar(entries: list[dict], month: str, holidays: str = "") -> list[dict]:
    """Every day of the month. Days without recorded work stay blank for the developer,
    except weekends ("Week Off") and the day numbers given as holidays."""
    year, number = map(int, month.split("-"))
    last = monthrange(year, number)[1]
    days_off = set()
    for part in re.split(r"[,\s]+", str(holidays).strip()):
        if not part:
            continue
        if not part.isdigit() or not 1 <= int(part) <= last:
            raise ValueError("Enter holidays as day numbers, such as 25, 31.")
        days_off.add(int(part))
    out = []
    for n in range(1, last + 1):
        day = date(year, number, n)
        work = [e for e in entries if e["date"] == day.isoformat()]
        label = "Holiday" if n in days_off else "Week Off" if day.weekday() >= 5 else ""
        out += work or [{"date": day.isoformat(), "task": label, "hours": None, "off": bool(label)}]
    return out


def sheet_name(name: str) -> str:
    return re.sub(r"[\[\]:*?/\\\x00-\x1f]", "", str(name or "")).strip().upper()[:31] or "TIMESHEET"


def filename(month: str) -> str:
    year, number = map(int, month.split("-"))
    return f"{FILE_PREFIX}_{date(year, number, 1):%B}_{year}.xlsx".upper().replace(".XLSX", ".xlsx")


def to_xlsx(entries: list[dict], name: str = "") -> bytes:
    """The company layout: one row per task, date and day total merged over the day.
    Totals are formulas, so edited hours add up again."""
    book = Workbook()
    sheet = book.active
    sheet.title = sheet_name(name)
    sheet.append(["Date", "Task Details", "Hours", "Total"])
    blue, grey, yellow = (PatternFill("solid", fgColor=c) for c in ("0000FF", "D9D9D9", "FFFF00"))
    middle = Alignment(horizontal="center", vertical="center")
    for cell in sheet[1]:
        cell.fill, cell.alignment = blue, middle
        cell.font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    start = 2
    for i, entry in enumerate(entries):
        row = i + 2
        for column in range(1, 5):
            sheet.cell(row, column).fill = yellow if entry["off"] else grey
            sheet.cell(row, column).font = Font(name="Arial", size=10)
        task = sheet.cell(row, 2, re.sub(r"[\x00-\x1f]", " ", entry["task"]))
        task.data_type = "s"  # ticket titles are other people's text: never a formula
        task.alignment = Alignment(wrap_text=True, vertical="bottom")
        sheet.cell(row, 3, entry["hours"]).alignment = Alignment(horizontal="center", vertical="bottom")
        if i + 1 == len(entries) or entries[i + 1]["date"] != entry["date"]:
            day = sheet.cell(start, 1, datetime.strptime(entry["date"], "%Y-%m-%d").date())
            day.number_format, day.alignment = "DD-MMM-YYYY", middle
            if not entry["off"]:
                total = sheet.cell(start, 4, f"=SUM(C{start}:C{row})")
                total.alignment = middle
            if row > start:
                sheet.merge_cells(start_row=start, end_row=row, start_column=1, end_column=1)
                sheet.merge_cells(start_row=start, end_row=row, start_column=4, end_column=4)
            start = row + 1
    last = len(entries) + 1
    sheet.append([None, "Total", None, f"=SUM(D2:D{last})"])
    for cell in sheet[sheet.max_row]:
        cell.font = Font(name="Arial", size=10, bold=True)
    sheet.cell(sheet.max_row, 2).alignment = middle
    sheet.cell(sheet.max_row, 4).number_format = "0.0"
    for column, width in zip("ABCD", (19.9, 55.3, 29.6, 27.4)):
        sheet.column_dimensions[column].width = width
    data = io.BytesIO()
    book.save(data)
    return data.getvalue()
