import asyncio
from types import SimpleNamespace

from backend.context_memory import (
    CONTEXT_MEMORY_SECTIONS,
    CHECKPOINT_SUMMARY_REQUEST_CHARS,
    ContextMemoryMixin,
    checkpoint_evidence_events,
    checkpoint_summary_chunks,
    fit_context_memory_summary,
    parse_context_memory_summary,
)
from backend.context_builder import build_authoritative_current_state, encoded_json_length


def structured_memory(body: str = "A confirmed fact.") -> str:
    return "\n\n".join(f"## {heading}\n{body}" for heading in CONTEXT_MEMORY_SECTIONS)


def test_memory_requires_the_same_six_sections_in_order() -> None:
    memory = structured_memory()
    assert parse_context_memory_summary(memory) == ["A confirmed fact."] * 6
    assert parse_context_memory_summary(memory.replace("## Next actions", "## Miscellaneous")) is None
    assert parse_context_memory_summary("## Objective and success criteria\nOnly one section") is None


def test_memory_truncation_keeps_every_section() -> None:
    memory = structured_memory("Long verified detail. " * 150)
    fitted = fit_context_memory_summary(memory, 700)
    assert len(fitted) <= 700
    assert parse_context_memory_summary(fitted) is not None
    assert all(f"## {heading}\n" in fitted for heading in CONTEXT_MEMORY_SECTIONS)


def test_current_state_carries_compact_recent_status_readouts() -> None:
    events = [
        {"type": "mcp_tool_result", "t": 1, "ts": "2026-01-01T00:00:00Z", "tool": "plan_summary", "ok": True,
         "result": {"available": True, "frame_count": 12, "planning_success": True,
                    "active_droplet_ids": [1, 2], "targets_reached": {"1": True},
                    "events": [[1, "move", {"event_id": 1, "frame_span": [0, 11], "droplet_ids": [1, 2]}]]}},
        {"type": "mcp_tool_result", "t": 2, "ts": "2026-01-01T00:00:01Z", "tool": "execution_status_summary", "ok": True,
         "result": {"executor": {"is_executing": False, "current_frame": 12, "total_frames": 12,
                                  "progress": 100, "last_applied_frame": {"index": 11}},
                    "plan": {"available": True, "frame_count": 12, "planning_success": True,
                             "targets_reached": {"1": True}}}},
    ]
    state = build_authoritative_current_state(events)
    readouts = state["RECENT_STATUS_READOUTS"]["results"]
    assert [item["tool"] for item in readouts] == ["plan_summary", "execution_status_summary"]
    assert readouts[0]["readout"]["plan"]["frame_count"] == 12
    assert readouts[1]["readout"]["executor"]["current_frame"] == 12

    reset_state = build_authoritative_current_state([
        *events,
        {"type": "mcp_tool_result", "t": 3, "ts": "2026-01-01T00:00:02Z", "tool": "clear_droplet_state",
         "ok": True, "result": {"ok": True}},
    ])
    assert reset_state["RECENT_STATUS_READOUTS"]["results"] == []


def test_evidence_keeps_failures_and_aggregates_repeated_status_activity() -> None:
    events = [
        {"type": "mcp_tool_call", "t": 1, "tool": "calibration_stage_jog", "arguments": {"x": 1}},
        {"type": "mcp_tool_result", "t": 2, "ts": "first", "tool": "calibration_stage_jog", "call_event_id": 1, "ok": True, "result": {"ok": True}},
        {"type": "mcp_tool_result", "t": 3, "ts": "second", "tool": "calibration_stage_jog", "call_event_id": 1, "ok": True, "result": {"ok": True}},
        {"type": "mcp_tool_result", "t": 4, "ts": "third", "tool": "calibration_stage_jog", "call_event_id": 1, "ok": False, "error": "blocked"},
        {"type": "dashboard_tool_call", "t": 5, "tool": "dashboard_wait_for_event", "arguments": {"event_types": ["done"]}},
        {"type": "dashboard_tool_result", "t": 6, "tool": "dashboard_wait_for_event", "call_event_id": 5, "ok": True, "result": {"armed": True}},
        {"type": "execution_wait_finished", "t": 7, "ok": True, "state": {"completed": True}},
    ]
    evidence = checkpoint_evidence_events(events)
    assert evidence[0]["type"] == "repeated_tool_activity"
    assert evidence[0]["count"] == 2
    assert evidence[0]["last_ts"] == "second"
    assert evidence[1]["error"] == "blocked"
    assert not any(item.get("tool") == "dashboard_wait_for_event" for item in evidence)
    assert evidence[-1]["type"] == "execution_wait_finished"


def test_chunks_preserve_order_and_bound_each_request() -> None:
    evidence = [{"type": "agent_steer", "text": f"{index}:" + "x" * 900} for index in range(65)]
    prior = structured_memory("previous")
    chunks = checkpoint_summary_chunks(evidence, prior)
    assert len(chunks) > 1
    assert [event for chunk in chunks for event in chunk] == evidence
    assert all(encoded_json_length([{"type": "previous_context_checkpoint", "text": prior}, *chunk])
               < CHECKPOINT_SUMMARY_REQUEST_CHARS for chunk in chunks)


class FakeRecorder:
    run_id = "test-run"
    run_dir = "/tmp"

    def __init__(self, checkpoint=None):
        self.checkpoint = checkpoint
        self.writes = []

    def read_context_checkpoint(self):
        return self.checkpoint

    def write_context_checkpoint(self, checkpoint):
        self.writes.append(checkpoint)
        self.checkpoint = checkpoint


class FakeAi:
    configured = True

    def __init__(self, fail_at=0):
        self.calls = []
        self.fail_at = fail_at

    def status(self):
        return {"profile": "test"}

    async def summarize_context_memory(self, events, **kwargs):
        self.calls.append(events)
        if len(self.calls) == self.fail_at:
            return "malformed response"
        return structured_memory(f"memory pass {len(self.calls)}")


class FakeMemory(ContextMemoryMixin):
    def __init__(self, ai, checkpoint=None):
        self.ai = ai
        self.recorder = FakeRecorder(checkpoint)
        self.config = SimpleNamespace(ai=SimpleNamespace(
            ai_context_summary_enabled=True, ai_context_summary_trigger_chars=100,
            ai_context_summary_max_chars=12_000, recent_event_target=100,
        ))
        self.recorded = []

    async def record(self, event_type, **details):
        self.recorded.append((event_type, details))

    async def capture_model_context(self, *args, **kwargs):
        return None


def test_checkpoint_commits_only_after_every_chunk_succeeds() -> None:
    events = [{"type": "agent_steer", "t": index, "text": f"step {index}:" + "x" * 900}
              for index in range(70)]
    prior = {"summary": structured_memory("earlier"), "covered_event_count": 1}
    failing = FakeMemory(FakeAi(fail_at=2), prior)
    result = asyncio.run(failing.ensure_context_checkpoint(events, None, None))
    assert result == prior
    assert failing.recorder.writes == []
    assert len(failing.ai.calls) == 2
    assert failing.ai.calls[0][0]["type"] == "previous_context_checkpoint"
    assert failing.ai.calls[1][0]["type"] == "previous_context_checkpoint"

    succeeding = FakeMemory(FakeAi(), prior)
    result = asyncio.run(succeeding.ensure_context_checkpoint(events, None, None))
    assert result["covered_event_count"] == len(events) - 2
    assert result["summary_block_count"] == len(succeeding.ai.calls) > 1
    assert succeeding.recorder.writes == [result]
    assert parse_context_memory_summary(result["summary"]) is not None
    assert all(encoded_json_length(call) < CHECKPOINT_SUMMARY_REQUEST_CHARS for call in succeeding.ai.calls)
