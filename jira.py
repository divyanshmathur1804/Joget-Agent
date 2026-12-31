"""The few Jira Cloud calls the web page makes. The AI model never calls Jira itself.

Uses an email and an API token "without scopes" against https://<site>.atlassian.net.
Atlassian does not allow public apps to collect users' API tokens, so this is for your
own team: switch to Atlassian sign-in (OAuth) before offering it to outside users.
"""
import re

import httpx

_SITE = re.compile(r"https://[a-z0-9-]+\.atlassian\.net")
_KEY = re.compile(r"[A-Z][A-Z0-9_]*-[0-9]+")
MAX_TICKET_CHARS = 8000


def check_site(url) -> str:
    """Only Atlassian addresses, so the token is never sent anywhere else."""
    url = str(url or "").strip().lower().rstrip("/")
    if not _SITE.fullmatch(url):
        raise ValueError("Enter your Jira address like https://yourteam.atlassian.net")
    return url


def check_key(key) -> str:
    key = str(key or "").strip().upper()
    if not _KEY.fullmatch(key):
        raise ValueError("Enter a ticket key like ABC-123.")
    return key


async def _call(account: dict, method: str, path: str, **kwargs):
    url = check_site(account["url"]) + "/rest/api/3/" + path
    try:
        async with httpx.AsyncClient(auth=(account["email"], account["token"]), timeout=30) as client:
            reply = await client.request(method, url, headers={"Accept": "application/json"}, **kwargs)
    except httpx.HTTPError as exc:
        raise ValueError(f"Could not reach Jira: {type(exc).__name__}")
    if reply.status_code == 401:
        raise ValueError("Jira refused the email or API token (it may have expired).")
    if reply.status_code in (403, 404):
        raise ValueError("Jira says this does not exist or you do not have access.")
    if reply.status_code >= 300:
        raise ValueError(f"Jira returned HTTP {reply.status_code}.")
    return reply.json() if reply.content else {}


async def check_login(account: dict) -> None:
    await _call(account, "GET", "myself")


def adf_to_text(node) -> str:
    """Flatten Atlassian Document Format to plain text."""
    if isinstance(node, list):
        return "".join(adf_to_text(item) for item in node)
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return node.get("text", "")
    if node.get("type") == "hardBreak":
        return "\n"
    inner = adf_to_text(node.get("content", []))
    return inner + "\n" if node.get("type") in ("paragraph", "heading", "tableRow", "codeBlock") else inner


async def get_ticket(account: dict, key: str) -> dict:
    key = check_key(key)
    fields = (await _call(account, "GET", f"issue/{key}",
                          params={"fields": "summary,description,comment"}))["fields"]
    comments = (fields.get("comment") or {}).get("comments", [])
    text = adf_to_text(fields.get("description")).strip()
    for comment in comments[-5:]:
        text += "\n\nComment: " + adf_to_text(comment.get("body")).strip()
    return {"key": key, "summary": fields.get("summary", ""), "text": text[:MAX_TICKET_CHARS],
            "cut_off": len(text) > MAX_TICKET_CHARS}


async def add_comment(account: dict, key: str, text: str) -> None:
    paragraphs = [{"type": "paragraph", "content": [{"type": "text", "text": line}] if line else []}
                  for line in text.split("\n")]
    await _call(account, "POST", f"issue/{check_key(key)}/comment",
                json={"body": {"type": "doc", "version": 1, "content": paragraphs}})


async def move_to(account: dict, key: str, status: str) -> None:
    path = f"issue/{check_key(key)}/transitions"
    transitions = (await _call(account, "GET", path))["transitions"]
    for item in transitions:
        if item["to"]["name"].lower() == status.lower():
            await _call(account, "POST", path, json={"transition": {"id": item["id"]}})
            return
    names = ", ".join(item["to"]["name"] for item in transitions) or "none"
    raise ValueError(f"This ticket cannot move to '{status}'. Possible statuses: {names}.")
