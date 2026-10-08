from __future__ import annotations

import asyncio
from copy import deepcopy
import sys
import types
import unittest

sys.modules.setdefault("httpx", types.SimpleNamespace(Response=object))

from backend.ai_provider import AiProvider, recover_responses_tool_context
from backend.config import AiConfig
from backend.context_builder import build_authoritative_current_state


class GoalHandoffRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_without_goal_does_not_require_goal_completion(self) -> None:
        provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test"))
        attempts = []
        events = [{"type": "agent_prompt", "prompt": "Validate droplet 24"}]

        async def one(*args, **kwargs):
            attempts.append(1)
            return {"text": "Droplet 24 is not visually confirmed."}

        provider._ask_with_tools_once = one
        result = await provider.ask_with_tools(
            "Validate droplet 24", events, [], None,
            current_state_provider=lambda: build_authoritative_current_state(
                events, objective="Validate droplet 24", objective_source="current_user_request"),
        )
        self.assertEqual(result["text"], "Droplet 24 is not visually confirmed.")
        self.assertEqual(result["semantic_retries"], 0)
        self.assertEqual(len(attempts), 1)

    async def test_recovery_keeps_old_failures_and_recent_results_with_context(self) -> None:
        checkpoint = "HISTORICAL_TIMELINE (past events only, compactable):\n" + (
            '{"events":[{"type":"run_context_checkpoint","text":"six sections"}]}'
        )
        state = "CURRENT_STATE (authoritative, replaceable):\n" + (
            '{"PENDING_OBJECTIVE":{"objective":"finish run"}}'
        )
        items = [{"role": "user", "content": checkpoint},
                 {"role": "user", "content": "CURRENT_USER_REQUEST:\nfinish run"}]
        for index in range(12):
            items.extend([
                {"type": "function_call", "call_id": f"call_{index}",
                 "name": "physical_action", "arguments": "{}"},
                {"type": "function_call_output", "call_id": f"call_{index}",
                 "output": '{"ok":false,"error":"critical old failure"}' if index == 1
                 else f'{{"ok":true,"step":{index}}}'},
            ])
        items.append({"role": "user", "content": state})

        self.assertTrue(recover_responses_tool_context(items))
        self.assertEqual(items[0]["content"], checkpoint)
        self.assertEqual(items[-1]["content"], state)
        self.assertFalse(any(item.get("type") in {"function_call", "function_call_output"} for item in items))
        recovery = items[-2]["content"]
        self.assertIn("critical old failure", recovery)
        self.assertIn("call_0", recovery)
        self.assertIn("call_11", recovery)
        self.assertLess(recovery.index("call_0"), recovery.index("call_11"))
        self.assertNotIn("omitted", recovery)

    async def test_handoff_stops_before_later_physical_calls_in_every_transport(self) -> None:
        for transport in ("responses", "chat_completions", "anthropic_messages"):
            with self.subTest(transport=transport):
                provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test", model="test",
                                               base_url="https://example.invalid/v1", wire_api=transport))
                calls = []
                requests = []
                if transport == "responses":
                    data = {"output": [
                        {"type": "function_call", "call_id": "ask", "name": "dashboard_request_user_input",
                         "arguments": '{"question":"¿Qué reservorio?","reason":"Falta selección"}'},
                        {"type": "function_call", "call_id": "move", "name": "move_stage", "arguments": "{}"},
                    ]}
                    async def post(payload, **kwargs):
                        requests.append(deepcopy(payload))
                        return data
                    provider._post_response = post
                elif transport == "chat_completions":
                    data = {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "ask", "type": "function", "function": {"name": "dashboard_request_user_input",
                            "arguments": '{"question":"¿Qué reservorio?","reason":"Falta selección"}'}},
                        {"id": "move", "type": "function", "function": {"name": "move_stage", "arguments": "{}"}},
                    ]}}]}
                    async def post(payload, **kwargs):
                        requests.append(deepcopy(payload))
                        return data
                    provider._post_chat_completion = post
                else:
                    data = {"content": [
                        {"type": "tool_use", "id": "ask", "name": "dashboard_request_user_input",
                         "input": {"question": "¿Qué reservorio?", "reason": "Falta selección"}},
                        {"type": "tool_use", "id": "move", "name": "move_stage", "input": {}},
                    ]}
                    async def post(payload, **kwargs):
                        requests.append(deepcopy(payload))
                        return data
                    provider._post_anthropic_message = post

                async def tool(name, arguments):
                    calls.append(name)
                    return {"ok": True, "handoff": True, "question": arguments["question"]}

                result = await provider.ask_with_tools(
                    "Continúa", [], [], tool,
                    current_state_provider=lambda: {"PENDING_OBJECTIVE": {"status": "active", "objective": "Continúa"}},
                )
                self.assertEqual(calls, ["dashboard_request_user_input"])
                self.assertEqual(len(requests), 1)
                self.assertEqual(result["stopped_reason"], "waiting_for_user")
                self.assertEqual(result["semantic_retries"], 0)
                self.assertEqual(result["text"], "¿Qué reservorio?")

    async def test_missing_output_recovery_uses_recorded_result_without_replaying_tool(self) -> None:
        provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test", model="test",
                                       base_url="https://example.invalid/v1", wire_api="responses"))
        requests = []
        calls = []

        async def post(payload, **kwargs):
            requests.append(deepcopy(payload))
            if len(requests) == 1:
                return {"output": [{"type": "function_call", "call_id": "call_1",
                                    "name": "physical_action", "arguments": "{}"}]}
            if len(requests) == 2:
                raise RuntimeError("HTTP 400: tool_output_missing: No tool output found for function call call_1")
            return {"output": [{"type": "message", "content": [{"type": "output_text", "text": "Done"}]}]}

        async def tool(name, arguments):
            calls.append(name)
            return {"ok": True, "frame": 505}

        provider._post_response = post
        result = await provider.ask_with_tools("Report status", [], [], tool)
        self.assertEqual(result["text"], "Done")
        self.assertEqual(calls, ["physical_action"])
        self.assertEqual(len(requests), 3)
        self.assertTrue(any(item.get("type") == "function_call_output" for item in requests[1]["input"]))
        self.assertFalse(any(item.get("type") == "function_call_output" for item in requests[2]["input"]))
        self.assertIn("frame", str(requests[2]["input"]))

    async def test_second_missing_output_error_propagates(self) -> None:
        provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test", wire_api="responses"))
        requests = []

        async def post(payload, **kwargs):
            requests.append(deepcopy(payload))
            raise RuntimeError("HTTP 400: tool_output_missing: No tool output found for function call call_1")

        provider._post_response = post
        payload = {"model": "test", "input": [
            {"type": "function_call", "call_id": "call_1", "name": "physical_action", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "call_1", "output": '{"ok":true}'},
        ]}
        with self.assertRaisesRegex(RuntimeError, "tool_output_missing"):
            await provider._post_response_with_tool_history_recovery(
                payload, on_retry=None, on_retry_compact=None, on_context_compacted=None,
                on_context_capture=None, round_index=0,
            )
        self.assertEqual(len(requests), 2)

    async def test_rejected_handoff_does_not_end_active_goal(self) -> None:
        provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test"))
        attempts = []

        async def one(prompt, events, tools, call_tool, **kwargs):
            attempts.append(1)
            await call_tool("dashboard_request_user_input", {"question": "¿Cuál?", "reason": "Falta selección"})
            return {"text": "¿Cuál?"}

        async def tool(name, arguments):
            return {"ok": False, "handoff": True, "question": arguments["question"]}

        provider._ask_with_tools_once = one
        with self.assertRaisesRegex(RuntimeError, "goal remains active"):
            await provider.ask_with_tools(
                "Continúa", [], [], tool,
                current_state_provider=lambda: {"PENDING_OBJECTIVE": {"status": "active", "objective": "Continúa"}},
            )
        self.assertEqual(len(attempts), 3)


if __name__ == "__main__":
    unittest.main()
