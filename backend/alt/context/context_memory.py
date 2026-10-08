from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from .context_builder import (
    STATE_SNAPSHOT_TOOLS,
    bounded_projection,
    confirmed_progress_event,
    encoded_json_length,
    project_tool_result,
    tool_call_arguments_by_event_id,
)


CHECKPOINT_NEW_EVENT_TRIGGER = 40
CHECKPOINT_NEW_CHARS_TRIGGER = 40_000
CHECKPOINT_SUMMARY_REQUEST_CHARS = 24_000
CHECKPOINT_MEMORY_CHARS = 8_000
CHECKPOINT_REPEATABLE_TOOL_RESULTS = {
    "calibration_stage_jog", "dashboard_list_events", "read_context_file",
    "droplet_info", "visualizer_frame", "planning_job_status",
}
CONTEXT_MEMORY_SECTIONS = (
    "Objective and success criteria",
    "Confirmed progress and decisions",
    "Blockers and unresolved questions",
    "Next actions",
    "Artifacts and locations",
    "User preferences and constraints",
)


def parse_context_memory_summary(text: str) -> list[str] | None:
    """Accept only the stable six-section memory contract."""
    value = str(text or "").strip()
    headings = list(re.finditer(r"(?m)^## (.+?)\s*$", value))
    if [match.group(1).strip() for match in headings] != list(CONTEXT_MEMORY_SECTIONS):
        return None
    if value[:headings[0].start()].strip():
        return None
    bodies = [value[match.end():headings[index + 1].start() if index + 1 < len(headings) else len(value)].strip()
              for index, match in enumerate(headings)]
    return bodies if all(bodies) else None


def fit_context_memory_summary(text: str, max_chars: int) -> str:
    """Shorten valid sections independently so no heading is lost at the cap."""
    bodies = parse_context_memory_summary(text)
    if bodies is None:
        raise ValueError("Context memory must contain the six required sections in order")
    headings = [f"## {name}\n" for name in CONTEXT_MEMORY_SECTIONS]
    overhead = sum(len(heading) for heading in headings) + 2 * (len(headings) - 1)
    if overhead + 2 * len(bodies) > max_chars:
        raise ValueError("Context memory limit is too small for the required sections")
    remaining = max(0, int(max_chars) - overhead - len(bodies))
    allowances = [0] * len(bodies)
    unfinished = set(range(len(bodies)))
    while remaining and unfinished:
        share = max(1, remaining // len(unfinished))
        for index in tuple(unfinished):
            allocated = min(share, len(bodies[index]) - allowances[index], remaining)
            allowances[index] += allocated
            remaining -= allocated
            if allowances[index] >= len(bodies[index]):
                unfinished.remove(index)
    result = "\n\n".join(
        heading + (body[:allowance].rstrip() + "…" if allowance < len(body) else body)
        for heading, body, allowance in zip(headings, bodies, allowances)
    )
    return result


def checkpoint_evidence_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep decisions and outcomes; omit telemetry, old state snapshots and guide copies."""
    calls = tool_call_arguments_by_event_id(events)
    calls.update({str(event.get("t")): event.get("arguments") or {} for event in events
                  if event.get("type") == "dashboard_tool_call" and event.get("t") is not None})
    messages = [index for index, event in enumerate(events) if event.get("type") == "agent_message"][-4:]
    evidence = []
    omitted_tools: dict[str, dict[str, Any]] = {}
    for index, event in enumerate(events):
        kind = str(event.get("type") or "")
        base = {"type": kind, "ts": event.get("ts")}
        if kind in {"agent_prompt", "agent_steer", "agent_event_wakeup", "agent_response", "goal_set", "goal_updated", "goal_completed", "goal_paused"}:
            text = event.get("prompt") or event.get("text") or event.get("message") or event.get("objective")
            if text:
                if kind == "agent_event_wakeup" and "WAKEUP INSTRUCTION:" in str(text):
                    text = str(text).split("WAKEUP INSTRUCTION:", 1)[1].split("TRIGGER EVENT:", 1)[0].strip()
                evidence.append({**base, "text": str(text)[:600 if kind == "agent_event_wakeup" else 1600]})
        elif kind == "agent_message" and index in messages:
            text = str(event.get("text") or "").strip()
            if text and not text.startswith("NEXT_GUIDES:"):
                evidence.append({**base, "text": text[:900]})
        elif kind in {"mcp_tool_result", "dashboard_tool_result"}:
            tool = str(event.get("tool") or "")
            failed = event.get("ok") is False or bool(event.get("error")) or not confirmed_progress_event(event)
            if not failed and tool in CHECKPOINT_REPEATABLE_TOOL_RESULTS:
                if tool not in omitted_tools:
                    omitted_tools[tool] = {"type": "repeated_tool_activity", "tool": tool,
                                           "count": 0, "first_ts": event.get("ts")}
                    evidence.append(omitted_tools[tool])
                entry = omitted_tools[tool]
                entry["count"] += 1
                entry["last_ts"] = event.get("ts")
                continue
            if not failed and (tool in STATE_SNAPSHOT_TOOLS or tool == "dashboard_wait_for_event"):
                continue
            arguments = calls.get(str(event.get("call_event_id") or ""), {})
            evidence.append({**base, "tool": tool, "ok": not failed,
                             "arguments": bounded_projection(arguments, 500),
                             "outcome": bounded_projection(project_tool_result(tool, event.get("result")), 700),
                             **({"error": str(event["error"])[:500]} if event.get("error") else {})})
        elif kind in {"planning_job_finished", "execution_wait_finished", "operation_monitor_failed"}:
            evidence.append({**base, "outcome": bounded_projection(event, 650)})
        elif event.get("level") == "error" or kind.endswith("_error"):
            evidence.append({**base, "error": str(event.get("error") or event.get("message") or kind)[:600]})
    return evidence


def checkpoint_summary_chunks(evidence: list[dict[str, Any]], previous_summary: str) -> list[list[dict[str, Any]]]:
    """Bound each upload, leaving room for the structured summary carried forward."""
    carried = max(len(previous_summary), CHECKPOINT_MEMORY_CHARS)
    # Keep the complete request (carried memory, evidence, framing, and JSON
    # overhead) well below the provider context limit. A later block receives
    # the previous block's six-section memory, never the entire event log.
    budget = CHECKPOINT_SUMMARY_REQUEST_CHARS - carried - 1_800
    if budget < 2_000:
        raise ValueError("Previous context memory leaves too little room for evidence")
    chunks = []
    current = []
    for event in evidence:
        if current and encoded_json_length([*current, event]) > budget:
            chunks.append(current)
            current = []
        current.append(event)
    if current:
        chunks.append(current)
    return chunks


class ContextMemoryMixin:
    def should_make_ai_context_summary(self, events: list[dict[str, Any]]) -> bool:
        if not self.config.ai.ai_context_summary_enabled:
            return False
        if not self.ai.configured:
            return False
        if not events:
            return False
        chars = encoded_json_length(events)
        if chars < self.config.ai.ai_context_summary_trigger_chars:
            return False
        last_summary_index = None
        for index in range(len(events) - 1, -1, -1):
            if events[index].get("type") == "context_ai_summary":
                last_summary_index = index
                break
        if last_summary_index is None:
            return True
        events_since_summary = len(events) - last_summary_index - 1
        if events_since_summary >= max(20, self.config.ai.recent_event_target // 2):
            return True
        chars_since_summary = encoded_json_length(events[last_summary_index + 1 :])
        return chars_since_summary >= max(20_000, self.config.ai.ai_context_summary_trigger_chars // 3)

    async def ensure_context_checkpoint(
        self,
        events: list[dict[str, Any]],
        on_retry: Any,
        on_context_compacted: Any,
    ) -> dict[str, Any] | None:
        checkpoint = self.valid_context_checkpoint(events)
        if not self.should_update_context_checkpoint(events, checkpoint):
            return checkpoint
        if not self.config.ai.ai_context_summary_enabled or not self.ai.configured:
            return checkpoint

        target_count = self.context_checkpoint_target_count(events)
        if target_count <= 0:
            return checkpoint

        previous_summary = str((checkpoint or {}).get("summary") or "").strip()
        previous_covered = int((checkpoint or {}).get("covered_event_count") or 0) if previous_summary else 0
        events_to_summarize = events[previous_covered:target_count] if previous_summary else events[:target_count]
        if not events_to_summarize and previous_summary:
            return checkpoint
        try:
            evidence = checkpoint_evidence_events(events_to_summarize)
            chunks = checkpoint_summary_chunks(evidence, previous_summary)
        except Exception as exc:
            await self.record(
                "context_compacted",
                level="warning",
                scope="run_context_checkpoint",
                message=f"Context checkpoint preparation failed; preserving previous checkpoint: {exc}",
            )
            return checkpoint
        if not chunks:
            await self.record(
                "context_compacted",
                level="warning",
                scope="run_context_checkpoint",
                message="Context checkpoint update skipped because no summarizable evidence was selected.",
            )
            return checkpoint

        summary = previous_summary
        chunk_chars = []
        current_chunk_index = 0
        async def log_summary_usage(metrics: dict[str, Any]) -> None:
            # Count memory calls, without treating their output as agent guide selection.
            metrics["usage_purpose"] = "context_summary"
            metrics["ai_profile"] = self.ai.status().get("profile")
            metrics["context_summary_chunk_index"] = current_chunk_index
            metrics["context_summary_chunk_count"] = len(chunks)
            await self.record("agent_model_response", **metrics)

        try:
            for index, chunk in enumerate(chunks):
                current_chunk_index = index
                chunk_events = self.checkpoint_summary_events(chunk, summary)
                chunk_chars.append(encoded_json_length(chunk_events))
                for attempt in range(2):
                    try:
                        candidate = await self.ai.summarize_context_memory(
                            chunk_events,
                            max_chars=min(self.config.ai.ai_context_summary_max_chars, CHECKPOINT_MEMORY_CHARS),
                            on_retry=on_retry,
                            on_context_compacted=on_context_compacted,
                            on_model_response=log_summary_usage,
                            on_context_capture=self.capture_model_context,
                        )
                        if parse_context_memory_summary(candidate) is None:
                            raise ValueError("omitted or reordered required sections")
                        summary = candidate
                        break
                    except ValueError:
                        if attempt:
                            raise ValueError(
                                f"Context memory response for block {index + 1}/{len(chunks)} "
                                "omitted or reordered required sections"
                            ) from None
                summary = fit_context_memory_summary(summary, CHECKPOINT_MEMORY_CHARS)
        except Exception as exc:
            await self.record(
                "context_compacted",
                level="warning",
                scope="run_context_checkpoint",
                message=f"Context checkpoint update failed; using previous checkpoint/deterministic context: {exc}",
            )
            return checkpoint

        new_checkpoint = {
            "version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "run_id": self.recorder.run_id,
            "covered_event_count": target_count,
            "covered_until_t": events[target_count - 1].get("t") if target_count > 0 else None,
            "covered_until_ts": events[target_count - 1].get("ts") if target_count > 0 else None,
            "source": "ai+deterministic",
            "summary": summary,
            "source_event_count": target_count,
            "new_source_event_count": len(events_to_summarize),
            "previous_covered_event_count": previous_covered,
            "deterministic_context_chars": sum(chunk_chars),
            "summary_block_count": len(chunks),
            "summary_block_chars": chunk_chars,
            "max_summary_chars": self.config.ai.ai_context_summary_max_chars,
            "safety_note": (
                "This checkpoint is narrative memory only. Before hardware actions, refresh physical state "
                "with execution_status_summary() or a targeted MCP tool; do not trust the checkpoint for "
                "live matrix, stage, temperature, droplets, or voltages."
            ),
        }
        self.recorder.write_context_checkpoint(new_checkpoint)
        await self.record(
            "context_checkpoint_saved",
            scope="run_context_checkpoint",
            message="Persistent context checkpoint saved for future turns.",
            covered_event_count=new_checkpoint["covered_event_count"],
            covered_until_t=new_checkpoint["covered_until_t"],
            source_event_count=new_checkpoint["source_event_count"],
            new_source_event_count=new_checkpoint["new_source_event_count"],
            previous_covered_event_count=new_checkpoint["previous_covered_event_count"],
            deterministic_context_chars=new_checkpoint["deterministic_context_chars"],
            summary_block_count=new_checkpoint["summary_block_count"],
            max_summary_chars=new_checkpoint["max_summary_chars"],
        )
        return new_checkpoint

    def valid_context_checkpoint(self, events: list[dict[str, Any]]) -> dict[str, Any] | None:
        checkpoint = self.recorder.read_context_checkpoint()
        if not checkpoint:
            return None
        covered = int(checkpoint.get("covered_event_count") or 0)
        summary = str(checkpoint.get("summary") or "").strip()
        if (covered <= 0 or covered > len(events)
                or parse_context_memory_summary(summary) is None
                or len(summary) > CHECKPOINT_MEMORY_CHARS
                or checkpoint.get("run_id", self.recorder.run_id) != self.recorder.run_id):
            return None
        return checkpoint

    def should_update_context_checkpoint(
        self,
        events: list[dict[str, Any]],
        checkpoint: dict[str, Any] | None,
    ) -> bool:
        if not events:
            return False
        total_chars = encoded_json_length(events)
        if checkpoint is None:
            return total_chars >= self.config.ai.ai_context_summary_trigger_chars
        covered = int(checkpoint.get("covered_event_count") or 0)
        tail = events[covered:]
        if len(tail) >= CHECKPOINT_NEW_EVENT_TRIGGER:
            return True
        if encoded_json_length(tail) >= CHECKPOINT_NEW_CHARS_TRIGGER:
            return True
        return False

    def context_checkpoint_target_count(self, events: list[dict[str, Any]]) -> int:
        if len(events) < 2:
            return 0
        # Leave the current prompt/agent_started and immediate fresh context outside the checkpoint.
        return max(0, len(events) - 2)

    def checkpoint_summary_events(self, events: list[dict[str, Any]], previous_summary: str) -> list[dict[str, Any]]:
        events = [
            event
            for event in events
            if event.get("type") not in {"context_checkpoint_used", "context_compacted", "pinned_context_used"}
        ]
        if not previous_summary:
            return events
        return [
            {
                "type": "previous_context_checkpoint",
                "message": (
                    "Previous persistent context checkpoint. Merge it with newer events and produce "
                    "a fresh checkpoint; do not treat it as live hardware state."
                ),
                "text": previous_summary,
            },
            *events,
        ]

    def events_for_model_from_checkpoint(
        self,
        events: list[dict[str, Any]],
        checkpoint: dict[str, Any] | None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        checkpoint = self.valid_context_checkpoint(events)
        if checkpoint is None:
            return events, None
        covered = int(checkpoint.get("covered_event_count") or 0)
        tail = events[covered:]
        memory_event = {
            "type": "run_context_checkpoint",
            "message": (
                "Persistent run memory checkpoint loaded. It summarizes earlier events only; "
                "the complete events.jsonl remains on disk."
            ),
            "covered_event_count": covered,
            "covered_until_t": checkpoint.get("covered_until_t"),
            "covered_until_ts": checkpoint.get("covered_until_ts"),
            "text": checkpoint.get("summary"),
            "safety_note": checkpoint.get("safety_note"),
        }
        details = {
            "scope": "run_context_checkpoint",
            "message": "Persistent context checkpoint loaded for this model turn.",
            "covered_event_count": covered,
            "new_event_count": len(tail),
            "checkpoint_chars": len(str(checkpoint.get("summary") or "")),
            "estimated_chars_after": encoded_json_length([memory_event, *tail]),
        }
        return [memory_event, *tail], details
