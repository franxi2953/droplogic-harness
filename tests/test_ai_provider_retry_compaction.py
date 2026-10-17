from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

# Allow both direct execution and unittest discovery from the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.modules.setdefault("httpx", types.SimpleNamespace(Response=object))

from backend.ai_provider import (
    AiProvider,
    RetryableProviderStreamError,
    ResponseContextSession,
    compact_consumed_tool_history,
    compact_payload_for_retry,
    load_response_context_session,
    model_response_metrics,
    next_guides_metadata,
    response_context_items,
    save_response_context_session,
    apply_response_context_options,
    apply_chat_options,
    chat_assistant_message,
    chat_model_response_metrics,
    context_compaction_strategy,
    compact_chat_transcript,
    current_state_message,
    historical_context_message,
    request_context_message,
    decode_response_event_stream,
    enforce_chat_payload_budget,
    enforce_model_payload_budget,
    image_wire_chars,
    model_context_budget_chars,
    extract_chat_reasoning,
    is_retryable_provider_stream_error,
    normalized_provider_attempt_limit,
    provider_retry_metrics,
    provider_retry_delay_seconds,
    raise_for_embedded_provider_error,
    retry_after_seconds,
    response_stream_payload,
)
from backend.next_guides import strip_next_guides_metadata
from backend.config import AiConfig


class RetryPayloadCompactionTests(unittest.TestCase):
    def test_dgx_payload_uses_gateway_reasoning_and_single_tool_controls(self) -> None:
        config = AiConfig(
            provider_name="dgx",
            reasoning_effort="high",
            reasoning_summary="full",
        )
        payload: dict = {}
        apply_chat_options(payload, config)
        self.assertEqual(payload["reasoning_effort"], "high")
        self.assertEqual(payload["x_dgx_reasoning_visibility"], "full")
        self.assertFalse(payload["parallel_tool_calls"])

        payload = {}
        config.reasoning_summary = "detailed"
        apply_chat_options(payload, config)
        self.assertEqual(payload["x_dgx_reasoning_visibility"], "summary")

        payload = {}
        config.reasoning_summary = "none"
        apply_chat_options(payload, config)
        self.assertEqual(payload["x_dgx_reasoning_visibility"], "hidden")

        payload = {}
        config.provider_name = "openai"
        apply_chat_options(payload, config)
        self.assertNotIn("x_dgx_reasoning_visibility", payload)
        self.assertNotIn("parallel_tool_calls", payload)

    def test_ask_with_tools_redacts_next_guides_from_final_text(self) -> None:
        async def exercise() -> dict:
            provider = AiProvider(
                AiConfig(context_engine="legacy",
                    base_url="https://example.invalid/v1",
                    model="gpt-5.6-terra",
                    api_key="test-key",
                    wire_api="responses",
                )
            )

            async def fake_once(*_args, **_kwargs):
                return {
                    "text": "Completed the step. NEXT_GUIDES: []",
                    "tool_calls": [],
                    "reasoning": [],
                    "pending_tool_calls": [],
                    "stopped_reason": None,
                }

            provider._ask_with_tools_once = fake_once
            return await provider.ask_with_tools(
                "continue",
                [],
                [],
                lambda *_args: None,
                current_state_provider=lambda: {},
            )

        result = asyncio.run(exercise())
        self.assertEqual(result["text"], "Completed the step.")

    def test_next_guides_metadata_normalizes_dgx_handoff(self) -> None:
        data = {
            "dgx_routing": {
                "handoff": {
                    "next_guides": ["agent-guide/b.md", "agent-guide/a.md"],
                }
            }
        }
        self.assertEqual(
            next_guides_metadata(data),
            {
                "next_guides": ["agent-guide/b.md", "agent-guide/a.md"],
                "next_guides_status": "declared",
                "next_guides_source": "dgx_handoff",
            },
        )

    def test_next_guides_metadata_reads_text_for_native_providers(self) -> None:
        data = {
            "content": [
                {"type": "thinking", "thinking": 'NEXT_GUIDES: ["agent-guide/a.md"]'},
            ]
        }
        self.assertEqual(next_guides_metadata(data)["next_guides"], ["agent-guide/a.md"])
        self.assertEqual(next_guides_metadata(data)["next_guides_status"], "declared")

    def test_next_guides_metadata_reads_multiline_fenced_text(self) -> None:
        data = {
            "content": [
                {
                    "type": "text",
                    "text": '```json\nNEXT_GUIDES: [\n"agent-guide/a.md"\n]\n```',
                }
            ]
        }
        self.assertEqual(next_guides_metadata(data)["next_guides"], ["agent-guide/a.md"])

    def test_next_guides_metadata_distinguishes_invalid_from_missing(self) -> None:
        self.assertEqual(next_guides_metadata({})["next_guides_status"], "missing")
        self.assertEqual(
            next_guides_metadata({"choices": [{"message": {"next_guides": {"bad": True}}}]})[
                "next_guides_status"
            ],
            "invalid",
        )

    def test_visible_provider_text_never_contains_a_next_guides_suffix(self) -> None:
        for text in (
            'Done. NEXT_GUIDES: []',
            'Done.\nNEXT_GUIDES: [\n"agent-guide/a.md"\n]',
            '```json\nNEXT_GUIDES: ["agent-guide/a.md"]\n```\nDone.',
        ):
            self.assertNotIn("NEXT_GUIDES", strip_next_guides_metadata(text))

    def test_provider_attempt_limit_defaults_to_six_and_accepts_single_attempt(self) -> None:
        self.assertEqual(normalized_provider_attempt_limit(None), 6)
        self.assertEqual(normalized_provider_attempt_limit(1), 1)
        self.assertEqual(normalized_provider_attempt_limit(0), 1)

    def test_rate_limit_backoff_is_slower_than_transient_server_backoff(self) -> None:
        rate_limited = types.SimpleNamespace(status_code=429, headers={})
        unavailable = types.SimpleNamespace(status_code=503, headers={})

        self.assertEqual(provider_retry_delay_seconds(1, response=rate_limited), 5.0)
        self.assertEqual(provider_retry_delay_seconds(2, response=rate_limited), 15.0)
        self.assertEqual(provider_retry_delay_seconds(1, response=unavailable), 1.0)

    def test_retry_after_header_overrides_shorter_local_backoff(self) -> None:
        response = types.SimpleNamespace(status_code=429, headers={"retry-after": "42"})

        self.assertEqual(retry_after_seconds(response), 42.0)
        self.assertEqual(provider_retry_delay_seconds(1, response=response), 42.0)

    def test_retry_after_header_is_capped(self) -> None:
        response = types.SimpleNamespace(status_code=429, headers={"retry-after": "9999"})

        self.assertEqual(retry_after_seconds(response), 120.0)

    def test_retry_metrics_separate_actual_backoff_from_request_elapsed_time(self) -> None:
        metrics = provider_retry_metrics(
            {
                "_cockpit_retry_attempts": 3,
                "_cockpit_retry_wait_seconds": 8.5,
            },
            elapsed_seconds=20.0,
        )

        self.assertEqual(metrics["provider_attempts"], 3)
        self.assertEqual(metrics["retry_attempts"], 2)
        self.assertEqual(metrics["retry_wait_seconds"], 8.5)
        self.assertEqual(metrics["elapsed_excluding_retry_wait_seconds"], 11.5)

    def test_response_stream_payload_is_non_mutating(self) -> None:
        payload = {"model": "gpt-test", "input": [{"role": "user", "content": "hello"}]}

        streamed = response_stream_payload(payload)

        self.assertNotIn("stream", payload)
        self.assertIsNot(streamed, payload)
        self.assertTrue(streamed["stream"])

    def test_response_stream_returns_canonical_completed_response(self) -> None:
        expected = {
            "id": "resp_123",
            "status": "completed",
            "output": [{"type": "message", "content": []}],
        }

        async def lines():
            yield "event: response.created"
            yield 'data: {"type":"response.created","response":{"id":"resp_123","status":"in_progress"}}'
            yield ""
            yield "event: response.completed"
            yield "data: " + json.dumps({"type": "response.completed", "response": expected})
            yield ""
            yield "data: [DONE]"

        result = asyncio.run(decode_response_event_stream(lines()))

        self.assertEqual(result, expected)

    def test_response_stream_surfaces_provider_error(self) -> None:
        async def lines():
            yield 'data: {"type":"error","error":{"message":"upstream failed"}}'

        with self.assertRaisesRegex(RetryableProviderStreamError, "upstream failed"):
            asyncio.run(decode_response_event_stream(lines()))

    def test_response_stream_does_not_retry_permanent_request_error(self) -> None:
        async def lines():
            yield (
                'data: {"type":"response.failed","error":'
                '{"type":"invalid_request_error","message":"invalid tool schema"}}'
            )

        with self.assertRaisesRegex(RuntimeError, "invalid tool schema") as raised:
            asyncio.run(decode_response_event_stream(lines()))
        self.assertNotIsInstance(raised.exception, RetryableProviderStreamError)

    def test_response_stream_error_classifier_defaults_transient_but_rejects_permanent_errors(self) -> None:
        self.assertTrue(is_retryable_provider_stream_error({"message": "Upstream request failed"}))
        self.assertTrue(is_retryable_provider_stream_error({"code": "server_error"}))
        self.assertFalse(is_retryable_provider_stream_error({"type": "invalid_request_error"}))
        self.assertFalse(is_retryable_provider_stream_error({"code": "model_not_found"}))

    def test_http_200_gateway_error_payload_is_not_treated_as_empty_completion(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "serializer rejected the request"):
            raise_for_embedded_provider_error(
                {"error": {"message": "serializer rejected the request", "type": "gateway_error"}}
            )

        raise_for_embedded_provider_error(
            {"choices": [{"message": {"role": "assistant", "content": "ok"}}], "error": None}
        )

    def test_profile_token_budget_counts_tool_schemas_and_bounds_initial_request(self) -> None:
        config = AiConfig(context_engine="legacy", max_context_tokens=10_000)
        payload = {
            "model": "dgx-auto",
            "messages": [
                {"role": "system", "content": "instructions"},
                {
                    "role": "user",
                    "content": (
                        "Curated dashboard event log JSON for model context:\n"
                        + json.dumps([{"type": "event", "text": "x" * 20_000}])
                        + "\n\nUser request:\ndo the work"
                    ),
                },
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "large_tool",
                        "description": "y" * 4_000,
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
            "tool_choice": "auto",
        }

        details = enforce_chat_payload_budget(payload, config)

        self.assertIsNotNone(details)
        self.assertLessEqual(len(json.dumps(payload)), 12_000)
        self.assertGreater(details["compacted_user_context_sections"], 0)
        self.assertIn("User request:\ndo the work", payload["messages"][-1]["content"])

    def test_global_budget_compacts_responses_and_anthropic_payloads(self) -> None:
        config = AiConfig(context_engine="legacy", max_context_tokens=10_000)
        current = current_state_message({"section": "CURRENT_STATE", "system_loaded": True})
        history = historical_context_message(
            {
                "section": "HISTORICAL_TIMELINE",
                "events_are_past": True,
                "events": [
                    {"type": "old_event", "padding": "x" * 30_000}
                    for _index in range(4)
                ],
            }
        )
        request = request_context_message("continue safely")
        tool = {
            "type": "function",
            "name": "status",
            "description": "status tool",
            "parameters": {"type": "object", "properties": {}},
        }
        payloads = [
            {
                "model": "gpt-5.6-sol",
                "instructions": "dashboard instructions",
                "input": [deepcopy(current), deepcopy(history), deepcopy(request)],
                "tools": [deepcopy(tool)],
            },
            {
                "model": "claude-opus-4-8",
                "system": "dashboard instructions",
                "messages": [deepcopy(current), deepcopy(history), deepcopy(request)],
                "tools": [deepcopy(tool)],
                "max_tokens": 8192,
            },
        ]

        for transport, payload in zip(("responses", "anthropic_messages"), payloads):
            details = enforce_model_payload_budget(
                payload,
                config,
                chars_per_token=2.0,
                transport=transport,
            )
            self.assertIsNotNone(details)
            self.assertLessEqual(len(json.dumps(payload)), 20_000)
            items = payload.get("input") or payload.get("messages")
            self.assertTrue(any("CURRENT_STATE" in str(item.get("content")) for item in items))
            self.assertTrue(any("continue safely" in str(item.get("content")) for item in items))
            self.assertEqual(details["scope"], "global_context_budget")

    def test_context_estimator_calibrates_from_returned_input_usage(self) -> None:
        provider = AiProvider(AiConfig(context_engine="legacy", active_profile="dgx", max_context_tokens=100_000))
        payload = {"model": "dgx-auto", "messages": [{"role": "user", "content": "x" * 9_900}]}
        metrics = {"input_tokens": 7_500}

        provider.annotate_and_calibrate_context_metrics(metrics, payload)

        self.assertEqual(metrics["context_estimator_chars_per_token"], 2.0)
        self.assertEqual(metrics["measured_context_tokens"], 7_500)
        self.assertLess(provider.context_chars_per_token(), 2.0)
        self.assertEqual(
            metrics["next_context_estimator_chars_per_token"],
            round(provider.context_chars_per_token(), 4),
        )

    def test_context_estimator_requires_repeated_evidence_and_rises_gradually(self) -> None:
        provider = AiProvider(AiConfig(context_engine="legacy", active_profile="codex", max_context_tokens=122_000))
        payload = {"messages": [{"role": "user", "content": "x" * 54_900}]}

        ratios = []
        for _index in range(5):
            metrics = {"input_tokens": 10_000}
            provider.annotate_and_calibrate_context_metrics(metrics, payload)
            ratios.append(provider.context_chars_per_token())

        self.assertEqual(ratios[:2], [2.0, 2.0])
        self.assertGreater(ratios[-1], 3.0)
        self.assertLess(ratios[-1], 5.49)
        self.assertEqual(metrics["context_estimator_sample_count"], 5)
        self.assertEqual(metrics["previous_context_estimator_chars_per_token"], round(ratios[-2], 4))

    def test_context_estimator_ignores_one_high_outlier_and_moves_down_for_safety(self) -> None:
        provider = AiProvider(AiConfig(context_engine="legacy", active_profile="codex"))
        high_payload = {"messages": [{"role": "user", "content": "x" * 59_900}]}
        provider.annotate_and_calibrate_context_metrics({"input_tokens": 10_000}, high_payload)
        self.assertEqual(provider.context_chars_per_token(), 2.0)

        low_payload = {"messages": [{"role": "user", "content": "x" * 11_900}]}
        provider.annotate_and_calibrate_context_metrics({"input_tokens": 10_000}, low_payload)
        self.assertLess(provider.context_chars_per_token(), 2.0)

    def test_context_estimator_does_not_learn_from_base64_images(self) -> None:
        provider = AiProvider(AiConfig(context_engine="legacy", active_profile="codex"))
        payload = {
            "input": [{
                "role": "user",
                "content": [{"type": "input_image", "image_url": "data:image/png;base64," + "x" * 50_000}],
            }],
        }
        metrics = {"input_tokens": 1_000}

        provider.annotate_and_calibrate_context_metrics(metrics, payload)

        self.assertEqual(provider.context_chars_per_token(), 2.0)
        self.assertEqual(metrics["context_estimator_calibration_skipped"], "image_input")

    def test_image_bytes_are_not_counted_as_text_context(self) -> None:
        payload = {
            "input": [{
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "inspect this frame"},
                    {"type": "input_image", "image_url": "data:image/jpeg;base64," + "x" * 200_000},
                ],
            }],
        }

        self.assertGreater(image_wire_chars(payload), 200_000)
        self.assertLess(model_context_budget_chars(payload, 4.0), 25_000)

    def test_context_budget_keeps_compact_one_shot_image(self) -> None:
        config = AiConfig(context_engine="legacy", active_profile="codex", max_context_tokens=20_000)
        payload = {
            "model": "gpt-5.6-sol",
            "instructions": "x" * 2_000,
            "input": [{
                "role": "user",
                "content": [{"type": "input_image", "image_url": "data:image/jpeg;base64," + "x" * 200_000}],
            }],
            "tools": [],
        }

        self.assertIsNone(enforce_model_payload_budget(payload, config, chars_per_token=4.0))
        self.assertIn("data:image/jpeg;base64,", payload["input"][0]["content"][0]["image_url"])

    def test_calibrated_budget_avoids_early_compaction_but_keeps_hard_limit(self) -> None:
        provider = AiProvider(AiConfig(context_engine="legacy", active_profile="codex", max_context_tokens=122_000))
        calibration_payload = {"messages": [{"role": "user", "content": "x" * 54_900}]}
        for _index in range(5):
            provider.annotate_and_calibrate_context_metrics(
                {"input_tokens": 10_000}, calibration_payload
            )

        representative = {
            "model": "gpt-5.6-sol",
            "messages": [{"role": "user", "content": "x" * 250_000}],
        }
        self.assertIsNone(provider.enforce_context_budget(representative, "responses"))

        oversized = {
            "model": "gpt-5.6-sol",
            "messages": [
                historical_context_message({"events": [{"padding": "x" * 600_000}]}),
                request_context_message("continue"),
                current_state_message({"loaded": True}),
            ],
        }
        details = provider.enforce_context_budget(oversized, "responses")
        self.assertIsNotNone(details)
        self.assertLessEqual(
            details["estimated_tokens_after"],
            provider.config.max_context_tokens,
        )

    def test_turn_guides_and_current_state_are_a_replaceable_suffix_for_all_transports(self) -> None:
        async def exercise(transport: str) -> list[dict]:
            provider = AiProvider(AiConfig(context_engine="legacy",
                base_url="https://example.invalid/v1",
                model="test-model",
                api_key="test-key",
                wire_api=transport,
                anthropic_prompt_cache_enabled=False,
            ))
            requests: list[dict] = []
            state = {"generation": 0}
            if transport == "responses":
                responses = [
                    {"output": [{"type": "function_call", "call_id": "call-1", "name": "status", "arguments": "{}"}]},
                    {"output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]}]},
                ]
            elif transport == "chat_completions":
                responses = [
                    {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "call-1", "type": "function", "function": {"name": "status", "arguments": "{}"}}
                    ]}}]},
                    {"choices": [{"message": {"role": "assistant", "content": "done"}}]},
                ]
            else:
                responses = [
                    {"content": [{"type": "tool_use", "id": "call-1", "name": "status", "input": {}}]},
                    {"content": [{"type": "text", "text": "done"}]},
                ]

            async def post(payload: dict, **_kwargs: object) -> dict:
                requests.append(deepcopy(payload))
                return responses.pop(0)

            async def call_tool(_name: str, _arguments: dict) -> dict:
                state["generation"] = 1
                return {"ok": True}

            provider._post_response = post  # type: ignore[method-assign]
            provider._post_chat_completion = post  # type: ignore[method-assign]
            provider._post_anthropic_message = post  # type: ignore[method-assign]
            await provider.ask_with_tools(
                "continue",
                [],
                [{"name": "status", "inputSchema": {"type": "object", "properties": {}}}],
                call_tool,
                current_state_provider=lambda: deepcopy(state),
                pinned_context=lambda: (
                    "Stable operating rule.\n\n# Turn-Scoped Detailed Guide Expansions\n"
                    f"Guide revision {state['generation']}\n\n# Next-turn guide declaration\n"
                    f"Feedback {state['generation']}"
                ),
            )
            return requests

        for transport in ("responses", "chat_completions", "anthropic_messages"):
            with self.subTest(transport=transport):
                requests = asyncio.run(exercise(transport))
                self.assertEqual(len(requests), 2)
                if transport == "chat_completions":
                    first_system = requests[0]["messages"][0]["content"]
                    second_system = requests[1]["messages"][0]["content"]
                else:
                    system_key = "instructions" if transport == "responses" else "system"
                    first_system = requests[0][system_key]
                    second_system = requests[1][system_key]
                if transport == "anthropic_messages":
                    self.assertEqual(first_system[0], second_system[0])
                else:
                    self.assertEqual(first_system, second_system)
                self.assertIn("Stable operating rule", str(first_system))
                self.assertEqual(str(first_system).count("Pinned Harness operating context"), 1)
                if transport == "anthropic_messages":
                    self.assertNotIn("Guide revision", str(first_system[0]))
                else:
                    self.assertNotIn("Guide revision", str(first_system))

                item_key = "input" if transport == "responses" else "messages"
                first_items = requests[0][item_key]
                second_items = requests[1][item_key]
                if transport == "responses":
                    self.assertIn('"generation": 0', str(first_items[-1]))
                    self.assertIn("Guide revision 1", second_items[0]["content"])
                    self.assertNotIn("Guide revision 0", str(second_items))
                    self.assertTrue(second_items[-1]["content"].startswith("CURRENT_STATE"))
                    self.assertIn('"generation": 1', str(second_items[-1]))
                    self.assertEqual(
                        sum(
                            "CURRENT_STATE (authoritative" in str(item)
                            for item in second_items
                        ),
                        1,
                    )
                    tool_result = next(
                        item for item in second_items
                        if item.get("type") == "function_call_output"
                    )
                    decoded = json.loads(tool_result["output"])
                    self.assertEqual(
                        decoded["_dashboard_temporal"]["conversation_turn"], 1
                    )
                    self.assertEqual(decoded["_dashboard_temporal"]["mcp_round"], 1)
                    continue
                if transport == "chat_completions":
                    self.assertEqual(second_items[0], first_items[0])
                    self.assertEqual(second_items[2:len(first_items)-1], first_items[2:-1])
                    self.assertIn("Guide revision 0", first_items[1]["content"])
                    self.assertIn("Guide revision 1", second_items[1]["content"])
                else:
                    self.assertEqual(second_items[:len(first_items)-1], first_items[:-1])
                    self.assertIn("Guide revision 0", requests[0]["system"][1]["text"])
                    self.assertIn("Guide revision 1", requests[1]["system"][1]["text"])
                self.assertEqual(
                    sum("CURRENT_STATE (authoritative" in str(item) for item in second_items),
                    1,
                )
                self.assertIn('"generation": 1', str(second_items[-1]))
                if transport == "responses":
                    self.assertEqual(second_items[-3]["type"], "function_call")
                    self.assertEqual(second_items[-2]["type"], "function_call_output")
                elif transport == "chat_completions":
                    self.assertEqual(second_items[-3]["role"], "assistant")
                    self.assertEqual(second_items[-2]["role"], "tool")
                else:
                    self.assertEqual(second_items[-3]["role"], "assistant")
                    self.assertEqual(second_items[-2]["content"][0]["type"], "tool_result")

    def test_chat_transcript_is_bounded_and_keeps_recent_tool_pair(self) -> None:
        messages = [
            {"role": "system", "content": "instructions"},
            {"role": "user", "content": "authoritative state"},
        ]
        for index in range(20):
            messages.extend(
                [
                    {
                        "role": "assistant",
                        "content": "reasoning " + ("x" * 4_000),
                        "tool_calls": [
                            {
                                "id": f"call_{index}",
                                "type": "function",
                                "function": {"name": "status", "arguments": "{}"},
                            }
                        ],
                    },
                    {"role": "tool", "tool_call_id": f"call_{index}", "content": "result"},
                ]
            )

        removed = compact_chat_transcript(messages, max_chars=10_000)

        self.assertGreater(removed, 0)
        self.assertLessEqual(len(json.dumps(messages)), 10_000)
        self.assertIn("context safety", messages[2]["content"])
        self.assertEqual(messages[-1]["tool_call_id"], "call_19")

    def test_chat_compaction_protects_replaceable_current_state_not_frozen_history(self) -> None:
        current = {
            "section": "CURRENT_STATE",
            "CURRENT_STATE_ESSENTIAL": {"facts": {"system_loaded": {"value": True, "observed_at": "2026-09-13T13:57:24+00:00"}}},
        }
        history = {
            "section": "HISTORICAL_TIMELINE",
            "events_are_past": True,
            "events": [
                {
                    "type": "timeline_default_off",
                    "system_loaded": False,
                    "ts": "2026-09-13T13:54:58+00:00",
                    "_temporal_semantics": "past_event",
                    "padding": "x" * 30_000,
                }
            ],
        }
        messages = [
            {"role": "system", "content": "instructions"},
            current_state_message(current),
            historical_context_message(history),
            request_context_message("continue the protocol"),
        ]
        for index in range(20):
            messages.extend(
                [
                    {
                        "role": "assistant",
                        "content": "reasoning " + ("y" * 2_000),
                        "tool_calls": [
                            {
                                "id": f"call_{index}",
                                "type": "function",
                                "function": {"name": "status", "arguments": "{}"},
                            }
                        ],
                    },
                    {"role": "tool", "tool_call_id": f"call_{index}", "content": '{"ok":true}'},
                ]
            )

        removed = compact_chat_transcript(messages, max_chars=12_000)
        encoded = json.dumps(messages)
        current_payload = json.loads(messages[-1]["content"].split("\n", 1)[1])

        self.assertGreater(removed, 0)
        self.assertIs(current_payload["CURRENT_STATE_ESSENTIAL"]["HARDWARE"]["system"]["loaded"], True)
        self.assertIn("continue the protocol", encoded)
        self.assertNotIn('"system_loaded": false', encoded)
        self.assertEqual(messages[-2]["tool_call_id"], "call_19")
        self.assertTrue(messages[-1]["content"].startswith("CURRENT_STATE"))

    def test_chat_tool_round_replaces_current_state_after_tool_result(self) -> None:
        async def exercise() -> list[dict]:
            provider = AiProvider(
                AiConfig(context_engine="legacy",
                    base_url="https://example.invalid/v1",
                    model="dgx-auto",
                    api_key="test-key",
                    wire_api="chat_completions",
                )
            )
            requests: list[dict] = []
            responses = [
                {
                    "choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
                        {"id": "load", "type": "function", "function": {"name": "load_system", "arguments": '{"system":"boxmini"}'}}
                    ]}}]
                },
                {"choices": [{"message": {"role": "assistant", "content": "loaded"}}]},
            ]
            loaded = False

            async def fake_post(payload: dict, **_: object) -> dict:
                requests.append(deepcopy(payload))
                return responses.pop(0)

            async def call_tool(_: str, __: dict) -> dict:
                nonlocal loaded
                loaded = True
                return {"ok": True}

            def state_provider() -> dict:
                return {
                    "section": "CURRENT_STATE",
                    "facts": {"system_loaded": {"value": loaded, "observed_at": "2026-09-13T15:36:27+00:00"}},
                }

            provider._post_chat_completion = fake_post  # type: ignore[method-assign]
            await provider.ask_with_tools(
                prompt="load it",
                events=[{"type": "timeline_default_off", "system_loaded": False}],
                tools=[{"name": "load_system", "inputSchema": {"type": "object", "properties": {}}}],
                call_tool=call_tool,
                current_state_provider=state_provider,
            )
            return requests

        requests = asyncio.run(exercise())
        first_state = next(
            item for item in requests[0]["messages"]
            if item.get("content", "").startswith("CURRENT_STATE")
        )
        second_state = next(
            item for item in requests[1]["messages"]
            if item.get("content", "").startswith("CURRENT_STATE")
        )

        self.assertIn('"value": false', first_state["content"])
        self.assertIn('"value": true', second_state["content"])
        self.assertNotIn('"value": false', second_state["content"])
        self.assertIs(requests[0]["messages"][-1], first_state)
        self.assertIs(requests[1]["messages"][-1], second_state)
        self.assertEqual(requests[1]["messages"][-2]["role"], "tool")

    def test_goal_completion_stops_chat_tool_loop_without_followup_model_call(self) -> None:
        async def exercise() -> tuple[dict, list[dict]]:
            provider = AiProvider(
                AiConfig(context_engine="legacy",
                    base_url="https://example.invalid/v1",
                    model="dgx-auto",
                    api_key="test-key",
                    wire_api="chat_completions",
                )
            )
            requests: list[dict] = []
            response = {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "complete",
                                    "type": "function",
                                    "function": {
                                        "name": "dashboard_complete_goal",
                                        "arguments": '{"summary":"done"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }

            async def fake_post(payload: dict, **_: object) -> dict:
                requests.append(deepcopy(payload))
                return response

            async def call_tool(_: str, __: dict) -> dict:
                return {"ok": True, "status": "complete", "message": "Goal marked complete."}

            provider._post_chat_completion = fake_post  # type: ignore[method-assign]
            result = await provider.ask_with_tools(
                prompt="finish",
                events=[],
                tools=[
                    {
                        "name": "dashboard_complete_goal",
                        "description": "Complete the active goal",
                        "inputSchema": {"type": "object", "properties": {}},
                    }
                ],
                call_tool=call_tool,
                response_session_key="run-123:dgx-gateway",
            )
            return result, requests

        result, requests = asyncio.run(exercise())

        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["user"], "run-123:dgx-gateway")
        self.assertEqual(result["stopped_reason"], "goal_completed")
        self.assertEqual(result["text"], "Goal marked complete.")

    def test_unlimited_tool_rounds_continue_past_former_default_cap(self) -> None:
        async def exercise() -> tuple[dict, list[dict]]:
            provider = AiProvider(
                AiConfig(context_engine="legacy",
                    base_url="https://example.invalid/v1",
                    model="dgx-auto",
                    api_key="test-key",
                    wire_api="chat_completions",
                )
            )
            requests: list[dict] = []
            responses = [
                {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [{
                                "id": f"call_{index}",
                                "type": "function",
                                "function": {"name": "runtime_status", "arguments": "{}"},
                            }],
                        },
                        "finish_reason": "tool_calls",
                    }]
                }
                for index in range(25)
            ]
            responses.append({
                "choices": [{
                    "message": {"role": "assistant", "content": "Finished after the long run."},
                    "finish_reason": "stop",
                }]
            })

            async def fake_post(payload: dict, **_: object) -> dict:
                requests.append(deepcopy(payload))
                return responses.pop(0)

            async def call_tool(_: str, __: dict) -> dict:
                return {"ok": True}

            provider._post_chat_completion = fake_post  # type: ignore[method-assign]
            result = await provider.ask_with_tools(
                prompt="keep going",
                events=[],
                tools=[{
                    "name": "runtime_status",
                    "description": "Read runtime status",
                    "inputSchema": {"type": "object", "properties": {}},
                }],
                call_tool=call_tool,
            )
            return result, requests

        result, requests = asyncio.run(exercise())

        self.assertEqual(len(requests), 26)
        self.assertEqual(len(result["tool_calls"]), 25)
        self.assertIsNone(result["stopped_reason"])
        self.assertEqual(result["text"], "Finished after the long run.")

    def test_chat_reasoning_normalizes_local_runtime_fields(self) -> None:
        data = {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "reasoning_content": "Check the stage state first.",
                        "content": [
                            {"type": "reasoning", "text": "Then validate the requested range."},
                            {"type": "text", "text": "I can do that."},
                        ],
                    }
                }
            ]
        }

        self.assertEqual(
            extract_chat_reasoning(data),
            ["Check the stage state first.", "Then validate the requested range."],
        )
        assistant = chat_assistant_message(data)
        self.assertEqual(assistant["reasoning_content"], "Check the stage state first.")
        metrics = chat_model_response_metrics(data, round_index=0, elapsed_seconds=0.1)
        self.assertTrue(metrics["has_reasoning"])
        self.assertEqual(metrics["reasoning_summary_item_count"], 2)

    def test_chat_metrics_accept_reasoning_token_usage_variants(self) -> None:
        metrics = chat_model_response_metrics(
            {
                "choices": [{"message": {"role": "assistant", "content": "done"}}],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 8,
                    "completion_tokens_details": {"reasoning_tokens": 5},
                    "total_tokens": 18,
                },
            },
            round_index=0,
            elapsed_seconds=0.1,
        )
        self.assertEqual(metrics["reasoning_tokens"], 5)

    def test_chat_tool_loop_emits_and_replays_reasoning_content(self) -> None:
        async def exercise() -> tuple[dict, list[dict], list[tuple[str, int]]]:
            config = AiConfig(context_engine="legacy",
                base_url="https://example.invalid/v1",
                model="openai/gpt-oss-120b",
                api_key="test-key",
                wire_api="chat_completions",
                reasoning_effort="high",
                chat_template_kwargs={"enable_thinking": True, "preserve_thinking": True},
            )
            provider = AiProvider(config)
            requests: list[dict] = []
            responses = [
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "reasoning_content": "Inspect the stage before moving it.",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_status",
                                        "type": "function",
                                        "function": {
                                            "name": "runtime_status",
                                            "arguments": "{}",
                                        },
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "reasoning_content": "The status is safe; report completion.",
                                "content": "Stage status is safe.",
                            },
                            "finish_reason": "stop",
                        }
                    ]
                },
            ]

            async def fake_post(payload: dict, **_: object) -> dict:
                requests.append(deepcopy(payload))
                return responses.pop(0)

            async def call_tool(_: str, __: dict) -> dict:
                return {"ok": True, "stage": "idle"}

            thinking: list[tuple[str, int]] = []

            async def on_reasoning(text: str, round_index: int) -> None:
                thinking.append((text, round_index))

            provider._post_chat_completion = fake_post  # type: ignore[method-assign]
            result = await provider.ask_with_tools(
                prompt="Check the stage",
                events=[],
                tools=[
                    {
                        "name": "runtime_status",
                        "description": "Read runtime status",
                        "inputSchema": {"type": "object", "properties": {}},
                    }
                ],
                call_tool=call_tool,
                on_reasoning=on_reasoning,
            )
            return result, requests, thinking

        result, requests, thinking = asyncio.run(exercise())

        self.assertEqual(result["text"], "Stage status is safe.")
        self.assertEqual(
            result["reasoning"],
            ["Inspect the stage before moving it.", "The status is safe; report completion."],
        )
        self.assertEqual(
            thinking,
            [
                ("Inspect the stage before moving it.", 0),
                ("The status is safe; report completion.", 1),
            ],
        )
        assistant = next(
            message for message in requests[1]["messages"]
            if message.get("role") == "assistant" and message.get("tool_calls")
        )
        self.assertEqual(
            requests[0]["chat_template_kwargs"],
            {"enable_thinking": True, "preserve_thinking": True},
        )
        self.assertEqual(assistant["reasoning_content"], "Inspect the stage before moving it.")
        self.assertEqual(assistant["tool_calls"][0]["id"], "call_status")
        self.assertEqual(requests[1]["messages"][-2]["role"], "tool")
        self.assertTrue(requests[1]["messages"][-1]["content"].startswith("CURRENT_STATE"))

    def test_native_response_compaction_is_transport_specific(self) -> None:
        responses_config = AiConfig(context_engine="legacy",
            wire_api="responses",
            native_response_compaction_enabled=True,
            native_response_compaction_threshold=180_000,
        )
        responses_payload = {}
        apply_response_context_options(responses_payload, responses_config)
        self.assertEqual(
            responses_payload["context_management"],
            [{"type": "compaction", "compact_threshold": 180_000}],
        )
        self.assertEqual(context_compaction_strategy(responses_config), "dashboard+native_responses")

        claude_config = AiConfig(context_engine="legacy",
            wire_api="anthropic_messages",
            native_response_compaction_enabled=True,
        )
        claude_payload = {}
        apply_response_context_options(claude_payload, claude_config)
        self.assertNotIn("context_management", claude_payload)
        self.assertEqual(context_compaction_strategy(claude_config), "dashboard")

    def test_response_context_round_trips_reasoning_and_assistant_phase(self) -> None:
        input_list = [
            {
                "role": "user",
                "content": "Curated dashboard event log JSON for model context:\nold snapshot",
            },
            {
                "type": "reasoning",
                "id": "rs_old",
                "encrypted_content": "opaque-reasoning",
                "summary": [{"type": "summary_text", "text": "**Old plan**"}],
            },
            {"type": "function_call", "call_id": "call_1", "name": "status", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "call_1", "output": "{\"ok\": true}"},
        ]
        final_response = {
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "phase": "final_answer",
                    "content": [{"type": "output_text", "text": "Status confirmed."}],
                }
            ]
        }

        items = response_context_items(input_list, final_response)

        self.assertEqual([item["type"] for item in items], ["reasoning", "function_call", "function_call_output", "message"])
        self.assertEqual(items[0]["encrypted_content"], "opaque-reasoning")
        self.assertEqual(items[-1]["phase"], "final_answer")

    def test_current_turn_context_keeps_prior_user_request_without_event_log(self) -> None:
        items = response_context_items(
            [
                {
                    "role": "user",
                    "content": (
                        "Curated dashboard event log JSON for model context:\n"
                        "[large current state]\n\nUser request:\nRemember LANTERN-72 exactly."
                    ),
                }
            ],
            {"output": [{"type": "reasoning", "encrypted_content": "opaque"}]},
            retain_dashboard_user_requests=True,
        )

        self.assertEqual(items[0], {"role": "user", "content": "Remember LANTERN-72 exactly."})
        self.assertNotIn("large current state", items[0]["content"])
        self.assertEqual(items[1]["encrypted_content"], "opaque")

    def test_response_metrics_identify_heading_only_reasoning_summary(self) -> None:
        metrics = model_response_metrics(
            {
                "output": [
                    {
                        "type": "reasoning",
                        "summary": [
                            {"type": "summary_text", "text": "## Planning"},
                            {"type": "summary_text", "text": "**Execution**"},
                        ],
                    }
                ]
            },
            round_index=0,
            elapsed_seconds=0.1,
        )

        self.assertEqual(metrics["reasoning_summary_item_count"], 2)
        self.assertEqual(metrics["reasoning_summary_chars"], len("## Planning**Execution**"))
        self.assertTrue(metrics["reasoning_summary_heading_only"])

    def test_response_metrics_preserve_complete_usage_breakdown(self) -> None:
        usage = {
            "input_tokens": 15_000,
            "input_tokens_details": {
                "cached_tokens": 12_000,
                "cache_write_tokens": 3_000,
            },
            "output_tokens": 250,
            "output_tokens_details": {"reasoning_tokens": 100},
            "total_tokens": 15_250,
            "attribution": {"items": [{"type": "message", "cached_tokens": 12_000}]},
        }
        metrics = model_response_metrics(
            {"status": "completed", "output": [], "usage": usage},
            round_index=0,
            elapsed_seconds=0.1,
        )

        self.assertEqual(metrics["input_tokens"], 15_000)
        self.assertEqual(metrics["cached_input_tokens"], 12_000)
        self.assertEqual(metrics["cache_write_input_tokens"], 3_000)
        self.assertEqual(metrics["raw_usage"], usage)
        self.assertEqual(metrics["raw_usage"]["attribution"]["items"][0]["type"], "message")

        # The event metrics own a copy, so later provider-object mutation
        # cannot silently rewrite recorded telemetry.
        usage["input_tokens_details"]["cached_tokens"] = 0
        self.assertEqual(metrics["raw_usage"]["input_tokens_details"]["cached_tokens"], 12_000)

    def test_response_context_persistence_is_bound_to_profile_and_model(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "responses" / "codex.json"
            session = ResponseContextSession(
                profile_id="codex-5-6-terra",
                model="gpt-5.6-terra",
                items=[{"type": "reasoning", "encrypted_content": "opaque"}],
                path=path,
                revision=3,
                last_response_id="resp_previous",
            )

            self.assertIsNone(save_response_context_session(session))
            restored = load_response_context_session(path, "codex-5-6-terra", "gpt-5.6-terra")
            wrong_model = load_response_context_session(path, "codex-5-6-terra", "gpt-5.5")

        self.assertTrue(restored.loaded_from_disk)
        self.assertEqual(restored.revision, 3)
        self.assertEqual(restored.last_response_id, "resp_previous")
        self.assertEqual(restored.items[0]["encrypted_content"], "opaque")
        self.assertFalse(wrong_model.loaded_from_disk)
        self.assertEqual(wrong_model.items, [])

    def test_responses_followup_metrics_keep_full_context_capture_reference(self) -> None:
        async def exercise() -> list[dict]:
            provider = AiProvider(
                AiConfig(context_engine="legacy",
                    base_url="https://example.invalid/v1",
                    model="gpt-5.6-terra",
                    api_key="test-key",
                    wire_api="responses",
                )
            )
            responses = [
                {
                    "id": "resp_tool",
                    "output": [
                        {
                            "type": "function_call",
                            "call_id": "call_status",
                            "name": "runtime_status",
                            "arguments": "{}",
                        }
                    ],
                },
                {
                    "id": "resp_done",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "Done."}],
                        }
                    ],
                },
            ]
            metrics: list[dict] = []

            async def fake_post(_: dict, **__: object) -> dict:
                return responses.pop(0)

            async def call_tool(_: str, __: dict) -> dict:
                return {"ok": True}

            async def capture(_: dict, metadata: dict) -> dict:
                round_index = int(metadata["round"])
                return {
                    "artifact_path": f"artifacts/model_context/rounds/{round_index}.json",
                    "round": round_index,
                    "transport": metadata["transport"],
                }

            async def model_response(value: dict) -> None:
                metrics.append(value)

            provider._post_response = fake_post  # type: ignore[method-assign]
            await provider.ask_with_tools(
                prompt="Check status",
                events=[],
                tools=[
                    {
                        "name": "runtime_status",
                        "description": "Read status",
                        "inputSchema": {"type": "object", "properties": {}},
                    }
                ],
                call_tool=call_tool,
                on_context_capture=capture,
                on_model_response=model_response,
            )
            return metrics

        metrics = asyncio.run(exercise())

        self.assertEqual([item["round"] for item in metrics], [0, 1])
        self.assertEqual(metrics[0]["context_capture"]["round"], 0)
        self.assertEqual(metrics[1]["context_capture"]["round"], 1)
        self.assertTrue(metrics[1]["context_capture"]["artifact_path"].endswith("1.json"))

    def test_response_context_replays_opaque_items_on_the_next_dashboard_prompt(self) -> None:
        async def exercise() -> tuple[list[dict], str | None]:
            config = AiConfig(context_engine="legacy",
                base_url="https://example.invalid/v1",
                model="gpt-5.6-terra",
                api_key="test-key",
                reasoning_effort="xhigh",
                reasoning_summary="auto",
                reasoning_context="all_turns",
            )
            provider = AiProvider(config)
            requests: list[dict] = []
            responses = [
                {
                    "id": "resp_first_tool_call",
                    "output": [
                        {"type": "reasoning", "encrypted_content": "opaque-first", "summary": []},
                        {"type": "function_call", "call_id": "call_1", "name": "status", "arguments": "{}"},
                    ]
                },
                {
                    "id": "resp_first_complete",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "phase": "final_answer",
                            "content": [{"type": "output_text", "text": "First complete."}],
                        }
                    ]
                },
                {
                    "id": "resp_second_complete",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "phase": "final_answer",
                            "content": [{"type": "output_text", "text": "Second complete."}],
                        }
                    ]
                },
            ]

            async def fake_post(payload: dict, **_: object) -> dict:
                requests.append(deepcopy(payload))
                return responses.pop(0)

            async def call_tool(_: str, __: dict) -> dict:
                return {"ok": True}

            provider._post_response = fake_post  # type: ignore[method-assign]
            with tempfile.TemporaryDirectory() as temp_dir:
                path = Path(temp_dir) / "responses.json"
                common = {
                    "events": [{"type": "state", "value": "old"}],
                    "tools": [{"name": "status", "inputSchema": {"type": "object", "properties": {}}}],
                    "call_tool": call_tool,
                    "response_session_key": "run-1:codex-5-6-terra",
                    "response_session_path": path,
                    "response_session_profile_id": "codex-5-6-terra",
                    "response_context_max_chars": 300_000,
                }
                await provider.ask_with_tools(prompt="first", **common)
                await provider.ask_with_tools(prompt="second", **common)
                session = provider.response_context_session(
                    common["response_session_key"],
                    common["response_session_path"],
                    common["response_session_profile_id"],
                )
                return requests, session.last_response_id if session else None

        requests, last_response_id = asyncio.run(exercise())

        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[0]["reasoning"]["context"], "all_turns")
        self.assertEqual(requests[1]["input"][:2], requests[0]["input"][:2])
        self.assertTrue(requests[1]["input"][-1]["content"].startswith("CURRENT_STATE"))
        self.assertEqual(requests[0]["prompt_cache_key"], requests[1]["prompt_cache_key"])
        self.assertEqual(requests[1]["prompt_cache_key"], requests[2]["prompt_cache_key"])
        first_state = next(
            item for item in requests[0]["input"]
            if str(item.get("content", "")).startswith("CURRENT_STATE")
        )
        second_turn_state = next(
            item for item in requests[2]["input"]
            if str(item.get("content", "")).startswith("CURRENT_STATE")
        )
        self.assertIn('"conversation_turn": 1', first_state["content"])
        self.assertIn('"conversation_turn": 2', second_turn_state["content"])
        first_tool_result = next(
            item for item in requests[1]["input"]
            if item.get("type") == "function_call_output"
        )
        first_tool_payload = json.loads(first_tool_result["output"])
        self.assertEqual(first_tool_payload["_dashboard_temporal"]["conversation_turn"], 1)
        self.assertEqual(first_tool_payload["_dashboard_temporal"]["mcp_round"], 1)
        replayed = requests[2]["input"]
        self.assertEqual(
            [item.get("type") or item.get("role") for item in replayed],
            ["developer", "user", "reasoning", "function_call", "function_call_output", "message", "user", "user", "user"],
        )
        self.assertEqual(replayed[1], {"role": "user", "content": "first"})
        self.assertEqual(replayed[2]["encrypted_content"], "opaque-first")
        self.assertEqual(replayed[5]["phase"], "final_answer")
        self.assertIn("CURRENT_USER_REQUEST:\nsecond", replayed[-3]["content"])
        self.assertNotIn("CURRENT_USER_REQUEST:\nfirst", replayed[-2]["content"])
        self.assertTrue(replayed[-1]["content"].startswith("CURRENT_STATE"))
        self.assertEqual(last_response_id, "resp_second_complete")

    def test_anthropic_messages_payload_returns_all_expected_detail_keys(self) -> None:
        payload = {
            "model": "claude-opus-4-8",
            "messages": [
                {
                    "role": "user",
                    "content": "Curated dashboard event log JSON for model context:\n"
                    + json.dumps([{"type": "note", "text": "x" * 4000}])
                    + "\n\nUser request:\ncontinue",
                }
            ],
        }

        details = compact_payload_for_retry(payload, attempt=5, level=1, max_tool_output_chars=6000)

        self.assertIn("image_messages", details)
        self.assertEqual(details["image_messages"], 0)
        self.assertGreaterEqual(details["user_context_sections"], 0)

    def test_anthropic_tool_results_are_compacted_without_crashing(self) -> None:
        large_result = json.dumps({"ok": True, "payload": "x" * 12000})
        payload = {
            "model": "claude-opus-4-8",
            "messages": [
                {
                    "role": "assistant",
                    "content": [{"type": "tool_use", "id": "toolu_1", "name": "runtime_status", "input": {}}],
                },
                {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": large_result}],
                },
            ],
        }

        details = compact_payload_for_retry(payload, attempt=5, level=1, max_tool_output_chars=1500)

        compacted = payload["messages"][1]["content"][0]["content"]
        self.assertEqual(details["tool_outputs"], 1)
        self.assertIsInstance(compacted, str)
        self.assertLessEqual(len(compacted), 1500)

    def test_anthropic_history_keeps_latest_result_per_tool(self) -> None:
        messages = [
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "status_old", "name": "runtime_status", "input": {}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "status_old", "content": json.dumps({"ok": True, "old": "x" * 2000})}],
            },
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "plan_latest", "name": "plan_summary", "input": {}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "plan_latest", "content": json.dumps({"ok": True, "plan": "latest"})}],
            },
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "status_latest", "name": "runtime_status", "input": {}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "status_latest", "content": json.dumps({"ok": True, "status": "latest"})}],
            },
        ]

        compacted_count = compact_consumed_tool_history(messages)

        old_content = json.loads(messages[1]["content"][0]["content"])
        latest_plan = json.loads(messages[3]["content"][0]["content"])
        latest_status = json.loads(messages[5]["content"][0]["content"])
        self.assertEqual(compacted_count, 1)
        self.assertTrue(old_content["_compacted_prior_tool_output"])
        self.assertEqual(latest_plan["plan"], "latest")
        self.assertEqual(latest_status["status"], "latest")

    def test_tool_history_does_not_compact_error_outputs(self) -> None:
        messages = [
            {
                "type": "function_call",
                "call_id": "failed_response",
                "name": "runtime_status",
                "arguments": json.dumps({"verbose": True}),
            },
            {
                "type": "function_call_output",
                "call_id": "failed_response",
                "output": json.dumps({"ok": False, "error": "Connection refused", "details": "x" * 1200}),
            },
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "failed_anthropic", "name": "plan_summary", "input": {}}],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "failed_anthropic",
                        "content": json.dumps({"content": [{"text": json.dumps({"isError": True, "message": "bad request"})}]}),
                    }
                ],
            },
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "failed_chat",
                        "type": "function",
                        "function": {"name": "file_read", "arguments": json.dumps({"path": "missing"})},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "failed_chat",
                "content": "Error executing tool: missing file",
            },
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "latest_status", "name": "runtime_status", "input": {}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "latest_status", "content": json.dumps({"ok": True})}],
            },
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "latest_plan", "name": "plan_summary", "input": {}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "latest_plan", "content": json.dumps({"ok": True})}],
            },
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "latest_file", "name": "file_read", "input": {}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "latest_file", "content": json.dumps({"ok": True})}],
            },
        ]

        compacted_count = compact_consumed_tool_history(messages)

        self.assertEqual(compacted_count, 0)
        self.assertEqual(json.loads(messages[1]["output"])["error"], "Connection refused")
        anthropic_result = json.loads(messages[3]["content"][0]["content"])
        self.assertTrue(json.loads(anthropic_result["content"][0]["text"])["isError"])
        self.assertEqual(messages[5]["content"], "Error executing tool: missing file")


if __name__ == "__main__":
    unittest.main()
