"""Accounts, login sessions and saved projects for web.py (SQLite).

Account passwords are hashed with scrypt. Joget passwords are encrypted, because the
agent has to send them to Joget. The key is in secret.key beside the database (or the
APP_SECRET_KEY environment variable): keep it apart from database backups.
"""
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet

SESSION_SECONDS = 7 * 24 * 3600


def _folder() -> Path:
    folder = Path(os.environ.get("AGENT_DATA_DIR") or Path.home() / ".joget-agent")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


def _run(sql: str, args: tuple = ()):
    """Run one statement. Returns (rows, last inserted id)."""
    path = _folder() / "agent.db"
    if not path.exists():
        os.close(os.open(path, os.O_CREAT, 0o600))
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE, salt BLOB, hash BLOB);
            CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER, expires REAL);
            CREATE TABLE IF NOT EXISTS projects(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, url TEXT,
                username TEXT, password BLOB, allow_write INTEGER);
            CREATE TABLE IF NOT EXISTS tasks(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, project_id INTEGER, title TEXT,
                ticket TEXT, status TEXT, created REAL, updated REAL, events TEXT);
            CREATE TABLE IF NOT EXISTS chats(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, project_id INTEGER, app_id TEXT,
                app_name TEXT, title TEXT, updated REAL);
            CREATE TABLE IF NOT EXISTS jira(user_id INTEGER PRIMARY KEY, url TEXT, email TEXT, token BLOB);
        """)
        if "allow_run" not in [row[1] for row in db.execute("PRAGMA table_info(projects)")]:
            db.execute("ALTER TABLE projects ADD COLUMN allow_run INTEGER DEFAULT 0")
        if "allow_deploy" not in [row[1] for row in db.execute("PRAGMA table_info(projects)")]:
            db.execute("ALTER TABLE projects ADD COLUMN allow_deploy INTEGER DEFAULT 0")
        if "allow_users" not in [row[1] for row in db.execute("PRAGMA table_info(projects)")]:
            db.execute("ALTER TABLE projects ADD COLUMN allow_users INTEGER DEFAULT 0")
        if "chat_id" not in [row[1] for row in db.execute("PRAGMA table_info(tasks)")]:
            db.execute("ALTER TABLE tasks ADD COLUMN chat_id INTEGER")
            # Tasks from before chats existed each become a chat of their own.
            db.execute("INSERT INTO chats(id, user_id, project_id, app_id, app_name, title, updated)"
                       " SELECT id, user_id, project_id, '', '', substr(title, 1, 80), updated FROM tasks")
            db.execute("UPDATE tasks SET chat_id=id")
        cursor = db.execute(sql, args)
        return cursor.fetchall(), cursor.lastrowid


def _cipher() -> Fernet:
    key = os.environ.get("APP_SECRET_KEY")
    if not key:
        path = _folder() / "secret.key"
        if not path.exists():
            with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "wb") as fh:
                fh.write(Fernet.generate_key())
        key = path.read_bytes()
    return Fernet(key)


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def create_user(email, password) -> int:
    email, password = str(email or "").strip().lower(), str(password or "")
    if "@" not in email or len(password) < 8:
        raise ValueError("Enter an email and a password of at least 8 characters.")
    salt = secrets.token_bytes(16)
    try:
        return _run("INSERT INTO users(email, salt, hash) VALUES (?,?,?)",
                    (email, salt, _hash(password, salt)))[1]
    except sqlite3.IntegrityError:
        raise ValueError("That email already has an account.")


def check_user(email, password) -> int:
    rows, _ = _run("SELECT id, salt, hash FROM users WHERE email=?", (str(email or "").strip().lower(),))
    user_id, salt, expected = rows[0] if rows else (None, b"0" * 16, b"")
    # Hash even for unknown emails, so both failures take about as long.
    if not hmac.compare_digest(_hash(str(password or ""), salt), expected):
        raise ValueError("Wrong email or password.")
    return user_id


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    _run("DELETE FROM sessions WHERE expires < ?", (time.time(),))
    _run("INSERT INTO sessions VALUES (?,?,?)", (_digest(token), user_id, time.time() + SESSION_SECONDS))
    return token


def user_for(token) -> int | None:
    if not token:
        return None
    rows, _ = _run("SELECT user_id FROM sessions WHERE token=? AND expires > ?", (_digest(token), time.time()))
    return rows[0][0] if rows else None


def end_session(token) -> None:
    if token:
        _run("DELETE FROM sessions WHERE token=?", (_digest(token),))


def add_project(user_id: int, name, url: str, username: str, password: str, allow_write: bool) -> int:
    name = str(name or "").strip()[:80]
    if not name:
        raise ValueError("Give the project a name.")
    return _run("INSERT INTO projects(user_id, name, url, username, password, allow_write) VALUES (?,?,?,?,?,?)",
                (user_id, name, url, username, _cipher().encrypt(password.encode()), int(allow_write)))[1]


def list_projects(user_id: int) -> list[dict]:
    """Never includes passwords: this goes to the browser."""
    rows, _ = _run("SELECT id, name, url, username, allow_write, allow_run, allow_deploy, allow_users FROM projects"
                   " WHERE user_id=? ORDER BY id", (user_id,))
    return [{"id": i, "name": n, "url": u, "username": un, "allow_write": bool(w), "allow_run": bool(r), "allow_deploy": bool(d), "allow_users": bool(m)}
            for i, n, u, un, w, r, d, m in rows]


def get_project(user_id: int, project_id) -> dict:
    """One project with its password, only for its owner."""
    rows, _ = _run("SELECT url, username, password, allow_write, allow_run, allow_deploy, allow_users FROM projects WHERE id=? AND user_id=?",
                   (project_id if isinstance(project_id, int) else -1, user_id))
    if not rows:
        raise ValueError("Project not found.")
    url, username, password, allow_write, allow_run, allow_deploy, allow_users = rows[0]
    return {"url": url, "username": username, "password": _cipher().decrypt(password).decode(),
            "allow_write": bool(allow_write), "allow_run": bool(allow_run),
            "allow_deploy": bool(allow_deploy), "allow_users": bool(allow_users)}


def delete_project(user_id: int, project_id: int) -> None:
    _run("DELETE FROM tasks WHERE project_id=? AND user_id=?", (project_id, user_id))
    _run("DELETE FROM chats WHERE project_id=? AND user_id=?", (project_id, user_id))
    _run("DELETE FROM projects WHERE id=? AND user_id=?", (project_id, user_id))


def set_jira(user_id: int, url: str, email: str, token: str) -> None:
    _run("INSERT OR REPLACE INTO jira VALUES (?,?,?,?)",
         (user_id, url, email, _cipher().encrypt(token.encode())))


def get_jira(user_id: int) -> dict | None:
    """Includes the token: never send this to the browser."""
    rows, _ = _run("SELECT url, email, token FROM jira WHERE user_id=?", (user_id,))
    if not rows:
        return None
    url, email, token = rows[0]
    return {"url": url, "email": email, "token": _cipher().decrypt(token).decode()}


def delete_jira(user_id: int) -> None:
    _run("DELETE FROM jira WHERE user_id=?", (user_id,))


def set_allow_write(user_id: int, project_id: int, allow: bool) -> None:
    _run("UPDATE projects SET allow_write=? WHERE id=? AND user_id=?", (int(allow), project_id, user_id))


def set_allow_run(user_id: int, project_id: int, allow: bool) -> None:
    _run("UPDATE projects SET allow_run=? WHERE id=? AND user_id=?", (int(allow), project_id, user_id))


def set_allow_deploy(user_id: int, project_id: int, allow: bool) -> None:
    _run("UPDATE projects SET allow_deploy=? WHERE id=? AND user_id=?", (int(allow), project_id, user_id))


def set_allow_users(user_id: int, project_id: int, allow: bool) -> None:
    _run("UPDATE projects SET allow_users=? WHERE id=? AND user_id=?", (int(allow), project_id, user_id))


# ---- chats and their tasks ----------------------------------------------------

def create_chat(user_id: int, project_id: int, app_id: str, app_name: str, title: str = "") -> int:
    return _run("INSERT INTO chats(user_id, project_id, app_id, app_name, title, updated) VALUES (?,?,?,?,?,?)",
                (user_id, project_id, app_id, app_name[:120], title[:80], time.time()))[1]


def get_chat(user_id: int, chat_id) -> dict:
    rows, _ = _run("SELECT id, project_id, app_id, app_name, title FROM chats WHERE id=? AND user_id=?",
                   (chat_id if isinstance(chat_id, int) else -1, user_id))
    if not rows:
        raise ValueError("Chat not found.")
    return dict(zip(("id", "project_id", "app_id", "app_name", "title"), rows[0]))


def list_chats(user_id: int, project_id: int) -> list[dict]:
    rows, _ = _run("SELECT c.id, c.app_id, c.app_name, c.title, c.updated,"
                   " (SELECT status FROM tasks t WHERE t.chat_id=c.id ORDER BY t.id DESC LIMIT 1)"
                   " FROM chats c WHERE c.user_id=? AND c.project_id=? ORDER BY c.updated DESC LIMIT 300",
                   (user_id, project_id))
    return [dict(zip(("id", "app_id", "app_name", "title", "updated", "status"), r)) for r in rows]


def delete_chat(user_id: int, chat_id: int) -> None:
    _run("DELETE FROM tasks WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    _run("DELETE FROM chats WHERE id=? AND user_id=?", (chat_id, user_id))


def create_task(user_id: int, project_id: int, chat_id: int, title: str, ticket: str | None) -> int:
    now = time.time()
    _run("UPDATE chats SET updated=?, title=CASE WHEN title='' THEN ? ELSE title END WHERE id=? AND user_id=?",
         (now, title[:80], chat_id, user_id))
    return _run("INSERT INTO tasks(user_id, project_id, chat_id, title, ticket, status, created, updated, events)"
                " VALUES (?,?,?,?,?,'running',?,?,'[]')",
                (user_id, project_id, chat_id, title[:500], ticket, now, now))[1]


def save_task(task_id: int, status: str, events: list) -> None:
    _run("UPDATE tasks SET status=?, updated=?, events=? WHERE id=?",
         (status, time.time(), json.dumps(events), task_id))


def chat_tasks(user_id: int, chat_id: int) -> list[dict]:
    rows, _ = _run("SELECT id, title, ticket, status, created, events FROM tasks"
                   " WHERE chat_id=? AND user_id=? ORDER BY id", (chat_id, user_id))
    return [{"id": r[0], "title": r[1], "ticket": r[2], "status": r[3], "created": r[4],
             "events": json.loads(r[5])} for r in rows]


def stop_unfinished_tasks() -> None:
    """Nothing is still running when the app starts."""
    _run("UPDATE tasks SET status='stopped' WHERE status IN ('running','waiting')")
