"""Exercise the full context pipeline with a long run and a captured failed round.

Set DROPLOGIC_CONTEXT_REPLAY_DIR to a private directory containing events.jsonl,
context_checkpoint.json and failed-round.json from one Dashboard run. The default
synthetic case still covers the same long-run boundaries in CI.
"""

import asyncio
import json
import os
import sys
import types
from copy import deepcopy
from pathlib import Path

sys.modules.setdefault("httpx", types.SimpleNamespace(Response=object))

from backend.ai_provider import (
    AiProvider,
    compact_chat_transcript,
    compact_context_string_for_retry,
    compact_payload_for_retry,
    retry_payload_compactor,
    enforce_model_payload_budget,
    historical_context_message,
    request_context_message,
    current_state_message,
)
from backend.config import AiConfig
from backend.context_builder import build_historical_timeline, build_model_context
from backend.context_memory import (
    CONTEXT_MEMORY_SECTIONS, ContextMemoryMixin, checkpoint_evidence_events,
    checkpoint_summary_chunks, parse_context_memory_summary,
)


def _summary() -> str:
    return "\n\n".join(
        f"## {section}\n{section}: " + "retained verified fact. " * 30
        for section in CONTEXT_MEMORY_SECTIONS
    )


def _source():
    private = os.environ.get("DROPLOGIC_CONTEXT_REPLAY_DIR")
    if private:
        root = Path(private)
        events = [json.loads(line) for line in (root / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        checkpoint = json.loads((root / "context_checkpoint.json").read_text(encoding="utf-8"))
        failed_round = json.loads((root / "failed-round.json").read_text(encoding="utf-8"))
        assert len(events) >= 3_000
        assert parse_context_memory_summary(checkpoint["summary"]) is not None
        return events, checkpoint, failed_round
    events = [
        {"type": "mcp_tool_result", "t": index, "ts": f"2026-10-03T00:{index // 60:02d}:{index % 60:02d}Z",
         "tool": "plan_summary", "ok": True,
         "result": {"frame_count": index, "details": "old observation " * 80}}
        for index in range(3_287)
    ]
    checkpoint = {"run_id": "test-run", "covered_event_count": 3_200, "summary": _summary()}
    return events, checkpoint, None


def _checkpoint_event(checkpoint):
    return {"type": "run_context_checkpoint", "covered_event_count": checkpoint["covered_event_count"],
            "text": checkpoint["summary"], "safety_note": "Refresh physical state before acting."}


def _wire_checkpoint(payload):
    items = payload.get("input", payload.get("messages", []))
    historical = [item["content"] for item in items
                  if isinstance(item.get("content"), str) and item["content"].startswith("HISTORICAL_TIMELINE (past")]
    assert historical
    timeline = json.loads(historical[-1].split("\n", 1)[1])
    memory = [item for item in timeline["events"] if item.get("type") == "run_context_checkpoint"]
    assert len(memory) == 1
    assert isinstance(memory[0]["text"], str)
    assert parse_context_memory_summary(memory[0]["text"]) is not None
    return memory[0]["text"], timeline


def test_long_run_checkpoint_survives_every_compaction_boundary() -> None:
    events, checkpoint, failed_round = _source()
    assert parse_context_memory_summary(checkpoint["summary"]) is not None
    fresh_tail = events[checkpoint["covered_event_count"]:]
    future_tail = [
        {"type": "agent_steer", "t": len(events) + index, "ts": f"2026-10-04T00:00:{index % 60:02d}Z",
         "text": f"future observation {index}: " + "recent evidence " * 60}
        for index in range(120)
    ]
    model = build_model_context(
        [_checkpoint_event(checkpoint), *fresh_tail, *future_tail],
        target_chars=40_000, max_chars=300_000, recent_event_target=80,
        large_event_chars=6_000,
    )
    retained = [event for event in model.events if event.get("type") == "run_context_checkpoint"]
    assert len(retained) == 1
    assert retained[0]["text"] == checkpoint["summary"]
    assert model.details["omitted_event_count"] > 0
    assert not any(event.get("type") == "mcp_tool_result" and event.get("t") == events[0].get("t")
                   for event in model.events)
    assert any(event.get("type") == "agent_steer" and event.get("t") == future_tail[-1]["t"]
               for event in model.events)

    evidence = checkpoint_evidence_events(events[:checkpoint["covered_event_count"]])
    chunks = checkpoint_summary_chunks(evidence, "")
    if failed_round is not None:
        assert len(chunks) > 1
    assert [event for chunk in chunks for event in chunk] == evidence

    payload = {
        "model": "test", "instructions": "Pinned operating rules remain stable.",
        "tools": [{"name": "status", "description": "schema " * 2_000}],
        "input": [
            historical_context_message(build_historical_timeline(model.events)),
            request_context_message("Finish the current protocol"),
            current_state_message({"PENDING_OBJECTIVE": {"status": "active", "objective": "Finish the current protocol"},
                                   "CURRENT_STATE_ESSENTIAL": {"machine": "fresh observation"}}),
        ],
    }
    text, _ = _wire_checkpoint(payload)
    assert text == checkpoint["summary"]

    retry_payload = deepcopy(payload)
    retry_historical = next(item for item in retry_payload["input"] if item.get("content", "").startswith("HISTORICAL_TIMELINE (past"))
    retry_text, changed = compact_context_string_for_retry(retry_historical["content"], target_chars=16_000)
    assert changed
    retry_historical["content"] = retry_text
    assert _wire_checkpoint(retry_payload)[0] == checkpoint["summary"]
    compact_payload_for_retry(retry_payload, attempt=5, level=1, max_tool_output_chars=4_000)
    assert _wire_checkpoint(retry_payload)[0] == checkpoint["summary"]

    config = AiConfig(max_context_tokens=15_000)
    details = enforce_model_payload_budget(payload, config, chars_per_token=2, transport="responses")
    assert details is not None
    assert _wire_checkpoint(payload)[0] == checkpoint["summary"]
    assert "fresh observation" in json.dumps(payload)
    assert "Finish the current protocol" in json.dumps(payload)

    compact_chat_transcript(payload["input"], max_chars=13_000)
    assert _wire_checkpoint(payload)[0] == checkpoint["summary"]

    if failed_round is not None:
        historical = next(item["content"] for item in failed_round["input"]
                          if isinstance(item.get("content"), str) and item["content"].startswith("HISTORICAL_TIMELINE (past"))
        timeline = json.loads(historical.split("\n", 1)[1])
        captured = next(item for item in timeline["events"] if item.get("type") == "run_context_checkpoint")
        assert captured["text"]["type"] == "string_summary"
        assert captured["text"]["chars"] == len(checkpoint["summary"])


def test_replay_invalid_checkpoint_is_not_used_as_memory() -> None:
    events, checkpoint, _ = _source()
    class Recorder:
        run_id = checkpoint.get("run_id", "test-run")
        def read_context_checkpoint(self):
            return {**checkpoint, "summary": "(the summary text)\nNEXT_GUIDES: []"}
    memory = object.__new__(ContextMemoryMixin)
    memory.recorder = Recorder()
    assert memory.valid_context_checkpoint(events) is None
    assert memory.events_for_model_from_checkpoint(events, None)[0] == events


def test_retry_capture_follows_the_payload_sent_after_compaction() -> None:
    payload = {"input": [{"role": "user", "content": "HISTORICAL_TIMELINE (past events only, compactable):\n"
                          + json.dumps(build_historical_timeline([
                              {"type": "agent_steer", "text": "old evidence " * 1_000},
                              _checkpoint_event({"covered_event_count": 1, "summary": _summary()}),
                          ]))}]}
    captures = []
    async def capture(request, metadata):
        captures.append(deepcopy(request))
        return {"artifact_path": f"round-{len(captures)}.json"}
    original = {"artifact_path": "original.json"}
    compact = retry_payload_compactor(payload, on_context_capture=capture,
                                      context_capture=original, round_index=7)
    asyncio.run(compact(5))
    assert captures == [payload]
    assert original["artifact_path"] == "round-1.json"
    assert len(captures[0]["input"][0]["content"]) < 10_000


def test_replayed_run_reaches_the_normal_responses_request() -> None:
    events, checkpoint, _ = _source()
    model = build_model_context([
        _checkpoint_event(checkpoint), *events[checkpoint["covered_event_count"]:]
    ], target_chars=40_000, max_chars=300_000, recent_event_target=80)
    provider = AiProvider(AiConfig(enabled=True, api_key="test", base_url="https://test.invalid/v1",
                                   model="test", max_context_tokens=40_000))
    sent = []
    captured = []
    async def post(payload, **kwargs):
        sent.append(deepcopy(payload))
        return {"id": "fake-response", "output": [{"type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": "Ready."}]}], "usage": {}}
    async def capture(payload, metadata):
        captured.append(deepcopy(payload))
        return {"artifact_path": "replay.json"}
    provider._post_response = post
    async def call_tool(*args):
        raise AssertionError("The replay must not call hardware")
    result = asyncio.run(provider._ask_with_tools_once(
        "Continue the protocol", model.events, [], call_tool,
        pinned_context="Pinned operating rules.",
        current_state_provider=lambda: {"PENDING_OBJECTIVE": {"status": "active", "objective": "Continue the protocol"},
                                        "CURRENT_STATE_ESSENTIAL": {"machine": "fresh observation"}},
        on_context_capture=capture,
    ))
    assert result["text"] == "Ready."
    assert sent == captured
    assert _wire_checkpoint(sent[0])[0] == checkpoint["summary"]
    assert "fresh observation" in json.dumps(sent[0])
