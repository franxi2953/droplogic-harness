from copy import deepcopy
import json
import sys
import types
import unittest

sys.modules.setdefault("httpx", types.SimpleNamespace(Response=object))

from backend.ai_provider import AiProvider, compact_chat_transcript, current_state_message, request_context_message
from backend.anthropic_cache import complete_transcript
from backend.config import AiConfig
from backend.context_builder import encoded_json_length
from backend.transcript import exchange_groups


GOAL = (
    "Initialize BoxMini. Clear the previous matrix state, during the protocol show the whole cartridge. "
    "Create six separated 2 x 2 blocks around the periphery. Route four inward; merge them as two pairs "
    "at a central hub. Mix one product and isometrically split the other into two children; keep two controls. "
    "Route the children, mixed product, and controls to five separated right/bottom outputs (~2 electrodes space). "
    "Use the temperature module for a short melting-style routine, 30 to 45 C in 5 C steps, capturing "
    "whole-cartridge state at each step; return to 30 C and stop. Do not claim wet validation."
)


class LongContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_semantic_retry_keeps_status_facts_without_replaying_large_mcp_payload(self):
        provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test"))
        calls = []
        attempts = []
        large_result = {
            "executor": {"is_executing": False, "current_frame": 42, "total_frames": 42},
            "plan": {"available": True, "frame_count": 42, "planning_success": True},
            "matrix": {"rows": ["x" * 1000 for _ in range(100)]},
        }

        async def one(prompt, events, tools, tool, **kwargs):
            attempts.append(encoded_json_length(events))
            if len(attempts) == 1:
                await tool("execution_status_summary", {})
                return {"text": "I will continue.", "tool_calls": []}
            status_events = [event for event in events if event.get("tool") == "execution_status_summary"]
            self.assertEqual(status_events[-1]["result"]["executor"]["current_frame"], 42)
            await tool("dashboard_request_user_input", {"question": "¿Qué reservorio?", "reason": "Falta la selección"})
            return {"text": "¿Qué reservorio?", "tool_calls": []}

        async def tool(name, args):
            calls.append(name)
            if name == "dashboard_request_user_input":
                return {"ok": True, "handoff": True, "question": args["question"]}
            return large_result

        provider._ask_with_tools_once = one
        await provider.ask_with_tools(
            "Continue the plan", [], [], tool,
            current_state_provider=lambda: {"PENDING_OBJECTIVE": {"status": "active", "objective": "Continue the plan"},
                                           "ACTIVE_EVENT_WAITS": {"count": 0}},
        )
        self.assertEqual(calls, ["execution_status_summary", "dashboard_request_user_input"])
        self.assertLess(attempts[-1], 10_000)

    async def test_120_rounds_changing_guides_wakeups_and_compaction(self):
        """Transport stress test, not a claim of simulated physical validation."""
        provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test", model="claude-test", base_url="https://test.invalid/v1",
            wire_api="anthropic_messages", max_context_tokens=60_000))
        requests, compactions = [], []
        counter = 0
        state = {"PENDING_OBJECTIVE": {"status": "active", "objective": GOAL},
                 "CURRENT_STATE_ESSENTIAL": {"matrix_size": [128, 128], "execution_frame": 0},
                 "COMPLETED_STEPS": {"steps": []}, "ACTIVE_EVENT_WAITS": {"count": 1, "waits": ["wake"]}}

        async def post(payload, **kwargs):
            nonlocal counter
            requests.append(deepcopy(payload))
            counter += 1
            if counter % 15 == 0:
                return {"content": [{"type": "text", "text": "Waiting for the armed event.\nNEXT_GUIDES: []"}]}
            return {"content": [{"type": "thinking", "thinking": "reasoning " * 500,
                        "signature": f"immutable-{counter}"},
                    {"type": "tool_use", "name": "test_operation", "id": f"call-{counter}",
                     "input": {"sequence": counter}}],
                    "usage": {"input_tokens": 100, "cache_creation_input_tokens": 5000,
                              "cache_read_input_tokens": 0, "output_tokens": 40}}

        async def tool(name, args):
            state["CURRENT_STATE_ESSENTIAL"]["execution_frame"] = counter
            state["COMPLETED_STEPS"]["steps"].append({"tool": name, "frame": counter})
            return {"ok": True, "frame_count": counter + 380, "details": "result " * 300}

        async def compact(details): compactions.append(details)
        provider._post_anthropic_message = post
        for wake in range(8):
            await provider.ask_with_tools(GOAL if wake == 0 else f"Continuation event {wake}; keep the same goal",
                [], [{"name": "test_operation", "description": "schema " * 3000}], tool,
                response_session_key="same-run", current_state_provider=lambda: state,
                pinned_context=lambda: "Pinned safety and completion contract\n# Turn-Scoped Detailed Guide Expansions\n"
                    + (f"guide revision {counter % 4} " * 500) + "\n# Next-turn guide declaration\nInclude metadata AND actions.",
                on_context_compacted=compact)
        self.assertEqual(len(requests), 120)
        self.assertGreaterEqual(len(compactions), 3)
        for payload in requests:
            encoded = json.dumps(payload, ensure_ascii=True)
            self.assertLessEqual(len(encoded), 360_000)
            self.assertEqual(encoded.count(GOAL), 1)
            self.assertEqual(encoded.count("ACTIVE_GOAL (full objective and completion criteria):"), 1)
            self.assertEqual(encoded.count("CURRENT_STATE (authoritative, replaceable):"), 1)
            self.assertEqual(encoded.count("CURRENT_OPERATING_GUIDES (current selection, replaceable):"), 1)
            self.assertEqual(payload["tools"], requests[0]["tools"])
            self.assertEqual(payload["system"][0], requests[0]["system"][0])
            self.assertIn(GOAL, encoded)
            state_text = payload["messages"][-1]["content"][-1]["text"].split(
                "CURRENT_STATE (authoritative, replaceable):\n", 1,
            )[1]
            pending = json.loads(state_text)["PENDING_OBJECTIVE"]
            self.assertEqual(pending["objective_reference"], "SYSTEM_ACTIVE_GOAL")
            self.assertNotIn("objective", pending)
            transcript = deepcopy(payload["messages"])
            transcript[-1]["content"].pop()
            self.assertTrue(complete_transcript(transcript))
            for message in transcript:
                for block in message["content"]:
                    if block.get("type") == "thinking":
                        self.assertEqual(block["thinking"], "reasoning " * 500)
                        self.assertTrue(block["signature"].startswith("immutable-"))
        self.assertTrue(all(row["reason"] == "context_budget" for row in compactions))

    async def test_metadata_only_repair_is_bounded_preserves_goal_and_never_replays_tools(self):
        for transport in ("responses", "chat_completions", "anthropic_messages"):
            with self.subTest(transport=transport):
                provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test", wire_api=transport))
                calls, prompts, retries = [], [], []
                state = {"PENDING_OBJECTIVE": {"status": "active", "objective": GOAL},
                         "ACTIVE_EVENT_WAITS": {"count": 0}}
                async def one(prompt, events, tools, call_tool, **kwargs):
                    prompts.append(prompt)
                    await kwargs["on_model_response"]({"round": 0})
                    if len(prompts) == 1:
                        await call_tool("start_plan", {})
                        return {"text": "NEXT_GUIDES: []", "tool_calls": [{"name": "start_plan"}]}
                    self.assertIn("start_plan", str(events))
                    self.assertIn(GOAL, prompt)
                    await call_tool("dashboard_wait_for_event", {})
                    state["ACTIVE_EVENT_WAITS"]["count"] = 1
                    return {"text": "NEXT_GUIDES: []"}
                async def tool(name, args):
                    calls.append(name)
                    return {"ok": True}
                async def retry(event): retries.append(event)
                provider._ask_with_tools_once = one
                result = await provider.ask_with_tools(GOAL, [], [], tool,
                    current_state_provider=lambda: state, on_retry=retry)
                self.assertEqual(calls, ["start_plan", "dashboard_wait_for_event"])
                self.assertEqual(result["semantic_retries"], 1)
                self.assertEqual(len(retries), 1)

    async def test_persistent_empty_output_errors_instead_of_false_done(self):
        provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test"))
        attempts = []
        async def one(*args, **kwargs):
            attempts.append(1)
            return {"text": ""}
        provider._ask_with_tools_once = one
        async def tool(*args): self.fail("No hardware calls allowed")
        with self.assertRaisesRegex(RuntimeError, "goal remains active"):
            await provider.ask_with_tools(GOAL, [], [], tool,
                current_state_provider=lambda: {"PENDING_OBJECTIVE": {"status": "active"}})
        self.assertEqual(len(attempts), 3)

    async def test_blocker_text_in_any_language_requires_explicit_handoff(self):
        provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test"))
        attempts = []
        async def one(*args, **kwargs):
            attempts.append(1)
            return {"text": "La cámara no está disponible. ¿Puedes reconectarla?"}
        provider._ask_with_tools_once = one
        with self.assertRaisesRegex(RuntimeError, "goal remains active"):
            await provider.ask_with_tools(GOAL, [], [], None,
                current_state_provider=lambda: {"PENDING_OBJECTIVE": {"status": "active", "objective": GOAL}})
        self.assertEqual(len(attempts), 3)

    async def test_active_goal_forces_continuation_after_nonterminal_narrative(self):
        provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test"))
        prompts, calls = [], []

        async def one(prompt, events, tools, call_tool, **kwargs):
            prompts.append(prompt)
            if len(prompts) == 1:
                return {"text": "I reviewed the current state and will continue."}
            await call_tool("next_step", {})
            await call_tool("dashboard_request_user_input", {"question": "次の手順を確認しますか？", "reason": "確認が必要"})
            return {"text": "次の手順を確認しますか？\nNEXT_GUIDES: []"}

        async def tool(name, args):
            calls.append((name, args))
            if name == "dashboard_request_user_input":
                return {"ok": True, "handoff": True, "question": args["question"]}
            return {"ok": True}

        provider._ask_with_tools_once = one
        result = await provider.ask_with_tools(
            GOAL, [], [{"name": "next_step"}], tool,
            current_state_provider=lambda: {
                "PENDING_OBJECTIVE": {"status": "active", "objective": GOAL},
                "ACTIVE_EVENT_WAITS": {"count": 0},
            },
        )

        self.assertEqual(result["semantic_retries"], 1)
        self.assertEqual([name for name, _ in calls], ["next_step", "dashboard_request_user_input"])
        self.assertEqual(len(prompts), 2)

    async def test_wait_firing_during_inference_does_not_schedule_duplicate_continuation(self):
        provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test"))
        async def one(prompt, events, tools, tool, **kwargs):
            await tool("dashboard_wait_for_event", {})
            return {"text": "NEXT_GUIDES: []"}
        async def tool(*args): return {"ok": True, "armed": True}
        provider._ask_with_tools_once = one
        result = await provider.ask_with_tools(GOAL, [], [], tool,
            current_state_provider=lambda: {"PENDING_OBJECTIVE": {"status": "active"},
                                           "ACTIVE_EVENT_WAITS": {"count": 0}})
        self.assertEqual(result["semantic_retries"], 0)

    async def test_long_chat_and_responses_runs_obey_full_payload_budget(self):
        for transport in ("responses", "chat_completions"):
            with self.subTest(transport=transport):
                provider = AiProvider(AiConfig(context_engine="legacy", enabled=True, api_key="test", model="test",
                    base_url="https://test.invalid/v1", wire_api=transport, max_context_tokens=30_000))
                captures, compactions = [], []
                counter = 0
                async def post(payload, **kwargs):
                    nonlocal counter
                    captures.append(deepcopy(payload))
                    counter += 1
                    if transport == "responses":
                        output = ([{"type": "function_call", "id": f"fc-{counter}",
                                    "call_id": f"call-{counter}", "name": "dashboard_request_user_input",
                                    "arguments": '{"question":"¿Qué reservorio?","reason":"Falta selección"}'}]
                                  if counter > 120 else [{"type": "function_call", "id": f"fc-{counter}",
                                    "call_id": f"call-{counter}", "name": "test_operation", "arguments": "{}"}])
                        return {"id": f"response-{counter}", "output": output, "usage": {}}
                    message = ({"role": "assistant", "content": "", "tool_calls": [{"id": f"call-{counter}",
                         "type": "function", "function": {"name": "dashboard_request_user_input",
                         "arguments": '{"question":"¿Qué reservorio?","reason":"Falta selección"}'}}]} if counter > 120 else
                        {"role": "assistant", "content": "Step " + "narrative " * 300, "tool_calls": [{"id": f"call-{counter}",
                         "type": "function", "function": {"name": "test_operation", "arguments": "{}"}}]})
                    return {"choices": [{"message": message}], "usage": {}}
                async def tool(name, arguments):
                    if name == "dashboard_request_user_input":
                        return {"ok": True, "handoff": True, "question": arguments["question"]}
                    return {"ok": True, "details": "status " * 700, "frame_count": counter}
                async def compact(details): compactions.append(details)
                provider._post_response = provider._post_chat_completion = post
                result = await provider.ask_with_tools(GOAL, [], [{"name": "test_operation", "description": "schema " * 1500}], tool,
                    current_state_provider=lambda: {"PENDING_OBJECTIVE": {"status": "active", "objective": GOAL},
                        "CURRENT_STATE_ESSENTIAL": {"frame": counter}, "COMPLETED_STEPS": {"steps": []},
                        "ACTIVE_EVENT_WAITS": {"count": 0}}, on_context_compacted=compact)
                self.assertEqual(len(captures), 121)
                self.assertEqual(len(result["tool_calls"]), 121)
                self.assertGreaterEqual(len(compactions), 3)
                final_payload = json.dumps(captures[-1]).replace('\\"', '"')
                if transport == "responses":
                    self.assertIn('"frame_count": 120', final_payload)
                    self.assertIn('"mcp_round": 120', final_payload)
                    self.assertIn('"conversation_turn": 1', final_payload)
                else:
                    self.assertIn('"frame": 120', final_payload)
                for payload in captures:
                    self.assertLessEqual(len(json.dumps(payload)), 60_000)
                    encoded = json.dumps(payload)
                    self.assertEqual(encoded.count(GOAL), 1)
                    self.assertEqual(encoded.count("ACTIVE_GOAL (full objective and completion criteria):"), 1)
                    state_text = next(
                        item["content"] for item in reversed(payload.get("input") or payload["messages"])
                        if isinstance(item.get("content"), str) and item["content"].startswith("CURRENT_STATE (")
                    )
                    pending = json.loads(state_text.split("\n", 1)[1])["PENDING_OBJECTIVE"]
                    self.assertEqual(pending["objective_reference"], "SYSTEM_ACTIVE_GOAL")
                    self.assertNotIn("objective", pending)
                    self.assertIn("CURRENT_STATE_ESSENTIAL", json.dumps(payload))

    def test_parallel_tool_batches_are_atomic_in_every_transport(self):
        for transport in ("responses", "chat_completions", "anthropic_messages"):
            with self.subTest(transport=transport):
                history = [current_state_message({"PENDING_OBJECTIVE": GOAL}), request_context_message(GOAL)]
                for index in range(30):
                    ids = [f"{index}-{i}" for i in range(4)]
                    if transport == "responses":
                        history.append({"type": "reasoning", "encrypted_content": "opaque" * 100})
                        history.extend({"type": "function_call", "call_id": cid, "name": "test", "arguments": "{}"} for cid in ids)
                        history.extend({"type": "function_call_output", "call_id": cid, "output": "x" * 500} for cid in ids)
                    elif transport == "chat_completions":
                        history.append({"role": "assistant", "tool_calls": [{"id": cid} for cid in ids]})
                        history.extend({"role": "tool", "tool_call_id": cid, "content": "x" * 500} for cid in ids)
                    else:
                        history.append({"role": "assistant", "content": [{"type": "tool_use", "id": cid} for cid in ids]})
                        history.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": cid, "content": "x" * 500} for cid in ids]})
                compact_chat_transcript(history, max_chars=10_000)
                self.assertLessEqual(len(json.dumps(history)), 10_000)
                tool_history = [
                    item for item in history
                    if not (
                        isinstance(item.get("content"), str)
                        and (
                            item["content"].startswith("CURRENT_STATE")
                            or item["content"].startswith("CURRENT_USER_REQUEST")
                            or item["content"].startswith("Earlier tool transcript")
                        )
                    )
                ]
                groups = exchange_groups(tool_history)
                self.assertTrue(groups)
                for group in groups:
                    encoded = json.dumps(group)
                    for cid in [f"{i}-{j}" for i in range(30) for j in range(4)]:
                        self.assertIn(encoded.count('"' + cid + '"'), (0, 2))
                self.assertIn("29-3", json.dumps(history))
