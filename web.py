"""Web page for the Joget agent, for one person on their own computer.

    python web.py        then open http://127.0.0.1:8000

Needs ANTHROPIC_API_KEY in .env. The Joget URL and login are typed into the page and
kept in memory only. There are no user accounts yet, so it listens on 127.0.0.1 only:
do not expose it to a network.
"""
import asyncio
import hashlib
import uuid

import httpx
import uvicorn
from claude_agent_sdk import AssistantMessage, ClaudeSDKClient, ResultMessage, TextBlock, ToolUseBlock
from starlette.applications import Starlette
from starlette.responses import FileResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

import agent

HOST, PORT = "127.0.0.1", 8000
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


def project_settings(base: dict, form: dict) -> dict:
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
        # Same URL and login -> same backups folder.
        JOGET_PROJECT_ID=hashlib.sha256(f"{url}\n{username}".encode()).hexdigest()[:16],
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
    await socket.accept()
    worker = None
    tasks: asyncio.Queue = asyncio.Queue()
    approvals = WebApprovals(socket.send_json)
    try:
        while True:
            message = await socket.receive_json()
            kind = message.get("type")
            if kind == "connect" and worker is None:
                try:
                    settings = project_settings(
                        agent.load_settings(required=("ANTHROPIC_API_KEY",)), message)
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


app = Starlette(routes=[Route("/", index), WebSocketRoute("/ws", session)])

if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)
