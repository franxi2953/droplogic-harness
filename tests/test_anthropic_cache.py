from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from backend.ai_provider import AiProvider, anthropic_model_response_metrics
from backend.anthropic_cache import (AnthropicTranscript, complete_transcript, cached_messages_payload,
                                    remove_historical_state_copies, split_pinned_context)
from backend.config import AiConfig


def without_cache(value):
    if isinstance(value, dict):
        return {key: without_cache(item) for key, item in value.items() if key != "cache_control"}
    if isinstance(value, list):
        return [without_cache(item) for item in value]
    return value


def stable_transcript(payload):
    messages = without_cache(deepcopy(payload["messages"]))
    messages[-1]["content"].pop()  # the deliberately uncached current-state/guide suffix
    return messages


def cache_count(value):
    if isinstance(value, dict):
        return int("cache_control" in value) + sum(cache_count(item) for item in value.values())
    if isinstance(value, list):
        return sum(cache_count(item) for item in value)
    return 0


def tool_response(index, *, thinking_size=10, batch=1):
    return {
        "stop_reason": "tool_use",
        "content": [
            {"type": "thinking", "thinking": "t" * thinking_size, "signature": f"signed-{index}"},
            *[{"type": "tool_use", "id": f"call-{index}-{item}", "name": "status",
               "input": {"round": index}} for item in range(batch)],
        ],
        "usage": {"input_tokens": 20, "cache_read_input_tokens": 50,
                  "cache_creation_input_tokens": 30, "output_tokens": 10},
    }


class AnthropicCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_thirty_rounds_do_not_accumulate_large_states_or_repeated_guides(self):
        for mode in ("static_prefix", "explicit", "automatic"):
            with self.subTest(mode=mode):
                provider = self.provider(anthropic_cache_mode=mode, max_context_tokens=122_000)
                requests, compacted = [], []
                generation = 0
                async def post(payload, **_kwargs):
                    requests.append(deepcopy(payload))
                    if len(requests) <= 30:
                        return tool_response(len(requests))
                    return {"content": [{"type": "text", "text": "Waiting."}]}
                async def tool(*_args):
                    nonlocal generation
                    generation += 1
                    return {"ok": True, "generation": generation}
                async def compact(value): compacted.append(value)
                provider._post_anthropic_message = post
                await provider.ask_with_tools("Continue goal", [],
                    [{"name": "status", "description": "s" * 52_000}], tool,
                    response_session_key="run:p",
                    pinned_context=lambda: "Rules\n# Turn-Scoped Detailed Guide Expansions\nGUIDE_MARKER:"
                        + "g" * 21_000 + f"\n# Next-turn guide declaration\nAlert {generation}",
                    current_state_provider=lambda: {"generation": generation, "machine": "SNAPSHOT_MARKER:" + "x" * 26_000,
                        "PENDING_OBJECTIVE": {"objective": "Continue goal"},
                        "ACTIVE_EVENT_WAITS": {"waits": ["pending-1"]}},
                    on_context_compacted=compact)
                self.assertFalse(compacted, "Repeated snapshots caused premature compaction")
                for i, payload in enumerate(requests):
                    encoded = json.dumps(payload)
                    self.assertEqual(encoded.count("SNAPSHOT_MARKER:"), 1)
                    self.assertEqual(encoded.count("GUIDE_MARKER:"), 1)
                    self.assertEqual(payload["system"][0], requests[0]["system"][0])
                    self.assertIn(f'"generation": {i}', payload["messages"][-1]["content"][-1]["text"])
                    self.assertIn("pending-1", encoded)
                    self.assertLessEqual(cache_count(payload), 4)
                    self.assertLess(len(encoded), 244_000)
                growth = len(json.dumps(requests[-1])) - len(json.dumps(requests[0]))
                self.assertLess(growth, 30_000, "Only real tool/assistant exchanges should grow the request")
                persisted = json.dumps(provider._anthropic_transcripts["run:p"].messages)
                self.assertNotIn("SNAPSHOT_MARKER:", persisted)
                self.assertNotIn("GUIDE_MARKER:", persisted)

    def test_v1_migration_removes_only_dashboard_state_not_signed_thinking_or_results(self):
        transcript = [{"role": "user", "content": [
            {"type": "text", "text": "CURRENT_USER_REQUEST: goal"},
            {"type": "text", "text": "CURRENT_STATE (authoritative, replaceable):\nold + guides"}]},
            {"role": "assistant", "content": tool_response(1)["content"]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call-1-0",
                "content": "CURRENT_STATE inside actual evidence must stay"}]}]
        old = deepcopy(transcript)
        self.assertEqual(remove_historical_state_copies(transcript), 1)
        self.assertEqual(transcript[1:], old[1:])
        self.assertTrue(complete_transcript(transcript))
        self.assertEqual(remove_historical_state_copies(transcript), 0)

    async def test_goal_completion_keeps_pairs_without_executing_trailing_calls(self):
        provider = self.provider()
        executed = []
        async def post(*_args, **_kwargs):
            return {"content": [{"type": "tool_use", "id": "complete", "name": "dashboard_complete_goal", "input": {}},
                                {"type": "tool_use", "id": "extra", "name": "reset_system", "input": {}}]}
        async def tool(name, _args):
            executed.append(name)
            return {"ok": True, "status": "complete"}
        provider._post_anthropic_message = post
        await provider.ask_with_tools("finish", [], [], tool, response_session_key="run:p")
        self.assertEqual(executed, ["dashboard_complete_goal"])
        messages = provider._anthropic_transcripts["run:p"].messages
        self.assertTrue(complete_transcript(messages))
        self.assertEqual(messages[-1]["content"][-1]["tool_use_id"], "extra")
        self.assertIn("Not executed", messages[-1]["content"][-1]["content"])

    async def test_wakeup_preserves_exact_wire_prefix_and_final_message_across_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            requests = []
            async def post(payload, **_kwargs):
                requests.append(deepcopy(payload))
                if len(requests) == 1:
                    return tool_response(1)
                return {"content": [{"type": "text", "text": "Waiting for the event. NEXT_GUIDES: []"}]}
            async def tool(*_args):
                return {"ok": True, "subscription_id": "wake-1"}
            options = {"response_session_key": "run-one:opus", "response_session_path": path,
                       "response_session_profile_id": "opus"}
            first = self.provider(anthropic_cache_mode="explicit")
            first._post_anthropic_message = post
            await first.ask_with_tools("Start protocol", [], [], tool,
                                       current_state_provider=lambda: {"generation": 1}, **options)
            stored = json.loads(path.with_suffix(".anthropic.json").read_text())
            self.assertTrue(stored["complete"])
            self.assertEqual(stored["turn_index"], 1)
            self.assertEqual(stored["messages"][:-1], stable_transcript(requests[-1]))
            stored_tool_block = next(
                block
                for message in stored["messages"]
                for block in message["content"]
                if block.get("type") == "tool_result"
            )
            stored_tool_result = json.loads(stored_tool_block["content"])
            self.assertEqual(stored_tool_result["_dashboard_temporal"]["conversation_turn"], 1)
            self.assertEqual(stored_tool_result["_dashboard_temporal"]["mcp_round"], 1)
            second = self.provider(anthropic_cache_mode="explicit")  # restart/new provider instance
            second._post_anthropic_message = post
            result = await second.ask_with_tools("Wake: execution_finished for operation-1", [], [], tool,
                                                 current_state_provider=lambda: {"generation": 2}, **options)
            wake = requests[-1]
            prior = stored["messages"]
            self.assertEqual(without_cache(wake["messages"][:len(prior)]), prior)
            self.assertIn("Waiting for the event", str(wake["messages"]))
            self.assertEqual(wake["messages"][1]["content"][0]["signature"], "signed-1")
            self.assertIn('"generation": 2', wake["messages"][-1]["content"][-1]["text"])
            self.assertIn('"conversation_turn": 2', wake["messages"][-1]["content"][-1]["text"])
            self.assertIn("execution_finished", wake["messages"][-1]["content"][0]["text"])
            self.assertTrue(result["anthropic_context"]["reused"])
            self.assertTrue(result["anthropic_context"]["loaded_from_disk"])
            self.assertEqual(result["anthropic_context"]["conversation_turn"], 2)
            self.assertEqual(wake["system"][0]["cache_control"]["ttl"], "1h")
            self.assertNotIn("CURRENT_STATE (", json.dumps(stored["messages"]))
            self.assertLessEqual(cache_count(wake), 4)
            boundary = len(prior) - 2
            self.assertEqual(result["anthropic_context"]["restored_cache_boundary"], boundary)
            self.assertEqual(wake["messages"][boundary]["content"][-1]["cache_control"],
                             {"type": "ephemeral", "ttl": "1h"})

    async def test_repeated_in_memory_wakes_keep_previous_boundary_and_four_slots(self):
        for mode in ("static_prefix", "explicit", "automatic"):
            with self.subTest(mode=mode):
                provider = self.provider(anthropic_cache_mode=mode)
                requests, metrics = [], []
                async def post(payload, **kwargs):
                    requests.append(deepcopy(payload))
                    return {"content": [{"type": "text", "text": "Waiting for the armed event."}]}
                async def record(value): metrics.append(value)
                async def tool(*args): self.fail("No tools expected")
                provider._post_anthropic_message = post
                for index in range(8):
                    await provider.ask_with_tools(f"Wake {index}", [], [{"name": "status"}], tool,
                        response_session_key="same-run", on_model_response=record,
                        current_state_provider=lambda: {"generation": index})
                    payload = requests[-1]
                    self.assertIn(
                        f'"conversation_turn": {index + 1}',
                        payload["messages"][-1]["content"][-1]["text"],
                    )
                    self.assertLessEqual(cache_count(payload), 4)
                    self.assertNotIn("cache_control", payload["messages"][-1]["content"][-1])
                    if mode == "static_prefix":
                        self.assertEqual(cache_count(payload), 2)
                        self.assertEqual(cache_count(payload['messages']), 0)
                        self.assertIsNone(metrics[-1]['cache_prefix']['previous_boundary_message_index'])
                    if index and mode == "explicit":
                        previous = len(requests[-2]["messages"]) - 1
                        self.assertEqual(metrics[-1]["cache_prefix"]["previous_boundary_message_index"], previous)
                        self.assertEqual(payload["messages"][previous]["content"][-1]["cache_control"]["ttl"], "1h")
                        self.assertEqual(cache_count(payload), 4)
                        self.assertEqual(stable_transcript(requests[-2]),
                                         without_cache(payload["messages"][:previous + 1]))

    async def test_session_isolated_by_run_profile_model_and_endpoint(self):
        for changed in ("run", "profile", "model", "endpoint", "mode"):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "same-file.json"
                requests = []
                async def post(payload, **_kwargs):
                    requests.append(deepcopy(payload))
                    return {"content": [{"type": "text", "text": "OLD_RUN_SECRET"}]}
                async def tool(*_args):
                    self.fail("Unexpected tool call")
                first = self.provider()
                first._post_anthropic_message = post
                await first.ask_with_tools("old", [], [], tool, response_session_key="run:profile",
                                            response_session_path=path, response_session_profile_id="profile")
                second = self.provider()
                second._post_anthropic_message = post
                if changed == "model": second.config.model = "different"
                if changed == "endpoint": second.config.base_url = "https://other.invalid/v1"
                if changed == "mode": second.config.anthropic_cache_mode = "automatic"
                result = await second.ask_with_tools("new", [], [], tool,
                    response_session_key="new:profile" if changed == "run" else "run:profile",
                    response_session_profile_id="other" if changed == "profile" else "profile",
                    response_session_path=path)
                self.assertNotIn("OLD_RUN_SECRET", str(requests[-1]))
                self.assertFalse(result["anthropic_context"]["reused"])

    async def test_interrupted_tool_exchange_is_not_restored_or_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            provider = self.provider()
            async def post(*_args, **_kwargs): return tool_response(1)
            async def interrupted(*_args): raise RuntimeError("hardware response lost")
            provider._post_anthropic_message = post
            options = {"response_session_key": "run:p", "response_session_path": path}
            with self.assertRaisesRegex(RuntimeError, "hardware response lost"):
                await provider.ask_with_tools("start", [], [], interrupted, **options)
            self.assertFalse(json.loads(path.with_suffix(".anthropic.json").read_text())["complete"])
            recovered = self.provider()
            async def final(payload, **_kwargs):
                self.assertNotIn("call-1-0", str(payload))
                return {"content": [{"type": "text", "text": "Inspect current state"}]}
            recovered._post_anthropic_message = final
            result = await recovered.ask_with_tools("inspect", [], [], interrupted, **options)
            self.assertFalse(result["anthropic_context"]["reused"])
            self.assertEqual(result["anthropic_context"]["reset_reason"], "incomplete_tool_exchange")

    async def test_persistent_continuations_still_obey_compaction_budget(self):
        provider = self.provider(max_context_tokens=12_000)
        captures, compacted = [], []
        async def post(payload, **_kwargs):
            captures.append(deepcopy(payload))
            return {"content": [{"type": "text", "text": "x" * 10_000}]}
        async def tool(*_args): self.fail("Unexpected tool")
        async def compact(value): compacted.append(value)
        provider._post_anthropic_message = post
        for index in range(5):
            await provider.ask_with_tools(f"Continue {index}", [], [], tool,
                response_session_key="run:profile", on_context_compacted=compact,
                current_state_provider=lambda: {"generation": index})
        self.assertTrue(compacted)
        for index, request in enumerate(captures):
            self.assertLessEqual(len(json.dumps(request)), 24_000)
            self.assertIn(f'"generation": {index}', request["messages"][-1]["content"][-1]["text"])
            self.assertTrue(complete_transcript(request["messages"]))

    async def test_compacted_context_survives_provider_restart_between_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.json"
            captures, compacted = [], []

            async def post(payload, **_kwargs):
                captures.append(deepcopy(payload))
                return {
                    "content": [{
                        "type": "text",
                        "text": "Waiting for the armed event. " + ("context " * 10_000),
                    }]
                }

            async def tool(*_args):
                self.fail("No hardware tool should be replayed")

            async def on_compacted(details):
                compacted.append(details)

            options = {
                "response_session_key": "persistent-run:profile",
                "response_session_path": path,
                "response_session_profile_id": "profile",
                "current_state_provider": lambda: {
                    "PENDING_OBJECTIVE": {"status": "active", "objective": "Continue protocol"},
                    "ACTIVE_EVENT_WAITS": {"count": 1, "waits": ["execution_finished"]},
                },
                "on_context_compacted": on_compacted,
            }
            first = self.provider(max_context_tokens=12_000)
            first._post_anthropic_message = post
            for index in range(5):
                await first.ask_with_tools(f"Run segment {index}", [], [], tool, **options)

            second = self.provider(max_context_tokens=12_000)
            second._post_anthropic_message = post
            result = await second.ask_with_tools("Resume next run", [], [], tool, **options)

            self.assertTrue(compacted)
            self.assertTrue(result["anthropic_context"]["loaded_from_disk"])
            self.assertTrue(result["anthropic_context"]["reused"])
            self.assertLessEqual(len(json.dumps(captures[-1])), 24_000)
            self.assertTrue(complete_transcript(captures[-1]["messages"]))

    def test_corrupt_or_unpaired_session_rebuilds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.json"
            path.write_text("{incomplete", encoding="utf-8")
            session = AnthropicTranscript({"run": "1"}, path)
            self.assertFalse(session.messages)
            self.assertEqual(session.reset_reason, "unreadable_session")
            for bad in ([{"role": "assistant", "content": []}],
                        [{"role": "user", "content": []},
                         {"role": "assistant", "content": [{"type": "tool_use", "id": "a"}]}]):
                self.assertFalse(complete_transcript(bad))

    def provider(self, **kwargs):
        return AiProvider(AiConfig(context_engine="legacy", model="claude-test", wire_api="anthropic_messages",
                                   api_key="test", base_url="https://example.invalid/v1", **kwargs))

    async def exercise(self, *, rounds=4, thinking_size=10, batch=1, budget=122_000, retry=False,
                       low_cache=False, mode="automatic"):
        provider = self.provider(max_context_tokens=budget, anthropic_cache_mode=mode)
        requests, metrics, compacted, captures = [], [], [], []
        state = {"generation": 0, "CURRENT_STATE_ESSENTIAL": {"loaded": True},
                 "PENDING_OBJECTIVE": {"objective": "Finish the existing protocol"}}

        async def post(payload, **kwargs):
            if retry and len(requests) == 2:
                await kwargs["on_retry_compact"](5)
            requests.append(deepcopy(payload))
            if len(requests) <= rounds:
                result = tool_response(len(requests), thinking_size=thinking_size, batch=batch)
                if low_cache:
                    result["usage"].update({"cache_read_input_tokens": 20, "cache_creation_input_tokens": 4960})
                return result
            return {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Done."}]}

        async def tool(_name, arguments):
            state["generation"] += 1
            return {"ok": True, "required_next_tool": "status", "details": "x" * 8000,
                    "generation": state["generation"], "round": arguments["round"]}

        async def record_metric(value):
            metrics.append(deepcopy(value))

        async def record_compaction(value):
            compacted.append(deepcopy(value))

        async def capture(payload, metadata):
            captures.append((deepcopy(payload), metadata))
            return {"index": len(captures)}

        provider._post_anthropic_message = post
        result = await provider.ask_with_tools(
            "Finish the existing protocol", [], [{"name": "status"}], tool,
            pinned_context=lambda: ("Always use safe voltage.\n\n# Turn-Scoped Detailed Guide Expansions\n"
                                    f"Guide revision {0 if low_cache else state['generation']}\n\n# Next-turn guide declaration\n"
                                    f"Alert {state['generation']}"),
            current_state_provider=lambda: deepcopy(state), on_model_response=record_metric,
            on_context_compacted=record_compaction, on_context_capture=capture,
        )
        self.assertEqual(result["text"], "Done.")
        return requests, metrics, compacted, captures

    async def test_prefix_survives_guide_and_state_changes_and_old_outputs_are_immutable(self):
        requests, metrics, compacted, _ = await self.exercise()
        self.assertFalse(compacted)
        for index, request in enumerate(requests):
            self.assertEqual(request["system"][0], requests[0]["system"][0])
            self.assertEqual(request["tools"], requests[0]["tools"])
            self.assertLessEqual(cache_count(request), 4)
            suffix = request["messages"][-1]["content"][-1]
            self.assertNotIn("cache_control", suffix)
            self.assertIn(f'"generation": {index}', suffix["text"])
            self.assertIn("Guide revision", request["system"][1]["text"])
            self.assertEqual(request["system"][0], requests[0]["system"][0])
            self.assertIn(f"Guide revision {index}", request["system"][1]["text"])
            self.assertIn(f"Alert {index}", request["system"][1]["text"])
            current = stable_transcript(request)
            if index:
                previous = stable_transcript(requests[index - 1])
                self.assertEqual(current[:len(previous)], previous)
        self.assertEqual(requests[-1]["messages"][1]["content"][0], tool_response(1)["content"][0])
        self.assertEqual(metrics[0]["total_input_tokens"], 100)
        self.assertEqual(metrics[0]["cache_read_fraction"], 0.5)
        self.assertEqual(metrics[0]["raw_usage"], tool_response(1)["usage"])

    async def test_large_tool_batch_keeps_previous_breakpoint_within_four_slots(self):
        requests, _, _, _ = await self.exercise(rounds=1, batch=25)
        self.assertEqual(cache_count(requests[1]), 4)
        self.assertIn("cache_control", requests[1])
        self.assertEqual(len(requests[1]["messages"][-1]["content"]), 26)

    async def test_compaction_preserves_static_prefix_current_state_and_complete_tool_pairs(self):
        requests, metrics, compacted, _ = await self.exercise(rounds=8, thinking_size=14_000, budget=15_000)
        self.assertTrue(compacted)
        for request in requests:
            self.assertLessEqual(len(json.dumps(request)), 90_000)
            self.assertEqual(request["system"][0], requests[0]["system"][0])
            self.assertEqual(request["tools"], requests[0]["tools"])
            self.assertIn(
                "Finish the existing protocol",
                json.dumps(request["messages"][0]["content"]),
            )
            self.assertIn("CURRENT_STATE_ESSENTIAL", request["messages"][-1]["content"][-1]["text"])
            transcript = stable_transcript(request)
            for index in range(1, len(transcript), 2):
                assistant, user = transcript[index:index + 2]
                calls = [block["id"] for block in assistant["content"] if block["type"] == "tool_use"]
                results = [block["tool_use_id"] for block in user["content"] if block["type"] == "tool_result"]
                self.assertEqual(calls, results)
                self.assertTrue(assistant["content"][0]["signature"].startswith("signed-"))
            if len(transcript) > 1:
                self.assertEqual(len(transcript[-2]["content"][0]["thinking"]), 14_000)
        self.assertGreater(metrics[-1]["cache_epoch"], 0)

    async def test_retry_compaction_uses_the_same_safe_boundaries(self):
        requests, metrics, compacted, captures = await self.exercise(retry=True)
        self.assertTrue(any(event["reason"] == "provider_retry" for event in compacted))
        for request in requests:
            self.assertLessEqual(cache_count(request), 4)
            self.assertIn("CURRENT_STATE", request["messages"][-1]["content"][-1]["text"])
        capture_index = metrics[2]["context_capture"]["index"] - 1
        self.assertEqual(captures[capture_index][0], requests[2])

    async def test_low_reuse_warns_without_destroying_cached_history(self):
        _, metrics, compacted, _ = await self.exercise(rounds=7, thinking_size=15_000, low_cache=True)
        self.assertFalse(metrics[0]["cache_cost_guard_active"])
        self.assertFalse(metrics[3]["cache_cost_guard_active"])
        self.assertTrue(metrics[3]["cache_low_reuse_warning"])
        self.assertIn("cache_warning", metrics[3])
        self.assertFalse(any(event["reason"] == "low_cache_reuse" for event in compacted))
        self.assertEqual(metrics[3]["cache_creation_input_tokens"], 4960)

    async def test_explicit_mode_keeps_volatile_state_outside_transcript(self):
        requests, _, _, _ = await self.exercise(mode="explicit")
        for index, request in enumerate(requests):
            self.assertNotIn("cache_control", request)
            current = stable_transcript(request)
            self.assertNotIn("CURRENT_STATE (", json.dumps(current))
            if index:
                previous = stable_transcript(requests[index - 1])
                self.assertEqual(current[:len(previous)], previous)

    async def test_fixed_context_over_budget_fails_before_network(self):
        provider = self.provider(max_context_tokens=100)
        async def no_network(*_args, **_kwargs):
            self.fail("An oversized request reached the provider")
        provider._post_anthropic_message = no_network
        with self.assertRaisesRegex(RuntimeError, "Claude context budget"):
            await provider.ask_with_tools("Keep safe", [], [], no_network)

    async def test_disabling_cache_restores_legacy_payload(self):
        provider = self.provider(anthropic_prompt_cache_enabled=False)
        requests = []
        async def post(payload, **_kwargs):
            requests.append(deepcopy(payload))
            return {"content": [{"type": "text", "text": "Done."}]}
        async def no_tools(*_args):
            self.fail("No tool calls were expected")
        provider._post_anthropic_message = post
        await provider.ask_with_tools("Report status", [], [], no_tools)
        self.assertEqual(cache_count(requests[0]), 0)
        self.assertIsInstance(requests[0]["system"], list)
        self.assertTrue(requests[0]["messages"][-1]["content"].startswith("CURRENT_STATE"))

    async def test_summary_usage_and_payload_are_recorded_for_every_transport(self):
        for transport in ("anthropic_messages", "responses", "chat_completions"):
            with self.subTest(transport=transport):
                provider = self.provider()
                provider.config.wire_api = transport
                usage = {"input_tokens": 200, "output_tokens": 12, "custom_detail": {"billed": True}}
                captured, metrics = [], []
                memory = "\n\n".join(
                    f"## {heading}\nMemory" for heading in (
                        "Objective and success criteria", "Confirmed progress and decisions",
                        "Blockers and unresolved questions", "Next actions",
                        "Artifacts and locations", "User preferences and constraints",
                    )
                )
                async def post(_payload, **_kwargs):
                    return {"usage": usage, "content": [{"type": "text", "text": memory}],
                            "output": [{"type": "message", "content": [{"type": "output_text", "text": memory}]}],
                            "choices": [{"message": {"content": memory}}]}
                async def capture(payload, metadata):
                    captured.append(metadata)
                    return {"path": "summary.json"}
                async def record(value):
                    metrics.append(value)
                provider._post_anthropic_message = post
                provider._post_response = post
                provider._post_chat_completion = post
                summary = await provider.summarize_context_memory(
                    [], on_model_response=record, on_context_capture=capture,
                )
                self.assertEqual(summary, memory)
                self.assertEqual(len(metrics), 1)
                self.assertEqual(metrics[0]["raw_usage"], usage)
                self.assertEqual(metrics[0]["usage_purpose"], "context_summary")
                self.assertEqual(metrics[0]["context_capture"]["path"], "summary.json")
                self.assertEqual(captured[0]["purpose"], "context_summary")

    def test_ttl_details_are_not_double_counted_and_missing_usage_is_unknown(self):
        usage = {"input_tokens": 10, "cache_read_input_tokens": 200, "cache_creation_input_tokens": 70,
                 "cache_creation": {"ephemeral_5m_input_tokens": 20, "ephemeral_1h_input_tokens": 50},
                 "output_tokens": 30}
        metrics = anthropic_model_response_metrics({"usage": usage}, 0, 1.0)
        self.assertEqual(metrics["total_input_tokens"], 280)
        self.assertEqual(metrics["total_tokens"], 310)
        self.assertEqual(metrics["cache_creation_1h_input_tokens"], 50)
        missing = anthropic_model_response_metrics({}, 0, 0)
        self.assertIsNone(missing["cache_read_fraction"])
        self.assertFalse(missing["cache_usage_complete"])

    def test_pinned_split_and_cache_ttl(self):
        self.assertEqual(split_pinned_context("Stable\n# Next-turn guide declaration\nAlert"),
                         ("Stable", "# Next-turn guide declaration\nAlert"))
        transcript = [{"role": "user", "content": "Request"}]
        payload = cached_messages_payload(model="test", system="Rules", tools=[], transcript=transcript,
                                          volatile_text="State", ttl="1h")
        self.assertEqual(payload["system"][0]["cache_control"]["ttl"], "1h")
        self.assertEqual(transcript[0]["content"], "Request")
        explicit = cached_messages_payload(model="test", system="Rules", tools=[{"name": "tool"}],
                                           transcript=[*transcript, {"role": "assistant", "content": []},
                                                       {"role": "user", "content": "Next"}],
                                           volatile_text="State", automatic=False, previous_boundary=0)
        self.assertEqual(cache_count(explicit), 4)
        self.assertNotIn("cache_control", explicit)
        self.assertIn("cache_control", explicit["messages"][0]["content"][-1])
        with self.assertRaises(ValueError):
            cached_messages_payload(model="test", system="Rules", tools=[], transcript=transcript,
                                     volatile_text="State", ttl="1d")

    def test_static_prefix_changes_only_cache_markers(self):
        transcript = [
            {'role': 'user', 'content': [{'type': 'text', 'text': 'Goal'}]},
            {'role': 'assistant', 'content': tool_response(1)['content']},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'call-1-0',
                                       'content': 'ok', 'cache_control': {'type': 'ephemeral', 'ttl': '5m'}}]},
        ]
        tools = [{'name': 'status', 'input_schema': {'properties': {'cache_control': {'type': 'string'}}}}]
        original = deepcopy(transcript)
        args = dict(model='test', system='Rules', tools=tools, transcript=transcript,
                    volatile_text='State', guide_text='Guides', ttl='1h', previous_boundary=0)
        old = cached_messages_payload(**args)
        new = cached_messages_payload(**args, static_prefix=True)
        self.assertEqual(without_cache(old), without_cache(new))
        self.assertEqual(new['messages'][1], original[1])
        self.assertEqual(cache_count(new['messages']), 0)
        self.assertNotIn('cache_control', new)
        self.assertIn('cache_control', new['tools'][0]['input_schema']['properties'])
        self.assertEqual(transcript, original)
        self.assertEqual(new['system'][0]['cache_control'], {'type': 'ephemeral', 'ttl': '1h'})
        self.assertEqual(new['tools'][-1]['cache_control'], new['system'][0]['cache_control'])

    async def test_default_static_prefix_preserves_thinking_options_and_response(self):
        provider = self.provider(reasoning_effort='high')
        self.assertEqual(provider.config.anthropic_cache_mode, 'static_prefix')
        requests, reasoning = [], []
        async def post(payload, **kwargs):
            requests.append(deepcopy(payload))
            return tool_response(1) if len(requests) == 1 else {'content': [{'type': 'text', 'text': 'Finished'}]}
        async def tool(*args): return {'ok': True}
        async def thinking(text, index): reasoning.append(text)
        provider._post_anthropic_message = post
        await provider.ask_with_tools('Continue', [], [{'name': 'status'}], tool,
                                      on_reasoning=thinking, response_session_key='static-run')
        self.assertTrue(reasoning)
        self.assertEqual(requests[1]['messages'][1]['content'][0]['signature'], 'signed-1')
        for payload in requests:
            self.assertIn('thinking', payload)
            self.assertEqual(cache_count(payload), 2)
            self.assertEqual(cache_count(payload['messages']), 0)


if __name__ == "__main__":
    unittest.main()
