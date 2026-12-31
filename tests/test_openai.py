"""The OpenAI loop against the real Joget MCP server, with the model faked."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent
import openai_agent


def call(name, **args):
    item = mock.Mock(type="function_call", call_id=name, arguments=json.dumps(args))
    item.name = name
    item.model_dump.return_value = {"type": "function_call", "call_id": name}
    return mock.Mock(output=[item], output_text="", status="completed")


DONE = mock.Mock(output=[], output_text="Finished.", status="completed")


class Api:
    def __init__(self, *replies):
        self.replies, self.requests = list(replies), []
        self.responses = self

    async def create(self, **request):
        self.requests.append({**request, "input": list(request["input"])})
        return self.replies.pop(0)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *error):
        return False


class Approvals(agent.Approvals):
    answer = False

    async def confirm(self, preview):
        return self.answer


class OpenAI(unittest.TestCase):
    def run_task(self, *replies, approvals=None):
        api = Api(*replies)
        with tempfile.TemporaryDirectory() as tmp:
            settings = {"OPENAI_API_KEY": "sk-secret", "JOGET_BACKUP_DIR": tmp,
                        "JOGET_BASE_URL": "http://joget.invalid/jw", "JOGET_USERNAME": "u",
                        "JOGET_PASSWORD": "p", "JOGET_ALLOW_WRITE": "true"}

            async def go():
                with mock.patch.object(openai_agent, "AsyncOpenAI", lambda **kw: api):
                    async with openai_agent.OpenAIClient(settings, approvals or Approvals()) as client:
                        await client.query("do it")
                        return [m async for m in client.receive_response()]

            return api, asyncio.run(go())

    def output(self, api):
        return api.requests[-1]["input"][-1]["output"]

    def test_tools_run_and_the_answer_comes_back(self):
        api, messages = self.run_task(call("recall"), DONE)
        self.assertIn('"notes":[]', self.output(api))
        self.assertEqual(messages[-2].content[0].text, "Finished.")
        self.assertFalse(messages[-1].is_error)

    def test_only_the_allowed_tools_are_offered_or_run(self):
        api, _ = self.run_task(call("joget_get", path="x"), DONE)
        offered = {t["name"] for t in api.requests[0]["tools"]}
        self.assertEqual(offered, set(agent.SAFE_TOOLS) | {"apply_change", "run_case_action"})
        self.assertIn("not allowed", self.output(api))

    def test_saving_without_a_preview_or_an_approval_never_reaches_the_server(self):
        api, _ = self.run_task(call("apply_change", change_id="nope"), DONE)
        self.assertIn("No diff was recorded", self.output(api))
        approvals = Approvals()
        approvals.previews["ab"] = "change_id: ab\n+x"
        api, _ = self.run_task(call("apply_change", change_id="ab"), DONE, approvals=approvals)
        self.assertEqual(self.output(api), "The user declined this change.")

    def test_keys_are_not_sent_to_the_model(self):
        api, _ = self.run_task(DONE)
        self.assertNotIn("sk-secret", str(api.requests))

    def test_provider_choice(self):
        both = {"ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "o"}
        self.assertEqual(agent.provider(both), "anthropic")
        self.assertEqual(agent.provider({"OPENAI_API_KEY": "o"}), "openai")
        self.assertEqual(agent.provider({**both, "AGENT_PROVIDER": "openai"}), "openai")
        for bad in ({}, {"AGENT_PROVIDER": "openai", "ANTHROPIC_API_KEY": "a"}, {"AGENT_PROVIDER": "x"}):
            with self.assertRaises(ValueError):
                agent.provider(bad)


if __name__ == "__main__":
    unittest.main()
