"""Web page for the Joget agent, running on your own computer.

    python web.py        then open http://127.0.0.1:8000

Needs ANTHROPIC_API_KEY in .env. Users sign up, then save Joget projects; see store.py
for how passwords are kept. It listens on 127.0.0.1 only. Before putting it on a
network it needs HTTPS, sign-up and login limits, and checks on which URLs it may call.
"""
import asyncio
import hashlib
import json
import uuid

import httpx
import uvicorn
from claude_agent_sdk import AssistantMessage, ClaudeSDKClient, ResultMessage, TextBlock, ToolUseBlock
from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

import agent
import store

COOKIE = "session"
HOST, PORT = "127.0.0.1", 8000
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


def project_settings(base: dict, form: dict, user_id: int) -> dict:
    """Server settings for the project typed into the page. JOGET_* from .env is not reused."""
    url = str(form.get("url", "")).strip().rstrip("/")
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))
    if not url.startswith(("http://", "https://")) or not username or not password:
        raise ValueError("Enter the Joget URL (starting with http), username and password.")
    settings = {k: v for k, v in base.items() if not k.startswith("JOGET_")}
    settings.update(
        JOGET_BASE_URL=url,
        JOGET_USERNAME=username,
        JOGET_PASSWORD=password,
        JOGET_ALLOW_WRITE="true" if form.get("allow_write") is True else "false",
        # Same account, URL and login -> same backups folder.
        JOGET_PROJECT_ID=hashlib.sha256(f"{user_id}\n{url}\n{username}".encode()).hexdigest()[:16],
    )
    return settings


async def check_login(settings: dict) -> None:
    url = settings["JOGET_BASE_URL"] + "/web/json/console/app/list"
    auth = (settings["JOGET_USERNAME"], settings["JOGET_PASSWORD"])
    try:
        async with httpx.AsyncClient(auth=auth, timeout=30, follow_redirects=False) as client:
            reply = await client.get(url)
        if reply.status_code != 200:
            raise ValueError(f"Joget refused the connection (HTTP {reply.status_code}). Check the URL and login.")
        reply.json()
    except httpx.HTTPError as exc:
        raise ValueError(f"Could not reach Joget: {type(exc).__name__}")


class WebApprovals(agent.Approvals):
    def __init__(self, send):
        super().__init__()
        self.send = send
        self.waiting: dict[str, asyncio.Future] = {}

    async def confirm(self, preview: str) -> bool:
        ask_id = uuid.uuid4().hex
        answer = self.waiting[ask_id] = asyncio.get_running_loop().create_future()
        try:
            await self.send({"type": "approve", "id": ask_id, "diff": preview,
                             "cut_off": "more diff lines not shown" in preview})
            return await answer
        finally:
            self.waiting.pop(ask_id, None)

    def answer(self, ask_id: str, ok: bool) -> None:
        future = self.waiting.get(ask_id)
        if future and not future.done():
            future.set_result(ok)


async def run_tasks(settings, approvals, tasks: asyncio.Queue, send) -> None:
    """Owns one Claude session: the SDK client must stay inside a single asyncio task."""
    try:
        async with ClaudeSDKClient(options=agent.build_options(settings, approvals)) as client:
            while True:
                await client.query(await tasks.get())
                async for message in client.receive_response():
                    if isinstance(message, AssistantMessage):
                        for block in message.content:
                            if isinstance(block, TextBlock):
                                await send({"type": "text", "text": block.text})
                            elif isinstance(block, ToolUseBlock):
                                await send({"type": "step", "text": block.name.removeprefix(agent.PREFIX)})
                    elif isinstance(message, ResultMessage):
                        await send({"type": "done", "error": message.is_error,
                                    "cost": message.total_cost_usd})
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # shown to the user; a silent dead session is worse
        await send({"type": "error", "text": f"The agent stopped: {exc}. Reload the page to start again."})


async def session(socket: WebSocket) -> None:
    # Browsers let any website open a WebSocket to localhost, so check who is asking.
    host = socket.headers.get("host", "")
    if host not in ALLOWED_HOSTS or socket.headers.get("origin") != f"http://{host}":
        await socket.close(code=1008)
        return
    token = socket.cookies.get(COOKIE)
    if store.user_for(token) is None:
        await socket.close(code=1008)
        return
    await socket.accept()
    worker = None
    tasks: asyncio.Queue = asyncio.Queue()
    approvals = WebApprovals(socket.send_json)
    try:
        while True:
            message = await socket.receive_json()
            kind = message.get("type")
            user_id = store.user_for(token)  # checked every time: logout ends this too
            if user_id is None:
                break
            if kind == "connect" and worker is None:
                try:
                    project = store.get_project(user_id, message.get("project_id"))
                    settings = project_settings(
                        agent.load_settings(required=("ANTHROPIC_API_KEY",)), project, user_id)
                    await check_login(settings)
                except (ValueError, SystemExit) as exc:
                    await socket.send_json({"type": "error", "text": str(exc)})
                    continue
                worker = asyncio.create_task(run_tasks(settings, approvals, tasks, socket.send_json))
                await socket.send_json({"type": "connected", "url": settings["JOGET_BASE_URL"],
                                        "writes": settings["JOGET_ALLOW_WRITE"] == "true"})
            elif kind == "task" and worker and str(message.get("text", "")).strip():
                tasks.put_nowait(str(message["text"]).strip())
            elif kind == "answer":
                approvals.answer(str(message.get("id")), message.get("ok") is True)
    except WebSocketDisconnect:
        pass
    finally:
        # Cancelling also abandons any waiting approval, so nothing is saved after you leave.
        if worker:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


async def index(request):
    return FileResponse(agent.HERE / "static" / "index.html")


async def body(request) -> dict:
    """JSON from our own page only. Other websites cannot send this Origin."""
    host = request.headers.get("host", "")
    if host not in ALLOWED_HOSTS or request.headers.get("origin") != f"http://{host}":
        raise PermissionError("Request refused.")
    try:
        data = await request.json()
    except json.JSONDecodeError:
        raise ValueError("Invalid request.")
    if not isinstance(data, dict):
        raise ValueError("Invalid request.")
    return data


def current_user(request) -> int:
    user_id = store.user_for(request.cookies.get(COOKIE))
    if user_id is None or request.headers.get("host") not in ALLOWED_HOSTS:
        raise PermissionError("Please log in.")
    return user_id


def api(handler):
    async def wrapped(request):
        try:
            return await handler(request)
        except PermissionError as exc:
            return JSONResponse({"error": str(exc)}, 403)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
    return wrapped


def logged_in(user_id: int) -> JSONResponse:
    reply = JSONResponse({"ok": True})
    # No "secure" flag because this is plain HTTP on localhost. Add it with HTTPS.
    reply.set_cookie(COOKIE, store.new_session(user_id), max_age=store.SESSION_SECONDS,
                     httponly=True, samesite="strict")
    return reply


@api
async def signup(request):
    data = await body(request)
    return logged_in(store.create_user(data.get("email"), data.get("password")))


@api
async def login(request):
    data = await body(request)
    return logged_in(store.check_user(data.get("email"), data.get("password")))


@api
async def logout(request):
    await body(request)
    store.end_session(request.cookies.get(COOKIE))
    reply = JSONResponse({"ok": True})
    reply.delete_cookie(COOKIE)
    return reply


@api
async def projects(request):
    if request.method == "GET":
        return JSONResponse(store.list_projects(current_user(request)))
    data = await body(request)
    user_id = current_user(request)
    settings = project_settings({}, data, user_id)  # validates the fields
    await check_login(settings)
    project_id = store.add_project(
        user_id, data.get("name"), settings["JOGET_BASE_URL"], settings["JOGET_USERNAME"],
        settings["JOGET_PASSWORD"], data.get("allow_write") is True)
    return JSONResponse({"id": project_id})


@api
async def delete_project(request):
    await body(request)
    store.delete_project(current_user(request), request.path_params["project_id"])
    return JSONResponse({"ok": True})


app = Starlette(routes=[
    Route("/", index),
    Route("/api/signup", signup, methods=["POST"]),
    Route("/api/login", login, methods=["POST"]),
    Route("/api/logout", logout, methods=["POST"]),
    Route("/api/projects", projects, methods=["GET", "POST"]),
    Route("/api/projects/{project_id:int}", delete_project, methods=["DELETE"]),
    WebSocketRoute("/ws", session),
])

if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)
