"""The same agent on OpenAI models.

OpenAIClient behaves like ClaudeSDKClient as far as web.py needs: query() a task,
then iterate receive_response(). It runs the Joget MCP server itself and applies the
same rules: only SAFE_TOOLS run freely, saving and case actions ask the user first.
"""

import json
import sys
from contextlib import AsyncExitStack

from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import get_default_environment, stdio_client
from openai import AsyncOpenAI

import agent

DEFAULT_MODEL = "gpt-6.2-sol"
MAX_TURNS = 40
MAX_OUTPUT_CHARS = 100_000
GATED = ("apply_change", "run_case_action")


def _arguments(text: str) -> dict:
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


class OpenAIClient:
    def __init__(self, settings: dict[str, str], approvals: agent.Approvals):
        self.settings = settings
        self.approvals = approvals
        self.model = settings.get("OPENAI_MODEL", DEFAULT_MODEL)
        self.allowed = set(agent.SAFE_TOOLS) | set(GATED)
        options = agent.build_options(settings, approvals)  # one place for the instructions
        # A developer message first in the history, so it is cached between requests.
        self.history: list = [{"role": "developer", "content": options.system_prompt}]

    async def __aenter__(self):
        self.stack = AsyncExitStack()
        # The server gets the Joget settings only, through the environment: no API keys.
        env = {**get_default_environment(),
               **{k: v for k, v in self.settings.items() if k.startswith("JOGET_")}}
        server = StdioServerParameters(command=sys.executable, args=[str(agent.HERE / "server.py")], env=env)
        try:
            read, write = await self.stack.enter_async_context(stdio_client(server))
            self.session = await self.stack.enter_async_context(ClientSession(read, write))
            await self.session.initialize()
            self.tools = [
                {"type": "function", "name": t.name, "description": t.description or "",
                 "parameters": t.inputSchema, "strict": False}
                for t in (await self.session.list_tools()).tools if t.name in self.allowed]
            self.api = await self.stack.enter_async_context(
                AsyncOpenAI(api_key=self.settings["OPENAI_API_KEY"]))
        except BaseException:
            await self.stack.aclose()
            raise
        return self

    async def __aexit__(self, *error):
        await self.stack.aclose()
        return False

    async def query(self, task: str) -> None:
        self.history.append({"role": "user", "content": task})

    async def _run_tool(self, name: str, arguments: str) -> str:
        try:
            args = json.loads(arguments or "{}")
        except ValueError:
            return "The arguments were not valid JSON. Nothing was run."
        if name not in self.allowed or not isinstance(args, dict):
            return "This agent is not allowed to use that tool."
        full_name = agent.PREFIX + name
        if name in GATED:
            decision = await self.approvals.can_use_tool(full_name, args)
            if decision.behavior != "allow":
                return decision.message
        result = await self.session.call_tool(name, args)
        text = "\n".join(block.text for block in result.content if block.type == "text")
        # The approval diff is recorded in full, before anything is cut for the model.
        await self.approvals.record_preview({"tool_name": full_name, "tool_response": text})
        if len(text) > MAX_OUTPUT_CHARS:
            text = text[:MAX_OUTPUT_CHARS] + "\n[Cut off. Ask for a smaller part.]"
        return text

    async def receive_response(self):
        for turn in range(1, MAX_TURNS + 1):
            response = await self.api.responses.create(
                model=self.model, input=self.history, tools=self.tools,
                parallel_tool_calls=False, store=False, include=["reasoning.encrypted_content"])
            self.history += [item.model_dump(exclude_none=True) for item in response.output]
            calls = [item for item in response.output if item.type == "function_call"]
            blocks = [TextBlock(response.output_text)] if response.output_text else []
            blocks += [ToolUseBlock(id=c.call_id, name=agent.PREFIX + c.name, input=_arguments(c.arguments)) for c in calls]
            yield AssistantMessage(content=blocks, model=self.model)
            if not calls:
                yield self._result(turn, response.status != "completed")
                return
            for call in calls:
                output = await self._run_tool(call.name, call.arguments)
                self.history.append({"type": "function_call_output", "call_id": call.call_id, "output": output})
        yield self._result(MAX_TURNS, True)

    def _result(self, turns: int, error: bool) -> ResultMessage:
        return ResultMessage(subtype="error" if error else "success", duration_ms=0, duration_api_ms=0,
                             is_error=error, num_turns=turns, session_id="openai", total_cost_usd=None)
