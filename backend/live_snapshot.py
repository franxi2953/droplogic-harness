from __future__ import annotations

import asyncio
import json
import time
import traceback as traceback_module
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import DROPLOGIC_ROOT
from .context_builder import find_named_mapping, project_current_state_section
from .tool_payloads import compact_tool_payload, image_payload_for_ui
from .tool_origin import tool_provenance


LIVE_TIMELINE_FRAME_SAMPLE_LIMIT = 160
LIVE_TIMELINE_FRAME_FOCUS_WINDOW = 24
LIVE_TIMELINE_EDGE_FRAME_COUNT = 4
LIVE_SCENE_SESSION_FALLBACK_MAX_AGE_SECONDS = 5.0
LIVE_SCENE_SNAPSHOT_MAX_AGE_SECONDS = 10.0
LIVE_VISUALIZER_FRAME_TIMEOUT_SECONDS = 2.0
LIVE_DASHBOARD_SCENE_TIMEOUT_SECONDS = 2.0
LIVE_PLAN_SUMMARY_TIMEOUT_SECONDS = 5.0
LIVE_PLAN_EVENT_SAMPLE_LIMIT = 64
LIVE_PLAN_POLL_MIN_INTERVAL_SECONDS = 0.75


class LiveSnapshotMixin:
    async def collect_current_state_snapshot(self) -> dict[str, Any]:
        """Read authoritative DropLogic state silently at an inference boundary.

        This snapshot is private to CURRENT_STATE compilation: no agent tool
        event, tool result message, cached scene or previous-turn result is used.
        Separate read failures leave only the affected surface unknown.
        """
        started_at = datetime.now(timezone.utc).isoformat()
        snapshot: dict[str, Any] = {"updated_at": started_at, "state_observations": {}}
        observations = snapshot["state_observations"]
        errors = []

        async def read(name: str, tool: str, arguments=None):
            result = await self.safe_tool(tool, arguments or {}, timeout_seconds=5.0,
                                          via="dashboard_current_state")
            payload = compact_tool_payload(result)
            ok = (result.get("ok") is True and isinstance(payload, dict)
                  and not payload.get("isError") and payload.get("ok") is not False
                  and not payload.get("error"))
            observation = {"status": "fresh" if ok else "degraded", "source": tool,
                           "observed_at": datetime.now(timezone.utc).isoformat()}
            if ok:
                snapshot[name] = payload
            else:
                error = str(result.get("error") or (payload.get("error") if isinstance(payload, dict) else None)
                            or "Invalid state readout")
                observation["error"] = error
                errors.append(f"{tool}: {error}")
            observations[name] = observation
            return payload if ok else None

        if not self.mcp.running:
            snapshot["runtime"] = {"system": {"loaded": False}}
            snapshot["mcp_running"] = False
            observations["runtime"] = {"status": "fresh", "source": "dashboard_mcp_lifecycle",
                                       "observed_at": started_at}
        else:
            snapshot["mcp_running"] = True
            runtime = await read("runtime", "runtime_status")
            system = find_named_mapping(runtime, "system")
            # A failed runtime read must not resurrect cached state or prevent
            # independent surfaces from reporting their own fresh observations.
            loaded = system.get("loaded") if isinstance(system, dict) else None
            if loaded is not False:
                await asyncio.gather(
                    read("state", "state_summary"),
                    read("voltage", "matrix_voltage_status"),
                    read("execution", "execution_status_summary", {"include_visualizers": True}),
                    read("registered", "droplets_summary", {"detail": "full", "active_only": False}),
                    read("plan", "plan_summary", {"detail": "full"}),
                    read("temperature_routine", "temperature_routine_status"),
                )
                state = snapshot.get("state")
                voltage = snapshot.get("voltage")
                # Carry voltage failures explicitly; never substitute configured
                # voltage for measured channel values.
                if observations.get("voltage", {}).get("status") != "fresh":
                    voltage = {"ok": False, "error": observations["voltage"].get("error")}
                snapshot["state"] = attach_matrix_voltage_status(state, voltage)
                execution = snapshot.get("execution") or {}
                if isinstance(execution.get("visualizers"), dict):
                    snapshot["visualizers"] = execution["visualizers"]
                    observations["visualizers"] = observations["execution"]
                if "registered" in snapshot:
                    snapshot["registered"] = {"droplets": snapshot["registered"]}
                if "plan" in snapshot:
                    snapshot["plan"] = {"plan": snapshot["plan"]}
            snapshot["plan_observation"] = observations.get("plan")
        snapshot["live_poll_degraded"] = bool(errors)
        snapshot["live_poll_error"] = "; ".join(errors) if errors else None
        snapshot["updated_at"] = datetime.now(timezone.utc).isoformat()
        return snapshot

    _BOXMINI_INITIALIZATION_PHASES = (
        ("BOXMini initialization started", 5, "Starting BoxMini initialization"),
        ("Initializing serial connections", 18, "Initializing serial connections"),
        ("Serial connections initialized successfully", 28, "Serial connections ready"),
        ("Electrode matrix initialized", 42, "Initializing electrode matrix"),
        ("XY Stage initialized", 54, "Initializing XY stage"),
        ("Camera initialized", 64, "Initializing camera"),
        ("Microscope initialized", 73, "Initializing microscope"),
        ("Light initialized", 81, "Initializing lights"),
        ("Front panel initialized", 86, "Initializing front panel"),
        ("MatrixVisualizer initialized", 91, "Initializing matrix visualizer"),
        ("StreamerVisualizer initialized", 95, "Initializing live streamer"),
        ("BOXMini initialized successfully", 100, "BoxMini initialized successfully"),
    )

    async def _broadcast_initialization_progress(self, *, tool: str, status: str, percent: int, phase: str, message: str | None = None) -> None:
        """Send ephemeral hardware initialization progress to connected dashboards.

        DropLogic emits the authoritative phase messages through its logger.  The
        dashboard tails the MCP stderr log while the synchronous MCP call is in
        flight, so the progress bar reflects real initialization work without
        adding a second hardware protocol or persisting noisy log lines.
        """
        try:
            await self.broadcast_json({
                "type": "initialization_progress",
                "tool": tool,
                "status": status,
                "percent": int(max(0, min(100, percent))),
                "phase": phase,
                "message": message or phase,
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception:
            # Progress is observational only and must never turn a successful
            # hardware call into a failed tool result.
            return

    async def _tail_initialization_progress(self, tool: str) -> None:
        path_value = getattr(self.mcp, "errlog_path", None)
        if not path_value:
            return
        path = Path(path_value)
        try:
            offset = path.stat().st_size if path.exists() else 0
        except OSError:
            offset = 0
        seen: set[str] = set()
        await self._broadcast_initialization_progress(
            tool=tool, status="starting", percent=2,
            phase="Starting BoxMini initialization…",
        )
        try:
            while True:
                try:
                    with path.open("rb") as handle:
                        handle.seek(offset)
                        payload = handle.read()
                        offset = handle.tell()
                except OSError:
                    payload = b""
                if payload:
                    for raw_line in payload.decode("utf-8", errors="replace").splitlines():
                        line = raw_line.strip()
                        if not line:
                            continue
                        for marker, percent, phase in self._BOXMINI_INITIALIZATION_PHASES:
                            if marker in line and marker not in seen:
                                seen.add(marker)
                                await self._broadcast_initialization_progress(
                                    tool=tool, status="loading", percent=percent,
                                    phase=phase, message=line,
                                )
                                break
                await asyncio.sleep(0.08)
        except asyncio.CancelledError:
            raise

    async def _finish_initialization_progress(self, tool: str, result: Any) -> None:
        nested = result.get("result") if isinstance(result, dict) else None
        failed = isinstance(result, dict) and (
            result.get("ok") is False or result.get("error")
            or (isinstance(nested, dict) and (nested.get("ok") is False or nested.get("error")))
        )
        if failed:
            phase = str(
                result.get("error")
                or (nested.get("error") if isinstance(nested, dict) else None)
                or "BoxMini initialization failed"
            )
            await self._broadcast_initialization_progress(
                tool=tool, status="error", percent=0, phase=phase,
            )
        else:
            await self._broadcast_initialization_progress(
                tool=tool, status="success", percent=100,
                phase="BoxMini initialized successfully",
            )

    async def _call_mcp_timed_with_initialization_progress(
        self, tool: str, arguments: dict[str, Any], *, timeout_seconds: float | None = None
    ) -> tuple[Any, dict[str, float]]:
        progress_task = None
        if tool in {"load_system", "restart_system"}:
            progress_task = asyncio.create_task(self._tail_initialization_progress(tool))
        try:
            result, timing = await self.mcp.call_tool_timed(
                tool, arguments, read_timeout_seconds=timeout_seconds,
            )
            if progress_task is not None:
                await self._finish_initialization_progress(tool, {"ok": True, "result": result})
            return result, timing
        except Exception as exc:
            if progress_task is not None:
                await self._finish_initialization_progress(tool, {"ok": False, "error": str(exc)})
            raise
        finally:
            if progress_task is not None:
                progress_task.cancel()
                try:
                    await progress_task
                except asyncio.CancelledError:
                    pass
    def streamer_snapshots_requested(self) -> bool:
        clients = getattr(self, "_streamer_snapshot_clients", None)
        if clients is not None:
            return bool(clients)
        return bool(getattr(self, "_streamer_snapshot_requested", False))

    def ensure_live_polling(self) -> None:
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self.live_poll_loop())
        if getattr(self, "_stream_task", None) is None or self._stream_task.done():
            self._stream_task = asyncio.create_task(self.streamer_frame_loop())
        if getattr(self, "_scene_task", None) is None or self._scene_task.done():
            self._scene_task = asyncio.create_task(self.scene_snapshot_loop())
        if getattr(self, "_stage_task", None) is None or self._stage_task.done():
            self._stage_task = asyncio.create_task(self.stage_readback_loop())

    async def stop_live_polling(self) -> None:
        tasks = [
            self._poll_task,
            getattr(self, "_stream_task", None),
            getattr(self, "_scene_task", None),
            getattr(self, "_stage_task", None),
        ]
        self._poll_task = None
        self._stream_task = None
        self._scene_task = None
        self._stage_task = None
        for task in tasks:
            if task is None or task.done():
                continue
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        executor = getattr(self, "_stage_read_executor", None)
        self._stage_read_executor = None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    async def live_poll_loop(self) -> None:
        last_state_poll = 0.0
        while self.mcp.running:
            try:
                now = time.monotonic()
                include_state = (
                    not self.live
                    or now - last_state_poll >= max(0.1, self.config.live_state_interval_seconds)
                )
                live = await self.collect_live_snapshot(
                    include_state=include_state,
                    include_streamer_frame=False,
                    prefer_scene_file=True,
                )
                if include_state:
                    last_state_poll = now
                live = self.merge_newer_live_frames(live, self.live or {})
                self.live = live
                if include_state:
                    await self.record_live_temperature_sample(live)
                outbound = live
                if getattr(self, "_direct_stream_available", False) and not self.streamer_snapshots_requested():
                    frames = dict(live.get("frames") or {})
                    frames.pop("streamer", None)
                    outbound = {**live, "frames": frames}
                if isinstance(outbound.get("scene"), dict) and outbound["scene"].get("available"):
                    await self.broadcast_live_json({
                        "type": "live_state",
                        "live": {key: outbound.get(key) for key in (
                            "updated_at", "runtime", "state", "visualizers", "plan", "plan_observation",
                            "live_poll_degraded", "live_poll_error"
                        )},
                    })
                else:
                    await self.broadcast_live_json({"type": "live", "live": outbound})
            except Exception as exc:
                await self.record_live_loop_error("live_poll_error", exc)
            await asyncio.sleep(max(0.05, self.config.live_frame_interval_seconds))

    async def streamer_frame_loop(self) -> None:
        while self.mcp.running:
            started = time.monotonic()
            try:
                if (
                    getattr(self, "_direct_stream_available", False)
                    and not self.streamer_snapshots_requested()
                ):
                    await asyncio.sleep(max(0.2, float(getattr(self.config, "live_state_interval_seconds", 1.0))))
                    continue
                frame = await self.collect_streamer_frame()
                previous = (self.live.get("frames") or {}).get("streamer") if isinstance(self.live, dict) else None
                if frame is not previous:
                    self.live = self.merge_live_frame(self.live or {}, "streamer", frame)
                    await self.broadcast_live_json(
                        {
                            "type": "live_frame",
                            "visualizer": "streamer",
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                            "sequence": live_frame_sequence(frame),
                            "frame": frame,
                        }
                    )
            except Exception as exc:
                await self.record_live_loop_error("live_stream_error", exc)
            elapsed = time.monotonic() - started
            interval = max(0.05, float(getattr(self.config, "live_streamer_interval_seconds", 0.12)))
            await asyncio.sleep(max(0.01, interval - elapsed))

    async def scene_snapshot_loop(self) -> None:
        last_key = ""
        loop_started_at = time.time()
        self._scene_snapshot_loop_started_at = loop_started_at
        while self.mcp.running:
            started = time.monotonic()
            try:
                runtime = self.live.get("runtime") if isinstance(self.live, dict) else None
                runtime_session_id = live_runtime_session_id(runtime)
                scene = await self.read_dashboard_scene_snapshot_async(runtime_session_id=runtime_session_id)
                if (
                    runtime_session_id
                    and isinstance(scene, dict)
                    and scene.get("reason") == "scene_session_mismatch"
                ):
                    fresh_scene = await self.read_dashboard_scene_snapshot_async(runtime_session_id=None)
                    state_interval = number_or_none(getattr(self.config, "live_state_interval_seconds", 1.0))
                    max_age = max(
                        LIVE_SCENE_SESSION_FALLBACK_MAX_AGE_SECONDS,
                        4.0 * max(0.0, state_interval if state_interval is not None else 1.0),
                    )
                    if scene_session_mismatch_fallback_is_fresh(
                        fresh_scene,
                        runtime=runtime,
                        runtime_session_id=runtime_session_id,
                        loop_started_at=loop_started_at,
                        max_age_seconds=max_age,
                    ):
                        fresh_scene = dict(fresh_scene)
                        fresh_scene["dashboard_live_session_fallback"] = True
                        scene = fresh_scene
                if isinstance(scene, dict) and scene.get("available"):
                    key = scene_snapshot_key(scene)
                    if key and key != last_key:
                        last_key = key
                        scene = await asyncio.to_thread(
                            self.compact_live_scene, self.annotate_live_scene(scene)
                        )
                        self.live = self.merge_live_scene(self.live or {}, scene)
                        await self.broadcast_live_json(
                            {
                                "type": "live_scene",
                                "updated_at": datetime.now(timezone.utc).isoformat(),
                                "sequence": live_scene_sequence(scene),
                                "runtime": self.live.get("runtime"),
                                "state": self.live.get("state"),
                                "visualizers": self.live.get("visualizers"),
                                "scene": scene,
                            }
                        )
            except Exception as exc:
                await self.record_live_loop_error("live_scene_error", exc)
            elapsed = time.monotonic() - started
            interval = max(0.05, float(getattr(self.config, "live_scene_interval_seconds", 0.05)))
            await asyncio.sleep(max(0.01, interval - elapsed))

    def scene_environment(self) -> dict:
        # The producer keeps its launch-time scene path until an explicit
        # MCP restart. Saving folders must not disconnect the live consumer.
        mcp = getattr(self, "mcp", None)
        launched = getattr(mcp, "launch_env", None)
        if isinstance(launched, dict) and getattr(mcp, "running", False):
            return launched
        return self.config.mcp.env

    async def stage_readback_loop(self) -> None:
        scene_path = Path(self.scene_environment()["DROPLOGIC_DASHBOARD_SCENE_PATH"])
        stage_path = scene_path.with_name("stage_readback.json")
        last_readback_key = None
        while self.mcp.running:
            started = time.monotonic()
            try:
                readback = await self.read_stage_readback_async(stage_path)
                runtime = self.live.get("runtime") if isinstance(self.live, dict) else None
                session_id = live_runtime_session_id(runtime)
                if self.valid_stage_readback(readback, session_id):
                    readback_key = (session_id, readback["observed_at"])
                else:
                    readback_key = None
                if readback_key is not None and readback_key != last_readback_key:
                    last_readback_key = readback_key
                    payload = {"type": "stage_readback", "readback": readback}
                    if getattr(self, "stage_clients", None):
                        await self.broadcast_stage_json(payload, timeout_seconds=0.015)
                    else:
                        # Keep older /live-only dashboards functional until
                        # their dedicated /stage socket is connected.
                        await self.broadcast_live_json(payload, timeout_seconds=0.08)
            except Exception as exc:
                await self.record_live_loop_error("stage_readback_error", exc)
            await asyncio.sleep(max(0.001, 0.02 - (time.monotonic() - started)))

    @staticmethod
    def read_stage_readback_file(path: Path) -> dict[str, Any]:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    async def read_stage_readback_async(self, path: Path) -> dict[str, Any]:
        executor = getattr(self, "_stage_read_executor", None)
        if executor is None:
            executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dashboard-stage-read")
            self._stage_read_executor = executor
        return await asyncio.get_running_loop().run_in_executor(
            executor, self.read_stage_readback_file, path
        )

    async def send_current_stage_readback(self, websocket: Any) -> None:
        scene_path = self.scene_environment().get("DROPLOGIC_DASHBOARD_SCENE_PATH")
        if not scene_path or not isinstance(self.live, dict):
            return
        session_id = live_runtime_session_id(self.live.get("runtime"))
        stage_path = Path(scene_path).with_name("stage_readback.json")
        readback = await self.read_stage_readback_async(stage_path)
        if self.valid_stage_readback(readback, session_id):
            await self.safe_send(
                websocket,
                {"type": "stage_readback", "readback": readback},
                timeout_seconds=0.015,
            )

    @staticmethod
    def valid_stage_readback(readback: Any, session_id: str | None) -> bool:
        if not isinstance(readback, dict) or not session_id or readback.get("session_id") != session_id:
            return False
        position = readback.get("position")
        if not isinstance(position, dict) or any(number_or_none(position.get(axis)) is None for axis in ("X", "Y", "Z")):
            return False
        observed_at = number_or_none(readback.get("observed_at"))
        started_at = number_or_none(readback.get("read_started_at"))
        freshness_origin = started_at if started_at is not None else observed_at
        now = time.time()
        return (
            observed_at is not None
            and freshness_origin is not None
            and freshness_origin <= observed_at <= now
            and 0 <= now - freshness_origin <= 0.1
        )

    async def record_live_loop_error(self, event_type: str, exc: Exception) -> None:
        message = str(exc)
        now = time.monotonic()
        states = getattr(self, "_live_loop_error_states", None)
        if not isinstance(states, dict):
            states = {}
            self._live_loop_error_states = states
        key = (event_type, message)
        state = states.get(key) or {"count": 0, "last_emit": 0.0, "emitted": False}
        state["count"] = int(state.get("count") or 0) + 1
        elapsed = now - float(state.get("last_emit") or 0.0)
        if not state.get("emitted") or elapsed >= 10.0:
            suppressed = max(0, state["count"] - 1)
            await self.record(
                event_type,
                level="warning",
                message=message,
                suppressed_repeats=suppressed,
                error_traceback="".join(
                    traceback_module.format_exception(type(exc), exc, exc.__traceback__, limit=8)
                ),
            )
            state["count"] = 0
            state["last_emit"] = now
            state["emitted"] = True
        states[key] = state

    @staticmethod
    def _live_plan_mapping(value: Any) -> dict[str, Any] | None:
        """Find a DropLogic plan payload in a scene or plan-summary envelope."""
        if not isinstance(value, dict):
            return None
        candidates = [
            value,
            value.get("plan"),
            value.get("value"),
            value.get("result"),
            value.get("structuredContent"),
        ]
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            nested = candidate.get("plan")
            if isinstance(nested, dict):
                return nested
            if any(key in candidate for key in (
                "available", "frame_count", "total_frames", "planning_success",
                "events", "event_index", "recent_events", "actions", "tasks",
            )):
                return candidate
        return None

    @classmethod
    def _live_plan_index_complete(cls, value: Any) -> bool:
        """Whether a plan contains enough metadata to build its task index.

        A frame count without events/tasks is intentionally incomplete. This is
        the case produced when the UI has not started timeline recording or when
        a sparse scene omitted the plan tail.
        """
        plan = cls._live_plan_mapping(value)
        if not isinstance(plan, dict):
            return False
        if plan.get("available") is False:
            # DropLogic explicitly reports that no plan exists. That is a
            # complete empty observation, unlike a missing plan object.
            return True
        total = plan.get("frame_count", plan.get("total_frames"))
        if isinstance(total, bool) or not isinstance(total, (int, float)):
            return False
        if total < 0:
            return False
        sources = ("events", "event_index", "recent_events", "actions", "tasks")
        source = next((key for key in sources if isinstance(plan.get(key), list)), None)
        if source is None:
            return total == 0
        # ``events_sampled`` means this host fetched the full plan and bounded
        # only the copy kept in the live snapshot. The task index is still a
        # valid current observation; ``events_omitted`` remains visible so the
        # model knows that older descriptions are outside the compact window.
        if plan.get("events_sampled") is True:
            return True
        return not bool(plan.get("events_omitted"))

    @staticmethod
    def _compact_live_plan_payload(value: Any) -> dict[str, Any] | None:
        """Bound a plan-summary result before storing it in the live snapshot."""
        plan = LiveSnapshotMixin._live_plan_mapping(value)
        if not isinstance(plan, dict):
            return None
        compact: dict[str, Any] = {}
        for key in (
            "available", "plan_id", "frame_count", "total_frames", "planning_success",
            "active_droplet_ids", "targets_reached", "event_count", "conflicts_resolved",
            "transport_warnings", "error", "message", "reason",
        ):
            if key in plan:
                compact[key] = plan[key]
        for key in ("events", "event_index", "recent_events", "actions", "tasks"):
            items = plan.get(key)
            if not isinstance(items, list):
                continue
            compact[key] = items[-LIVE_PLAN_EVENT_SAMPLE_LIMIT:]
            if len(items) > LIVE_PLAN_EVENT_SAMPLE_LIMIT:
                compact["events_omitted"] = max(
                    int(plan.get("events_omitted") or 0),
                    len(items) - LIVE_PLAN_EVENT_SAMPLE_LIMIT,
                )
                if not plan.get("events_omitted"):
                    compact["events_sampled"] = True
            break
        if "events_omitted" in plan and "events_omitted" not in compact:
            compact["events_omitted"] = plan["events_omitted"]
        # Always wrap the value under plan so the context builder can distinguish
        # it from the observation metadata.
        return {"plan": compact}

    async def refresh_live_plan_observation(
        self,
        scene: dict[str, Any] | None,
        previous: dict[str, Any],
        *,
        force: bool = False,
    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """Refresh DropLogic's logical plan before a model sees CURRENT_STATE.

        This is a host-side read-only MCP call. It never records an agent tool
        call and never promotes the reply into causal history. A complete scene
        plan is reused; an absent or incomplete plan triggers ``plan_summary``.
        """
        previous_plan = previous.get("plan") if isinstance(previous, dict) else None
        previous_observation = previous.get("plan_observation") if isinstance(previous, dict) else None
        scene_plan = self._live_plan_mapping(scene)
        previous_complete = self._live_plan_index_complete(previous_plan)
        scene_complete = self._live_plan_index_complete(scene_plan)
        now = time.monotonic()
        previous_polled = number_or_none(
            previous_observation.get("polled_monotonic")
            if isinstance(previous_observation, dict) else None
        )
        if not force and (scene_complete or (previous_complete and scene_plan is not None)):
            if isinstance(previous_observation, dict):
                return previous_plan, previous_observation
            return previous_plan, {
                "status": "fresh" if scene_complete else "unknown",
                "source": "dashboard_live_snapshot:scene_plan",
                "observed_at": datetime.now(timezone.utc).isoformat() if scene_complete else None,
                "degraded": not scene_complete,
            }
        if not force and previous_polled is not None and now - previous_polled < LIVE_PLAN_POLL_MIN_INTERVAL_SECONDS:
            if isinstance(previous_observation, dict):
                return previous_plan, previous_observation
        started = time.monotonic()
        captured_at = datetime.now(timezone.utc).isoformat()
        result = await self.safe_tool(
            "plan_summary",
            {"detail": "full"},
            timeout_seconds=LIVE_PLAN_SUMMARY_TIMEOUT_SECONDS,
            via="dashboard_live_poll",
        )
        elapsed = round(max(0.0, time.monotonic() - started), 3)
        payload = compact_tool_payload(result)
        compact = self._compact_live_plan_payload(payload)
        ok = bool(result.get("ok")) and isinstance(compact, dict)
        error = None
        if not ok:
            error = str(result.get("error") or "DropLogic plan_summary did not return a plan")
        observation = {
            "status": "fresh" if ok else "degraded",
            "source": "dashboard_live_poll:plan_summary",
            "observed_at": captured_at,
            "polled_monotonic": now,
            "elapsed_seconds": elapsed,
            "degraded": not ok,
            "complete": bool(ok and self._live_plan_index_complete(compact)),
            "error": error,
        }
        if ok:
            compact["dashboard_live_captured_at"] = captured_at
            compact["dashboard_live_captured_ts"] = time.time()
            return compact, observation
        # Keep the old value for UI continuity, but its observation is marked
        # degraded so CURRENT_STATE never treats it as a fresh poll.
        return previous_plan, observation

    async def collect_live_snapshot(
        self,
        include_state: bool = True,
        include_streamer_frame: bool = True,
        prefer_scene_file: bool = False,
        force_plan_refresh: bool = False,
    ) -> dict[str, Any]:
        previous = self.live or {}
        runtime = previous.get("runtime")
        state = previous.get("state")
        visualizer_status = previous.get("visualizers")
        scene = None
        if prefer_scene_file:
            cached_scene = previous.get("scene") if isinstance(previous.get("scene"), dict) else None
            cached_mtime = number_or_none(cached_scene.get("dashboard_snapshot_mtime")) if cached_scene else None
            if (
                cached_scene and cached_scene.get("available")
                and cached_mtime is not None
                and (
                    not live_runtime_session_id(runtime)
                    or scene_session_id(cached_scene) == live_runtime_session_id(runtime)
                )
                and 0 <= time.time() - cached_mtime <= self.live_scene_snapshot_max_age_seconds()
            ):
                scene = cached_scene
            else:
                scene = await self.read_dashboard_scene_snapshot_async(
                    runtime_session_id=live_runtime_session_id(runtime),
                )
        if include_state:
            runtime_result = None
            runtime_captured_ts = time.time()
            runtime_captured_at = datetime.now(timezone.utc).isoformat()
            if isinstance(scene, dict) and scene.get("available"):
                runtime = scene.get("runtime") if isinstance(scene.get("runtime"), dict) else runtime
                state = scene.get("state") if isinstance(scene.get("state"), dict) else state
                visualizer_status = scene.get("visualizers") if isinstance(scene.get("visualizers"), dict) else visualizer_status
            else:
                runtime_result = await self.safe_tool("runtime_status", timeout_seconds=3.0)
                runtime = compact_tool_payload(runtime_result)
                if not runtime_result.get("ok"):
                    return {
                        **previous,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                        "runtime": runtime,
                        "live_poll_degraded": True,
                        "live_poll_error": runtime_result.get("error"),
                    }
                state = compact_tool_payload(await self.safe_tool("state_summary", timeout_seconds=3.0))
                voltage_status = compact_tool_payload(await self.safe_tool("matrix_voltage_status", timeout_seconds=3.0))
                state = attach_matrix_voltage_status(state, voltage_status)
                visualizer_status = compact_tool_payload(await self.safe_tool("visualizer_status", timeout_seconds=3.0))
            if isinstance(runtime, dict):
                runtime = dict(runtime)
                runtime["dashboard_live_captured_at"] = runtime_captured_at
                runtime["dashboard_live_captured_ts"] = runtime_captured_ts
                if isinstance(runtime_result, dict) and runtime_result.get("dashboard_timing"):
                    runtime["dashboard_live_tool_timing"] = runtime_result["dashboard_timing"]
            self._direct_stream_available = streamer_direct_stream_available(visualizer_status)
        if not (isinstance(scene, dict) and scene.get("available")):
            scene = await self.safe_dashboard_scene(
                prefer_file=prefer_scene_file,
                runtime=runtime,
            )
        scene = self.compact_live_scene(scene)
        if include_state or force_plan_refresh:
            plan_payload, plan_observation = await self.refresh_live_plan_observation(
                scene, previous, force=force_plan_refresh,
            )
        else:
            plan_payload = previous.get("plan")
            plan_observation = previous.get("plan_observation")

        streamer_options = getattr(self, "streamer_frame_options", {}) or {}
        streamer_full_resolution = bool(streamer_options.get("full_resolution"))
        streamer_max_width = None if streamer_full_resolution else int(streamer_options.get("max_width") or 720)
        streamer_max_height = None if streamer_full_resolution else int(streamer_options.get("max_height") or 460)
        previous_frames = previous.get("frames") if isinstance(previous.get("frames"), dict) else {}
        streamer_frame = previous_frames.get("streamer")
        snapshot_requested = self.streamer_snapshots_requested()
        if include_streamer_frame and (
            not getattr(self, "_direct_stream_available", False) or snapshot_requested
        ):
            streamer_frame = self.annotate_live_frame("streamer", await self.safe_frame(
                "streamer",
                "snapshot",
                max_width=streamer_max_width,
                max_height=streamer_max_height,
                image_quality=72,
            ))
        matrix_frame = previous_frames.get("matrix")
        if not (isinstance(scene, dict) and scene.get("available")):
            matrix_frame = self.annotate_live_frame(
                "matrix",
                await self.safe_frame("matrix", "snapshot", max_width=520, max_height=360),
            )
        frames = {
            "matrix": matrix_frame,
            "streamer": streamer_frame,
        }
        snapshot = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "runtime": runtime,
            "state": state,
            "visualizers": visualizer_status,
            "scene": scene,
            # This is a dashboard-owned read-only observation. It is deliberately
            # separate from the agent event log and LATEST_TOOL_RESULT. The
            # context builder consumes it only when the observation is fresh.
            "plan": plan_payload,
            "plan_observation": plan_observation,
            "frames": frames,
        }
        return self.merge_newer_live_frames(snapshot, self.live or {})

    async def collect_streamer_frame(self) -> dict[str, Any]:
        streamer_options = getattr(self, "streamer_frame_options", {}) or {}
        streamer_full_resolution = bool(streamer_options.get("full_resolution"))
        streamer_max_width = None if streamer_full_resolution else int(streamer_options.get("max_width") or 720)
        streamer_max_height = None if streamer_full_resolution else int(streamer_options.get("max_height") or 460)
        return self.annotate_live_frame("streamer", await self.safe_frame(
            "streamer",
            "snapshot",
            max_width=streamer_max_width,
            max_height=streamer_max_height,
            image_quality=72,
        ))

    @staticmethod
    def merge_live_frame(live: dict[str, Any], visualizer: str, frame: dict[str, Any]) -> dict[str, Any]:
        next_live = dict(live or {})
        frames = dict(next_live.get("frames") or {})
        frames[visualizer] = frame
        next_live["frames"] = frames
        next_live["updated_at"] = datetime.now(timezone.utc).isoformat()
        return next_live

    def merge_live_scene(self, live: dict[str, Any], scene: dict[str, Any]) -> dict[str, Any]:
        next_live = dict(live or {})
        compact_scene = self.compact_live_scene(scene)
        next_live["scene"] = compact_scene
        runtime = compact_scene.get("runtime") if isinstance(compact_scene.get("runtime"), dict) else next_live.get("runtime")
        runtime = runtime_with_scene_session(runtime, compact_scene)
        if runtime is not None:
            next_live["runtime"] = runtime
        if isinstance(compact_scene.get("state"), dict):
            next_live["state"] = compact_scene["state"]
        if isinstance(compact_scene.get("visualizers"), dict):
            next_live["visualizers"] = compact_scene["visualizers"]
        next_live["updated_at"] = datetime.now(timezone.utc).isoformat()
        return next_live

    def next_live_sequence(self, channel: str) -> int:
        sequences = getattr(self, "_live_frame_sequences", None)
        if not isinstance(sequences, dict):
            sequences = {}
            self._live_frame_sequences = sequences
        next_value = int(sequences.get(channel, 0)) + 1
        sequences[channel] = next_value
        return next_value

    def annotate_live_frame(self, visualizer: str, frame: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(frame, dict):
            return frame
        frame_id = frame.get("frame_id")
        source_sequence = frame.get("source_sequence")
        previous = ((self.live or {}).get("frames") or {}).get(visualizer) if isinstance(self.live, dict) else None
        if (
            frame_id is not None and source_sequence is not None
            and isinstance(previous, dict)
            and previous.get("frame_id") == frame_id
            and previous.get("source_sequence") == source_sequence
            and previous.get("base64")
        ):
            return previous
        sequence = self.next_live_sequence(f"frame:{visualizer}")
        captured_at = datetime.now(timezone.utc).isoformat()
        annotated = dict(frame)
        metadata = {
            "visualizer": visualizer,
            "sequence": sequence,
            "captured_at": captured_at,
            "emitted_at": captured_at,
        }
        annotated["dashboard_live"] = metadata
        annotated["dashboard_live_sequence"] = sequence
        annotated["dashboard_live_captured_at"] = captured_at
        annotated["dashboard_live_visualizer"] = visualizer
        return annotated

    def annotate_live_scene(self, scene: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(scene, dict):
            return scene
        sequence = self.next_live_sequence("scene:matrix")
        captured_at = datetime.now(timezone.utc).isoformat()
        annotated = dict(scene)
        session_id = scene_session_id(annotated)
        if session_id and not annotated.get("session_id"):
            annotated["session_id"] = session_id
        annotated["dashboard_live"] = {
            "visualizer": "matrix",
            "sequence": sequence,
            "captured_at": captured_at,
            "emitted_at": captured_at,
        }
        annotated["dashboard_live_sequence"] = sequence
        annotated["dashboard_live_captured_at"] = captured_at
        return annotated

    def merge_newer_live_frames(self, incoming: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(incoming, dict):
            return incoming
        incoming_frames = incoming.get("frames") if isinstance(incoming.get("frames"), dict) else {}
        current_frames = current.get("frames") if isinstance(current.get("frames"), dict) else {}
        if not incoming_frames or not current_frames:
            return incoming
        merged = dict(incoming_frames)
        for visualizer, current_frame in current_frames.items():
            incoming_frame = merged.get(visualizer)
            if incoming_frame is None:
                merged[visualizer] = current_frame
                continue
            if live_frame_is_newer(current_frame, incoming_frame):
                merged[visualizer] = current_frame
        next_live = dict(incoming)
        next_live["frames"] = merged
        return next_live

    def compact_live_scene(self, scene: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(scene, dict):
            return scene
        timeline = scene.get("timeline")
        if not isinstance(timeline, dict):
            return scene
        if timeline.get("live_frames_compacted") is True:
            return scene
        frames = timeline.get("frames")
        if not isinstance(frames, list) or not frames:
            return scene
        heavy = len(frames) > 80 or len(json.dumps(frames, ensure_ascii=True)) > 160_000
        if not heavy:
            return scene
        indexed_frames = live_timeline_indexed_frames(frames)
        focused_frame = live_timeline_focus_frame(scene)
        frame_indices = live_timeline_sample_indices(
            indexed_frames,
            focused_frame=focused_frame,
            limit=LIVE_TIMELINE_FRAME_SAMPLE_LIMIT,
            focus_window=LIVE_TIMELINE_FRAME_FOCUS_WINDOW,
        )
        frame_lookup = {index: frame for index, frame in indexed_frames}
        compact_frames = [
            compact_live_timeline_frame(frame_lookup[index], fallback_index=index)
            for index in frame_indices
            if index in frame_lookup
        ]
        compact_timeline = dict(timeline)
        compact_timeline["frames"] = compact_frames
        compact_timeline["frames_compact"] = True
        compact_timeline["live_frames_compacted"] = True
        compact_timeline["live_frames_sampled"] = len(compact_frames) < len(indexed_frames)
        compact_timeline["live_frame_count"] = len(indexed_frames)
        compact_timeline["live_frames_sent"] = len(compact_frames)
        compact_timeline["live_frames_omitted"] = max(0, len(indexed_frames) - len(compact_frames))
        compact_timeline["live_frame_sample_limit"] = LIVE_TIMELINE_FRAME_SAMPLE_LIMIT
        compact_timeline["live_frame_focus"] = focused_frame
        compact_timeline["live_frame_lookup"] = "exact_index"
        if focused_frame is not None:
            compact_timeline["live_frame_focus_window"] = [
                max(0, focused_frame - LIVE_TIMELINE_FRAME_FOCUS_WINDOW),
                focused_frame + LIVE_TIMELINE_FRAME_FOCUS_WINDOW,
            ]
        compact_timeline["live_omitted_frame_details"] = True
        compact_timeline["encoding"] = "sampled_compact_frame_index"
        compact_timeline["detailed_frame_limit"] = min(int(timeline.get("detailed_frame_limit") or 0) or 80, 80)
        compact_scene = dict(scene)
        compact_scene["timeline"] = compact_timeline
        return compact_scene

    async def record_live_temperature_sample(self, live: dict[str, Any]) -> None:
        state = unwrap_live_state(live.get("state"))
        measured = extract_live_temperature(state)
        target = extract_live_temperature_target(state)
        measured_valid = is_valid_live_temperature(measured)
        target_valid = is_valid_live_temperature_target(target)
        if not measured_valid and not target_valid:
            return

        now = time.time()
        previous = getattr(self, "_last_temperature_record", {}) or {}
        previous_at = number_or_none(previous.get("t")) or 0.0
        previous_measured = number_or_none(previous.get("measured_c"))
        previous_target = number_or_none(previous.get("target_c"))
        target_changed = (
            target_valid
            and (
                previous_target is None
                or abs(float(target) - previous_target) > 0.02
            )
        )
        measured_changed = (
            measured_valid
            and (
                previous_measured is None
                or now - previous_at >= 5.0
                or target_changed
            )
        )
        if not measured_changed and not target_changed:
            return

        event = {
            "source": "live_poll",
            "state_updated_at": live.get("updated_at"),
        }
        if measured_valid:
            event["measured_c"] = round(float(measured), 4)
        if target_valid:
            event["target_c"] = round(float(target), 4)
        recorded = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "t": time.time(),
            "type": "temperature_sample",
            **event,
        }
        self.recorder.append_temperature_sample(recorded)
        await self.broadcast_event(recorded)
        self._last_temperature_record = {
            "t": now,
            "measured_c": float(measured) if measured_valid else previous_measured,
            "target_c": float(target) if target_valid else previous_target,
        }

    async def safe_tool(
        self,
        tool: str,
        arguments: dict[str, Any] | None = None,
        timeout_seconds: float | None = None,
        via: str = "automatic",
    ) -> dict[str, Any]:
        try:
            result, timing = await self._call_mcp_timed_with_initialization_progress(
                tool, arguments or {}, timeout_seconds=timeout_seconds,
            )
            payload = {
                "ok": True,
                "result": result,
                "dashboard_timing": timing,
                "provenance": tool_provenance({"via": via}),
            }
            return payload
        except Exception as exc:
            payload = {"ok": False, "error": str(exc),
                       "provenance": tool_provenance({"via": via})}
            return payload

    async def safe_dashboard_scene(
        self,
        prefer_file: bool = False,
        runtime: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        runtime_session_id = live_runtime_session_id(runtime)
        if live_runtime_system_loaded(runtime) is False:
            return {
                "available": False,
                "reason": "no_system_loaded",
                "system_loaded": False,
                "session_id": runtime_session_id,
            }
        if prefer_file:
            fallback = await self.read_dashboard_scene_snapshot_async(runtime_session_id=runtime_session_id)
            if fallback.get("available"):
                return fallback
        result = await self.safe_tool(
            "dashboard_scene",
            {"max_path_points": 256, "max_droplet_cells": 1024},
            timeout_seconds=LIVE_DASHBOARD_SCENE_TIMEOUT_SECONDS,
        )
        scene = compact_tool_payload(result)
        if isinstance(scene, dict) and "available" in scene:
            if runtime_session_id and scene_session_id(scene) not in {None, runtime_session_id}:
                scene = {
                    "available": False,
                    "reason": "scene_session_mismatch",
                    "session_id": scene_session_id(scene),
                    "runtime_session_id": runtime_session_id,
                }
            else:
                if runtime_session_id and not scene.get("session_id"):
                    scene = dict(scene)
                    scene["session_id"] = runtime_session_id
                if not scene.get("coordinate_mapping"):
                    mapping = self.dashboard_coordinate_mapping()
                    if mapping:
                        scene["coordinate_mapping"] = mapping
                scene = self.attach_cartridge_metadata(scene)
                scene["transport"] = "dashboard_scene_tool"
                if result.get("dashboard_timing"):
                    scene["dashboard_live_tool_timing"] = result["dashboard_timing"]
                return scene
        fallback = await self.read_dashboard_scene_snapshot_async(runtime_session_id=runtime_session_id)
        if fallback is scene:
            fallback = dict(fallback)
        fallback["tool_error"] = scene if isinstance(scene, dict) else result
        return fallback

    async def read_dashboard_scene_snapshot_async(
        self,
        runtime_session_id: str | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self.read_dashboard_scene_snapshot,
            runtime_session_id=runtime_session_id,
        )

    def read_dashboard_scene_snapshot(
        self,
        runtime_session_id: str | None = None,
    ) -> dict[str, Any]:
        path = self.scene_environment().get("DROPLOGIC_DASHBOARD_SCENE_PATH")
        if not path:
            return {"available": False, "reason": "scene_path_not_configured"}
        scene_path = Path(path)
        if not scene_path.is_file():
            return {"available": False, "reason": "scene_snapshot_not_ready"}
        last_error: Exception | None = None
        scene: Any = None
        snapshot_stat = None
        try:
            snapshot_stat = scene_path.stat()
            cache = getattr(self, "_scene_file_cache", None)
            if (
                isinstance(cache, dict)
                and cache.get("path") == scene_path
                and cache.get("mtime_ns") == snapshot_stat.st_mtime_ns
            ):
                cached_scene = cache.get("scene")
                snapshot_age = max(0.0, time.time() - snapshot_stat.st_mtime)
                if snapshot_age <= self.live_scene_snapshot_max_age_seconds():
                    if not runtime_session_id or scene_session_id(cached_scene) == runtime_session_id:
                        return {**cached_scene, "dashboard_snapshot_age_seconds": round(snapshot_age, 3)}
        except OSError:
            pass
        for attempt in range(4):
            try:
                snapshot_stat = scene_path.stat()
                with scene_path.open("r", encoding="utf-8") as handle:
                    scene = json.load(handle)
                last_error = None
                break
            except json.JSONDecodeError as exc:
                last_error = exc
                time.sleep(0.03 * (attempt + 1))
            except OSError as exc:
                last_error = exc
                time.sleep(0.03 * (attempt + 1))
        if last_error is not None:
            return {"available": False, "reason": "scene_snapshot_read_error", "error": str(last_error)}
        try:
            if not isinstance(scene, dict):
                return {"available": False, "reason": "scene_snapshot_invalid"}
            snapshot_session_id = scene_session_id(scene)
            if runtime_session_id and snapshot_session_id != runtime_session_id:
                return {
                    "available": False,
                    "reason": "scene_session_mismatch",
                    "session_id": snapshot_session_id,
                    "runtime_session_id": runtime_session_id,
                }
            if runtime_session_id and not scene.get("session_id"):
                scene["session_id"] = runtime_session_id
            if snapshot_stat is not None:
                scene["dashboard_snapshot_mtime"] = snapshot_stat.st_mtime
                scene["dashboard_snapshot_mtime_ns"] = snapshot_stat.st_mtime_ns
                snapshot_age = max(0.0, time.time() - snapshot_stat.st_mtime)
                scene["dashboard_snapshot_age_seconds"] = round(snapshot_age, 3)
                max_age = self.live_scene_snapshot_max_age_seconds()
                if snapshot_age > max_age:
                    return {
                        "available": False,
                        "reason": "scene_snapshot_stale",
                        "session_id": snapshot_session_id,
                        "runtime_session_id": runtime_session_id,
                        "dashboard_snapshot_mtime": snapshot_stat.st_mtime,
                        "dashboard_snapshot_mtime_ns": snapshot_stat.st_mtime_ns,
                        "dashboard_snapshot_age_seconds": round(snapshot_age, 3),
                        "dashboard_snapshot_max_age_seconds": max_age,
                    }
            if not scene.get("coordinate_mapping"):
                mapping = self.dashboard_coordinate_mapping()
                if mapping:
                    scene["coordinate_mapping"] = mapping
            scene = self.attach_cartridge_metadata(scene)
            scene["transport"] = "dashboard_scene_file"
            if snapshot_stat is not None:
                self._scene_file_cache = {
                    "path": scene_path,
                    "mtime_ns": snapshot_stat.st_mtime_ns,
                    "scene": scene,
                }
            return scene
        except Exception as exc:
            return {"available": False, "reason": "scene_snapshot_read_error", "error": str(exc)}

    def attach_cartridge_metadata(self, scene: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(scene, dict) or scene.get("cartridge"):
            return scene
        cartridge = self.load_cartridge_metadata()
        if not cartridge:
            return scene
        next_scene = dict(scene)
        next_scene["cartridge"] = cartridge
        return next_scene

    def load_cartridge_metadata(self) -> dict[str, Any] | None:
        candidates = [
            DROPLOGIC_ROOT / "droplogic" / "mcp" / "context" / "boxmini" / "cartridge.default.json",
            DROPLOGIC_ROOT / "droplogic" / "mcp" / "context" / "cartridge.default.json",
        ]
        for path in candidates:
            if not path.is_file():
                continue
            try:
                stat = path.stat()
                cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
                cached = getattr(self, "_cartridge_metadata_cache", None)
                if isinstance(cached, dict) and cached.get("key") == cache_key:
                    payload = cached.get("payload")
                    return payload if isinstance(payload, dict) else None
                with path.open("r", encoding="utf-8-sig") as handle:
                    payload = json.load(handle)
                if not isinstance(payload, dict):
                    return None
                self._cartridge_metadata_cache = {"key": cache_key, "payload": payload}
                return payload
            except Exception:
                continue
        return None

    def live_scene_snapshot_max_age_seconds(self) -> float:
        state_interval = number_or_none(getattr(self.config, "live_state_interval_seconds", 1.0))
        scene_interval = number_or_none(getattr(self.config, "live_scene_interval_seconds", 0.05))
        interval = max(
            0.0,
            state_interval if state_interval is not None else 1.0,
            scene_interval if scene_interval is not None else 0.05,
        )
        return max(LIVE_SCENE_SNAPSHOT_MAX_AGE_SECONDS, 6.0 * interval)

    def dashboard_coordinate_mapping(self) -> dict[str, Any] | None:
        config_path = DROPLOGIC_ROOT / "config.json"
        if not config_path.is_file():
            return None
        try:
            with config_path.open("r", encoding="utf-8") as handle:
                config = json.load(handle)
        except Exception:
            return None
        if not isinstance(config, dict):
            return None
        calibration = config.get("calibration")
        electrode_mapping = calibration.get("electrode_mapping") if isinstance(calibration, dict) else None
        chip_origin = calibration.get("chip_origin") if isinstance(calibration, dict) else None
        if not isinstance(electrode_mapping, dict) or not isinstance(chip_origin, dict):
            return None

        def number(value: Any, default: Any = None) -> Any:
            if value is None:
                return default
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                return default
            if parsed != parsed or parsed in {float("inf"), float("-inf")}:
                return default
            return int(parsed) if parsed.is_integer() else parsed

        def vector(values: Any) -> list[Any]:
            if not isinstance(values, list):
                return []
            parsed_values = []
            for item in values:
                parsed = number(item)
                if parsed is None:
                    return []
                parsed_values.append(parsed)
            return parsed_values

        origin = {
            axis: parsed
            for axis in ("X", "Y", "Z")
            if (parsed := number(chip_origin.get(axis, chip_origin.get(axis.lower())))) is not None
        }
        inter_row = vector(electrode_mapping.get("inter_row"))
        inter_column = vector(electrode_mapping.get("inter_column"))
        if "X" not in origin or "Y" not in origin or len(inter_row) < 2 or len(inter_column) < 2:
            return None

        electrode_config = config.get("electrode_matrix")
        matrix_shape = None
        if isinstance(electrode_config, dict):
            rows = number(electrode_config.get("rows"))
            columns = number(electrode_config.get("columns"))
            if rows is not None and columns is not None:
                matrix_shape = [int(rows), int(columns)]

        return {
            "kind": "electrode_to_stage_affine",
            "units": "stage_steps",
            "origin_electrode": [0, 0],
            "matrix_shape": matrix_shape,
            "chip_origin": origin,
            "offset": {
                "X": number(electrode_mapping.get("offset_x"), 0),
                "Y": number(electrode_mapping.get("offset_y"), 0),
            },
            "inter_row": inter_row,
            "inter_column": inter_column,
            "source": "dashboard_config_fallback",
        }

    async def safe_frame(
        self,
        visualizer: str,
        frame_source: str,
        max_width: int | None,
        max_height: int | None,
        image_quality: int | None = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "visualizer": visualizer,
            "frame_source": frame_source,
            "image_format": "jpg",
            "include_base64": True,
            **({"image_quality": int(image_quality)} if image_quality is not None else {}),
        }
        if max_width is not None:
            arguments["max_width"] = max_width
        if max_height is not None:
            arguments["max_height"] = max_height
        result = await self.safe_tool(
            "visualizer_frame",
            arguments,
            timeout_seconds=LIVE_VISUALIZER_FRAME_TIMEOUT_SECONDS,
        )
        if not result.get("ok"):
            return result
        payload = image_payload_for_ui(result)
        if isinstance(payload, dict) and result.get("dashboard_timing"):
            payload = dict(payload)
            payload["dashboard_live_tool_timing"] = result["dashboard_timing"]
        return payload if isinstance(payload, dict) else {"ok": True, "result": payload}


def unwrap_live_state(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return payload
    roots = [
        payload.get("value"),
        get_path(payload, "result.value"),
        payload.get("result"),
        payload,
    ]
    return next((root for root in roots if isinstance(root, dict)), payload)


def live_frame_sequence(frame: Any) -> int | None:
    if not isinstance(frame, dict):
        return None
    roots = [
        frame,
        frame.get("dashboard_live"),
        frame.get("result") if isinstance(frame.get("result"), dict) else None,
    ]
    for root in roots:
        if not isinstance(root, dict):
            continue
        value = root.get("dashboard_live_sequence") or root.get("sequence")
        try:
            sequence = int(value)
        except (TypeError, ValueError):
            continue
        return sequence
    return None


def live_scene_sequence(scene: Any) -> int | None:
    return live_frame_sequence(scene)


def live_frame_captured_at(frame: Any) -> str:
    if not isinstance(frame, dict):
        return ""
    roots = [
        frame,
        frame.get("dashboard_live"),
        frame.get("result") if isinstance(frame.get("result"), dict) else None,
    ]
    for root in roots:
        if not isinstance(root, dict):
            continue
        value = root.get("dashboard_live_captured_at") or root.get("captured_at") or root.get("updated_at")
        if value:
            return str(value)
    return ""


def live_frame_is_newer(candidate: Any, baseline: Any) -> bool:
    candidate_sequence = live_frame_sequence(candidate)
    baseline_sequence = live_frame_sequence(baseline)
    if candidate_sequence is not None and baseline_sequence is not None:
        return candidate_sequence > baseline_sequence
    if candidate_sequence is not None and baseline_sequence is None:
        return True
    if candidate_sequence is None and baseline_sequence is not None:
        return False
    candidate_time = live_frame_captured_at(candidate)
    baseline_time = live_frame_captured_at(baseline)
    return bool(candidate_time and baseline_time and candidate_time > baseline_time)


def live_timeline_indexed_frames(frames: list[Any]) -> list[tuple[int, dict[str, Any]]]:
    indexed: dict[int, dict[str, Any]] = {}
    for position, frame in enumerate(frames):
        if not isinstance(frame, dict):
            continue
        explicit_index = number_or_none(frame.get("index"))
        index = int(explicit_index) if explicit_index is not None and explicit_index >= 0 else position
        indexed[index] = frame
    return sorted(indexed.items(), key=lambda item: item[0])


def live_timeline_focus_frame(scene: Any) -> int | None:
    if not isinstance(scene, dict):
        return None
    current_frame = number_or_none(get_path(scene, "executor.current_frame"))
    focus = first_number(
        get_path(scene, "frame.index"),
        get_path(scene, "executor.last_applied_frame.index"),
        get_path(scene, "executor.last_frame.index"),
        current_frame - 1 if current_frame is not None else None,
    )
    if focus is None or focus < 0:
        return None
    return int(focus)


def live_timeline_sample_indices(
    indexed_frames: list[tuple[int, dict[str, Any]]],
    focused_frame: int | None,
    limit: int,
    focus_window: int,
) -> list[int]:
    if limit <= 0:
        return []
    indices = [index for index, _frame in indexed_frames]
    if len(indices) <= limit:
        return indices
    keep: set[int] = set(indices[:LIVE_TIMELINE_EDGE_FRAME_COUNT])
    keep.update(indices[-LIVE_TIMELINE_EDGE_FRAME_COUNT:])
    if focused_frame is not None:
        start = max(0, focused_frame - max(0, focus_window))
        end = focused_frame + max(0, focus_window)
        keep.update(index for index in indices if start <= index <= end)
    remaining = max(0, limit - len(keep))
    if remaining > 0:
        step = max(1, (len(indices) + remaining - 1) // remaining)
        keep.update(indices[position] for position in range(0, len(indices), step))
    if len(keep) <= limit:
        return sorted(keep)
    prioritized = []
    if focused_frame is not None:
        prioritized.extend(sorted(keep, key=lambda index: (abs(index - focused_frame), index))[:limit])
    if len(prioritized) < limit:
        for index in sorted(keep):
            if index in prioritized:
                continue
            prioritized.append(index)
            if len(prioritized) >= limit:
                break
    return sorted(prioritized[:limit])


def compact_live_timeline_frame(frame: dict[str, Any], fallback_index: int) -> dict[str, Any]:
    explicit_index = number_or_none(frame.get("index"))
    active_droplet_ids = frame.get("active_droplet_ids") if isinstance(frame.get("active_droplet_ids"), list) else []
    compact: dict[str, Any] = {
        "index": int(explicit_index) if explicit_index is not None and explicit_index >= 0 else fallback_index,
        "event_id": frame.get("event_id"),
        "event_type": frame.get("event_type"),
        "active_droplet_ids": active_droplet_ids,
    }
    summary = compact_live_timeline_summary(frame.get("summary"), active_droplet_ids)
    if summary:
        compact["summary"] = summary
    return compact


def compact_live_timeline_summary(summary: Any, active_droplet_ids: list[Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    if isinstance(summary, dict):
        for key in ("active_count", "active_mask_sha256", "matrix_values_sha256"):
            if key in summary:
                compact[key] = summary.get(key)
    if "active_count" not in compact and active_droplet_ids:
        compact["active_count"] = len(active_droplet_ids)
    return compact


def attach_matrix_voltage_status(state_payload: Any, voltage_status: Any) -> Any:
    if not isinstance(state_payload, dict):
        return state_payload
    root = state_payload.get("value") if isinstance(state_payload.get("value"), dict) else state_payload
    if not isinstance(root, dict):
        return state_payload
    matrix = root.get("electrode_matrix")
    if not isinstance(matrix, dict):
        return state_payload

    next_state = dict(state_payload)
    next_root = dict(root)
    next_matrix = dict(matrix)
    next_matrix["voltage_status"] = normalize_matrix_voltage_status(voltage_status, matrix)
    next_root["electrode_matrix"] = next_matrix
    if isinstance(next_state.get("value"), dict):
        next_state["value"] = next_root
    else:
        next_state = next_root
    return next_state


def normalize_matrix_voltage_status(voltage_status: Any, matrix: dict[str, Any]) -> dict[str, Any]:
    if isinstance(voltage_status, dict):
        roots = [
            voltage_status,
            voltage_status.get("result"),
            get_path(voltage_status, "structuredContent"),
            get_path(voltage_status, "structuredContent.result"),
        ]
        for root in roots:
            if isinstance(root, dict) and (
                "values" in root or "voltage" in root or "display" in root
            ):
                return root
    fallback = matrix.get("initial_voltages")
    if fallback is None:
        fallback = matrix.get("voltage")
    values = normalize_voltage_values(fallback)
    all_equal = bool(values) and all(value == values[0] for value in values)
    if all_equal:
        display = f"{values[0]} V x{len(values)}"
    elif values:
        display = f"{'/'.join(str(value) for value in values)} V"
    else:
        display = "-"
    return {
        "ok": False,
        "source": "state_fallback",
        "values": values,
        "voltage": values[0] if values else matrix.get("voltage"),
        "count": len(values),
        "all_equal": all_equal,
        "display": display,
    }


def normalize_voltage_values(value: Any) -> list[int]:
    if value is None:
        return []
    if isinstance(value, (int, float, str)):
        try:
            return [int(float(value))]
        except (TypeError, ValueError):
            return []
    if isinstance(value, (list, tuple)):
        values: list[int] = []
        for item in value:
            try:
                values.append(int(float(item)))
            except (TypeError, ValueError):
                continue
        return values
    return []


def streamer_direct_stream_available(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    roots = [
        payload,
        payload.get("result"),
        get_path(payload, "structuredContent.result"),
        get_path(payload, "result.structuredContent.result"),
    ]
    for root in roots:
        if not isinstance(root, dict):
            continue
        stream = get_path(root, "streamer.stream")
        if isinstance(stream, dict) and stream.get("available") and stream.get("url"):
            return True
    return False


def scene_snapshot_key(scene: Any) -> str:
    if not isinstance(scene, dict):
        return ""
    frame = scene.get("frame") if isinstance(scene.get("frame"), dict) else {}
    summary = frame.get("summary") if isinstance(frame.get("summary"), dict) else {}
    executor = scene.get("executor") if isinstance(scene.get("executor"), dict) else {}
    timeline = scene.get("timeline") if isinstance(scene.get("timeline"), dict) else {}
    control = timeline.get("control") if isinstance(timeline.get("control"), dict) else {}
    return ":".join(
        str(item)
        for item in (
            scene.get("session_id"),
            frame.get("source"),
            frame.get("index"),
            frame.get("count"),
            summary.get("active_mask_sha256"),
            summary.get("matrix_values_sha256"),
            executor.get("current_frame"),
            executor.get("frames_executed"),
            executor.get("is_executing"),
            scene.get("revision"),
            control.get("paused"),
            control.get("paused_at"),
            len(control.get("intervals") or []),
        )
    )


def scene_session_mismatch_fallback_is_fresh(
    scene: Any,
    *,
    runtime: Any,
    runtime_session_id: str,
    loop_started_at: float | None,
    max_age_seconds: float = LIVE_SCENE_SESSION_FALLBACK_MAX_AGE_SECONDS,
    now: float | None = None,
) -> bool:
    if not isinstance(scene, dict) or not scene.get("available"):
        return False
    if live_runtime_system_loaded(runtime) is False:
        return False
    snapshot_session_id = scene_session_id(scene)
    if not snapshot_session_id or snapshot_session_id == runtime_session_id:
        return False
    mtime = number_or_none(scene.get("dashboard_snapshot_mtime"))
    if mtime is None:
        return False
    runtime_captured_at = live_runtime_captured_at(runtime)
    if runtime_captured_at is not None and mtime < runtime_captured_at - 0.25:
        return False
    reference = time.time() if now is None else now
    if mtime < reference - max(0.1, max_age_seconds):
        return False
    if mtime > reference + 1.0:
        return False
    started = number_or_none(loop_started_at)
    if started is not None and mtime < started - 0.001:
        return False
    return True


def extract_live_temperature(root: Any) -> float | None:
    for candidate_root in live_payload_roots(root):
        value = first_number(
            get_path(candidate_root, "temperature.current"),
            get_path(candidate_root, "temperature.current_c"),
            get_path(candidate_root, "temperature.value"),
            get_path(candidate_root, "temperature.temperature"),
            get_path(candidate_root, "temperature.current_temperature"),
            get_path(candidate_root, "current_temperature"),
            get_path(candidate_root, "measured_temperature"),
            get_path(candidate_root, "temperature_c"),
            get_path(candidate_root, "measured_c"),
        )
        if is_valid_live_temperature(value):
            return value
        temperature = get_path(candidate_root, "temperature")
        if isinstance(temperature, dict):
            for key, nested in temperature.items():
                if any(token in key.lower() for token in ("target", "tarjet", "setpoint", "limit", "port", "version")):
                    continue
                number = number_or_none(nested)
                if is_valid_live_temperature(number):
                    return number
    return None


def extract_live_temperature_target(root: Any) -> float | None:
    for candidate_root in live_payload_roots(root):
        value = first_number(
            get_path(candidate_root, "temperature.target"),
            get_path(candidate_root, "temperature.tarjet"),
            get_path(candidate_root, "temperature.target_c"),
            get_path(candidate_root, "temperature.tarjet_c"),
            get_path(candidate_root, "temperature.target_temperature"),
            get_path(candidate_root, "temperature.tarjet_temperature"),
            get_path(candidate_root, "temperature.setpoint"),
            get_path(candidate_root, "temperature.setpoint_c"),
            get_path(candidate_root, "target_c"),
            get_path(candidate_root, "tarjet_c"),
            get_path(candidate_root, "target_temperature"),
            get_path(candidate_root, "tarjet_temperature"),
            get_path(candidate_root, "target"),
            get_path(candidate_root, "tarjet"),
            get_path(candidate_root, "setpoint"),
        )
        if is_valid_live_temperature_target(value):
            return value
        temperature = get_path(candidate_root, "temperature")
        if isinstance(temperature, dict):
            for key, nested in temperature.items():
                if any(token in key.lower() for token in ("target", "tarjet", "setpoint")):
                    number = number_or_none(nested)
                    if is_valid_live_temperature_target(number):
                        return number
    return None


def live_payload_roots(root: Any) -> list[Any]:
    roots: list[Any] = []
    if isinstance(root, dict):
        roots.extend([
            root,
            root.get("value"),
            root.get("result"),
            get_path(root, "result.value"),
            get_path(root, "structuredContent"),
            get_path(root, "structuredContent.result"),
        ])
    return [item for item in roots if isinstance(item, dict)]


def live_runtime_session_id(root: Any) -> str | None:
    for candidate_root in live_payload_roots(root):
        value = first_defined(
            candidate_root.get("session_id"),
            get_path(candidate_root, "runtime.session_id"),
            get_path(candidate_root, "result.session_id"),
            get_path(candidate_root, "structuredContent.result.session_id"),
        )
        if value:
            return str(value)
    return None


def live_runtime_captured_at(root: Any) -> float | None:
    for candidate_root in live_payload_roots(root):
        value = first_defined(
            candidate_root.get("dashboard_live_captured_ts"),
            get_path(candidate_root, "runtime.dashboard_live_captured_ts"),
            get_path(candidate_root, "result.dashboard_live_captured_ts"),
            get_path(candidate_root, "structuredContent.result.dashboard_live_captured_ts"),
        )
        number = number_or_none(value)
        if number is not None:
            return number
        text_value = first_defined(
            candidate_root.get("dashboard_live_captured_at"),
            get_path(candidate_root, "runtime.dashboard_live_captured_at"),
            get_path(candidate_root, "result.dashboard_live_captured_at"),
            get_path(candidate_root, "structuredContent.result.dashboard_live_captured_at"),
        )
        if text_value:
            try:
                parsed = datetime.fromisoformat(str(text_value).replace("Z", "+00:00"))
            except ValueError:
                continue
            return parsed.timestamp()
    return None


def runtime_with_scene_session(runtime: Any, scene: Any) -> Any:
    session_id = scene_session_id(scene)
    if not session_id:
        return runtime
    if not isinstance(runtime, dict):
        return {"session_id": session_id}
    if live_runtime_session_id(runtime) == session_id:
        return runtime
    updated = dict(runtime)
    updated["session_id"] = session_id
    for key in ("result", "value"):
        nested = updated.get(key)
        if isinstance(nested, dict):
            nested_copy = dict(nested)
            nested_copy["session_id"] = session_id
            updated[key] = nested_copy
    structured = updated.get("structuredContent")
    if isinstance(structured, dict):
        structured_copy = dict(structured)
        structured_result = structured_copy.get("result")
        if isinstance(structured_result, dict):
            structured_result_copy = dict(structured_result)
            structured_result_copy["session_id"] = session_id
            structured_copy["result"] = structured_result_copy
        updated["structuredContent"] = structured_copy
    return updated


def live_runtime_system_loaded(root: Any) -> bool | None:
    for candidate_root in live_payload_roots(root):
        value = first_defined(
            get_path(candidate_root, "system.loaded"),
            get_path(candidate_root, "result.system.loaded"),
            get_path(candidate_root, "structuredContent.result.system.loaded"),
        )
        if isinstance(value, bool):
            return value
    return None


def scene_session_id(scene: Any) -> str | None:
    if not isinstance(scene, dict):
        return None
    value = first_defined(
        scene.get("session_id"),
        get_path(scene, "runtime.session_id"),
        get_path(scene, "executor.session_id"),
    )
    return str(value) if value else None


def get_path(root: Any, path: str) -> Any:
    current = root
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def first_defined(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def first_number(*values: Any) -> float | None:
    for value in values:
        number = number_or_none(value)
        if number is not None:
            return number
    return None


def number_or_none(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in {float("inf"), float("-inf")}:
        return None
    return number


def is_finite_number(value: Any) -> bool:
    return number_or_none(value) is not None


def is_valid_live_temperature(value: Any) -> bool:
    number = number_or_none(value)
    if number is None:
        return False
    if is_missing_temperature_sentinel(number):
        return False
    return -50 < number < 180


def is_valid_live_temperature_target(value: Any) -> bool:
    number = number_or_none(value)
    if number is None:
        return False
    if is_missing_temperature_sentinel(number):
        return False
    return -50 < number < 180


def is_missing_temperature_sentinel(value: Any) -> bool:
    number = number_or_none(value)
    if number is None:
        return False
    return abs(number) < 1e-9 or abs(number + 1) < 1e-9
