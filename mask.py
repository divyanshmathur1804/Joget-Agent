"""Keeps keys and passwords out of what the AI model reads.

Every tool result has known secrets swapped for placeholders; when the model sends a
placeholder back in a change, the real value is put back before the preview is built.
The values stay in this process. It catches the common shapes, not every possible secret.
"""

import functools
import hashlib
import hmac
import inspect
import json
import re
import secrets

_SALT = secrets.token_bytes(16)
_values: dict[str, str] = {}  # placeholder -> real value
_PLACEHOLDER = re.compile(r"__SECRET_[0-9a-f]{10}__")

_SECRET_NAME = re.compile(
    r"(?i)(password|passwd|secret|token|api[_ -]?key|apikey|authorization|private[_ -]?key|credential)")
_IN_TEXT = [re.compile(p) for p in (
    r"(?i)\bbearer\s+([A-Za-z0-9._~+/=-]{8,})",
    r"(?i)\bbasic\s+([A-Za-z0-9+/]{12,}={0,2})",
    r"://[^/\s:@\"']+:([^@\s\"'/]{4,})@",
    r"\b(sk-[A-Za-z0-9_-]{16,})",
    r"\b(AKIA[0-9A-Z]{16})\b",
    r"\b(eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})",
    # name = "value" in a script, and ("x-api-key", "value") in a header call
    r"(?i)\b\w*(?:password|passwd|secret|token|api_?key)\w*\s*=\s*\\?[\"']([^\"'\\\n]{4,})\\?[\"']",
    r"(?i)[\"'](?:x-api-key|api[_-]?key|authorization|client[_-]?secret|password|token)\\?[\"']\s*,"
    r"\s*\\?[\"']([^\"'\\\n]{6,})\\?[\"'](?!\s*:)",  # not the next JSON key
)]


def _add(value) -> None:
    if not isinstance(value, str) or len(value) < 4 or value.lower() in ("true", "false", "null", "none"):
        return
    if (value.startswith("#") and value.endswith("#")) or _PLACEHOLDER.fullmatch(value):
        return  # a Joget hash variable is a reference, not the secret itself
    digest = hmac.new(_SALT, value.encode(), hashlib.sha256).hexdigest()[:10]
    _values[f"__SECRET_{digest}__"] = value


def learn(data) -> None:
    """Note the secrets in a parsed definition, record or reply."""
    if isinstance(data, dict):
        name = data.get("name") or data.get("key") or data.get("param")
        if isinstance(name, str) and _SECRET_NAME.search(name):
            _add(data.get("value"))
        for key, value in data.items():
            if isinstance(value, str) and _SECRET_NAME.search(str(key)):
                _add(value)
            learn(value)
    elif isinstance(data, list):
        for item in data:
            learn(item)
    elif isinstance(data, str):
        _scan(data)


def _scan(text: str) -> None:
    for pattern in _IN_TEXT:
        for match in pattern.finditer(text):
            _add(match[1])


def hide(text: str) -> str:
    try:
        learn(json.loads(text))
    except ValueError:
        pass
    _scan(text)
    # "password": "value" lines, as they appear in a diff
    for match in re.finditer(r'"([^"\n]*)"\s*:\s*"((?:[^"\\\n]|\\.)*)"', text):
        if _SECRET_NAME.search(match[1]):
            try:
                _add(json.loads(f'"{match[2]}"'))
            except ValueError:
                pass
    for placeholder, value in sorted(_values.items(), key=lambda item: -len(item[1])):
        for form in (value, json.dumps(value)[1:-1], repr(value)[1:-1]):
            text = text.replace(form, placeholder)
    return text


def restore(text: str) -> str:
    inside_json = text.lstrip()[:1] in ('{', '[', '"')

    def real(match):
        if match[0] not in _values:
            raise ValueError("That hidden value is from an earlier session. Read the definition again.")
        value = _values[match[0]]
        return json.dumps(value)[1:-1] if inside_json else value

    return _PLACEHOLDER.sub(real, text)


def guard(function):
    """The version of a tool that the model calls."""
    signature = inspect.signature(function)
    change = function.__name__.startswith("preview_") and function.__name__ != "preview_plugin_file"

    @functools.wraps(function)
    def guarded(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        if change:
            for key, value in bound.arguments.items():
                if isinstance(value, str):
                    bound.arguments[key] = restore(value)
        try:
            result = function(*bound.args, **bound.kwargs)
        except Exception as exc:
            raise RuntimeError(hide(str(exc))) from None
        return hide(result) if isinstance(result, str) else result

    return guarded
