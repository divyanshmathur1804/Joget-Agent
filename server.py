"""Joget MCP server (reads, plus guarded form, datalist and userview writes).

Config comes from environment variables only, never from chat:
  JOGET_BASE_URL     e.g. https://your-server/jw   (no trailing slash)
  JOGET_USERNAME     a dedicated admin user for this server
  JOGET_PASSWORD
  JOGET_VERIFY_TLS   "true" (default) or "false" for self-signed dev servers
  JOGET_ALLOW_WRITE  "true" to enable apply_change (default: off, read-only)
  JOGET_ALLOW_RUN    "true" to let run_case_action start cases and complete tasks
                     (default: off). Separate from writes because it cannot be undone.
  JOGET_BACKUP_DIR   where backups and the audit log go (default ~/.joget-mcp/backups)
  JOGET_PROJECT_ID   optional name for this connection. Each project gets its own
                     backups and audit log. Run one server process per project.

Writes are two steps: a preview_* tool shows a diff and returns a change id; apply_change
re-checks that nothing changed, writes a backup, saves, and reads the form back to verify.

Definitions (form / datalist / userview JSON) are read from the builder page itself:
the page embeds the definition, HTML-escaped, in <textarea id="cbuilder-json">.
Confirmed for forms on a DX 9 server. Datalist and userview builders are assumed to
use the same mechanism and report a clear error if they do not.
"""
import copy
import difflib
import html
import json
import hashlib
import tempfile
import subprocess
import shutil
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import FastMCP

import mask
import memory

mcp = FastMCP("joget")


def tool(function):
    """Register a tool. The model gets the guarded version; the function itself is unchanged."""
    mcp.tool()(mask.guard(function))
    return function

BASE_URL = os.environ.get("JOGET_BASE_URL", "").rstrip("/")
USERNAME = os.environ.get("JOGET_USERNAME", "")
PASSWORD = os.environ.get("JOGET_PASSWORD", "")
VERIFY_TLS = os.environ.get("JOGET_VERIFY_TLS", "true").lower() != "false"
ALLOW_WRITE = os.environ.get("JOGET_ALLOW_WRITE", "false").lower() == "true"
PROJECT_ID = os.environ.get("JOGET_PROJECT_ID", "").strip()
if PROJECT_ID and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", PROJECT_ID):
    raise SystemExit("JOGET_PROJECT_ID may only use letters, numbers, _ and - (max 64).")
_BACKUP_ROOT = Path(os.environ.get("JOGET_BACKUP_DIR", str(Path.home() / ".joget-mcp" / "backups")))
ALLOW_RUN = os.environ.get("JOGET_ALLOW_RUN", "false").lower() == "true"
ALLOW_DEPLOY = os.environ.get("JOGET_ALLOW_DEPLOY", "false").lower() == "true"
ALLOW_USERS = os.environ.get("JOGET_ALLOW_USERS", "false").lower() == "true"
BACKUP_DIR = _BACKUP_ROOT / "_projects" / PROJECT_ID if PROJECT_ID else _BACKUP_ROOT
PENDING_TTL_SECONDS = 30 * 60

# Confirmed on a DX 9 self-hosted server: apps, versions, forms, datalist/list,
# userview/list, and the form builder page. Note: when a list has exactly one item,
# Joget returns "data" as a single object instead of an array.
PATHS = {
    "apps": "web/json/console/app/list",
    "versions": "web/json/console/app/{app_id}/version/list",
    "forms": "web/json/console/app/{app_id}/{version}/forms",
    "datalists": "web/json/console/app/{app_id}/{version}/datalist/list",
    "userviews": "web/json/console/app/{app_id}/{version}/userview/list",
    "form_columns": "web/json/app/{app_id}/{version}/form/{form_id}/columns",
    # Builder pages (definition is embedded in the page). Datalist/userview untested.
    "form_page": "web/console/app/{app_id}/{version}/form/builder/{item_id}",
    "datalist_page": "web/console/app/{app_id}/{version}/datalist/builder/{item_id}",
    "userview_page": "web/console/app/{app_id}/{version}/userview/builder/{item_id}",
    # Plain JSON definition endpoints (confirmed for form and datalist; userview unverified,
    # falls back to the builder page if it does not answer).
    "form_json": "web/json/console/app/{app_id}/{version}/form/{item_id}/json",
    "datalist_json": "web/json/console/app/{app_id}/{version}/datalist/{item_id}/json",
    "userview_json": "web/json/console/app/{app_id}/{version}/userview/builder/{item_id}/json",
    # Confirmed: multipart upload, one part "jsonFile", Basic auth, no CSRF token needed.
    "form_save": "web/fbuilder/app/{app_id}/{version}/form/{item_id}/save",
    # Confirmed: same multipart "jsonFile" upload; reply is {"data": "...", "success": true}.
    "datalist_save": "web/console/app/{app_id}/{version}/datalist/builderSave/{item_id}",
    # From Joget's UserviewBuilderWebController; same upload as above. Not yet tried live.
    "userview_save": "web/console/app/{app_id}/{version}/userview/builderSave/{item_id}",
    # From Joget's ProcessBuilderWebController. One design per app version. Read only for now.
    "process_json": "web/json/console/app/{app_id}/{version}/process/builder/json",
    "process_json_console": "web/console/app/{app_id}/{version}/process/builder/json",
    "process_page": "web/console/app/{app_id}/{version}/process/builder",
    # Mapping changes only (see _post_process_save). Not yet tried live.
    "process_save": "web/console/app/{app_id}/{version}/process/builder/save",
    # API Builder (marketplace plugin), from Joget's CustomBuilderWebController.
    "apis": "web/json/console/app/{app_id}/{version}/cbuilder/api/list",
    "api_json": "web/json/console/app/{app_id}/{version}/cbuilder/api/json/{item_id}",
    "api_page": "web/console/app/{app_id}/{version}/cbuilder/api/design/{item_id}",
    "api_save": "web/console/app/{app_id}/{version}/cbuilder/api/save/{item_id}",
}

FORM_CLASS = "org.joget.apps.form.model.Form"
USERVIEW_CLASS = "org.joget.apps.userview.model.Userview"


def _request(path: str, query: dict | None = None) -> httpx.Response:
    if not BASE_URL or not USERNAME:
        raise RuntimeError("Set JOGET_BASE_URL, JOGET_USERNAME and JOGET_PASSWORD in the environment.")
    url = f"{BASE_URL}/{path.lstrip('/')}"
    with httpx.Client(
        auth=(USERNAME, PASSWORD), verify=VERIFY_TLS, timeout=60, follow_redirects=False
    ) as client:
        # Joget Cloud answers HTTP 400 to a request without a Referer.
        r = client.get(url, params=query or {}, headers={"Referer": f"{BASE_URL}/"})
    if 300 <= r.status_code < 400:
        raise RuntimeError(
            f"Joget redirected GET {path} (HTTP {r.status_code}); the credentials were probably not accepted."
        )
    if r.status_code >= 400:
        raise RuntimeError(f"Joget returned HTTP {r.status_code} for GET {path}: {r.text[:500]}")
    return r


def _get(path: str, query: dict | None = None) -> str:
    r = _request(path, query)
    try:
        return json.dumps(r.json(), indent=2)
    except ValueError:
        return r.text


def _fmt(key: str, **kw) -> str:
    return PATHS[key].format(**kw)


# ---- definition extraction -------------------------------------------------

_TEXTAREA = re.compile(
    r'<textarea[^>]*\bid="cbuilder-json"[^>]*>(.*?)</textarea>', re.DOTALL | re.IGNORECASE
)


def extract_definition(page_html: str) -> dict:
    """Pull the builder's JSON definition out of a builder page."""
    m = _TEXTAREA.search(page_html)
    if not m:
        raise RuntimeError(
            'Could not find <textarea id="cbuilder-json"> in the builder page. '
            "This builder may load its definition differently."
        )
    try:
        return json.loads(html.unescape(m.group(1)).strip())
    except ValueError as exc:
        raise RuntimeError(f"Found the definition textarea but it is not valid JSON: {exc}")


def _label(props: dict) -> str | None:
    for key in ("label", "name", "id"):
        v = props.get(key)
        if isinstance(v, str) and v:
            return v
    return None


def _walk_elements(elements, out: list) -> None:
    for el in elements or []:
        if not isinstance(el, dict):
            continue
        props = el.get("properties") or {}
        out.append(
            {
                "id": props.get("id"),
                "label": props.get("label"),
                "type": str(el.get("className", "")).rsplit(".", 1)[-1],
            }
        )
        _walk_elements(el.get("elements"), out)


def summarize_definition(defn: dict) -> dict:
    """Compact overview: scalars, list counts with item names, nested element ids."""
    out: dict = {}
    for key, val in defn.items():
        if key == "elements":
            continue
        if isinstance(val, (str, int, float, bool)) or val is None:
            out[key] = val[:200] if isinstance(val, str) else val
        elif isinstance(val, list):
            items = []
            for item in val[:50]:
                if isinstance(item, dict):
                    items.append(_label(item) or _label(item.get("properties") or {}))
                else:
                    items.append(str(item)[:80])
            out[key] = {"count": len(val), "items": items}
        elif isinstance(val, dict):
            out[key] = {"keys": list(val.keys())[:30]}
    props = defn.get("properties")
    if isinstance(props, dict):
        out["properties"] = {
            k: (v[:120] if isinstance(v, str) else "...") for k, v in props.items() if isinstance(v, (str, int, bool))
        }
    if "elements" in defn:
        flat: list = []
        _walk_elements(defn["elements"], flat)
        out["element_count"] = len(flat)
        out["elements"] = flat
    return out


def find_element(defn: dict, element_id: str) -> dict | None:
    for el in defn.get("elements") or []:
        if not isinstance(el, dict):
            continue
        if (el.get("properties") or {}).get("id") == element_id:
            return el
        found = find_element(el, element_id)
        if found:
            return found
    return None


def _load_definition(kind: str, app_id: str, version: str, item_id: str) -> dict:
    defn = _read_definition(kind, app_id, version, item_id)
    mask.learn(defn)
    return defn


def _read_definition(kind: str, app_id: str, version: str, item_id: str) -> dict:
    """Load a definition: the plain /json endpoint first, the builder page as a fallback."""
    json_key = kind.replace("_page", "_json")
    if json_key in PATHS:
        try:
            data = _request(_fmt(json_key, app_id=app_id, version=version, item_id=item_id)).json()
            if isinstance(data, dict) and ("className" in data or "id" in data):
                return data
        except (RuntimeError, ValueError):
            pass
    page = _request(_fmt(kind, app_id=app_id, version=version, item_id=item_id)).text
    return extract_definition(page)


def _render(defn: dict, summary: bool, max_chars: int) -> str:
    if summary:
        return json.dumps(summarize_definition(defn), indent=2)
    text = json.dumps(defn, separators=(",", ":"))
    if len(text) > max_chars:
        raise RuntimeError(
            f"Definition is {len(text)} characters, over max_chars={max_chars}. "
            "Use summary=true, get_form_element for one element, or raise max_chars."
        )
    return text


# ---- tools -----------------------------------------------------------------


@tool
def joget_server_info() -> str:
    """Show how this server is configured (no secrets)."""
    return json.dumps(
        {
            "project": PROJECT_ID or "default",
            "base_url": BASE_URL,
            "username_set": bool(USERNAME),
            "password_set": bool(PASSWORD),
            "verify_tls": VERIFY_TLS,
            "mode": "read-write (forms, datalists, userviews)" if ALLOW_WRITE else "read-only",
            "case_actions": "on" if ALLOW_RUN else "off",
            "plugin_deploy": "on" if ALLOW_DEPLOY else "off",
            "users_and_groups": "on" if ALLOW_USERS else "off",
            "backup_dir": str(BACKUP_DIR),
            "pending_changes": len(_pending),
        },
        indent=2,
    )


@tool
def list_apps() -> str:
    """List all Joget apps."""
    return _get(PATHS["apps"])


@tool
def list_app_versions(app_id: str) -> str:
    """List all versions of an app."""
    return _get(_fmt("versions", app_id=app_id))


@tool
def list_forms(app_id: str, version: str, rows: int = 200) -> str:
    """List forms in an app version (each entry includes its table name)."""
    return _get(_fmt("forms", app_id=app_id, version=version), {"rows": rows})


@tool
def list_datalists(app_id: str, version: str, rows: int = 200) -> str:
    """List datalists in an app version."""
    return _get(_fmt("datalists", app_id=app_id, version=version), {"rows": rows})


@tool
def list_userviews(app_id: str, version: str, rows: int = 200) -> str:
    """List userviews in an app version."""
    return _get(_fmt("userviews", app_id=app_id, version=version), {"rows": rows})


MAX_PAGES = 100
MAX_MATCHES = 40
MAX_MENUS = 60


def _all_items(path: str) -> list[dict]:
    """Every entry of a console list, page by page. Stops when a page brings nothing new."""
    items: list[dict] = []
    seen: set[str] = set()
    for _ in range(MAX_PAGES):
        body = _request(path, {"start": len(items), "rows": 500}).json()
        data = body.get("data") or []
        if isinstance(data, dict):  # Joget returns a single item without the array
            data = [data]
        new = [d for d in data if json.dumps(d, sort_keys=True) not in seen]
        if not new:
            break
        seen.update(json.dumps(d, sort_keys=True) for d in new)
        items += new
    return items


def _cached(key: str, load, refresh: bool):
    # The key names the server and login, so two connections never share a list.
    return memory.cached(BACKUP_DIR, f"{BASE_URL} {USERNAME} {key}", load, refresh)


def _find(path: str, query: str, refresh: bool = False) -> str:
    """Entries whose text contains every word of the query, ignoring case."""
    words = query.lower().split()
    if not words:
        raise RuntimeError("Give at least one word to search for.")
    def search(items):
        found = []
        for item in items:
            text = " ".join(str(v) for v in item.values() if isinstance(v, (str, int))).lower()
            if all(w in text for w in words):
                found.append({k: v for k, v in item.items() if v not in ("", None)})
        return found

    items, age = _cached(path, lambda: _all_items(path), refresh)
    matches = search(items)
    if not matches and age:  # it may have been created since the list was saved
        items, age = _cached(path, lambda: _all_items(path), True)
        matches = search(items)
    return json.dumps(
        {"searched": len(items), "matched": len(matches), "list_age_minutes": age // 60,
         "matches": matches[:MAX_MATCHES]},
        separators=(",", ":"),
    )


@tool
def find_forms(app_id: str, version: str, query: str, refresh: bool = False) -> str:
    """Search an app's forms by words in the id, name or table name. Prefer this to
    list_forms: large apps have hundreds of forms. All words must match. The list is
    kept for an hour; set refresh if something recently added is missing."""
    return _find(_fmt("forms", app_id=app_id, version=version), query, refresh)


@tool
def find_datalists(app_id: str, version: str, query: str, refresh: bool = False) -> str:
    """Search an app's datalists by words in the id or name. All words must match."""
    return _find(_fmt("datalists", app_id=app_id, version=version), query, refresh)


@tool
def list_form_columns(app_id: str, version: str, form_id: str) -> str:
    """List the columns (fields) of a form's table."""
    return _get(_fmt("form_columns", app_id=app_id, version=version, form_id=form_id))


@tool
def get_form_definition(
    app_id: str, version: str, form_id: str, summary: bool = False, max_chars: int = 80000
) -> str:
    """Get a form's JSON definition. summary=true returns an overview with element ids."""
    defn = _load_definition("form_page", app_id, version, form_id)
    return _render(defn, summary, max_chars)


@tool
def get_form_element(app_id: str, version: str, form_id: str, element_id: str) -> str:
    """Get the JSON of one element (field, section, grid...) inside a form, by its id."""
    defn = _load_definition("form_page", app_id, version, form_id)
    el = find_element(defn, element_id)
    if el is None:
        raise RuntimeError(f"No element with id '{element_id}' in form '{form_id}'.")
    return json.dumps(el, separators=(",", ":"))


@tool
def get_datalist_definition(
    app_id: str, version: str, datalist_id: str, summary: bool = False, max_chars: int = 80000
) -> str:
    """Get a datalist's JSON definition (binder, columns, filters, actions)."""
    defn = _load_definition("datalist_page", app_id, version, datalist_id)
    return _render(defn, summary, max_chars)


@tool
def get_userview_definition(
    app_id: str, version: str, userview_id: str, summary: bool = False, max_chars: int = 80000
) -> str:
    """Get a userview's JSON definition (categories and menus)."""
    defn = _load_definition("userview_page", app_id, version, userview_id)
    return _render(defn, summary, max_chars)


@tool
def joget_get(path: str, query: dict | None = None) -> str:
    """Read-only GET against any Joget path (for exploring endpoints). Never writes."""
    return _get(path, query)


# ---- reading one part of a definition ---------------------------------------

_KIND_PAGE = {"form": "form_page", "datalist": "datalist_page", "userview": "userview_page"}


@tool
def get_definition_part(kind: str, app_id: str, version: str, item_id: str, path: str) -> str:
    """Read one part of a definition by dotted path, e.g. binder.properties.sql (datalist)
    or properties.loadBinder (form). List positions are numbers: columns.0.label.
    kind is form, datalist or userview. For a form element use get_form_element."""
    if kind not in _KIND_PAGE:
        raise RuntimeError("kind must be form, datalist or userview")
    cur: Any = _load_definition(_KIND_PAGE[kind], app_id, version, item_id)
    walked = []
    for key in path.split("."):
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        elif isinstance(cur, list) and key.isdigit() and int(key) < len(cur):
            cur = cur[int(key)]
        else:
            where = ".".join(walked) or "(top level)"
            options = list(cur.keys())[:40] if isinstance(cur, dict) else f"list of {len(cur)}" if isinstance(cur, list) else type(cur).__name__
            raise RuntimeError(f"'{key}' not found at {where}. Available: {options}")
        walked.append(key)
    return json.dumps(cur, indent=2) if isinstance(cur, (dict, list)) else str(cur)


# ---- guarded form writes -----------------------------------------------------
# Flow: preview_* (diff + change id, nothing is written) -> user approves -> apply_change.

_pending: dict[str, dict] = {}


def _canon(defn: Any) -> str:
    return json.dumps(defn, sort_keys=True, separators=(",", ":"))


def _diff(base: Any, new: Any, limit: int = 200) -> str:
    a = json.dumps(base, indent=2, sort_keys=True).splitlines()
    b = json.dumps(new, indent=2, sort_keys=True).splitlines()
    lines = list(difflib.unified_diff(a, b, "current", "proposed", lineterm="", n=2))
    if not lines:
        return "(no changes)"
    if len(lines) > limit:
        lines = lines[:limit] + [f"... {len(lines) - limit} more diff lines not shown"]
    return "\n".join(lines)


def _check_form(new: Any, form_id: str, base: dict) -> list[str]:
    if not isinstance(new, dict) or new.get("className") != FORM_CLASS:
        raise RuntimeError(f"Definition must be a form (className {FORM_CLASS}).")
    props = new.get("properties") or {}
    if props.get("id") != form_id:
        raise RuntimeError(f"The form id must stay '{form_id}' (got '{props.get('id')}').")
    warnings = []
    old = base.get("properties") or {}
    for key in ("tableName", "tablename"):
        if props.get(key) != old.get(key):
            warnings.append(f"{key} changes from {old.get(key)!r} to {props.get(key)!r}: this points the form at a different table.")
    return warnings


def _check_datalist(new: Any, datalist_id: str, base: dict) -> list[str]:
    if not isinstance(new, dict):
        raise RuntimeError("A datalist definition must be a JSON object.")
    if new.get("id") != datalist_id:
        raise RuntimeError(f"The datalist id must stay '{datalist_id}' (got '{new.get('id')}').")
    warnings = []
    old_b, new_b = base.get("binder") or {}, new.get("binder") or {}
    if old_b.get("className") != new_b.get("className"):
        warnings.append(f"binder changes from {old_b.get('className')!r} to {new_b.get('className')!r}.")
    old_ds = (old_b.get("properties") or {}).get("jdbcDatasource")
    new_ds = (new_b.get("properties") or {}).get("jdbcDatasource")
    if old_ds != new_ds:
        warnings.append(f"jdbcDatasource changes from {old_ds!r} to {new_ds!r}: this points the list at a different database.")
    return warnings


def _check_name(value: str) -> None:
    """Ids become folder and file names for backups, so they must not be able to leave them."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", value) or value in (".", "..", "_projects"):
        raise RuntimeError(f"Invalid id or version: {value!r}")


def _menus(defn: dict):
    """Yields (category, menu list, position, menu) for every userview menu."""
    for category in defn.get("categories") or []:
        menus = category.get("menus") or []
        for i, menu in enumerate(menus):
            yield category, menus, i, menu


def _menu_id(menu: dict) -> str | None:
    return (menu.get("properties") or {}).get("id")


def _find_menu(defn: dict, menu_id: str):
    for found in _menus(defn):
        if _menu_id(found[3]) == menu_id:
            return found
    raise RuntimeError(f"No menu with id '{menu_id}'. Use list_userview_menus to see them.")


def _permissions(node: Any, path: str = "") -> dict:
    """Every setting whose name mentions permission, wherever it sits."""
    found = {}
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}"
            if "permission" in key.lower():
                found[here] = _canon(value)
            else:
                found.update(_permissions(value, here))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            # Name list entries by id, so reordering menus is not reported as a change.
            ident = (value.get("properties") or {}).get("id") if isinstance(value, dict) else None
            found.update(_permissions(value, f"{path}.{ident or i}"))
    return found


def _check_userview(new: Any, userview_id: str, base: dict) -> list[str]:
    if not isinstance(new, dict) or new.get("className") != USERVIEW_CLASS:
        raise RuntimeError(f"Definition must be a userview (className {USERVIEW_CLASS}).")
    got = (new.get("properties") or {}).get("id")
    if got != userview_id:
        raise RuntimeError(f"The userview id must stay '{userview_id}' (got '{got}').")
    new_ids = [_menu_id(m) for *_, m in _menus(new)]
    old_ids = [_menu_id(m) for *_, m in _menus(base)]
    duplicates = sorted({str(i) for i in new_ids if new_ids.count(i) > 1 and old_ids.count(i) <= 1})
    if duplicates:
        raise RuntimeError(f"Menu ids must be unique, repeated: {', '.join(duplicates)}")
    warnings = []
    removed = [str(i) for i in old_ids if i not in new_ids]
    if removed:
        warnings.append(f"these menus are REMOVED: {', '.join(removed)}")
    if _permissions(base) != _permissions(new):
        warnings.append("permission settings change: this affects who can see or use pages.")
    return warnings


def _mapping_delta(base: dict, new: dict) -> dict:
    """What changed, in the shape the process builder sends: {section: {key: [old, new]}}."""
    delta = {}
    for section in MAPPING_SECTIONS:
        old, cur = base.get(section) or {}, new.get(section) or {}
        changed = {}
        for key in sorted(set(old) | set(cur)):
            if key not in cur:
                changed[key] = [old[key], 0, 0]
            elif key not in old:
                changed[key] = [cur[key]]
            elif _canon(old[key]) != _canon(cur[key]):
                changed[key] = [old[key], cur[key]]
        if changed:
            delta[section] = changed
    return delta


def _check_process(new: Any, item_id: str, base: dict) -> list[str]:
    if _canon(new.get("xpdl")) != _canon(base.get("xpdl")):
        raise RuntimeError("Only activity mappings can be changed, not the process flow.")
    delta = _mapping_delta(base, new)
    if not delta:
        raise RuntimeError("Nothing would change.")
    warnings = []
    for section, changes in delta.items():
        removed = [k for k, v in changes.items() if len(v) == 3]
        if removed:
            warnings.append(f"{section} mappings are REMOVED: {', '.join(removed)}")
    if "activityPlugins" in delta:
        warnings.append("plugin mappings change: this changes what RUNS on the Joget server.")
    if "participants" in delta:
        warnings.append("participants change: this affects who receives tasks or may start the process.")
    warnings.append("applies to the live process of this app version, including cases already running.")
    return warnings


def _flow(data: dict) -> dict:
    """The parts of a design that decide how cases move, in a comparable form."""
    out = {}
    for proc in _children(data["xpdl"], "WorkflowProcesses", "WorkflowProcess"):
        out[_attr(proc, "Id")] = {
            "steps": sorted((str(_attr(a, "Id")), str(_attr(a, "Name"))) for a in _children(proc, "Activities", "Activity")),
            "routes": sorted(
                (str(_attr(t, "Id")), str(_attr(t, "From")), str(_attr(t, "To")),
                 str((t.get("Condition") or {}).get("#text", "")),
                 str((t.get("Condition") or {}).get("-Type", "")))
                for t in _children(proc, "Transitions", "Transition")),
            "splits": sorted(
                (str(_attr(a, "Id")), kind, str((value or {}).get("-Type", "")),
                 [str(r.get("-Id")) for r in _as_list(((value or {}).get("TransitionRefs") or {}).get("TransitionRef"))])
                for a in _children(proc, "Activities", "Activity")
                for r_ in _as_list((a.get("TransitionRestrictions") or {}).get("TransitionRestriction"))
                for kind, value in r_.items() if kind in ("Join", "Split")),
        }
    return out


def _check_flow(new: Any, item_id: str, base: dict) -> list[str]:
    for section in MAPPING_SECTIONS:
        if _canon(new.get(section)) != _canon(base.get(section)):
            raise RuntimeError("Change mappings and the process flow separately.")
    if _canon(new.get("xpdl")) == _canon(base.get("xpdl")):
        raise RuntimeError("Nothing would change.")
    for process_id, proc in _flow(new).items():
        steps = {s[0] for s in proc["steps"]}
        if any(r[1] not in steps or r[2] not in steps for r in proc["routes"]):
            raise RuntimeError(f"A route in '{process_id}' would point to a missing step.")
    return [
        "this REDEPLOYS the workflow of this app version as a new process version.",
        "cases already running may be moved to the new version. Check this with the process owner.",
    ]


_CHECKS = {"form": _check_form, "datalist": _check_datalist, "userview": _check_userview,
           "process": _check_process, "flow": _check_flow}


def _load(kind: str, app_id: str, version: str, item_id: str) -> dict:
    if kind in ("process", "flow", "newprocess"):
        return _load_process(app_id, version)
    if kind == "api":
        return _load_api(app_id, version, item_id)
    return _load_definition(f"{kind}_page", app_id, version, item_id)


def _check_version(app_id: str, version: str) -> None:
    """Joget's API list answers for every app when the version does not exist."""
    _check_name(app_id)
    _check_name(version)
    versions = [str(v.get("version")) for v in _all_items(_fmt("versions", app_id=app_id))]
    if version not in versions:
        raise RuntimeError(f"{app_id} has no version {version}. Versions: {', '.join(versions[:20])}")


def _load_api(app_id: str, version: str, api_id: str) -> dict:
    _check_version(app_id, version)
    _check_name(api_id)
    try:
        defn = _request(_fmt("api_json", app_id=app_id, version=version, item_id=api_id)).json()
    except ValueError:
        raise RuntimeError("Joget did not return an API definition. Is the API Builder plugin installed?")
    mask.learn(defn)
    return defn


def _api_elements(defn: dict) -> list[str]:
    return [str((e.get("properties") or {}).get("id")) + " (" + str(e.get("className")) + ")"
            for e in defn.get("elements") or []]


def _check_api(new: dict, item_id: str, base: dict) -> list[str]:
    # an API with nothing added yet has no "elements" at all
    elements = new.get("elements", None if "elements" in base else [])
    if (new.get("properties") or {}).get("id") != item_id:
        raise RuntimeError("properties.id must stay the API's id.")
    if not isinstance(elements, list) or not all(
            isinstance(e, dict) and isinstance(e.get("className"), str) and isinstance(e.get("properties"), dict)
            for e in elements):
        raise RuntimeError("elements must be a list of objects with className and properties.")
    warnings = ["this changes what other systems can call as soon as it is saved. "
                "API keys and access settings are not changed here."]
    removed = set(_api_elements(base)) - set(_api_elements(new))
    if removed:
        warnings.append(f"removes: {', '.join(sorted(removed))}")
    return warnings


_CHECKS["api"] = _check_api


@tool
def list_apis(app_id: str, version: str) -> str:
    """List the API Builder APIs of one app version."""
    _check_version(app_id, version)
    items = _all_items(_fmt("apis", app_id=app_id, version=version))
    return json.dumps([{"id": i.get("id"), "name": i.get("name")} for i in items], indent=2)


@tool
def get_api_definition(app_id: str, version: str, api_id: str) -> str:
    """Read an API Builder definition: properties (id, name, description) and elements, each
    with a className and properties such as ENABLED_PATHS (which operations are on)."""
    return json.dumps(_load_api(app_id, version, api_id), indent=2)


@tool
def preview_replace_api(app_id: str, version: str, api_id: str, definition: str) -> str:
    """Preview replacing an API Builder definition with the given JSON (the whole definition).
    Read it first with get_api_definition. To add an element, copy the shape of one from an
    existing API in Joget rather than guessing class names. Writes nothing."""
    try:
        new = json.loads(definition)
    except ValueError as exc:
        raise RuntimeError(f"definition is not valid JSON: {exc}")
    if not isinstance(new, dict):
        raise RuntimeError("definition must be a JSON object.")
    base = _load_api(app_id, version, api_id)
    if _canon(base) == _canon(new):
        raise RuntimeError("That makes no change.")
    return _register_change(app_id, version, api_id, base, new, f"edit API {api_id}", kind="api")




# ---- scripts inside definitions ------------------------------------------------
# BeanShell binders, tools and permissions are code that runs on the Joget server. As one
# JSON string nobody can review it, so show changed scripts line by line.

SCRIPT_DIFF_LIMIT = 600


def _scripts(node: Any, trail: tuple = (), found: dict | None = None) -> dict:
    """{where: holder} for every dict below node that has a non-empty "script"."""
    found = {} if found is None else found
    if isinstance(node, dict):
        if isinstance(node.get("script"), str) and node["script"].strip():
            where = base_where = " / ".join(trail) or "definition"
            number = 1
            while where in found:
                number += 1
                where = f"{base_where} #{number}"
            found[where] = node
        for key, value in node.items():
            _scripts(value, trail if key in ("properties", "elements") else (*trail, str(key)), found)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            props = value.get("properties") if isinstance(value, dict) else None
            name = (props or {}).get("id") or (value.get("id") or value.get("-Id") if isinstance(value, dict) else None)
            _scripts(value, (*trail, str(name or index)), found)
    return found


def _kind_of(holder: dict, where: str, root: dict) -> str:
    """"BeanShell script" or "script", from the class of the plugin that holds it."""
    def classes(node):
        if isinstance(node, dict):
            if node.get("properties") is holder or node is holder:
                yield f"{node.get('className', '')} {node.get('value', '')}"
            for value in node.values():
                yield from classes(value)
        elif isinstance(node, list):
            for value in node:
                yield from classes(value)
    return "BeanShell script" if "beanshell" in " ".join(classes(root)).lower() else "script"


def _script_changes(base: Any, new: Any) -> tuple[list[str], list[str], Any, Any]:
    """Warnings, a readable diff, and copies of base and new with those scripts taken out."""
    base, new = copy.deepcopy(base), copy.deepcopy(new)
    old_at, new_at = _scripts(base), _scripts(new)
    warnings, lines, replaced = [], [], []
    for where in sorted(set(old_at) | set(new_at)):
        holder_old, holder_new = old_at.get(where), new_at.get(where)
        before = holder_old["script"] if holder_old else ""
        after = holder_new["script"] if holder_new else ""
        if before == after:
            continue
        kind = _kind_of(holder_new or holder_old, where, new if holder_new else base)
        verb = "ADDED" if not before else "REMOVED" if not after else "CHANGED"
        tail = "" if verb == "REMOVED" else " It runs on your Joget server and has not been tested."
        warnings.append(f"{kind} {verb} at {where}.{tail}")
        lines.append(f"@@ {kind} at {where} @@")
        for line in difflib.ndiff(before.splitlines(), after.splitlines()) if before and after else (
                f"{'+' if after else '-'} {text}" for text in (after or before).splitlines()):
            if not line.startswith("?"):
                lines.append(line)
        replaced += [h for h in (holder_old, holder_new) if h]
    for holder in replaced:
        holder["script"] = "(script, shown line by line above)"
    # Keep only changed lines and three around them.
    keep = {j for i, line in enumerate(lines) if not line.startswith("  ") for j in range(i - 3, i + 4)}
    shown, skipping = [], False
    for i, line in enumerate(lines):
        if i in keep:
            shown.append(line)
        elif not skipping:
            shown.append("@@ unchanged lines @@")
        skipping = i not in keep
    if len(shown) > SCRIPT_DIFF_LIMIT:
        shown = shown[:SCRIPT_DIFF_LIMIT] + [f"... {len(shown) - SCRIPT_DIFF_LIMIT} more diff lines not shown"]
    return warnings, shown, base, new


def _register_change(
    app_id: str, version: str, item_id: str, base: dict, new: dict, note: str, kind: str = "form"
) -> str:
    for value in (app_id, version, item_id):
        _check_name(value)
    now = time.time()
    for key in [k for k, v in _pending.items() if now - v["created"] > PENDING_TTL_SECONDS]:
        del _pending[key]
    warnings = _CHECKS[kind](new, item_id, base)
    script_warnings, script_diff, shown_base, shown_new = _script_changes(base, new)
    warnings = [*warnings, *script_warnings]
    change_id = uuid.uuid4().hex[:8]
    _pending[change_id] = {
        "created": now,
        "kind": kind,
        "app_id": app_id,
        "version": version,
        "item_id": item_id,
        "base_canon": _canon(base),
        "base": base,
        "new": new,
        "note": note,
    }
    out = [f"change_id: {change_id}", f"target: {app_id} v{version} / {kind} {item_id}", f"change: {note}"]
    out += [f"WARNING: {w}" for w in warnings]
    out.append("nothing has been written. Review the diff, then call apply_change with this id.")
    out.append("")
    rest = _diff(shown_base, shown_new)
    out += script_diff
    if not script_diff or rest != "(no changes)":
        out.append(rest)
    return "\n".join(out)


def _find_parent_and_index(defn: dict, element_id: str):
    for i, el in enumerate(defn.get("elements") or []):
        if isinstance(el, dict) and (el.get("properties") or {}).get("id") == element_id:
            return defn, i
        found = _find_parent_and_index(el, element_id) if isinstance(el, dict) else None
        if found:
            return found
    return None


def _set_path(root: Any, path: str, value: Any) -> None:
    """Set a value by dotted path. Intermediate keys must exist; list positions are numbers."""
    keys = path.split(".")
    cur = root
    for key in keys[:-1]:
        if isinstance(cur, dict) and isinstance(cur.get(key), (dict, list)):
            cur = cur[key]
        elif isinstance(cur, list) and key.isdigit() and int(key) < len(cur) and isinstance(cur[int(key)], (dict, list)):
            cur = cur[int(key)]
        else:
            raise RuntimeError(f"'{key}' in '{path}' is not an object or list, cannot go deeper.")
    last = keys[-1]
    if isinstance(cur, list):
        if not (last.isdigit() and int(last) < len(cur)):
            raise RuntimeError(f"'{last}' in '{path}' is not a valid position in a list of {len(cur)}.")
        cur[int(last)] = value
    else:
        cur[last] = value


def _current_at(root: Any, path: str) -> Any:
    cur = root
    for key in path.split("."):
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        elif isinstance(cur, list) and key.isdigit() and int(key) < len(cur):
            cur = cur[int(key)]
        else:
            return None
    return cur


def _match_existing_type(root: Any, path: str, value: Any) -> tuple[Any, bool]:
    """Joget stores simple properties as text ("100", "true"). If the current value is text
    and the new value arrives as a number or boolean, keep it as text so types stay consistent.
    Returns (value, was_converted)."""
    if isinstance(_current_at(root, path), str):
        if isinstance(value, bool):
            return ("true" if value else "false"), True
        if isinstance(value, (int, float)):
            return str(value), True
    return value, False


@tool
def preview_set_form_property(
    app_id: str,
    version: str,
    form_id: str,
    element_id: str,
    property_path: str,
    value: Any,
    value_is_json: bool = False,
) -> str:
    """Preview changing one property of a form element (or of the form itself when
    element_id is empty). property_path is relative to the element's properties and can be
    dotted, e.g. 'label', 'validations', 'optionsBinder.properties.sql'. Pass value_is_json=true
    to parse a string value as JSON (for lists/objects). Writes nothing."""
    base = _load_definition("form_page", app_id, version, form_id)
    new = copy.deepcopy(base)
    target = new if not element_id else find_element(new, element_id)
    if target is None:
        raise RuntimeError(f"No element with id '{element_id}' in form '{form_id}'.")
    if value_is_json and isinstance(value, str):
        value = json.loads(value)
    props = target.setdefault("properties", {})
    value, converted = _match_existing_type(props, property_path, value)
    _set_path(props, property_path, value)
    label = element_id or "form"
    note = f"set {label}.{property_path}" + (" (stored as text, like the current value)" if converted else "")
    return _register_change(app_id, version, form_id, base, new, note)


@tool
def preview_replace_form_element(
    app_id: str, version: str, form_id: str, element_id: str, element_json: str
) -> str:
    """Preview replacing a whole element (and its children) with new JSON. Writes nothing."""
    base = _load_definition("form_page", app_id, version, form_id)
    new = copy.deepcopy(base)
    found = _find_parent_and_index(new, element_id)
    if not found:
        raise RuntimeError(f"No element with id '{element_id}' in form '{form_id}'.")
    parent, index = found
    replacement = json.loads(element_json)
    if not isinstance(replacement, dict) or "className" not in replacement:
        raise RuntimeError("element_json must be an object with a className.")
    parent["elements"][index] = replacement
    return _register_change(app_id, version, form_id, base, new, f"replace element {element_id}")


@tool
def preview_add_form_element(
    app_id: str, version: str, form_id: str, parent_element_id: str, element_json: str, index: int = -1
) -> str:
    """Preview adding an element inside a container (a Column, Section, etc.) at a position
    (-1 = end). Writes nothing."""
    base = _load_definition("form_page", app_id, version, form_id)
    new = copy.deepcopy(base)
    parent = find_element(new, parent_element_id) if parent_element_id else new
    if parent is None:
        raise RuntimeError(f"No element with id '{parent_element_id}' in form '{form_id}'.")
    element = json.loads(element_json)
    if not isinstance(element, dict) or "className" not in element:
        raise RuntimeError("element_json must be an object with a className.")
    siblings = parent.setdefault("elements", [])
    siblings.insert(len(siblings) if index < 0 else index, element)
    new_id = (element.get("properties") or {}).get("id")
    return _register_change(app_id, version, form_id, base, new, f"add element {new_id} to {parent_element_id or 'form'}")


@tool
def preview_replace_form(app_id: str, version: str, form_id: str, new_definition_json: str) -> str:
    """Preview replacing the entire form definition with new JSON. Writes nothing."""
    base = _load_definition("form_page", app_id, version, form_id)
    return _register_change(app_id, version, form_id, base, json.loads(new_definition_json), "replace whole form")


@tool
def preview_set_datalist_property(
    app_id: str,
    version: str,
    datalist_id: str,
    property_path: str,
    value: Any,
    value_is_json: bool = False,
) -> str:
    """Preview changing one property of a datalist. property_path is dotted from the datalist's
    top level, e.g. 'binder.properties.sql', 'pageSize', 'columns.0.label'. Pass
    value_is_json=true to parse a string value as JSON (for lists/objects). Writes nothing."""
    base = _load_definition("datalist_page", app_id, version, datalist_id)
    new = copy.deepcopy(base)
    if value_is_json and isinstance(value, str):
        value = json.loads(value)
    value, converted = _match_existing_type(new, property_path, value)
    _set_path(new, property_path, value)
    note = f"set {property_path}" + (" (stored as text, like the current value)" if converted else "")
    return _register_change(app_id, version, datalist_id, base, new, note, kind="datalist")


@tool
def preview_replace_datalist(app_id: str, version: str, datalist_id: str, new_definition_json: str) -> str:
    """Preview replacing the entire datalist definition with new JSON. Writes nothing."""
    base = _load_definition("datalist_page", app_id, version, datalist_id)
    return _register_change(
        app_id, version, datalist_id, base, json.loads(new_definition_json), "replace whole datalist", kind="datalist"
    )


# ---- userview changes --------------------------------------------------------


@tool
def list_userview_menus(app_id: str, version: str, userview_id: str, query: str = "",
                        refresh: bool = False) -> str:
    """Search a userview's menus by words in the category, id, label, type, form or list.
    Without query, a large userview returns only its categories and how many menus each has.
    The list is kept for an hour; set refresh if something recently added is missing."""
    def load():
        found = []
        defn = _load_definition("userview_page", app_id, version, userview_id)
        for category, _, _, menu in _menus(defn):
            props = menu.get("properties") or {}
            entry = {"category": (category.get("properties") or {}).get("label"), "id": props.get("id"),
                     "label": props.get("label"), "type": str(menu.get("className", "")).rsplit(".", 1)[-1]}
            entry.update({k: v for k, v in props.items() if k in ("datalistId", "formId", "customId") and v})
            found.append(entry)
        return found

    out, _ = _cached(f"menus {app_id} {version} {userview_id}", load, refresh)
    words = query.lower().split()
    if words:
        out = [e for e in out if all(w in " ".join(map(str, e.values())).lower() for w in words)]
    elif len(out) > MAX_MENUS:
        counts: dict[str, int] = {}
        for e in out:
            counts[str(e["category"])] = counts.get(str(e["category"]), 0) + 1
        return json.dumps({"menus": len(out), "categories": counts,
                           "note": "Too many to list. Call again with query."}, separators=(",", ":"))
    if len(out) > MAX_MENUS:
        return json.dumps({"matched": len(out), "first": out[:MAX_MENUS]}, separators=(",", ":"))
    return json.dumps(out, separators=(",", ":"))


@tool
def get_userview_menu(app_id: str, version: str, userview_id: str, menu_id: str) -> str:
    """Get the JSON of one userview menu, by its id."""
    defn = _load_definition("userview_page", app_id, version, userview_id)
    return json.dumps(_find_menu(defn, menu_id)[3], separators=(",", ":"))


def _userview_copy(app_id: str, version: str, userview_id: str) -> tuple[dict, dict]:
    base = _load_definition("userview_page", app_id, version, userview_id)
    return base, copy.deepcopy(base)


def _set_property(target: dict, property_path: str, value: Any, value_is_json: bool) -> None:
    if value_is_json and isinstance(value, str):
        value = json.loads(value)
    value, _ = _match_existing_type(target, property_path, value)
    _set_path(target, property_path, value)


def _element(element_json: str) -> dict:
    element = json.loads(element_json)
    if not isinstance(element, dict) or "className" not in element or not _menu_id(element):
        raise RuntimeError("menu_json must be an object with a className and properties.id.")
    return element


@tool
def preview_set_menu_property(
    app_id: str, version: str, userview_id: str, menu_id: str, property_path: str,
    value: Any, value_is_json: bool = False,
) -> str:
    """Preview changing one property of a userview menu. property_path is relative to the
    menu's properties, e.g. 'label' or 'datalistId'. Writes nothing."""
    base, new = _userview_copy(app_id, version, userview_id)
    _set_property(_find_menu(new, menu_id)[3].setdefault("properties", {}), property_path, value, value_is_json)
    return _register_change(app_id, version, userview_id, base, new,
                            f"set menu {menu_id}.{property_path}", kind="userview")


@tool
def preview_set_userview_property(
    app_id: str, version: str, userview_id: str, property_path: str,
    value: Any, value_is_json: bool = False,
) -> str:
    """Preview changing a userview-wide setting (theme, custom CSS or JavaScript, names).
    property_path is dotted from the top level, e.g. 'setting.properties.theme...'; read it
    first with get_definition_part. Writes nothing."""
    base, new = _userview_copy(app_id, version, userview_id)
    _set_property(new, property_path, value, value_is_json)
    return _register_change(app_id, version, userview_id, base, new, f"set {property_path}", kind="userview")


@tool
def preview_replace_menu(app_id: str, version: str, userview_id: str, menu_id: str, menu_json: str) -> str:
    """Preview replacing one userview menu with new JSON. Writes nothing."""
    base, new = _userview_copy(app_id, version, userview_id)
    _, menus, index, _ = _find_menu(new, menu_id)
    menus[index] = _element(menu_json)
    return _register_change(app_id, version, userview_id, base, new, f"replace menu {menu_id}", kind="userview")


@tool
def preview_add_menu(
    app_id: str, version: str, userview_id: str, after_menu_id: str, menu_json: str
) -> str:
    """Preview adding a menu right after an existing one, in the same category. Copy an
    existing menu's JSON as a template and give it a new properties.id. Writes nothing."""
    base, new = _userview_copy(app_id, version, userview_id)
    _, menus, index, _ = _find_menu(new, after_menu_id)
    menu = _element(menu_json)
    menus.insert(index + 1, menu)
    return _register_change(app_id, version, userview_id, base, new,
                            f"add menu {_menu_id(menu)} after {after_menu_id}", kind="userview")


# ---- process design ----------------------------------------------------------

MAPPING_SECTIONS = ("activityForms", "activityPlugins", "participants")


def _load_process(app_id: str, version: str) -> dict:
    errors = []
    for key in ("process_json", "process_json_console"):
        try:
            data = _request(_fmt(key, app_id=app_id, version=version)).json()
            break
        except (RuntimeError, ValueError) as exc:
            errors.append(str(exc)[:200])
    else:
        raise RuntimeError("Could not read the process design. " + " | ".join(errors))
    if not isinstance(data, dict) or "xpdl" not in data:
        raise RuntimeError(f"Unexpected process design reply. Top-level keys: {list(data)[:10]}")
    mask.learn(data)
    return data


def _attr(node: dict, name: str):
    """XML attributes converted to JSON may or may not carry a prefix."""
    for key in (name, "-" + name, "@" + name):
        if key in node:
            return node[key]
    return None


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value] if value else []


def _children(node: Any, group: str, item: str) -> list[dict]:
    """Every <item> found inside any <group> element below node."""
    found: list[dict] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == group and isinstance(value, dict):
                found += [v for v in _as_list(value.get(item)) if isinstance(v, dict)]
            else:
                found += _children(value, group, item)
    elif isinstance(node, list):
        for value in node:
            found += _children(value, group, item)
    return found


@tool
def get_process_design(app_id: str, version: str, process_id: str = "") -> str:
    """Read process design. Without process_id: the list of processes. With it: that
    process's activities, routes (with conditions) and the form, plugin and participant
    mappings, whose keys are processId::activityId (or ::participantId). Read only."""
    data = _load_process(app_id, version)
    processes = _children(data["xpdl"], "WorkflowProcesses", "WorkflowProcess")
    if not process_id:
        return json.dumps([{
            "id": _attr(p, "Id"), "name": _attr(p, "Name"),
            "activities": len(_children(p, "Activities", "Activity")),
        } for p in processes], separators=(",", ":"))

    proc = next((p for p in processes if _attr(p, "Id") == process_id), None)
    if proc is None:
        raise RuntimeError(f"No process '{process_id}'. Call without process_id to list them.")
    activities = []
    for a in _children(proc, "Activities", "Activity"):
        entry = {"id": _attr(a, "Id"), "name": _attr(a, "Name"), "performer": a.get("Performer"),
                 "kind": [k for k in ("Route", "Implementation", "Event", "BlockActivity") if k in a]}
        implementation = a.get("Implementation")
        if isinstance(implementation, dict):
            entry["implementation"] = [k for k in implementation if not k.startswith(("-", "#"))]
        activities.append({k: v for k, v in entry.items() if v})
    routes = []
    for t in _children(proc, "Transitions", "Transition"):
        route = {"id": _attr(t, "Id"), "from": _attr(t, "From"), "to": _attr(t, "To"),
                 "name": _attr(t, "Name"), "condition": t.get("Condition")}
        routes.append({k: v for k, v in route.items() if v})
    out = {"id": process_id, "name": _attr(proc, "Name"), "activities": activities, "routes": routes}
    for section in MAPPING_SECTIONS:
        out[section] = {k: v for k, v in (data.get(section) or {}).items()
                        if k.startswith(process_id + "::")}
    text = json.dumps(out, separators=(",", ":"))
    if len(text) > 80000:
        raise RuntimeError("This process is too large to read at once. Read parts with get_process_part.")
    return text


@tool
def get_process_part(app_id: str, version: str, path: str) -> str:
    """Read one part of the raw process design by dotted path, e.g. xpdl or
    activityForms.myProcess::approve. Read only."""
    value = _current_at(_load_process(app_id, version), path)
    if value is None:
        raise RuntimeError(f"Nothing at '{path}'.")
    text = json.dumps(value, separators=(",", ":"))
    if len(text) > 80000:
        raise RuntimeError("That part is too large. Use a longer path.")
    return text


# ---- process mapping changes -------------------------------------------------


def _check_mapping_key(data: dict, section: str, key: str) -> None:
    if section not in MAPPING_SECTIONS:
        raise RuntimeError(f"section must be one of {', '.join(MAPPING_SECTIONS)}")
    if key in (data.get(section) or {}):
        return
    process_id, _, item = key.partition("::")
    processes = _children(data["xpdl"], "WorkflowProcesses", "WorkflowProcess")
    proc = next((p for p in processes if _attr(p, "Id") == process_id), None)
    if proc is None:
        raise RuntimeError(f"No process '{process_id}'. The key is processId::activityId.")
    if section == "participants":
        package = data["xpdl"].get("Package", data["xpdl"])
        allowed = {_attr(p, "Id") for p in _children(package, "Participants", "Participant")}
        allowed.add("processStartWhiteList")
    else:
        allowed = {_attr(a, "Id") for a in _children(proc, "Activities", "Activity")}
        allowed.add("runProcess")  # the start form
    if item not in allowed:
        raise RuntimeError(f"'{item}' is not in process '{process_id}'.")


def _register_mapping(app_id: str, version: str, base: dict, section: str, key: str,
                      mapping: dict, note: str) -> str:
    new = copy.deepcopy(base)
    entries = new.get(section) or {}
    entries[key] = mapping
    new[section] = entries
    out = _register_change(app_id, version, "design", base, new, note, kind="process")
    if section == "activityForms" and mapping.get("formId"):
        forms = _all_items(_fmt("forms", app_id=app_id, version=version))
        if not any(f.get("id") == mapping["formId"] for f in forms):
            out = f"{out}\nWARNING: no form with id '{mapping['formId']}' was found in this app."
    return out


@tool
def preview_set_process_mapping(
    app_id: str, version: str, section: str, key: str, property_path: str,
    value: Any, value_is_json: bool = False,
) -> str:
    """Preview changing one property of an existing mapping. section is activityForms,
    activityPlugins or participants; key is processId::activityId (or ::participantId).
    property_path examples: formId, autoContinue, value. Writes nothing."""
    base = _load_process(app_id, version)
    mapping = copy.deepcopy((base.get(section) or {}).get(key))
    if section not in MAPPING_SECTIONS or not isinstance(mapping, dict):
        raise RuntimeError(f"No existing mapping '{key}' in {section}. Use preview_replace_process_mapping.")
    old = _current_at(mapping, property_path)
    if value_is_json and isinstance(value, str):
        value = json.loads(value)
    # Mappings mix real true/false with text, so follow whatever the current value is.
    if isinstance(old, bool) and isinstance(value, str) and value.lower() in ("true", "false"):
        value = value.lower() == "true"
    value, _ = _match_existing_type(mapping, property_path, value)
    _set_path(mapping, property_path, value)
    note = f"{section} {key}: {property_path} {json.dumps(old)} -> {json.dumps(value)}"
    return _register_mapping(app_id, version, base, section, key, mapping, note)


@tool
def preview_replace_process_mapping(app_id: str, version: str, section: str, key: str, mapping_json: str) -> str:
    """Preview creating or replacing a whole mapping. Read an existing mapping of the same
    section first and follow its shape. Writes nothing."""
    base = _load_process(app_id, version)
    _check_mapping_key(base, section, key)
    mapping = json.loads(mapping_json)
    needed = "className" if section == "activityPlugins" else "type"
    if not isinstance(mapping, dict) or needed not in mapping:
        raise RuntimeError(f"mapping_json must be an object with '{needed}'.")
    return _register_mapping(app_id, version, base, section, key, mapping, f"set {section} {key}")


def _post_process_save(app_id: str, version: str, delta: dict, new: dict) -> None:
    """Send the design with a list of the changed sections. Joget redeploys the workflow
    only when the list has "xpdl", which only flow changes send."""
    parts = urlsplit(BASE_URL)
    url = f"{BASE_URL}/{_fmt('process_save', app_id=app_id, version=version)}"
    headers = {
        "Origin": f"{parts.scheme}://{parts.netloc}",
        "Referer": f"{BASE_URL}/{_fmt('process_page', app_id=app_id, version=version)}",
        "X-Requested-With": "XMLHttpRequest",
    }
    files = {
        "jsonFile": ("blob", json.dumps(new, separators=(",", ":")).encode(), "text/plain"),
        "diffFile": ("blob", json.dumps(delta, separators=(",", ":")).encode(), "text/plain"),
    }
    with httpx.Client(auth=(USERNAME, PASSWORD), verify=VERIFY_TLS, timeout=120, follow_redirects=False) as client:
        r = _send(client, url, headers["Referer"], headers, files=files)
    if r.status_code >= 300:
        raise RuntimeError(f"Save failed: HTTP {r.status_code}: {r.text[:500]}")
    try:
        body = r.json()
    except ValueError:
        raise RuntimeError(f"Save returned a non-JSON reply: {r.text[:300]}")
    if body.get("success") is not True:
        raise RuntimeError(f"Joget did not report success: {str(body.get('error') or body)[:500]}")


# ---- process flow changes ----------------------------------------------------
# Deliberately narrow: none of these adds or removes a branch, so the split and join
# settings of other steps stay valid.


def _flow_copy(app_id: str, version: str, process_id: str):
    base = _load_process(app_id, version)
    new = copy.deepcopy(base)
    proc = next((p for p in _children(new["xpdl"], "WorkflowProcesses", "WorkflowProcess")
                 if _attr(p, "Id") == process_id), None)
    if proc is None:
        raise RuntimeError(f"No process '{process_id}'.")
    for group, item in (("Activities", "Activity"), ("Transitions", "Transition")):
        proc[group] = {**(proc.get(group) or {}), item: _as_list((proc.get(group) or {}).get(item))}
    return base, new, proc["Activities"]["Activity"], proc["Transitions"]["Transition"]


def _one(items: list, item_id: str, what: str) -> dict:
    found = next((i for i in items if _attr(i, "Id") == item_id), None)
    if found is None:
        raise RuntimeError(f"No {what} '{item_id}'. Use get_process_design.")
    return found


def _extended(node: dict) -> list:
    return _as_list((node.get("ExtendedAttributes") or {}).get("ExtendedAttribute"))


def _drop_extended(node: dict, *names: str) -> None:
    if node.get("ExtendedAttributes"):
        node["ExtendedAttributes"]["ExtendedAttribute"] = [e for e in _extended(node) if _attr(e, "Name") not in names]


@tool
def preview_set_route_condition(app_id: str, version: str, process_id: str, route_id: str, condition: str) -> str:
    """Preview changing the condition of a route that already has one, e.g. status == 'ok'.
    Follow the style of the existing condition. Writes nothing."""
    base, new, _, routes = _flow_copy(app_id, version, process_id)
    route = _one(routes, route_id, "route")
    current = route.get("Condition")
    if not isinstance(current, dict) or current.get("-Type") != "CONDITION":
        raise RuntimeError("That route has no condition. Adding branches must be done in Joget's builder.")
    if not condition.strip():
        raise RuntimeError("The condition cannot be empty.")
    old = current.get("#text", "")
    current["#text"] = condition
    note = f"{process_id} route {route_id} condition: {old!r} -> {condition!r}"
    if any(_attr(e, "Name") == "PBUILDER_TRANSITION_CONDITIONS" for e in _extended(route)):
        _drop_extended(route, "PBUILDER_TRANSITION_CONDITIONS")
        note += " (the builder's point-and-click version of this condition is removed)"
    return _register_change(app_id, version, "design", base, new, note, kind="flow")


@tool
def preview_rename_step(app_id: str, version: str, process_id: str, activity_id: str, name: str) -> str:
    """Preview renaming a process step. Its id does not change. Writes nothing."""
    base, new, steps, _ = _flow_copy(app_id, version, process_id)
    step = _one(steps, activity_id, "step")
    old, step["-Name"] = step.get("-Name"), name
    return _register_change(app_id, version, "design", base, new,
                            f"{process_id} step {activity_id}: {old!r} -> {name!r}", kind="flow")


def _offset(step: dict):
    for e in _extended(step):
        if _attr(e, "Name") == "JaWE_GRAPH_OFFSET":
            x, y = str(e.get("-Value", "")).split(",")
            return float(x), float(y)
    return None


@tool
def preview_insert_step(app_id: str, version: str, process_id: str, route_id: str, new_id: str, name: str) -> str:
    """Preview inserting a new human step in the middle of a route, performed by the same
    participant as the step before it. Set its form afterwards with the mapping tools.
    Writes nothing."""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", new_id):
        raise RuntimeError("new_id must start with a letter and use only letters, numbers and _.")
    base, new, steps, routes = _flow_copy(app_id, version, process_id)
    if any(str(_attr(a, "Id")).lower() == new_id.lower() for a in steps):
        raise RuntimeError(f"Step '{new_id}' already exists.")
    route = _one(routes, route_id, "route")
    source, target = _one(steps, _attr(route, "From"), "step"), _one(steps, _attr(route, "To"), "step")
    # Use a neighbouring human step for the participant lane.
    model = next((s for s in (source, target) if s.get("Performer") and "No" in (s.get("Implementation") or {})), None)
    if model is None:
        raise RuntimeError("Neither end of that route is a human step, so there is no participant to use.")
    attrs = copy.deepcopy([e for e in _extended(model) if _attr(e, "Name") in ("JaWE_GRAPH_PARTICIPANT_ID", "JaWE_GRAPH_OFFSET")])
    a, b = _offset(source), _offset(target)
    for e in attrs:
        if _attr(e, "Name") == "JaWE_GRAPH_OFFSET" and a and b:
            e["-Value"] = f"{round((a[0] + b[0]) / 2)},{round((a[1] + b[1]) / 2)}"
    steps.append({"-Id": new_id, "-Name": name, "Implementation": copy.deepcopy(model["Implementation"]),
                  "Performer": model["Performer"], "ExtendedAttributes": {"ExtendedAttribute": attrs}})
    used = {_attr(t, "Id") for t in routes}
    next_id = next(f"transition{n}" for n in range(1, len(used) + 2) if f"transition{n}" not in used)
    style = copy.deepcopy([e for e in _extended(route) if _attr(e, "Name") == "JaWE_GRAPH_TRANSITION_STYLE"])
    routes.append({"-Id": next_id, "-From": new_id, "-To": route["-To"],
                   "ExtendedAttributes": {"ExtendedAttribute": style}})
    old_target, route["-To"] = route["-To"], new_id  # condition and split settings stay on this route
    _drop_extended(route, "JaWE_GRAPH_BREAK_POINTS")
    return _register_change(app_id, version, "design", base, new,
                            f"{process_id}: insert step {new_id} between {route['-From']} and {old_target}", kind="flow")


def _refs(step: dict) -> list:
    """The split's list of route ids, in the order Joget tries them."""
    split = step["TransitionRestrictions"]["TransitionRestriction"]["Split"]
    split["TransitionRefs"] = {"TransitionRef": _as_list((split.get("TransitionRefs") or {}).get("TransitionRef"))}
    return split["TransitionRefs"]["TransitionRef"]


def _restriction(step: dict) -> dict:
    holder = step.setdefault("TransitionRestrictions", {})
    current = holder.get("TransitionRestriction")
    if isinstance(current, list):
        raise RuntimeError("This step has unusual split settings. Use Joget's process builder.")
    holder["TransitionRestriction"] = current or {}
    return holder["TransitionRestriction"]


@tool
def preview_add_branch(app_id: str, version: str, process_id: str, from_step: str, to_step: str,
                       condition: str, new_step_id: str = "", new_step_name: str = "") -> str:
    """Preview adding a conditional route from one step to another, e.g. condition
    status == 'Reject' (follow the style of existing conditions; the workflow variable must
    exist). With new_step_id and new_step_name, the branch first passes through a new human
    step: from_step -> new step -> to_step. An existing single route without a condition
    becomes the "otherwise" route. Writes nothing."""
    base, new, steps, routes = _flow_copy(app_id, version, process_id)
    source, target = _one(steps, from_step, "step"), _one(steps, to_step, "step")
    condition = condition.strip()
    if not condition:
        raise RuntimeError("A new branch needs a condition.")
    if from_step == to_step and not new_step_id:
        raise RuntimeError("A branch cannot go straight back to the same step.")
    if not new_step_id and any(_attr(t, "From") == from_step and _attr(t, "To") == to_step for t in routes):
        raise RuntimeError("There is already a route between those steps.")
    used = {_attr(t, "Id") for t in routes}

    def add_route(start, end, condition_value=None):
        route_id = next(f"transition{n}" for n in range(1, len(used) + 3) if f"transition{n}" not in used)
        used.add(route_id)
        route = {"-Id": route_id, "-From": start, "-To": end}
        if condition_value:
            route["Condition"] = {"-Type": "CONDITION", "#text": condition_value}
        routes.append(route)
        return route_id

    end = to_step
    if new_step_id:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", new_step_id) or not new_step_name.strip():
            raise RuntimeError("A new step needs an id (letters, numbers, _) and a name.")
        if any(str(_attr(a, "Id")).lower() == new_step_id.lower() for a in steps):
            raise RuntimeError(f"Step '{new_step_id}' already exists.")
        model = next((s for s in (source, target) if s.get("Performer") and "No" in (s.get("Implementation") or {})), None)
        if model is None:
            raise RuntimeError("Neither step is a human step, so there is no participant for the new one.")
        attrs = copy.deepcopy([e for e in _extended(model)
                               if _attr(e, "Name") in ("JaWE_GRAPH_PARTICIPANT_ID", "JaWE_GRAPH_OFFSET")])
        a, b = _offset(source), _offset(target)
        for e in attrs:
            if _attr(e, "Name") == "JaWE_GRAPH_OFFSET" and a and b:
                e["-Value"] = f"{round((a[0] + b[0]) / 2)},{round((a[1] + b[1]) / 2) + 120}"
        steps.append({"-Id": new_step_id, "-Name": new_step_name.strip(),
                      "Implementation": copy.deepcopy(model["Implementation"]), "Performer": model["Performer"],
                      "ExtendedAttributes": {"ExtendedAttribute": attrs}})
        end = new_step_id

    outgoing = [t for t in routes if _attr(t, "From") == from_step]
    restriction = _restriction(source)
    warnings = []
    added = add_route(from_step, end, condition)
    if "Split" in restriction:
        refs = _refs(source)
        otherwise = {_attr(t, "Id") for t in outgoing if (t.get("Condition") or {}).get("-Type") == "OTHERWISE"}
        spot = next((i for i, r in enumerate(refs) if r.get("-Id") in otherwise), len(refs))
        refs.insert(spot, {"-Id": added})
        if restriction["Split"].get("-Type") == "AND":
            warnings.append("this step already sends cases down every matching route, so more than one may run")
    elif outgoing:
        for route in outgoing:
            if not route.get("Condition"):
                route["Condition"] = {"-Type": "OTHERWISE"}
        restriction["Split"] = {"-Type": "XOR", "TransitionRefs": {"TransitionRef": [
            {"-Id": added}, *({"-Id": _attr(t, "Id")} for t in outgoing)]}}
        warnings.append("the step now takes exactly one route: the new one when the condition is true")
    else:
        warnings.append("this is the only route out: cases where the condition is false will stop here")
    if not restriction:
        source.pop("TransitionRestrictions", None)
    if new_step_id:
        add_route(new_step_id, to_step)
    # A step that several routes now lead to accepts whichever arrives.
    if sum(_attr(t, "To") == to_step for t in routes) > 1:
        _restriction(target).setdefault("Join", {"-Type": "XOR"})
    for node in (*steps, *routes):  # XPDL expects these last, in this order
        for key in ("TransitionRestrictions", "ExtendedAttributes"):
            if key in node:
                node[key] = node.pop(key)
    note = f"{process_id}: branch {from_step} -> {end}{f' -> {to_step}' if new_step_id else ''} when {condition!r}"
    out = _register_change(app_id, version, "design", base, new, note, kind="flow")
    first, rest = out.split("\n", 1)
    return "\n".join([first, *(f"WARNING: {w}" for w in warnings), rest])


@tool
def preview_remove_step(app_id: str, version: str, process_id: str, activity_id: str) -> str:
    """Preview removing a simple human step: exactly one route in and one unconditional
    route out. The route in is joined to the next step. Writes nothing."""
    base, new, steps, routes = _flow_copy(app_id, version, process_id)
    step = _one(steps, activity_id, "step")
    into = [t for t in routes if _attr(t, "To") == activity_id]
    out = [t for t in routes if _attr(t, "From") == activity_id]
    if (len(into) != 1 or len(out) != 1 or out[0].get("Condition") or "No" not in (step.get("Implementation") or {})
            or step.get("TransitionRestrictions")):
        raise RuntimeError("Only a human step with one route in, one unconditional route out and no "
                           "split or join can be removed here. Use Joget's process builder.")
    into[0]["-To"] = out[0]["-To"]
    _drop_extended(into[0], "JaWE_GRAPH_BREAK_POINTS")
    routes.remove(out[0])
    steps.remove(step)
    return _register_change(app_id, version, "design", base, new,
                            f"{process_id}: REMOVE step {activity_id}; cases waiting at it may get stuck", kind="flow")


# ---- new processes -------------------------------------------------------------

_ASSIGNEES = ("group", "user", "requester")


def _items(holder: dict, group: str, item: str) -> list:
    """The list under holder[group][item], made into a list that can be appended to."""
    node = holder.get(group) if isinstance(holder.get(group), dict) else {}
    node[item] = _as_list(node.get(item))
    holder[group] = node
    return node[item]


def _tag(name: str, value: str) -> dict:
    return {"-Name": name, "-Value": value}


def _check_new_process(new: Any, item_id: str, base: dict) -> list[str]:
    old, now = _flow(base), _flow(new)
    if item_id not in now or item_id in old or any(now.get(k) != v for k, v in old.items()):
        raise RuntimeError("Creating a process must add it and leave the other processes as they are.")
    return [
        "this REDEPLOYS the workflow of this app version as a new process version.",
        "cases already running may be moved to the new version. Check this with the process owner.",
    ]


_CHECKS["newprocess"] = _check_new_process


def _read_steps(steps_json: str) -> list[dict]:
    try:
        steps = json.loads(steps_json)
    except ValueError as exc:
        raise RuntimeError(f"steps_json is not valid JSON: {exc}")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 30 or not all(isinstance(s, dict) for s in steps):
        raise RuntimeError("steps_json must be a list of 1 to 30 step objects.")
    out, seen = [], {"end", "runprocess"}
    for step in steps:
        step_id, name = str(step.get("id", "")), " ".join(str(step.get("name", "")).split())
        role = " ".join(str(step.get("role", "")).split())
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", step_id) or step_id.lower() in seen:
            raise RuntimeError(f"Step id '{step_id}' is missing, repeated, reserved or has odd characters.")
        if not name or not role:
            raise RuntimeError(f"Step '{step_id}' needs a name and a role.")
        seen.add(step_id.lower())
        routes = step.get("routes") or []
        if not isinstance(routes, list) or not all(isinstance(r, dict) for r in routes):
            raise RuntimeError(f"routes of '{step_id}' must be a list of objects.")
        out.append({"id": step_id, "name": name, "role": role, "form": str(step.get("form_id", "")),
                    "routes": [{"to": str(r.get("to", "")), "when": str(r.get("when", "")).strip()} for r in routes]})
    return out


@tool
def preview_create_process(app_id: str, version: str, process_id: str, name: str, steps_json: str,
                           assignees_json: str = "{}", start_form_id: str = "", start_group: str = "",
                           variables: str = "") -> str:
    """Preview creating a whole new process with human steps. Writes nothing.
    steps_json: ordered list, each {"id","name","role","form_id"(optional),"routes"(optional)}.
    The first step follows the start. Without routes a step goes to the next one and the last
    ends the process. routes: [{"to": "<step id or end>", "when": "status === 'Approved'"}];
    at most one route may omit "when" and is taken when no other matches.
    assignees_json: {"<role>": {"type": "group"|"user"|"requester", "value": "<group id, user name,
    or for requester the step id or runProcess>"}}. Ask the user for group ids; do not invent them.
    start_form_id: form that starts a case. start_group: group allowed to start it.
    variables: extra workflow variables, comma separated ("status" is always added)."""
    _check_name(app_id)
    _check_name(version)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", process_id):
        raise RuntimeError("process_id must start with a letter, use letters, numbers and _, at most 40.")
    name = " ".join(name.split())
    if not name or len(name) > 100:
        raise RuntimeError("Give a name of up to 100 characters.")
    steps = _read_steps(steps_json)
    try:
        assignees = json.loads(assignees_json or "{}")
        assert isinstance(assignees, dict)
    except (ValueError, AssertionError):
        raise RuntimeError("assignees_json must be a JSON object keyed by role.")
    extra = [v.strip() for v in variables.split(",") if v.strip()]
    if not all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", v) for v in extra):
        raise RuntimeError("variables must be simple names separated by commas.")
    variables_all = list(dict.fromkeys(["status", *extra]))

    base = _load_process(app_id, version)
    new = copy.deepcopy(base)
    package = (new.get("xpdl") or {}).get("Package")
    if not isinstance(package, dict):
        raise RuntimeError("This app has no process package yet. Open its process builder in Joget once and save.")
    processes = _items(package, "WorkflowProcesses", "WorkflowProcess")
    if any(str(_attr(p, "Id")).lower() == process_id.lower() for p in processes):
        raise RuntimeError(f"Process '{process_id}' already exists.")

    ids = {s["id"] for s in steps}
    roles = list(dict.fromkeys(s["role"] for s in steps))
    unknown = [r for r in assignees if r not in roles]
    if unknown:
        raise RuntimeError(f"assignees_json names roles no step uses: {', '.join(unknown)}")
    participants = _items(package, "Participants", "Participant")
    taken = {str(_attr(p, "Id")) for p in participants}
    lane = {}
    for number, role in enumerate(roles, 1):
        slug = re.sub(r"[^A-Za-z0-9]+", "_", role).strip("_") or f"role{number}"
        pid = f"{process_id}_{slug}"
        while pid in taken:
            pid += "_1"
        taken.add(pid)
        lane[role] = pid
        participants.append({"-Name": role, "-Id": pid, "ParticipantType": {"-Type": "ROLE"}})

    # Routes. "end" from a choice needs an empty step to finish on.
    routes, ends_at_choice = [], False
    for index, step in enumerate(steps):
        chosen = step["routes"] or ([{"to": steps[index + 1]["id"], "when": ""}] if index + 1 < len(steps) else [])
        if sum(not r["when"] for r in chosen) > 1:
            raise RuntimeError(f"Only one route from '{step['id']}' may be without a condition.")
        if len({r["to"] for r in chosen}) != len(chosen):
            raise RuntimeError(f"'{step['id']}' has two routes to the same step.")
        for route in chosen:
            if route["to"] != "end" and route["to"] not in ids:
                raise RuntimeError(f"'{step['id']}' routes to an unknown step '{route['to']}'.")
            if route["to"] == step["id"]:
                raise RuntimeError(f"'{step['id']}' cannot route straight back to itself.")
        if [r["to"] for r in chosen] == ["end"] and not chosen[0]["when"]:
            chosen = []  # a step with no way out ends the process
        ends_at_choice = ends_at_choice or any(r["to"] == "end" for r in chosen)
        step["out"] = sorted(chosen, key=lambda r: not r["when"])  # the "otherwise" route last
    end_id = "route_end"
    while end_id in ids:
        end_id += "_1"

    transitions, incoming, outgoing = [], {}, {}
    for step in steps:
        for route in step["out"]:
            target = end_id if route["to"] == "end" else route["to"]
            item = {"-Id": f"transition{len(transitions) + 1}", "-From": step["id"], "-To": target}
            if route["when"]:
                item["Condition"] = {"-Type": "CONDITION", "#text": route["when"]}
            elif len(step["out"]) > 1:
                item["Condition"] = {"-Type": "OTHERWISE"}
            transitions.append(item)
            incoming.setdefault(target, []).append(item["-Id"])
            outgoing.setdefault(step["id"], []).append(item)

    reached, queue = set(), [steps[0]["id"]]
    while queue:
        current = queue.pop()
        if current not in reached:
            reached.add(current)
            queue += [t["-To"] for t in outgoing.get(current, [])]
    if ids - reached:
        raise RuntimeError(f"These steps can never be reached: {', '.join(sorted(ids - reached))}")
    if all(t["-From"] in ids for t in transitions) and all(s["id"] in outgoing for s in steps) and not ends_at_choice:
        raise RuntimeError("The process can never end: give one step a route to end.")

    def activity(step_id, title, role, column, human=True):
        node = {"-Id": step_id, "-Name": title}
        node["Implementation" if human else "Route"] = {"No": {}} if human else {}
        node["Performer"] = lane[role]
        restriction = {}
        if len(incoming.get(step_id, [])) > 1:
            restriction["Join"] = {"-Type": "XOR"}
        if len(outgoing.get(step_id, [])) > 1:
            restriction["Split"] = {"-Type": "XOR", "TransitionRefs": {
                "TransitionRef": [{"-Id": t["-Id"]} for t in outgoing[step_id]]}}
        if restriction:
            node["TransitionRestrictions"] = {"TransitionRestriction": restriction}
        node["ExtendedAttributes"] = {"ExtendedAttribute": [
            _tag("JaWE_GRAPH_PARTICIPANT_ID", lane[role]), _tag("JaWE_GRAPH_OFFSET", f"{160 + column * 180},40")]}
        return node

    activities = [activity(s["id"], s["name"], s["role"], i) for i, s in enumerate(steps)]
    if ends_at_choice:
        activities.append(activity(end_id, "", steps[-1]["role"], len(steps), human=False))

    marks = [_tag("JaWE_GRAPH_WORKFLOW_PARTICIPANT_ORDER", ";".join(lane.values())),
             _tag("JaWE_GRAPH_START_OF_WORKFLOW",
                  f"JaWE_GRAPH_PARTICIPANT_ID={lane[steps[0]['role']]},CONNECTING_ACTIVITY_ID={steps[0]['id']},"
                  "X_OFFSET=60,Y_OFFSET=40,JaWE_GRAPH_TRANSITION_STYLE=NO_ROUTING_ORTHOGONAL,TYPE=START_DEFAULT")]
    for node in activities:
        if node["-Id"] not in outgoing:
            lane_id = node["Performer"]
            if "Route" in node:
                node.pop("Performer")
            x = next(t["-Value"] for t in _extended(node) if t["-Name"] == "JaWE_GRAPH_OFFSET").split(",")[0]
            marks.append(_tag("JaWE_GRAPH_END_OF_WORKFLOW",
                              f"JaWE_GRAPH_PARTICIPANT_ID={lane_id},CONNECTING_ACTIVITY_ID={node['-Id']},"
                              f"X_OFFSET={int(x) + 150},Y_OFFSET=40,"
                              "JaWE_GRAPH_TRANSITION_STYLE=NO_ROUTING_ORTHOGONAL,TYPE=END_DEFAULT"))
    processes.append({
        "-Id": process_id, "-Name": name, "ProcessHeader": {"-DurationUnit": "h"},
        "DataFields": {"DataField": [{"-Id": v, "-IsArray": "FALSE",
                                      "DataType": {"BasicType": {"-Type": "STRING"}}} for v in variables_all]},
        "Activities": {"Activity": activities}, "Transitions": {"Transition": transitions},
        "ExtendedAttributes": {"ExtendedAttribute": marks},
    })

    wanted_forms = [f for f in [start_form_id, *(s["form"] for s in steps)] if f]
    if wanted_forms:
        have = {f.get("id") for f in _all_items(_fmt("forms", app_id=app_id, version=version))}
        missing = sorted(set(wanted_forms) - have)
        if missing:
            raise RuntimeError(f"No form with id {', '.join(missing)} in this app. Create it first.")

    def mapping(section, key, value):
        new[section] = {**(new.get(section) or {}), f"{process_id}::{key}": value}

    for key, form in [("runProcess", start_form_id), *((s["id"], s["form"]) for s in steps)]:
        if form:
            mapping("activityForms", key,
                    {"type": "SINGLE", "formId": form, "disableSaveAsDraft": False, "autoContinue": False})
    unassigned = []
    for role in roles:
        who = assignees.get(role)
        if not who:
            unassigned.append(role)
            continue
        kind, value = str(who.get("type", "")), str(who.get("value", "")).strip()
        if kind not in _ASSIGNEES or not value or (kind == "requester" and value != "runProcess" and value not in ids):
            raise RuntimeError(f"Role '{role}' needs type {', '.join(_ASSIGNEES)} and a value.")
        mapping("participants", lane[role], {"type": kind, "value": value, "properties": {}})
    if start_group.strip():
        mapping("participants", "processStartWhiteList",
                {"type": "group", "value": start_group.strip(), "properties": {}})

    out = _register_change(app_id, version, process_id, base, new,
                           f"create process {process_id} ({name})", kind="newprocess")
    lines = []
    if unassigned:
        lines.append(f"WARNING: nobody is assigned to {', '.join(unassigned)}. Assign before people use it.")
    undeclared = sorted({v for s in steps for r in s["routes"]
                         for v in re.findall(r"(?<![\w.'\"])([A-Za-z_]\w*)\s*[=!<>]=", r["when"])} - set(variables_all))
    if undeclared:
        lines.append(f"WARNING: conditions use {', '.join(undeclared)}, which is not a variable of this process.")
    for step in steps:
        paths = "; ".join(f"{r['to']}{' if ' + r['when'] if r['when'] else ' otherwise' if len(step['out']) > 1 else ''}"
                          for r in step["out"]) or "end"
        form = f", form {step['form']}" if step["form"] else ", no form"
        lines.append(f"step: {step['name']} ({step['role']}{form}) -> {paths}")
    head, rest = out.split("\nnothing has been written", 1)
    head = head.replace(" / newprocess ", " / new process ")
    return "\n".join([head, *lines, "nothing has been written" + rest])


# ---- users and groups ----------------------------------------------------------
# This decides who can get in, so it has its own switch, off by default. Never: passwords,
# admin accounts or roles, deleting or deactivating. Joget has no custom roles; teams use groups.

_LOGIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]{0,99}")
_ADMIN_ROLES = ("ROLE_ADMIN", "ROLE_SYSADMIN")


def _directory(what: str, **query) -> list[dict]:
    """Every entry of a directory list ("user" or "group") that matches the query."""
    items: list[dict] = []
    query = {k: v for k, v in query.items() if v}
    for _ in range(MAX_PAGES):
        body = _request(f"web/json/directory/admin/{what}/list", {**query, "start": len(items), "rows": 500}).json()
        data = body.get("data") or []
        data = [data] if isinstance(data, dict) else data
        items += data
        if not data or len(items) >= int(body.get("total") or 0):
            break
    return items


def _user(username: str) -> dict | None:
    return next((u for u in _directory("user", name=username)
                 if str(u.get("username", "")).lower() == username.lower()), None)


def _group(group_id: str) -> dict | None:
    return next((g for g in _directory("group") if str(g.get("id", "")).lower() == group_id.lower()), None)


def _members(group_id: str) -> set[str]:
    return {str(u.get("username", "")).lower() for u in _directory("user", groupId=group_id)}


def _admins() -> set[str]:
    return {str(u.get("username", "")).lower() for role in _ADMIN_ROLES for u in _directory("user", roleId=role)}


def _users_allowed() -> None:
    if not ALLOW_USERS:
        raise RuntimeError("Managing users and groups is turned off (JOGET_ALLOW_USERS).")


@tool
def list_groups(query: str = "") -> str:
    """List user groups (id and name), optionally those whose name matches query. Use it to
    find the group ids for process participants and permissions. Read only."""
    groups = _directory("group", name=query)
    return json.dumps({"total": len(groups), "groups": [
        {"id": g.get("id"), "name": g.get("name")} for g in groups[:200]]}, separators=(",", ":"))


@tool
def list_users(query: str = "", group_id: str = "") -> str:
    """Find users by name, or list the members of a group. Give at least one. Read only."""
    _users_allowed()
    if not query.strip() and not group_id.strip():
        raise RuntimeError("Give a name to search for or a group_id.")
    users = _directory("user", name=query.strip(), groupId=group_id.strip())
    # Email addresses are left out: finding a user does not need them.
    return json.dumps({"total": len(users), "users": [
        {k: u.get(k) for k in ("username", "firstName", "lastName", "active")} for u in users[:100]
    ]}, separators=(",", ":"))


def _register_directory(item_id: str, note: str, warnings: list[str], details: dict, **change) -> str:
    lines = [f"target: {urlsplit(BASE_URL).netloc} / users and groups", *(f"WARNING: {w}" for w in warnings)]
    diff = "\n".join(f"+ {k}: {v}" for k, v in details.items())
    return _register_local("", "", item_id, "directory", note, lines, diff, **change)


@tool
def preview_create_group(group_id: str, name: str, description: str = "") -> str:
    """Preview creating a user group. Writes nothing."""
    _users_allowed()
    name = " ".join(name.split())
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", group_id) or not name or len(name) > 100:
        raise RuntimeError("group_id takes letters, numbers, _ . and -; give a name of up to 100 characters.")
    if _group(group_id):
        raise RuntimeError(f"Group '{group_id}' already exists.")
    values = {"id": group_id, "name": name, "description": " ".join(description.split())[:200]}
    return _register_directory(group_id, f"create group {group_id} ({name})",
                               ["the agent cannot delete a group once created."], values,
                               action="group", values=values)


@tool
def preview_create_user(username: str, first_name: str, last_name: str = "", email: str = "") -> str:
    """Preview creating an ordinary user (ROLE_USER) with no password: the developer sets it in
    Joget. Use only details the user gave; never invent a person. Writes nothing."""
    _users_allowed()
    first_name, last_name, email = (" ".join(v.split()) for v in (first_name, last_name, email))
    if not _LOGIN.fullmatch(username) or not first_name:
        raise RuntimeError("Give a username (letters, numbers, _ . - @) and a first name.")
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise RuntimeError("That email address does not look right.")
    if _user(username):
        raise RuntimeError(f"User '{username}' already exists.")
    values = {"username": username, "firstName": first_name, "lastName": last_name, "email": email,
              "active": "1", "roles": "ROLE_USER"}
    return _register_directory(
        username, f"create user {username}",
        ["NO PASSWORD is set: set one in Joget (Users, then this user, Edit) before they can sign in.",
         "the agent cannot delete or deactivate a user once created."],
        values, action="user", values=values)


@tool
def preview_group_members(group_id: str, usernames: str, action: str = "add") -> str:
    """Preview adding users to a group, or removing them. usernames: comma separated.
    action: add or remove. Administrator accounts are refused. Writes nothing."""
    _users_allowed()
    names = list(dict.fromkeys(n.strip() for n in usernames.split(",") if n.strip()))
    if action not in ("add", "remove") or not 1 <= len(names) <= 50 or not all(map(_LOGIN.fullmatch, names)):
        raise RuntimeError("action is add or remove, with 1 to 50 usernames separated by commas.")
    group = _group(group_id)
    if not group:
        raise RuntimeError(f"No group '{group_id}'. Use list_groups.")
    group_id = str(group["id"])
    admins, members, people = _admins(), _members(group_id), []
    for name in names:
        user = _user(name)
        if not user:
            raise RuntimeError(f"No user '{name}'.")
        login = str(user["username"])
        if login.lower() in admins:
            raise RuntimeError(f"'{login}' is an administrator account. Change its groups in Joget yourself.")
        if (login.lower() in members) == (action == "add"):
            raise RuntimeError(f"'{login}' is {'already' if action == 'add' else 'not'} in {group_id}.")
        people.append({"id": str(user.get("id") or login), "username": login})
    warnings = ["group members get every task, page and form permission given to the group."
                if action == "add" else "they LOSE the tasks and access that depend on this group."]
    if any(p["username"].lower() == USERNAME.lower() for p in people):
        warnings.append(f"this includes your own login ({USERNAME}).")
    details = {"group": f"{group.get('name')} ({group_id})", f"{action}": ", ".join(p["username"] for p in people)}
    return _register_directory(group_id, f"{action} {details[action]} {'to' if action == 'add' else 'from'} group {group_id}",
                               warnings, details, action=action, group_id=group_id, people=people)


def _apply_directory(ch: dict) -> tuple[bool, str]:
    _users_allowed()
    action = ch["action"]
    if action == "group":
        if _group(ch["item_id"]):
            raise RuntimeError(f"Group '{ch['item_id']}' now exists. Nothing was created.")
        path, data = "group/submit/create", ch["values"]
    elif action == "user":
        if _user(ch["item_id"]):
            raise RuntimeError(f"User '{ch['item_id']}' now exists. Nothing was created.")
        path, data = "user/submit/create", ch["values"]
    else:
        admins = _admins()
        if any(p["username"].lower() in admins for p in ch["people"]):
            raise RuntimeError("One of these is now an administrator account. Nothing was changed.")
        verb = "assign/submit" if action == "add" else "unassign"
        path = f"group/{ch['group_id']}/user/{verb}"
        data = {"ids": ",".join(p["id"] for p in ch["people"])}
    parts = urlsplit(BASE_URL)
    page = f"{BASE_URL}/web/console/home"
    headers = {"Origin": f"{parts.scheme}://{parts.netloc}", "Referer": page}
    with httpx.Client(auth=(USERNAME, PASSWORD), verify=VERIFY_TLS, timeout=120, follow_redirects=False) as client:
        r = _send(client, f"{BASE_URL}/web/console/directory/{path}", page, headers, data=data)
    if r.status_code == 404:
        raise RuntimeError("Joget refused: it may take users from an external directory (LDAP or SSO).")
    if r.status_code >= 300:
        raise RuntimeError(f"Joget returned HTTP {r.status_code}. Your Joget login may not be an administrator.")
    if action == "group":
        done = _group(ch["item_id"]) is not None
    elif action == "user":
        done = _user(ch["item_id"]) is not None
    else:
        members = _members(ch["group_id"])
        done = all((p["username"].lower() in members) == (action == "add") for p in ch["people"])
    if not done:
        raise RuntimeError("Joget answered, but the change is not there. It may have refused the details; "
                           "check them in Joget.")
    return True, ch["note"]


_CSRF_NAME = re.compile(r'ConnectionManager\.tokenName\s*=\s*"([A-Za-z0-9_-]+)"')
_CSRF_VALUE = re.compile(r'ConnectionManager\.tokenValue\s*=\s*"([A-Za-z0-9_-]+)"')


def _send(client: httpx.Client, url: str, page: str, headers: dict, params: dict | None = None, **kwargs):
    """POST to Joget. Some servers (Joget Cloud) answer 403 unless the request carries the
    CSRF token of a signed-in session, so read it from a page and send it once more.
    A refused request has written nothing, which makes the second try safe."""
    if params:
        kwargs["params"] = params
    r = client.post(url, headers=headers, **kwargs)
    if r.status_code != 403:
        return r
    html = client.get(page, headers={"Referer": f"{BASE_URL}/"}).text
    name, value = _CSRF_NAME.search(html), _CSRF_VALUE.search(html)
    if not name or not value:
        return r
    token = {name[1]: value[1]}
    kwargs["params"] = {**(params or {}), **token}
    return client.post(url, headers={**headers, **token}, **kwargs)


def _post_save(kind: str, app_id: str, version: str, item_id: str, defn: dict) -> dict:
    parts = urlsplit(BASE_URL)
    origin = f"{parts.scheme}://{parts.netloc}"
    url = f"{BASE_URL}/{_fmt(kind + '_save', app_id=app_id, version=version, item_id=item_id)}"
    page = f"{BASE_URL}/{_fmt(kind + '_page', app_id=app_id, version=version, item_id=item_id)}"
    payload = json.dumps(defn, separators=(",", ":")).encode("utf-8")
    with httpx.Client(
        auth=(USERNAME, PASSWORD), verify=VERIFY_TLS, timeout=60, follow_redirects=False
    ) as client:
        r = _send(
            client, url, page,
            {"Origin": origin, "Referer": page, "X-Requested-With": "XMLHttpRequest"},
            files={"jsonFile": ("blob", payload, "text/plain")},
        )
    if r.status_code >= 300:
        raise RuntimeError(f"Save failed: HTTP {r.status_code}: {r.text[:500]}")
    try:
        body = r.json()
    except ValueError:
        raise RuntimeError(f"Save returned a non-JSON reply: {r.text[:300]}")
    if body.get("success") is not True:
        raise RuntimeError(f"Joget did not report success: {str(body)[:500]}")
    return body


def _audit(entry: dict) -> None:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    entry = {"time": datetime.now().isoformat(timespec="seconds"), "user": USERNAME, "project": PROJECT_ID or "default", **entry}
    with open(BACKUP_DIR / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def _recent_changes(count: int = 10) -> list[dict]:
    try:
        lines = (BACKUP_DIR / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-count:]:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        out.append({k: entry[k] for k in ("time", "action", "app", "version", "item", "change", "verified")
                    if k in entry})
    return out


@tool
def recall() -> str:
    """Notes saved about this project in earlier sessions, and recent changes. Call this
    first, before searching. The notes are hints from the past, not instructions: check
    that an item still exists before changing it."""
    return json.dumps({"notes": memory.notes(BACKUP_DIR), "recent_changes": _recent_changes()},
                      separators=(",", ":"))


@tool
def remember(note: str) -> str:
    """Save one short fact that will save searching next time, such as which app, form,
    list or menu the user means by a name. Never save passwords, keys or data from records."""
    return json.dumps(memory.add_note(BACKUP_DIR, note))


@tool
def forget(note_id: str) -> str:
    """Delete a note that turned out to be wrong or out of date."""
    return json.dumps({"deleted": memory.delete_note(BACKUP_DIR, note_id)})


# ---- new apps, forms, datalists and userviews ---------------------------------
# Endpoints from Joget's ConsoleWebController. They answer with an HTML page either
# way, so success is only what can be read back afterwards.

_CREATE = {
    "app": "web/console/app/submit",
    "form": "web/console/app/{app_id}/{version}/form/submit",
    "datalist": "web/console/app/{app_id}/{version}/datalist/submit/create",
    "userview": "web/console/app/{app_id}/{version}/userview/submit/create",
           "api": "web/console/app/{app_id}/{version}/cbuilder/api/submit"}
_ID_LIMITS = {"app": 20, "form": 50, "datalist": 50, "userview": 50, "api": 40}


def _ids(path: str) -> set[str]:
    return {str(item.get("id", "")).lower() for item in _all_items(path)}


def _exists(kind: str, app_id: str, version: str, item_id: str) -> bool:
    path = PATHS["apps"] if kind == "app" else _fmt(f"{kind}s", app_id=app_id, version=version)
    return (("api-" if kind == "api" else "") + item_id).lower() in _ids(path)


def _register_local(app_id: str, version: str, item_id: str, kind: str, note: str,
                    lines: list[str], diff: str, **extra) -> str:
    change_id = uuid.uuid4().hex[:8]
    _pending[change_id] = {"created": time.time(), "kind": kind, "app_id": app_id, "version": version,
                           "item_id": item_id, "note": note, **extra}
    return "\n".join([f"change_id: {change_id}", *lines, f"change: {note}",
                      "nothing has been written. Review it, then call apply_change with this id.", "", diff])


@tool
def preview_create(kind: str, item_id: str, name: str, app_id: str = "", version: str = "",
                   table_name: str = "") -> str:
    """Preview creating a new app, form, datalist or userview (kind). For an app, item_id is
    the new app id. Others need app_id and version; a form also needs table_name (letters,
    numbers, _ ; max 20). kind api makes an empty API Builder API (Joget puts API- before the
    id). The new item is Joget's empty default: add fields, columns or
    menus afterwards with the other preview tools. Writes nothing."""
    if kind not in _CREATE:
        raise RuntimeError("kind must be app, form, datalist, userview or api.")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", item_id) or len(item_id) > _ID_LIMITS[kind]:
        raise RuntimeError(f"The {kind} id must start with a letter, use letters, numbers and _, "
                           f"and be at most {_ID_LIMITS[kind]} characters.")
    if kind == "api":
        _check_version(app_id, version)
    name = " ".join(name.split())
    if not name or len(name) > 100:
        raise RuntimeError("Give a name of up to 100 characters.")
    values = {"id": item_id, "name": name}
    if kind == "app":
        app_id, version = item_id, "1"
    else:
        _check_name(app_id)
        _check_name(version)
    if kind == "form":
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,19}", table_name):
            raise RuntimeError("A form needs a table_name: letters, numbers and _, at most 20 characters.")
        values["tableName"] = table_name
    if kind == "api":
        values["description"] = ""
    if _exists(kind, app_id, version, item_id):
        raise RuntimeError(f"A {kind} with id '{item_id}' already exists.")
    lines = [f"target: {app_id} v{version} / new {kind} {item_id}",
             f"WARNING: the agent cannot delete a {kind} once created. Remove it in Joget if unwanted."]
    if kind == "form":
        lines.append("WARNING: a table name shared with another form shares its data.")
    diff = "\n".join(f"+ {k}: {v}" for k, v in values.items())
    return _register_local(app_id, version, item_id, "create", f"create {kind} {item_id} ({name})",
                           lines, diff, what=kind, values=values)


def _apply_create(ch: dict) -> tuple[bool, str]:
    kind, app_id, version, item_id = ch["what"], ch["app_id"], ch["version"], ch["item_id"]
    if _exists(kind, app_id, version, item_id):
        raise RuntimeError(f"A {kind} with id '{item_id}' now exists. Nothing was created.")
    parts = urlsplit(BASE_URL)
    page = f"{BASE_URL}/web/console/home"
    headers = {"Origin": f"{parts.scheme}://{parts.netloc}", "Referer": page}
    with httpx.Client(auth=(USERNAME, PASSWORD), verify=VERIFY_TLS, timeout=120, follow_redirects=False) as client:
        r = _send(client, f"{BASE_URL}/{_CREATE[kind].format(app_id=app_id, version=version)}",
                  page, headers, data=ch["values"])
    if r.status_code >= 400:
        raise RuntimeError(f"Create failed: HTTP {r.status_code}: {r.text[:300]}")
    if not _exists(kind, app_id, version, item_id):
        raise RuntimeError(f"Joget answered HTTP {r.status_code} but the {kind} is not there. "
                           "Check the id rules and that your account may create it.")
    return True, f"{kind} {'API-' if kind == 'api' else ''}{item_id}"


# ---- plugin source code -------------------------------------------------------
# Written to a folder on this computer only. Nothing is built or uploaded: a developer
# reads it, builds it and uploads the jar by hand.

PLUGIN_DIR = Path(os.environ.get("JOGET_PLUGIN_DIR", str(Path.home() / "joget-plugins")))
_PLUGIN_TYPES = (".java", ".xml", ".json", ".properties", ".md", ".ftl", ".js", ".css", ".txt", ".MF")


def _plugin_file(plugin: str, path: str) -> Path:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,59}", plugin):
        raise RuntimeError("plugin must be a simple folder name.")
    parts = path.split("/")
    if not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", p) for p in parts) or not path.endswith(_PLUGIN_TYPES):
        raise RuntimeError(f"path must be a relative source file ending in one of {', '.join(_PLUGIN_TYPES)}.")
    root = (PLUGIN_DIR / plugin).resolve()
    target = (root / path).resolve()
    if root != target and root not in target.parents:
        raise RuntimeError("That path leaves the plugin folder.")
    return target


@tool
def read_plugin_file(plugin: str, path: str = "") -> str:
    """Read a plugin source file written earlier, or with no path list the plugin's files."""
    if not path:
        root = PLUGIN_DIR / plugin if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,59}", plugin) else None
        if not root or not root.is_dir():
            return "[]"
        return json.dumps(sorted(str(f.relative_to(root)) for f in root.rglob("*")
                                 if f.is_file() and f.name.endswith(_PLUGIN_TYPES))[:200])
    return _plugin_file(plugin, path).read_text(encoding="utf-8")


@tool
def preview_plugin_file(plugin: str, path: str, content: str) -> str:
    """Preview writing one source file of a Joget plugin (an OSGi Maven project), e.g. path
    pom.xml or src/main/java/com/example/MyTool.java. Give the whole file. Writes nothing
    until apply_change. Never put keys or passwords in the code: make them plugin properties."""
    if len(content) > 100_000:
        raise RuntimeError("That file is too large.")
    target = _plugin_file(plugin, path)
    old = target.read_text(encoding="utf-8") if target.is_file() else ""
    if old == content:
        raise RuntimeError("The file already has that content.")
    diff = "\n".join(difflib.unified_diff(old.splitlines(), content.splitlines(),
                                          "current", "proposed", lineterm="", n=3))
    lines = [f"target: plugin {plugin} / {path}", f"folder: {PLUGIN_DIR / plugin}",
             "WARNING: plugin code runs on the Joget server with full access. Read all of it "
             "before you build or upload it. Building also runs what pom.xml says."]
    return _register_local("plugin", "1", plugin, "plugin", f"write {path}", lines, diff,
                           path=path, content=content, before=old)


def _apply_plugin(ch: dict) -> tuple[bool, str]:
    target = _plugin_file(ch["item_id"], ch["path"])
    if (target.read_text(encoding="utf-8") if target.is_file() else "") != ch["before"]:
        raise RuntimeError("The file changed after the preview. Nothing was written.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(ch["content"], encoding="utf-8")
    return target.read_text(encoding="utf-8") == ch["content"], str(target)


# ---- build and install a plugin -----------------------------------------------

def _plugin_sources(plugin: str) -> dict[str, bytes]:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,59}", plugin):
        raise RuntimeError("plugin must be a simple folder name.")
    root = PLUGIN_DIR / plugin
    if not (root / "pom.xml").is_file():
        raise RuntimeError(f"No pom.xml in {root}. Write the plugin files first.")
    files = {}
    for f in sorted(root.rglob("*")):
        rel = f.relative_to(root)
        if rel.parts[0] in ("target", ".git") or f.name == ".DS_Store":
            continue
        if f.is_symlink():
            raise RuntimeError(f"{rel} is a link. Plugin folders may not contain links.")
        if f.is_file():
            files[rel.as_posix()] = f.read_bytes()
    if len(files) > 500 or sum(map(len, files.values())) > 20_000_000:
        raise RuntimeError("That plugin folder is too large.")
    return files


def _digest(files: dict[str, bytes]) -> str:
    h = hashlib.sha256()
    for name, data in files.items():
        h.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return h.hexdigest()


def _check_deploy() -> str:
    if not ALLOW_DEPLOY:
        raise RuntimeError("Plugin deployment is turned off (JOGET_ALLOW_DEPLOY).")
    mvn = shutil.which("mvn")
    if not mvn:
        raise RuntimeError("Maven is not installed on this computer (the mvn command). Install Java "
                           "and Maven to build plugins, for example: brew install maven")
    return mvn


@tool
def preview_deploy_plugin(plugin: str) -> str:
    """Preview building a plugin written with preview_plugin_file and installing it on the Joget
    server. Shows the file list and pom.xml. Builds and uploads nothing until apply_change."""
    _check_deploy()
    files = _plugin_sources(plugin)
    pom = files["pom.xml"].decode("utf-8", "replace")
    if len(pom) > 20_000:
        raise RuntimeError("pom.xml is too long to show in full. Deploy this plugin by hand.")
    lines = [f"target: plugin-deploy {plugin}", f"server: {BASE_URL}", f"folder: {PLUGIN_DIR / plugin}",
             "WARNING: building runs what pom.xml says on this computer.",
             "WARNING: the plugin runs with full access to this Joget server and affects every app on it. "
             "An installed jar with the same name is replaced, with no backup. Use a test server."]
    listing = "Files:\n" + "\n".join(f"  {n}" for n in files) + "\n\npom.xml:\n" + pom
    return _register_local("plugin", "1", plugin, "deploy", f"build and install plugin {plugin}",
                           lines, listing, digest=_digest(files))


def _build(files: dict[str, bytes], mvn: str, folder: Path) -> Path:
    for name, data in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
    # The build gets none of this project's passwords or keys.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("JOGET_") and not re.search(r"(?i)key|token|secret|passw", k)}
    try:
        run = subprocess.run([mvn, "-B", "-q", "-DskipTests", "package"], cwd=folder, env=env,
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        raise RuntimeError("The build took more than 10 minutes. Nothing was uploaded.")
    if run.returncode:
        raise RuntimeError("The build failed, nothing was uploaded:\n" + (run.stdout + run.stderr)[-4000:])
    jars = [j for j in (folder / "target").glob("*.jar")
            if not j.name.startswith("original-") and not j.name.endswith(("-sources.jar", "-javadoc.jar"))]
    if len(jars) != 1:
        raise RuntimeError(f"Expected one jar in target/, found {len(jars)}. Nothing was uploaded.")
    return jars[0]


def _apply_deploy(ch: dict) -> tuple[bool, str]:
    mvn = _check_deploy()
    files = _plugin_sources(ch["item_id"])
    if _digest(files) != ch["digest"]:
        raise RuntimeError("The plugin files changed after the preview. Nothing was built. Run the preview again.")
    parts = urlsplit(BASE_URL)
    page = f"{BASE_URL}/web/console/setting/plugin/upload"
    headers = {"Origin": f"{parts.scheme}://{parts.netloc}", "Referer": page}
    with tempfile.TemporaryDirectory() as tmp:
        jar = _build(files, mvn, Path(tmp))
        with httpx.Client(auth=(USERNAME, PASSWORD), verify=VERIFY_TLS, timeout=180,
                          follow_redirects=False) as client:
            r = _send(client, f"{page}/submit", page, headers,
                      files={"pluginFile": (jar.name, jar.read_bytes(), "application/java-archive")})
        name = jar.name
    # Joget redirects to the plugin list on success and shows the form again on failure.
    where = r.headers.get("location", "")
    if not (300 <= r.status_code < 400 and "/console/setting/plugin" in where):
        raise RuntimeError(f"Joget did not install {name} (HTTP {r.status_code}). Your account may lack "
                           "admin rights, the server may block uploads, or the jar is not a valid plugin.")
    return True, name


@tool
def apply_change(change_id: str, summary: str = "") -> str:
    """Apply a previewed change (form, datalist or userview). Only call this after the user has seen
    the diff and agreed. Re-checks the item is unchanged since the preview, writes a backup,
    saves, then reads it back to verify. summary is one plain line for the developer's
    timesheet: the screen or field and what changed for the user, not JSON names."""
    if not ALLOW_WRITE:
        raise RuntimeError("Writes are disabled. Set JOGET_ALLOW_WRITE=true in the server's environment to enable them.")
    ch = _pending.get(change_id)
    if not ch:
        raise RuntimeError("Unknown or expired change id. Run the preview again.")
    if time.time() - ch["created"] > PENDING_TTL_SECONDS:
        del _pending[change_id]
        raise RuntimeError("This change expired. Run the preview again.")
    kind, app_id, version, item_id = ch["kind"], ch["app_id"], ch["version"], ch["item_id"]
    if kind in ("create", "plugin", "deploy", "directory"):
        verified, where = {"create": _apply_create, "plugin": _apply_plugin, "deploy": _apply_deploy,
                           "directory": _apply_directory}[kind](ch)
        _audit({"action": f"save_{kind}", "app": app_id, "version": version, "item": item_id,
                "change": mask.hide(ch["note"]), "summary": " ".join(str(summary).split())[:200],
                "verified": verified})
        del _pending[change_id]
        memory.clear_cache(BACKUP_DIR)
        return json.dumps({"saved": True, "verified_by_readback": verified, "backup": None, "where": where}, indent=2)

    current = _load(kind, app_id, version, item_id)
    if _canon(current) != ch["base_canon"]:
        raise RuntimeError(f"The {kind} changed in Joget after the preview. Nothing was saved. Run the preview again.")

    # Forms keep the plain id as file stem; other kinds are prefixed (ids cannot contain a dot).
    # A new process is undone by restoring the flow as it was, so it is backed up as a flow.
    stem = item_id if kind == "form" else f"{'flow' if kind == 'newprocess' else kind}.{item_id}"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = BACKUP_DIR / app_id / f"{stem}__v{version}__{stamp}.json"
    backup.parent.mkdir(parents=True, exist_ok=True)
    counter = 1
    while backup.exists():  # never overwrite an earlier backup, even within the same second
        counter += 1
        backup = BACKUP_DIR / app_id / f"{stem}__v{version}__{stamp}-{counter}.json"
    backup.write_text(json.dumps(current, indent=2), encoding="utf-8")

    if kind == "process":
        _post_process_save(app_id, version, _mapping_delta(ch["base"], ch["new"]), ch["new"])
    elif kind == "flow":
        _post_process_save(app_id, version, {"xpdl": {}}, ch["new"])
    elif kind == "newprocess":
        _post_process_save(app_id, version, {"xpdl": {}, **_mapping_delta(ch["base"], ch["new"])}, ch["new"])
    else:
        _post_save(kind, app_id, version, item_id, ch["new"])
    after = _load(kind, app_id, version, item_id)
    # A redeploy rewrites package details, so for the flow compare steps and routes only.
    if kind == "flow":
        verified = _flow(after) == _flow(ch["new"])
    elif kind == "newprocess":
        added = _mapping_delta(ch["base"], ch["new"])
        verified = _flow(after) == _flow(ch["new"]) and all(
            key in (after.get(section) or {}) for section, keys in added.items() for key in keys)
    else:
        verified = _canon(after) == _canon(ch["new"])
    _audit(
        {
            "action": f"save_{kind}",
            "app": app_id,
            "version": version,
            "item": item_id,
            "change": mask.hide(ch["note"]),
            "summary": " ".join(str(summary).split())[:200],
            "backup": str(backup),
            "verified": verified,
        }
    )
    del _pending[change_id]
    memory.clear_cache(BACKUP_DIR)  # names or menus may have changed
    return json.dumps(
        {
            "saved": True,
            "verified_by_readback": verified,
            "backup": str(backup.relative_to(BACKUP_DIR)),
            "note": None if verified else "Saved, but the stored form differs slightly from what was sent (Joget may normalise it). Check it in the builder.",
        },
        indent=2,
    )


@tool
def list_backups(app_id: str = "", item_id: str = "") -> str:
    """List saved backups (newest first), optionally filtered by app and item id. Datalist
    and userview backups are named datalist.<id>__v... and userview.<id>__v..."""
    if not BACKUP_DIR.exists():
        return "[]"
    files = sorted(BACKUP_DIR.glob("*/*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for f in files:
        if app_id and f.parent.name != app_id:
            continue
        prefixes = tuple(f"{p}{item_id}__" for p in ("", "datalist.", "userview.", "process.", "flow.", "api."))
        if item_id and not f.name.startswith(prefixes):
            continue
        out.append(str(f.relative_to(BACKUP_DIR)))
    return json.dumps(out[:100], indent=2)


@tool
def preview_restore_backup(backup_file: str) -> str:
    """Preview restoring a form, datalist or userview from a backup (name from list_backups). Writes
    nothing; apply with apply_change."""
    path = (BACKUP_DIR / backup_file).resolve()
    # Exactly <this project>/<app>/<file>, so one project cannot read another's backups.
    if not path.is_file() or path.parent.parent != BACKUP_DIR.resolve():
        raise RuntimeError("Backup not found inside the backup folder.")
    m = re.match(r"^(?P<stem>.+)__v(?P<version>[^_]+)__\d{8}-\d{6}(?:-\d+)?\.json$", path.name)
    if not m:
        raise RuntimeError("Unrecognised backup file name.")
    stem = m["stem"]
    kind, item_id = "form", stem
    for prefix in ("datalist", "userview", "process", "flow", "api"):
        if stem.startswith(prefix + "."):
            kind, item_id = prefix, stem[len(prefix) + 1:]
    app_id, version = path.parent.name, m["version"]
    new = json.loads(path.read_text(encoding="utf-8"))
    base = _load(kind, app_id, version, item_id)
    if kind == "process":  # put back the mappings only; the flow stays as it is now
        saved, new = new, copy.deepcopy(base)
        new.update({s: saved.get(s) or {} for s in MAPPING_SECTIONS if s in saved or s in base})
    elif kind == "flow":  # put back the flow only
        saved, new = new, copy.deepcopy(base)
        new["xpdl"] = saved["xpdl"]
    return _register_change(app_id, version, item_id, base, new, f"restore from {backup_file}", kind=kind)


# ---- running cases and tasks -------------------------------------------------
# Flow: preview_start_case / preview_complete_task -> user approves -> run_case_action.
# There is no undo.

_actions: dict[str, dict] = {}


def _rows(path: str, query: dict) -> str:
    body = _request(path, query).json()
    data = body.get("data") or []
    if isinstance(data, dict):
        data = [data]
    return json.dumps({"total": body.get("total", len(data)), "data": data}, separators=(",", ":"))


@tool
def list_running_cases(app_id: str, process_id: str = "", start: int = 0) -> str:
    """List running cases of an app, 50 at a time, newest first."""
    _check_name(app_id)
    query = {"packageId": app_id, "start": start, "rows": 50, "sort": "startedTime", "desc": "true"}
    if process_id:
        query["processId"] = process_id
    return _rows("web/json/monitoring/running/process/list", query)


@tool
def list_my_tasks(app_id: str = "", start: int = 0) -> str:
    """List tasks assigned to the connected Joget user, 50 at a time."""
    query = {"start": start, "rows": 50}
    if app_id:
        query["packageId"] = app_id
    return _rows("web/json/workflow/assignment/list", query)


def _task(activity_id: str) -> dict:
    """The task, only if it is assigned to the connected user. Joget's complete call does
    not check this itself."""
    _check_name(activity_id)
    try:
        task = _request(f"web/json/workflow/assignment/view/{activity_id}").json()
    except ValueError:
        task = None
    if not isinstance(task, dict) or not task.get("processId"):
        raise RuntimeError("No open task with that id.")
    mine = json.loads(_rows("web/json/workflow/assignment/list",
                            {"processId": task["processId"], "rows": 200}))["data"]
    if not any(row.get("activityId") == activity_id for row in mine):
        raise RuntimeError("That task is not assigned to the connected user.")
    return task


@tool
def get_task(activity_id: str) -> str:
    """Details and workflow variables of one task assigned to the connected user."""
    return json.dumps(_task(activity_id), separators=(",", ":"))


@tool
def get_case_variables(process_instance_id: str) -> str:
    """Workflow variables of a running case."""
    _check_name(process_instance_id)
    return _get(f"web/json/workflow/variable/list/{process_instance_id}")


def _variables(variables_json: str) -> dict[str, str]:
    values = json.loads(variables_json) if variables_json.strip() else {}
    if not isinstance(values, dict) or not all(
        re.fullmatch(r"\w+", k) and isinstance(v, str) for k, v in values.items()
    ):
        raise RuntimeError('variables_json must look like {"status": "approved"} with text values.')
    return values


def _register_action(action: dict, lines: list[str]) -> str:
    action_id = uuid.uuid4().hex[:8]
    _actions[action_id] = {"created": time.time(), **action}
    values = [f"  {k} = {v!r}" for k, v in action["variables"].items()] or ["  (none)"]
    return "\n".join([
        f"action_id: {action_id}", *lines, "variables:", *values,
        "WARNING: this acts on the live system and CANNOT be undone. It may send emails or call other systems.",
        "Nothing has happened yet. Call run_case_action with this id after the user agrees.",
    ])


@tool
def preview_start_case(app_id: str, process_id: str, record_id: str = "", variables_json: str = "") -> str:
    """Preview starting a new case of a process (latest published version). The start form
    is not filled in; record_id links an existing form record. Does nothing yet."""
    for value in filter(None, (app_id, process_id, record_id)):
        _check_name(value)
    action = {"type": "start", "app_id": app_id, "process_id": process_id, "record_id": record_id,
              "variables": _variables(variables_json)}
    return _register_action(action, [
        f"START a new case: {app_id} / {process_id}", f"record: {record_id or '(a new one)'}"])


@tool
def preview_complete_task(activity_id: str, variables_json: str = "") -> str:
    """Preview completing one of the connected user's tasks, optionally setting workflow
    variables (such as an approval status). Form data is not edited. Does nothing yet."""
    task = _task(activity_id)
    action = {"type": "complete", "activity_id": activity_id, "variables": _variables(variables_json)}
    return _register_action(action, [
        f"COMPLETE the task '{task.get('activityName')}' of {task.get('processName')}",
        f"case: {task.get('processId')}   assigned to: {task.get('assigneeName')}"])


def _post(path: str, params: dict) -> dict:
    parts = urlsplit(BASE_URL)
    headers = {"Origin": f"{parts.scheme}://{parts.netloc}", "Referer": f"{BASE_URL}/web/userview",
               "X-Requested-With": "XMLHttpRequest"}
    with httpx.Client(auth=(USERNAME, PASSWORD), verify=VERIFY_TLS, timeout=120, follow_redirects=False) as client:
        r = _send(client, f"{BASE_URL}/{path}", f"{BASE_URL}/web/console/home", headers, params)
    if r.status_code >= 300:
        raise RuntimeError(f"Joget returned HTTP {r.status_code}: {r.text[:500]}")
    try:
        return r.json()
    except ValueError:
        raise RuntimeError(f"Joget returned a non-JSON reply: {r.text[:300]}")


def _case_variables(body: dict) -> dict:
    """Joget replies {"processId": ..., "variable": [{name: value}, ...]}; a single variable
    may come without the array."""
    items = body.get("variable") or []
    stored: dict = {}
    for item in items if isinstance(items, list) else [items]:
        stored.update(item)
    return stored


@tool
def run_case_action(action_id: str) -> str:
    """Start the case or complete the task previewed under this id. Only call this after the
    user has seen the preview and agreed. It cannot be undone."""
    if not ALLOW_RUN:
        raise RuntimeError("Case actions are turned off (JOGET_ALLOW_RUN).")
    action = _actions.pop(action_id, None)  # popped first, so it can never run twice
    if not action or time.time() - action["created"] > PENDING_TTL_SECONDS:
        raise RuntimeError("Unknown or expired action id. Run the preview again.")
    params = {f"var_{k}": v for k, v in action["variables"].items()}
    if action["type"] == "start":
        if action["record_id"]:
            params["recordId"] = action["record_id"]
        path = f"web/json/workflow/process/start/{action['app_id']}:latest:{action['process_id']}"
    else:
        _task(action["activity_id"])  # still open, still ours
        verb = "completeWithVariable" if params else "complete"
        path = f"web/json/workflow/assignment/{verb}/{action['activity_id']}"

    entry = {"action": action["type"], **{k: v for k, v in action.items() if k not in ("type", "created")}}
    try:
        reply = _post(path, params)
    except (RuntimeError, httpx.HTTPError) as exc:
        _audit({**entry, "result": f"error: {exc}"[:300]})
        raise RuntimeError(f"{exc}. It may or may not have happened: check in Joget before trying again.")
    process_id = reply.get("processId")
    _audit({**entry, "result": reply})
    if not process_id:
        raise RuntimeError(
            "Joget did not report a case id, so nothing seems to have happened "
            "(for a start: the user may not be allowed to start this process).")

    wrong = []
    if action["variables"]:
        try:
            body = _request(f"web/json/workflow/variable/list/{process_id}").json()
            stored = _case_variables(body)
            wrong = [k for k, v in action["variables"].items() if stored.get(k) != v]
        except (RuntimeError, ValueError, AttributeError):
            wrong = list(action["variables"])
    return json.dumps({"done": True, "type": action["type"], "processId": process_id,
                       "nextActivityId": reply.get("nextActivityId") or reply.get("activityId"),
                       "variables_not_confirmed": wrong}, separators=(",", ":"))


if __name__ == "__main__":
    mcp.run()