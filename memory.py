"""What is kept per project between sessions: short notes and a cache of name lists.

Both files sit at the top of the project's backup folder. The cache only helps to
find things; previews and saves always read the current definition from Joget.
"""

import json
import os
import time
import uuid
from datetime import date
from pathlib import Path

MAX_NOTES = 60
MAX_CHARS = 300
CACHE_SECONDS = 60 * 60


def folder(project_id: str) -> Path:
    root = Path(os.environ.get("JOGET_BACKUP_DIR", str(Path.home() / ".joget-mcp" / "backups")))
    return root / "_projects" / project_id if project_id else root


def _read(path: Path, empty):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    return data if isinstance(data, type(empty)) else empty


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    temp.replace(path)


def notes(directory: Path) -> list[dict]:
    return _read(directory / "memory.json", [])


def add_note(directory: Path, text: str) -> dict:
    text = " ".join(str(text or "").split())
    if not text or len(text) > MAX_CHARS:
        raise ValueError(f"A note needs 1 to {MAX_CHARS} characters.")
    kept = notes(directory)
    for note in kept:
        if note["text"].lower() == text.lower():
            return note
    if len(kept) >= MAX_NOTES:
        raise ValueError(f"There are already {MAX_NOTES} notes. Delete one first.")
    note = {"id": uuid.uuid4().hex[:8], "text": text, "date": date.today().isoformat()}
    _write(directory / "memory.json", kept + [note])
    return note


def delete_note(directory: Path, note_id: str) -> bool:
    kept = notes(directory)
    left = [n for n in kept if n["id"] != note_id]
    if len(left) != len(kept):
        _write(directory / "memory.json", left)
    return len(left) != len(kept)


def cached(directory: Path, key: str, load, refresh: bool = False):
    """(value, age in seconds). Calls load() when there is no fresh copy."""
    store = _read(directory / "cache.json", {})
    entry = store.get(key)
    if entry and not refresh and time.time() - entry["at"] < CACHE_SECONDS:
        return entry["value"], int(time.time() - entry["at"])
    value = load()
    store = _read(directory / "cache.json", {})
    store[key] = {"at": time.time(), "value": value}
    _write(directory / "cache.json", store)
    return value, 0


def clear_cache(directory: Path) -> None:
    (directory / "cache.json").unlink(missing_ok=True)


def forget_all(directory: Path) -> None:
    clear_cache(directory)
    (directory / "memory.json").unlink(missing_ok=True)
