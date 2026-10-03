from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.modules.setdefault("httpx", types.SimpleNamespace(Response=object))

from backend.ai_provider import AiProvider, conversation_update_message
from backend.config import AiConfig


def state_turn(payload: dict) -> int:
    items = payload.get("input") or payload.get("messages") or []
    texts: list[str] = []
    for item in items:
        content = item.get("content")
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            texts.extend(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict)
            )
    state = next(text for text in reversed(texts) if text.startswith("CURRENT_STATE ("))
    document = json.loads(state.split("\n", 1)[1])
    return int(document["_dashboard_conversation"]["conversation_turn"])


def response_tool_results(payload: dict) -> list[dict]:
    return [
        json.loads(item["output"])
        for item in payload["input"]
        if item.get("type") == "function_call_output"
    ]


def claude_stable_messages(payload: dict) -> list[dict]:
    messages = deepcopy(payload["messages"])
    messages[-1]["content"].pop()
    def strip(value):
        if isinstance(value, dict):
            return {key: strip(item) for key, item in value.items() if key != "cache_control"}
        if isinstance(value, list):
            return [strip(item) for item in value]
        return value
    return strip(messages)


def claude_tool_results(payload: dict) -> list[dict]:
    return [
        json.loads(block["content"])
        for message in payload["messages"]
        for block in message["content"]
        if block.get("type") == "tool_result"
    ]


class ProviderConversationContractTests(unittest.IsolatedAsyncioTestCase):
    def test_responses_conversation_update_contains_only_changed_sections(self) -> None:
        feedback_only = conversation_update_message(
            conversation_turn=3,
            mcp_round=4,
            stable_context=None,
            selected_guides=None,
            guide_feedback="Select a valid guide.",
        )["content"]
        self.assertIn("GUIDE_DECLARATION_FEEDBACK", feedback_only)
        self.assertNotIn("PINNED_CONTEXT_UPDATE", feedback_only)
        self.assertNotIn("CURRENT_OPERATING_GUIDES", feedback_only)

        guides_cleared = conversation_update_message(
            conversation_turn=3,
            mcp_round=5,
            stable_context=None,
            selected_guides="",
            guide_feedback=None,
        )["content"]
        self.assertIn("CURRENT_OPERATING_GUIDES", guides_cleared)
        self.assertIn("(none)", guides_cleared)

    async def test_responses_refreshes_replaceable_state_after_each_mcp_round(self) -> None:
        provider = AiProvider(
            AiConfig(
                base_url="https://example.invalid/v1",
                model="gpt-test",
                api_key="test",
                wire_api="responses",
                reasoning_context="all_turns",
            )
        )
        requests: list[dict] = []
        replies = [
            {"id": "r1", "output": [{"type": "function_call", "call_id": "c1", "name": "status", "arguments": "{}"}]},
            {"id": "r2", "output": [{"type": "function_call", "call_id": "c2", "name": "move", "arguments": "{}"}]},
            {"id": "r3", "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "turn one done"}]}]},
            {"id": "r4", "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "turn two done"}]}]},
        ]
        state = {"generation": 0, "PENDING_OBJECTIVE": {"status": "active"}}

        async def post(payload: dict, **_kwargs: object) -> dict:
            requests.append(deepcopy(payload))
            return replies.pop(0)

        async def tool(name: str, _arguments: dict) -> dict:
            state["generation"] += 1
            return {"ok": True, "tool": name, "generation": state["generation"]}

        provider._post_response = post  # type: ignore[method-assign]
        options = {
            "events": [],
            "tools": [{"name": "status"}, {"name": "move"}],
            "call_tool": tool,
            "current_state_provider": lambda: deepcopy(state),
            "response_session_key": "run-1:codex",
            "response_session_profile_id": "codex",
        }
        await provider.ask_with_tools("Do two simulated operations", **options)
        await provider.ask_with_tools("Review the completed operations", **options)

        self.assertEqual(len(requests), 4)
        self.assertEqual(requests[1]["input"][:2], requests[0]["input"][:2])
        self.assertTrue(requests[1]["input"][-1]["content"].startswith("CURRENT_STATE ("))
        self.assertIn('"generation": 1', requests[1]["input"][-1]["content"])
        self.assertIn('"generation": 2', requests[2]["input"][-1]["content"])
        self.assertEqual(requests[2]["input"][:2], requests[0]["input"][:2])
        self.assertTrue(requests[2]["input"][-1]["content"].startswith("CURRENT_STATE ("))
        self.assertEqual(len({request["prompt_cache_key"] for request in requests}), 1)
        self.assertEqual([state_turn(request) for request in requests], [1, 1, 1, 2])
        first_turn_results = response_tool_results(requests[2])
        self.assertEqual([result["generation"] for result in first_turn_results], [1, 2])
        self.assertEqual(
            [result["_dashboard_temporal"]["mcp_round"] for result in first_turn_results],
            [1, 2],
        )
        self.assertTrue(
            all(
                result["_dashboard_temporal"]["conversation_turn"] == 1
                for result in first_turn_results
            )
        )
        self.assertNotIn('"conversation_turn": 1', json.dumps(requests[3]["input"][-1]))
        session = provider._response_context_sessions["run-1:codex"]
        self.assertEqual(session.revision, 2)
        self.assertIn("Do two simulated operations", json.dumps(session.items))
        self.assertIn("Review the completed operations", json.dumps(session.items))
        self.assertNotIn("CURRENT_STATE (", json.dumps(session.items))
        self.assertNotIn("CONVERSATION_UPDATE (", json.dumps(session.items))

    async def test_responses_restart_restores_history_without_replaying_tools(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "responses-session.json"
            state = {"generation": 0, "PENDING_OBJECTIVE": {"status": "active"}}
            first_requests: list[dict] = []
            first_replies = [
                {
                    "id": "r1",
                    "output": [
                        {
                            "type": "function_call",
                            "call_id": "c1",
                            "name": "status",
                            "arguments": "{}",
                        }
                    ],
                },
                {
                    "id": "r2",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "checked"}],
                        }
                    ],
                },
            ]

            async def first_post(payload: dict, **_kwargs: object) -> dict:
                first_requests.append(deepcopy(payload))
                return first_replies.pop(0)

            async def first_tool(_name: str, _arguments: dict) -> dict:
                state["generation"] = 1
                return {"ok": True, "generation": 1}

            options = {
                "events": [],
                "tools": [{"name": "status"}],
                "current_state_provider": lambda: deepcopy(state),
                "response_session_key": "restart-run:codex",
                "response_session_path": path,
                "response_session_profile_id": "codex",
            }
            first = AiProvider(
                AiConfig(
                    base_url="https://example.invalid/v1",
                    model="gpt-test",
                    api_key="test",
                    wire_api="responses",
                    reasoning_context="all_turns",
                )
            )
            first._post_response = first_post  # type: ignore[method-assign]
            await first.ask_with_tools("Inspect once", call_tool=first_tool, **options)

            replayed_tools: list[str] = []
            second_requests: list[dict] = []

            async def second_post(payload: dict, **_kwargs: object) -> dict:
                second_requests.append(deepcopy(payload))
                return {
                    "id": "r3",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [
                                {"type": "output_text", "text": "inspection remains complete"}
                            ],
                        }
                    ],
                }

            async def reject_replay(name: str, _arguments: dict) -> dict:
                replayed_tools.append(name)
                raise AssertionError("A persisted tool call must not be replayed")

            second = AiProvider(
                AiConfig(
                    base_url="https://example.invalid/v1",
                    model="gpt-test",
                    api_key="test",
                    wire_api="responses",
                    reasoning_context="all_turns",
                )
            )
            second._post_response = second_post  # type: ignore[method-assign]
            result = await second.ask_with_tools(
                "Confirm prior inspection",
                call_tool=reject_replay,
                **options,
            )

            self.assertEqual(replayed_tools, [])
            self.assertTrue(result["response_context"]["loaded_from_disk"])
            self.assertEqual(result["response_context"]["conversation_turn"], 2)
            request = second_requests[0]
            self.assertEqual(state_turn(request), 2)
            self.assertIn("Inspect once", json.dumps(request["input"]))
            self.assertIn("Confirm prior inspection", json.dumps(request["input"]))
            self.assertEqual(response_tool_results(request)[0]["generation"], 1)
            self.assertNotIn('"conversation_turn": 1', json.dumps(request["input"][-1]))
            self.assertEqual(
                request["prompt_cache_key"],
                first_requests[0]["prompt_cache_key"],
            )

    async def test_claude_uses_same_turn_contract_with_uncached_state_suffix(self) -> None:
        provider = AiProvider(
            AiConfig(
                base_url="https://example.invalid/v1",
                model="claude-test",
                api_key="test",
                wire_api="anthropic_messages",
                anthropic_cache_mode="explicit",
            )
        )
        requests: list[dict] = []
        replies = [
            {"content": [{"type": "tool_use", "id": "c1", "name": "status", "input": {}}]},
            {"content": [{"type": "tool_use", "id": "c2", "name": "move", "input": {}}]},
            {"content": [{"type": "text", "text": "turn one done"}]},
            {"content": [{"type": "text", "text": "turn two done"}]},
        ]
        state = {"generation": 0, "PENDING_OBJECTIVE": {"status": "active"}}

        async def post(payload: dict, **_kwargs: object) -> dict:
            requests.append(deepcopy(payload))
            return replies.pop(0)

        async def tool(name: str, _arguments: dict) -> dict:
            state["generation"] += 1
            return {"ok": True, "tool": name, "generation": state["generation"]}

        provider._post_anthropic_message = post  # type: ignore[method-assign]
        options = {
            "events": [],
            "tools": [{"name": "status"}, {"name": "move"}],
            "call_tool": tool,
            "current_state_provider": lambda: deepcopy(state),
            "response_session_key": "run-1:claude",
            "response_session_profile_id": "claude",
        }
        await provider.ask_with_tools("Do two simulated operations", **options)
        await provider.ask_with_tools("Review the completed operations", **options)

        self.assertEqual(len(requests), 4)
        stable = [claude_stable_messages(request) for request in requests[:3]]
        self.assertEqual(stable[1][: len(stable[0])], stable[0])
        self.assertEqual(stable[2][: len(stable[1])], stable[1])
        self.assertEqual([state_turn(request) for request in requests], [1, 1, 1, 2])
        first_turn_results = claude_tool_results(requests[2])
        self.assertEqual([result["generation"] for result in first_turn_results], [1, 2])
        self.assertEqual(
            [result["_dashboard_temporal"]["mcp_round"] for result in first_turn_results],
            [1, 2],
        )
        self.assertTrue(
            all(
                result["_dashboard_temporal"]["conversation_turn"] == 1
                for result in first_turn_results
            )
        )
        session = provider._anthropic_transcripts["run-1:claude"]
        self.assertEqual(session.turn_index, 2)
        self.assertNotIn("CURRENT_STATE (", json.dumps(session.messages))


if __name__ == "__main__":
    unittest.main()
