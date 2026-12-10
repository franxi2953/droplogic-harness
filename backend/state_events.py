"""Run-scoped, model-independent observation of asynchronous MCP state.

MCP calls here are short read-only probes. No probe becomes a tool-history
message or an inference. Sources are explicitly registered, never arbitrary
tools supplied by a model. Adding a source extends the same event contract.
"""
from __future__ import annotations

import asyncio
import copy
import json
import time
import threading
import uuid
from pathlib import Path
from typing import Any

from .tool_payloads import compact_tool_payload, replace_mcp_text_payload
from .atomic_state import write_atomic_text


STATE_SOURCES = {
    "execution": {"tool": "executor_status", "identity": "execution_id", "terminal_event": "execution_finished"},
    "execution_wait": {"tool": "execution_wait_status", "identity": "wait_id", "terminal_event": "execution_wait_finished"},
    "temperature_routine": {"tool": "temperature_routine_status", "identity": "routine_id", "terminal_event": "temperature_routine_finished"},
    "melting_curve": {"tool": "melting_curve_capture_status", "identity": "routine_id", "terminal_event": "melting_curve_capture_finished"},
    "planning": {"tool": "planning_job_status", "identity": "job_id", "terminal_event": "planning_job_finished"},
    "temperature": {"tool": "state_summary", "arguments": {"path": "temperature"}},
    "timeline": {"tool": "timeline_status"},
    "runtime": {"tool": "runtime_status"},
    "plan": {"tool": "plan_summary"},
    "droplets": {"tool": "droplets_summary"},
    "matrix": {"tool": "matrix_summary", "arguments": {"include_active_cells": False, "include_hash": True}},
    "visualizers": {"tool": "visualizer_status"},
    "health": {"tool": "health_check"},
    "state": {"tool": "state_summary"},
}

START_TO_SOURCE = {
    "start_plan": "execution", "resume_plan": "execution",
    "start_execute_until_breakpoint": "execution_wait",
    "execute_segment_to_breakpoint": "execution_wait",
    "start_temperature_routine": "temperature_routine",
    "start_melting_curve_capture": "melting_curve",
    "resume_melting_curve_capture": "melting_curve",
}

CONDITION_OPS = {"eq", "ne", "gt", "gte", "lt", "lte", "changed"}


def field_value(value: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def matches_conditions(event: dict, conditions: list[dict]) -> bool:
    for condition in conditions:
        value = field_value(event, condition["path"])
        expected = condition.get("value")
        op = condition["op"]
        if op == "changed":
            path = condition["path"].removeprefix("state.")
            if field_value(event.get("previous"), path) == value:
                return False
        elif op in {"eq", "ne"}:
            if (value == expected) != (op == "eq"):
                return False
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return False
            if not isinstance(expected, (int, float)) or isinstance(expected, bool):
                return False
            if not {"gt": value > expected, "gte": value >= expected,
                    "lt": value < expected, "lte": value <= expected}[op]:
                return False
    return True


def validate_watch(watch: Any, conditions: Any) -> str | None:
    if watch is not None:
        if not isinstance(watch, dict) or watch.get("source") not in STATE_SOURCES:
            return "watch.source must be a source from dashboard_list_events.state_sources."
        if set(watch) - {"source", "path"}:
            return "watch accepts only source and an optional state path."
        if "path" in watch and (watch["source"] != "state" or not isinstance(watch["path"], str) or not watch["path"].strip()):
            return "watch.path is a non-empty dotted path, only for source=state."
    if not isinstance(conditions, list) or len(conditions) > 10:
        return "conditions must be an array of at most 10 field comparisons."
    for c in conditions:
        if not isinstance(c, dict) or c.get("op") not in CONDITION_OPS or not isinstance(c.get("path"), str) or not c["path"]:
            return "Each condition requires path and op (eq, ne, gt, gte, lt, lte, changed)."
        if c["op"] == "changed" and not c["path"].startswith("state."):
            return "changed conditions address state.<field>."
        if c["op"] in {"gt", "gte", "lt", "lte"}:
            v = c.get("value")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not float("-inf") < v < float("inf"):
                return "Numeric comparison values must be finite numbers."
    return None


def observed_state(source: str, payload: dict) -> dict:
    """Drop diagnostic histories; retain current facts, IDs, failures and outcome."""
    if not STATE_SOURCES[source].get("identity"):
        return copy.deepcopy(payload)
    keys = ("execution_id", "wait_id", "routine_id", "job_id", "running", "completed", "ok",
            "is_executing", "current_frame", "total_frames", "frame_delay", "breakpoint_reached",
            "reason", "error", "cancel_requested", "timed_out", "current_step_index",
            "completed_steps", "requested_steps", "active_step", "last_sample", "last_frame",
            "target_frame", "method", "executor_status", "finished_at", "paused", "pause_requested")
    state = {key: copy.deepcopy(payload[key]) for key in keys if key in payload}
    if isinstance(state.get("last_frame"), dict):
        state["last_frame"] = {k: state["last_frame"].get(k) for k in ("index", "error")}
    return state


def terminal_outcome(source: str, state: dict) -> dict | None:
    if source == "execution":
        if state.get("is_executing") is not False:
            return None
        error = (state.get("last_frame") or {}).get("error")
        total, current = state.get("total_frames"), state.get("current_frame")
        complete = isinstance(total, (int, float)) and total > 0 and isinstance(current, (int, float)) and current >= total
        reason = "failed" if error else "breakpoint_reached" if state.get("breakpoint_reached") else "completed" if complete else "paused_or_stopped"
        return {"ok": not bool(error) and (complete or bool(state.get("breakpoint_reached"))),
                "completed": complete and not bool(error), "reason": reason, "error": error}
    if source in {"execution_wait", "temperature_routine", "melting_curve", "planning"} and state.get("running") is False:
        return {"ok": state.get("ok") is True, "completed": state.get("completed") is True,
                "reason": state.get("reason") or ("paused" if state.get("paused") else "cancelled" if state.get("cancel_requested") else "completed" if state.get("completed") is True else "failed"),
                "error": state.get("error")}
    return None


class StateEventsMixin:
    @staticmethod
    def latest_goal_revision_event(events: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Return the latest event that establishes or changes goal authority."""
        revision_types = {"goal_set", "goal_updated", "goal_instruction", "user_instruction"}
        return next((event for event in reversed(events) if event.get("type") in revision_types), None)

    def wakeup_goal_is_current(self, run_id: str, goal_event_id: Any) -> bool:
        """Return whether a wait still belongs to the requested run operation.

        Event waits are independent continuations.  Completing the goal that
        armed a wait must not discard the continuation: a terminal event can
        arrive after the model marked the goal complete, and one-off requests
        may be armed with no goal at all.  A wait bound to an active goal is
        invalidated only when a later goal revision explicitly supersedes that
        request.
        """
        if goal_event_id is None:
            return True
        events = self.recorder.events_for_run(run_id)
        armed_at = self._event_time_value({"t": goal_event_id})
        if armed_at <= 0:
            # Legacy subscriptions may not have a numeric event timestamp;
            # retain their previous exact identity check where possible.
            latest = next(
                (e for e in reversed(events) if e.get("type") in {"goal_set", "goal_updated"}),
                {},
            )
            return latest.get("t") == goal_event_id
        return not any(
            e.get("type") in {"goal_set", "goal_updated"}
            and self._event_time_value(e) > armed_at
            for e in events
        )

    def acknowledge_wakeup_delivery(self, run_id: str, prompt: str) -> bool:
        allowed = True
        for delivery_id, item in list(getattr(self, "_wakeup_outbox", {}).items()):
            if item["run_id"] == run_id and item["prompt"] == prompt:
                allowed = self.wakeup_goal_is_current(run_id, item.get("goal_event_id")) and allowed
                self._wakeup_outbox.pop(delivery_id, None)
        self.persist_event_observers()
        return allowed

    def _init_state_events(self) -> None:
        self._state_monitors: dict[str, dict] = {}
        self._state_event_task: asyncio.Task | None = None
        self._wakeup_outbox: dict[str, dict] = {}
        self._state_monitor_lock = asyncio.Lock()
        self._event_persist_lock = threading.Lock()
        self._event_persisted_content = None

    def _event_state_path(self) -> Path:
        return self.recorder.runs_dir / ".event-observers.json"

    def persist_event_observers(self) -> None:
        if not hasattr(self, "_state_monitors"):
            return
        with self._event_persist_lock:
            subscriptions = [{k: v for k, v in s.items() if k != "websocket"} for s in self._event_wakeups.values()]
            payload = {"version": 1, "monitors": list(self._state_monitors.values()),
                       "subscriptions": subscriptions, "outbox": self._wakeup_outbox}
            path = self._event_state_path()
            encoded = json.dumps(payload, ensure_ascii=True, default=str)
            if self._event_persisted_content == (path, encoded) and path.exists():
                return
            write_atomic_text(path, encoded)
            # Cache only successful commits; a failed write is retried next tick.
            self._event_persisted_content = (path, encoded)

    async def restore_event_observers(self) -> None:
        path = self._event_state_path()
        if path.exists():
            payload = json.loads(path.read_text(encoding="utf-8"))
            self._event_persisted_content = (path, json.dumps(payload, ensure_ascii=True, default=str))
            self._state_monitors = {m["operation_id"]: m for m in payload.get("monitors", [])}
            self._event_wakeups = {s["subscription_id"]: {**s, "websocket": None} for s in payload.get("subscriptions", [])}
            self._wakeup_outbox = payload.get("outbox", {})
        for run_id in {m["run_id"] for m in self._state_monitors.values() if m["source"] == "melting_curve"}:
            for event in self.recorder.events_for_run(run_id):
                if event.get("type") == "melting_curve_capture_photo":
                    path = (event.get("capture") or {}).get("path")
                    if path:
                        self._melting_curve_seen_captures.add(f"{event.get('routine_id')}:{path}")
        for item in list(self._wakeup_outbox.values()):
            await self.queue_agent_prompt(None, item["prompt"], requested_run_id=item["run_id"], event_type="agent_event_wakeup")
        self.ensure_state_event_monitoring()

    def ensure_state_event_monitoring(self) -> None:
        if not hasattr(self, "_state_monitors"):
            return
        if self._state_event_task is None or self._state_event_task.done():
            self._state_event_task = asyncio.create_task(self.state_event_loop())

    def active_operation_summaries(self) -> list[dict]:
        return [{k: m.get(k) for k in ("operation_id", "source", "identity", "identity_value", "tool", "state")}
                for m in getattr(self, "_state_monitors", {}).values() if m["run_id"] == self.recorder.run_id]

    @staticmethod
    def operation_terminal_event_types() -> set[str]:
        return {spec["terminal_event"] for spec in STATE_SOURCES.values() if spec.get("terminal_event")} | {"operation_monitor_failed"}

    def event_wait_operation_error(self, filters: dict, events: list[dict]) -> dict | None:
        """Validate an explicit operation against this run's observers and durable log.

        Finished observers leave the live registry, so their recorded events
        remain authoritative. A suggested latest ID is diagnostic only: never
        silently bind a wait to a different operation.
        """
        if "operation_id" not in filters:
            return None
        run_id = self.recorder.run_id
        known: dict[str, dict] = {}
        event_types = self.operation_terminal_event_types() | {"dashboard_operation_started", "state_changed"}
        for event in events:
            if event.get("run_id", run_id) != run_id or event.get("type") not in event_types:
                continue
            operation_id = event.get("operation_id")
            if isinstance(operation_id, str) and operation_id and operation_id not in known:
                known[operation_id] = {
                    "operation_id": operation_id, "source": event.get("source"),
                    "tool": event.get("tool"), "created_at": self._event_time_value(event),
                }
        for operation_id, monitor in getattr(self, "_state_monitors", {}).items():
            if monitor.get("run_id") == run_id:
                known[operation_id] = {
                    "operation_id": operation_id, "source": monitor.get("source"),
                    "tool": monitor.get("tool"), "created_at": monitor.get("created_at", 0),
                }
        requested = filters["operation_id"]
        if isinstance(requested, str) and requested and requested in known:
            return None
        latest = max(known.values(), key=lambda item: item["created_at"], default=None)
        latest_id = latest["operation_id"] if latest else None
        hint = (
            f"The latest known operation in this run is {latest_id!r} "
            f"(source={latest['source']!r}, tool={latest['tool']!r}). "
            if latest else "No operation has been recorded in this run. "
        )
        return {
            "ok": False, "isError": True, "armed": False,
            "error_code": "unknown_operation", "run_id": run_id,
            "operation_id": requested, "latest_operation_id": latest_id,
            "latest_operation": latest,
            "error": (
                f"Operation {requested!r} does not exist in this run. " + hint
                + "No wait was armed. Continue in this turn: inspect the operation's returned outcome "
                "or retry with its exact operation_id. The latest ID is a diagnostic hint, not an automatic replacement."
            ),
        }

    async def track_mcp_operation(self, tool: str, result: Any, *, call_event_id: Any = None) -> Any:
        if not hasattr(self, "_state_monitors"):
            return result
        root = compact_tool_payload(result)
        if not isinstance(root, dict):
            return result
        source = START_TO_SOURCE.get(str(root.get("dashboard_actual_tool") or tool))
        candidates = [root] + [v for v in root.values() if isinstance(v, dict)]
        if source is None and not tool.endswith("_status") and any(c.get("job_id") for c in candidates):
            source = "planning"
        if source is None:
            return result
        identity = STATE_SOURCES[source]["identity"]
        state = next((c for c in candidates if c.get(identity)), None)
        if state is None:
            return result  # Old MCPs are usable, but cannot promise correlated events.
        async with self._state_monitor_lock:
            match = next((m for m in self._state_monitors.values() if m["run_id"] == self.recorder.run_id and m["source"] == source and m["identity_value"] == state[identity]), None)
            if match is None:
                match = self.new_state_monitor(source, state, tool=tool, call_event_id=call_event_id)
                self._state_monitors[match["operation_id"]] = match
                self.persist_event_observers()
                await self.record_for_run(match["run_id"], "dashboard_operation_started", **self.monitor_event_fields(match))
        hint = {"operation_id": match["operation_id"], "source": source,
                "event_types": [STATE_SOURCES[source]["terminal_event"], "operation_monitor_failed"],
                "filter": {"operation_id": match["operation_id"]},
                "instruction": "In Harness, arm dashboard_wait_for_event with these event_types and filter, then end this turn. Verify the outcome on wakeup."}
        if terminal_outcome(source, observed_state(source, state)) is not None:
            hint["already_terminal"] = True
            hint["instruction"] = "This operation already ended during the tool call. Inspect the returned outcome and continue; no additional wait is needed."
        self.ensure_state_event_monitoring()
        return replace_mcp_text_payload(result, {**root, "dashboard_operation": hint})

    def new_state_monitor(self, source: str, state: dict, *, tool: str = "", call_event_id: Any = None, path: str | None = None) -> dict:
        spec = STATE_SOURCES[source]
        identity = spec.get("identity")
        return {"operation_id": f"op_{uuid.uuid4().hex[:12]}", "run_id": self.recorder.run_id,
                "source": source, "tool": tool or spec["tool"], "identity": identity,
                "identity_value": state.get(identity) if identity else None,
                "state": observed_state(source, state), "path": path, "call_event_id": call_event_id,
                "created_at": time.time(), "errors": 0, "next_probe_at": 0.0, "initial": True}

    @staticmethod
    def monitor_event_fields(monitor: dict) -> dict:
        fields = {k: monitor.get(k) for k in ("operation_id", "source", "tool", "state")}
        if monitor.get("identity"):
            fields[monitor["identity"]] = monitor["identity_value"]
        return fields

    async def prepare_state_watch(self, watch: dict, filters: dict) -> tuple[dict, dict]:
        source = watch["source"]
        spec = STATE_SOURCES[source]
        args = dict(spec.get("arguments", {}))
        if watch.get("path"):
            args["path"] = watch["path"]
        if not self.mcp.running:
            raise RuntimeError("MCP is not running; a state watch cannot currently be armed.")
        payload = compact_tool_payload(await self.mcp.call_tool(spec["tool"], args))
        if not isinstance(payload, dict) or payload.get("isError") or payload.get("ok") is False and "running" not in payload:
            raise RuntimeError(f"Cannot observe {source}: {payload}")
        if spec.get("identity") and not payload.get(spec["identity"]):
            raise RuntimeError(f"No identifiable {source} operation exists. Start it first.")
        async with self._state_monitor_lock:
            existing = next((m for m in self._state_monitors.values() if m["run_id"] == self.recorder.run_id and m["source"] == source and m.get("path") == watch.get("path") and m.get("identity_value") == payload.get(spec.get("identity"))), None)
            monitor = existing or self.new_state_monitor(source, payload, path=watch.get("path"))
            if filters.get("operation_id") and filters["operation_id"] != monitor["operation_id"]:
                raise ValueError("watch and filter.operation_id refer to different operations.")
            self._state_monitors[monitor["operation_id"]] = monitor
        return monitor, observed_state(source, payload)

    async def observe_monitor(self, monitor: dict, payload: dict) -> None:
        if monitor["operation_id"] not in self._state_monitors:
            return
        identity = monitor.get("identity")
        if identity and payload.get(identity) != monitor["identity_value"]:
            await self.fail_monitor(monitor, "operation_replaced_or_runtime_restarted")
            return
        state = observed_state(monitor["source"], payload)
        previous = monitor["state"]
        changed = state != previous
        monitor["state"] = state
        initial = monitor.pop("initial", False)
        fields = self.monitor_event_fields(monitor)
        if monitor["source"] == "melting_curve":
            fields.update({key: payload.get(key) for key in ("output_dir", "metadata_path", "completed_steps", "requested_steps")})
        if changed or initial:
            # Compact transition event, not the full status/capture/plan history.
            await self.record_for_run(monitor["run_id"], "state_changed", **fields, previous=previous, initial=initial)
        if monitor["source"] == "melting_curve":
            await self.emit_melting_curve_capture_events(payload, routine_id=monitor["identity_value"], run_id=monitor["run_id"], call_event_id=monitor.get("call_event_id"), via="state_observer")
        outcome = terminal_outcome(monitor["source"], state)
        if outcome is not None:
            await self.record_for_run(monitor["run_id"], STATE_SOURCES[monitor["source"]]["terminal_event"], **fields, **outcome)
            self._state_monitors.pop(monitor["operation_id"], None)
        monitor["errors"] = 0
        monitor["next_probe_at"] = time.time() + 1.0
        self.persist_event_observers()

    async def fail_monitor(self, monitor: dict, reason: str, error: str | None = None) -> None:
        await self.record_for_run(monitor["run_id"], "operation_monitor_failed", **self.monitor_event_fields(monitor), ok=False, reason=reason, error=error)
        self._state_monitors.pop(monitor["operation_id"], None)
        self.persist_event_observers()

    async def expire_event_wakeups(self) -> None:
        now = time.time()
        for sid, subscription in list(self._event_wakeups.items()):
            if subscription.get("expires_at", now + 1) <= now:
                event = {"type": "dashboard_event_wait_timeout", "run_id": subscription["run_id"], "subscription_id": sid, "ok": False, "reason": "timeout", "t": now}
                await self._trigger_event_wakeup(subscription, event, queue_agent=True)

    async def state_event_tick(self) -> None:
        now = time.time()
        await self.expire_event_wakeups()
        async with self._state_monitor_lock:
            # Share each read between watchers from different runs/conditions.
            samples: dict[str, Any] = {}
            for monitor in list(self._state_monitors.values()):
                if monitor["operation_id"] not in self._state_monitors:
                    continue
                if not monitor.get("identity") and not any(s.get("filter", {}).get("operation_id") == monitor["operation_id"] for s in self._event_wakeups.values()):
                    self._state_monitors.pop(monitor["operation_id"], None)
                    continue
                if now < monitor.get("next_probe_at", 0):
                    continue
                spec = STATE_SOURCES[monitor["source"]]
                args = dict(spec.get("arguments", {}))
                if monitor.get("path"):
                    args["path"] = monitor["path"]
                key = json.dumps([spec["tool"], args], sort_keys=True)
                try:
                    if not self.mcp.running:
                        raise RuntimeError("MCP is not running")
                    if key not in samples:
                        result = await self.mcp.call_tool(spec["tool"], args, read_timeout_seconds=15.0)
                        parsed = compact_tool_payload(result)
                        # A completed failed job is a valid status observation.
                        if (isinstance(result, dict) and result.get("isError")) or not isinstance(parsed, dict) or parsed.get("isError"):
                            raise RuntimeError(str(compact_tool_payload(result)))
                        samples[key] = parsed
                    payload = samples[key]
                    if not isinstance(payload, dict):
                        raise RuntimeError("Status returned no object")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    monitor["errors"] = monitor.get("errors", 0) + 1
                    monitor["next_probe_at"] = now + min(30, 2 ** monitor["errors"])
                    if monitor["errors"] >= 3:
                        await self.fail_monitor(monitor, "status_unavailable", str(exc))
                    continue
                # Persistence/dispatch failures are not MCP probe failures.
                # Do not discard healthy monitors as "status_unavailable".
                await self.observe_monitor(monitor, payload)
        self.persist_event_observers()

    async def state_event_loop(self) -> None:
        async def deadlines():
            while True:
                await asyncio.sleep(0.5)
                try:
                    await self.expire_event_wakeups()
                except Exception as exc:
                    print(f"Harness event deadlines: {type(exc).__name__}: {exc}")

        # A slow/disconnected MCP must not delay the subscription deadline.
        timer = asyncio.create_task(deadlines())
        try:
            while True:
                try:
                    await self.state_event_tick()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    print(f"Harness state event observer: {type(exc).__name__}: {exc}")
                await asyncio.sleep(1.0)
        finally:
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)
