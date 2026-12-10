from __future__ import annotations

import argparse
import asyncio
import base64
import contextvars
import hashlib
import heapq
import http.server
import http.client
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, unquote, urlparse
from typing import Any

import websockets

AGENT_VISUALIZER_MAX_DIMENSION = 1280
AGENT_VISUALIZER_JPEG_QUALITY = 82

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend.ai_provider import AiProvider, MODEL_ATTACHMENTS_KEY, TOOL_CALL_EVENT_ID_KEY
    from backend.context_stack import build_context_stack
    from backend.agent_tools import (
        DASHBOARD_CANCEL_EVENT_WAKE_TOOL,
        DASHBOARD_EVENT_CATALOG,
        DASHBOARD_EVENT_WAKE_TOOL,
        DASHBOARD_LIST_EVENTS_TOOL,
        GOAL_USER_INPUT_TOOL,
        PROTOCOL_NOTIFY_TOOL,
        VISUALIZER_CAPTURE_TOOL,
        SEND_IMAGE_TOOL,
        LIST_IMAGES_TOOL,
        REPORT_GENERATE_TOOL,
        report_tools,
        dashboard_event_wakeup_tools,
        goal_user_input_tool,
        protocol_notify_tool,
        visualizer_capture_tool,
        chat_image_tools,
        filter_agent_tools,
        annotate_tool_catalog,
        parse_optional_float,
    )
    from backend.audio_handlers import AudioHandlersMixin
    from backend.state_events import StateEventsMixin, STATE_SOURCES, matches_conditions, validate_watch
    from backend.calibration import HarnessCalibrationSession, load_config as load_droplogic_config, positive_float_or_none, resolve_config_path, save_config as save_droplogic_config
    from backend.config import HARNESS_ROOT, DROPLOGIC_ROOT, CockpitConfig, load_config
    from backend.context_builder import build_authoritative_current_state, build_model_context, project_tool_result
    from backend.context_memory import ContextMemoryMixin
    from backend.goals import (
        GOAL_MAX_CHARS,
        goal_status_from_events,
        normalize_goal_max_chars,
    )
    from backend.live_snapshot import LiveSnapshotMixin, live_runtime_session_id
    from backend.long_term_memory import LongTermMemoryStore, execute as execute_long_term_memory, is_memory_tool, redact_event_payload, tools as long_term_memory_tools
    from backend.mcp_client import McpStdioClient
    from backend.next_guides import parse_next_guides_text, strip_next_guides_metadata
    from backend.pinned_context import (
        GUIDE_EXPANSION_CHAR_LIMIT,
        compact_pinned_context_file,
        guide_shard_catalog,
    )
    from backend.recorder import RunRecorder, utc_now
    from backend.output_layout import run_capture_dir, run_log_dir
    from backend.runtime_utils import safe_filename, websocket_closed_ok
    from backend.webhook import ProtocolWebhook
    from backend.optional_telegram import TelegramBridge
    from backend.reporting import generate_run_report
    from backend.settings import SettingsMixin
    from backend.researcher import ResearcherBridge, tools as researcher_tools
    from backend.run_notes import execute as execute_run_note, tools as run_note_tools
    from backend.tool_payloads import (
        canonical_tool_payload,
        mcp_content_blocks,
        image_payload_for_ui,
        compact_tool_payload,
        mark_failed_mcp_payload,
        mcp_tool_call_succeeded,
        replace_mcp_text_payload,
        tool_attachment_metrics,
        tool_context_metrics,
        visualizer_attachment_label,
    )
else:
    from .ai_provider import AiProvider, MODEL_ATTACHMENTS_KEY, TOOL_CALL_EVENT_ID_KEY
    from .context_stack import build_context_stack
    from .agent_tools import (
        DASHBOARD_CANCEL_EVENT_WAKE_TOOL,
        DASHBOARD_EVENT_CATALOG,
        DASHBOARD_EVENT_WAKE_TOOL,
        DASHBOARD_LIST_EVENTS_TOOL,
        GOAL_USER_INPUT_TOOL,
        PROTOCOL_NOTIFY_TOOL,
        VISUALIZER_CAPTURE_TOOL,
        SEND_IMAGE_TOOL,
        LIST_IMAGES_TOOL,
        REPORT_GENERATE_TOOL,
        report_tools,
        dashboard_event_wakeup_tools,
        goal_user_input_tool,
        protocol_notify_tool,
        visualizer_capture_tool,
        chat_image_tools,
        filter_agent_tools,
        annotate_tool_catalog,
        parse_optional_float,
    )
    from .audio_handlers import AudioHandlersMixin
    from .state_events import StateEventsMixin, STATE_SOURCES, matches_conditions, validate_watch
    from .calibration import HarnessCalibrationSession, load_config as load_droplogic_config, positive_float_or_none, resolve_config_path, save_config as save_droplogic_config
    from .config import HARNESS_ROOT, DROPLOGIC_ROOT, CockpitConfig, load_config
    from .context_builder import build_authoritative_current_state, build_model_context, project_tool_result
    from .context_memory import ContextMemoryMixin
    from .goals import (
        GOAL_MAX_CHARS,
        goal_status_from_events,
        normalize_goal_max_chars,
    )
    from .live_snapshot import LiveSnapshotMixin, live_runtime_session_id
    from .long_term_memory import LongTermMemoryStore, execute as execute_long_term_memory, is_memory_tool, redact_event_payload, tools as long_term_memory_tools
    from .mcp_client import McpStdioClient
    from .next_guides import parse_next_guides_text, strip_next_guides_metadata
    from .pinned_context import (
        GUIDE_EXPANSION_CHAR_LIMIT,
        compact_pinned_context_file,
        guide_shard_catalog,
    )
    from .recorder import RunRecorder, utc_now

    from .output_layout import run_capture_dir, run_log_dir
    from .runtime_utils import safe_filename, websocket_closed_ok
    from .webhook import ProtocolWebhook
    from .optional_telegram import TelegramBridge
    from .reporting import generate_run_report
    from .settings import SettingsMixin
    from .researcher import ResearcherBridge, tools as researcher_tools
    from .run_notes import execute as execute_run_note, tools as run_note_tools
    from .tool_payloads import (
        canonical_tool_payload,
        mcp_content_blocks,
        image_payload_for_ui,
        compact_tool_payload,
        mark_failed_mcp_payload,
        mcp_tool_call_succeeded,
        replace_mcp_text_payload,
        tool_attachment_metrics,
        tool_context_metrics,
        visualizer_attachment_label,
    )


FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
GOAL_COMPLETE_TOOL = "dashboard_complete_goal"
GUIDE_CONTEXT_TOOL = "select_guide_context"
NEXT_GUIDES_MARKER = "NEXT_GUIDES"
DEFAULT_AGENT_FRAME_DELAY_SECONDS = 1.0
DEFAULT_AGENT_EXECUTION_WAIT_SECONDS = 30.0
DEFAULT_AGENT_PLANNING_WAIT_SECONDS = 15.0
DASHBOARD_PLANNING_TIMEOUT_SECONDS = 135.0
DASHBOARD_USER_TOOL_DEFAULT_TIMEOUT_SECONDS = 45.0
MAX_ACTIVE_EVENT_WAKEUPS_PER_RUN = 20
FRAME_DELAY_AGENT_TOOLS = {"start_plan", "execute_segment_to_breakpoint"}
MCP_STATEFUL_EXECUTION_TOOLS = {
    "cancel_execution_wait",
    "execute_segment_to_breakpoint",
    "execution_wait_status",
    "resume_plan",
    "start_plan",
    "replay_plan_from_frame",
}
MCP_HEALTH_GUARDED_TOOLS = {
    "calibration_stage_jog",
    "calibration_stage_move_to_target",
    "calibration_stage_set_speed",
    "capture_camera_image",
    "capture_droplet_images",
    "measure_droplet_volumes",
    "capture_microscope_image",
    "configure_camera_imaging",
    "configure_microscope_imaging",
    "execute_segment_to_breakpoint",
    "execution_wait_status",
    "move_stage",
    "resume_plan",
    "replay_plan_from_frame",
    "set_execution_view_mode",
    "set_light_state",
    "set_matrix_cells",
    "set_matrix_voltage",
    "set_stage_motion_params",
    "set_stage_motion_speed",
    "set_streamer_source",
    "set_temperature_target",
    "start_execute_until_breakpoint",
    "start_melting_curve_capture",
    "start_plan",
    "start_temperature_routine",
    "start_visualizer",
    "temperature_hold",
    "verify_droplets",
}


def parse_next_guide_declaration(text: str, allowed_paths: list[str]) -> dict[str, Any]:
    """Parse the model's ordered next-turn guide declaration."""
    parsed = parse_next_guides_text(text)
    if parsed["status"] != "valid":
        return {key: value for key, value in parsed.items() if key != "declarations"}
    raw_paths = parsed["paths"]
    allowed = set(allowed_paths)
    paths: list[str] = []
    invalid: list[str] = []
    for raw_path in raw_paths:
        path = raw_path.strip().replace("\\", "/")
        if path not in allowed:
            if path not in invalid:
                invalid.append(path)
            continue
        if path not in paths:
            paths.append(path)
    if invalid:
        return {
            "status": "invalid",
            "paths": [],
            "invalid_paths": invalid,
            "error": "One or more declared guide paths are not present in the guide catalog.",
        }
    return {"status": "valid", "paths": paths, "invalid_paths": []}


# A health probe can briefly exceed the short MCP request timeout while a
# camera/streamer or hardware initialization call is releasing a lock.  Keep
# the guard fail-closed, but allow a bounded set of increasingly patient
# probes before refusing the requested tool.
MCP_HEALTH_CHECK_TIMEOUTS_SECONDS = (3.0, 6.0, 12.0, 24.0)
RUN_EVENT_WINDOW_LIMIT = 420
RUN_EVENT_OLDER_LIMIT = 260
FRONTEND_OMITTED_EVENT_TYPES = {
    "temperature_sample",
    "live_poll_error",
    "live_scene_error",
    "live_stream_error",
    "state_changed",
    "melting_curve_capture_photo",
}
MODEL_CONTEXT_ARTIFACT_RE = re.compile(
    r"^(?P<stamp>\d{8}T\d{12}Z)_(?P<round>\d{3})_(?P<transport>.+)_[0-9a-fA-F]{8}\.json$"
)


def saved_model_context_captures(run_dir: Path) -> list[dict[str, Any]]:
    """Return lightweight metadata for context artifacts, including legacy runs.

    Context payloads deliberately live outside ``events.jsonl`` because they can
    be large.  Older Responses rounds saved the files but failed to copy their
    references into ``agent_model_response`` events, so discover those files by
    their stable filename metadata when a run is loaded.
    """
    rounds_dir = run_dir / "artifacts" / "model_context" / "rounds"
    if not rounds_dir.is_dir():
        return []
    captures: list[dict[str, Any]] = []
    for path in rounds_dir.glob("*.json"):
        match = MODEL_CONTEXT_ARTIFACT_RE.match(path.name)
        if match is None:
            continue
        try:
            captured_at = datetime.strptime(match.group("stamp"), "%Y%m%dT%H%M%S%fZ").replace(
                tzinfo=timezone.utc
            ).timestamp()
            byte_count = path.stat().st_size
            with path.open("r", encoding="utf-8") as handle:
                preview = handle.read(361).rstrip()
        except (OSError, ValueError):
            continue
        if len(preview) > 360:
            preview = preview[:360].rstrip() + "\n… [preview truncated]"
        captures.append(
            {
                "artifact_path": path.relative_to(run_dir).as_posix(),
                "bytes": byte_count,
                "round": int(match.group("round")),
                "transport": match.group("transport"),
                "preview": preview,
                "captured_at": captured_at,
            }
        )
        sidecar = path.with_suffix(".stack.json")
        if sidecar.is_file():
            try:
                stack = json.loads(sidecar.read_text(encoding="utf-8"))
                captures[-1].update({"stack_path": sidecar.relative_to(run_dir).as_posix(),
                                    "previous_artifact_path": stack.get("previous_artifact_path"),
                                    "stable_prefix": stack.get("prefix"),
                                    "stack_tokens_estimate": stack.get("total_tokens_estimate"),
                                    "usage_purpose": stack.get("purpose", "agent_turn")})
            except (OSError, ValueError):
                pass  # The original payload remains inspectable without metadata.
    return sorted(captures, key=lambda item: (item["captured_at"], item["artifact_path"]))


def attach_saved_model_contexts(events: list[dict[str, Any]], run_dir: Path) -> list[dict[str, Any]]:
    """Attach saved context references missing from legacy response events."""
    captures = saved_model_context_captures(run_dir)
    if not captures:
        return events
    used_paths = {
        str(event.get("context_capture", {}).get("artifact_path") or "")
        for event in events
        if isinstance(event.get("context_capture"), dict)
    }
    enriched: list[dict[str, Any]] = []
    for original in events:
        event = dict(original)
        if event.get("type") != "agent_model_response" or isinstance(event.get("context_capture"), dict):
            enriched.append(event)
            continue
        try:
            round_index = int(event.get("round") or 0)
            response_at = float(event.get("t"))
        except (TypeError, ValueError):
            enriched.append(event)
            continue
        eligible = [
            capture
            for capture in captures
            if capture["artifact_path"] not in used_paths
            and capture["round"] == round_index
            and capture["captured_at"] <= response_at + 1.0
        ]
        if eligible:
            capture = eligible[-1]
            used_paths.add(capture["artifact_path"])
            event["context_capture"] = {
                key: value for key, value in capture.items() if key != "captured_at"
            }
        enriched.append(event)
    return enriched


def exception_diagnostic(exc: BaseException) -> str:
    """Return a useful local error string even for exceptions with an empty str()."""
    detail = str(exc).strip()
    if not detail:
        detail = repr(exc).strip()
    if not detail:
        detail = "no exception detail was provided"
    return f"{type(exc).__name__}: {detail}"


def score_ai_eval_events(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Score an AI evaluation from deterministic tool-call evidence."""
    if not isinstance(events, list):
        return None
    calls = [event for event in events if event.get("type") in {"mcp_tool_call", "dashboard_tool_call"}]
    tool_names = {str(event.get("tool") or "") for event in calls}
    result_text = json.dumps(
        [event.get("result") for event in events if event.get("type") == "mcp_tool_result"],
        ensure_ascii=True,
        default=str,
    ).lower()
    verify_debug = any(
        event.get("tool") == "verify_droplets"
        and isinstance(event.get("arguments"), dict)
        and event["arguments"].get("debug") is True
        for event in calls
    )
    checkpoint = bool({"transport_checkpoint_schedule", "execute_segment_to_breakpoint"} & tool_names) or "checkpoint" in result_text
    extraction = bool({"plan_reservoir_extraction", "extract_droplet", "create_droplet"} & tool_names)
    long_move = bool({"plan_move", "move_stage"} & tool_names)
    checks = {
        "reservoir_extraction": extraction,
        "long_movement": long_move,
        "checkpoint_scheduling": checkpoint,
        "verify_droplets_debug_true": verify_debug,
    }
    return {
        "status": "passed" if all(checks.values()) else "failed",
        "checks": checks,
        "tool_count": len(calls),
        "analyzed_at": utc_now(),
    }


class CockpitApp(AudioHandlersMixin, LiveSnapshotMixin, ContextMemoryMixin, StateEventsMixin, SettingsMixin):
    def __init__(self, config: CockpitConfig):
        self.config = config
        runs_dir = Path(config.runs_dir)
        if not runs_dir.is_absolute():
            runs_dir = HARNESS_ROOT / runs_dir
        # The selected recorder owns the single active hardware run. Browser
        # history navigation is separate. Agent turns also pin their recorder
        # so background work is always written to its originating run.
        self._run_recorder_context: contextvars.ContextVar[RunRecorder | None] = (
            contextvars.ContextVar("droplogic_agent_run_recorder", default=None)
        )
        self.recorder = RunRecorder.open_latest_or_create(runs_dir)
        self._settings_run_roots = tuple(dict.fromkeys([runs_dir, *map(Path, config.history_runs_dirs)]))
        self.recorder.catalog_roots = self._settings_run_roots
        self._long_term_memory_stores: dict[str, LongTermMemoryStore] = {}
        self._long_term_memory_store_lock = threading.Lock()
        self.long_term_memory = self._memory_store_for(self.recorder)
        self.researcher = ResearcherBridge(config, runs_dir)
        self.ai = AiProvider(config.ai)
        self.protocol_webhook = ProtocolWebhook(
            url=config.protocol_webhook.url if config.protocol_webhook.enabled else "",
            secret=config.protocol_webhook.secret,
            secret_env=config.protocol_webhook.secret_env,
            timeout_seconds=config.protocol_webhook.timeout_seconds,
            max_image_bytes=config.protocol_webhook.max_image_bytes,
            allowed_roots=(
                runs_dir,
                Path(config.captures_dir),
                Path(config.mcp.env.get("DROPLOGIC_CAPTURE_ROOT") or config.captures_dir),
                HARNESS_ROOT,
            ),
        )
        self.telegram = TelegramBridge(
            config.telegram, Path(config.runtime_dir), self.handle_telegram_message,
            self.handle_telegram_callback,
        )
        self._telegram_running = False
        self._webhook_handoff_tasks: dict[str, asyncio.Task[Any]] = {}
        mcp_env = dict(config.mcp.env)
        if config.unified_output:
            mcp_env["DROPLOGIC_OUTPUT_ROOT"] = str(self.recorder.run_dir)
            # Recovery state is shared across runs for the same hardware.
            mcp_env.setdefault("DROPLOGIC_RUNTIME_DIR", str(Path(config.data_root) / ".runtime" / "droplogic"))
            mcp_env["DROPLOGIC_CAPTURE_ROOT"] = str(run_capture_dir(runs_dir, self.recorder.run_id))
            mcp_env["DROPLOGIC_LOG_DIR"] = str(run_log_dir(runs_dir, self.recorder.run_id))
            mcp_env["DROPLOGIC_LOG_FILE"] = str(run_log_dir(runs_dir, self.recorder.run_id) / "droplogic_debug.log")
        capture_root = Path(mcp_env.get("DROPLOGIC_CAPTURE_ROOT") or config.captures_dir).resolve()
        if capture_root not in self.protocol_webhook.allowed_roots:
            self.protocol_webhook.allowed_roots = (*self.protocol_webhook.allowed_roots, capture_root)
        self.mcp = McpStdioClient(
            command=config.mcp.command,
            args=config.mcp.args,
            env=mcp_env,
            cwd=str(DROPLOGIC_ROOT),
            errlog_path=str((run_log_dir(runs_dir, self.recorder.run_id)
                             if config.unified_output else Path(config.logs_dir or runs_dir)) / "mcp.stderr.log"),
        )
        if config.unified_output:
            self.mcp.run_output_provider = lambda: (
                str(run_capture_dir(runs_dir, self.recorder.run_id)),
                str(run_log_dir(runs_dir, self.recorder.run_id)),
            )
        self.clients: set[Any] = set()
        # A browser can inspect a historical run while the selected recorder
        # remains the single active run that owns MCP and hardware.
        self._dashboard_view_recorders: dict[Any, RunRecorder] = {}
        self._dashboard_history_ids: dict[Any, str] = {}
        self.live_clients: set[Any] = set()
        self.stage_clients: set[Any] = set()
        self._client_send_locks: dict[Any, asyncio.Lock] = {}
        self.now = "Idle"
        self.live: dict[str, Any] = {}
        self.streamer_frame_options: dict[str, Any] = {
            "max_width": 720,
            "max_height": 460,
        }
        self._streamer_snapshot_clients: set[Any] = set()
        self.calibration: HarnessCalibrationSession | None = None
        self._poll_task: asyncio.Task | None = None
        self._stream_task: asyncio.Task | None = None
        self._agent_task: asyncio.Task | None = None
        self._agent_run_id: str | None = None
        self._dashboard_tasks: set[asyncio.Task[Any]] = set()
        self._dashboard_planning_lock = asyncio.Lock()
        self._agent_queue: list[dict[str, Any]] = []
        self._direct_stream_available = False
        self._scene_task: asyncio.Task | None = None
        self._live_frame_sequences: dict[str, int] = {}
        self._melting_curve_monitor_tasks: dict[str, asyncio.Task] = {}
        self._melting_curve_seen_captures: set[str] = set()
        self._event_wakeups: dict[str, dict[str, Any]] = {}
        self._restore_event_wakeups()
        self._init_state_events()
        self._audio_transcriber: Any | None = None
        self._audio_transcriber_lock = threading.Lock()
        self._audio_preload_task: asyncio.Task | None = None
        self._last_temperature_record: dict[str, Any] = {}
        # Full model request contexts are captured by default for debugging and
        # reproducibility. The UI can disable this per dashboard process/run.
        self.context_capture_enabled = True

    @property
    def recorder(self) -> RunRecorder:
        scoped = getattr(self, "_run_recorder_context", None)
        if scoped is not None:
            recorder = scoped.get()
            if recorder is not None:
                return recorder
        return self._selected_recorder

    @recorder.setter
    def recorder(self, recorder: RunRecorder) -> None:
        # Assignments change the active hardware run, not other browsers' views.
        # A scoped agent keeps its immutable recorder through the getter.
        self._selected_recorder = recorder

    def _memory_store_for(self, recorder: RunRecorder | None = None) -> LongTermMemoryStore:
        """Return the scratchpad isolated to the selected Harness run."""
        target = recorder or self.recorder
        run_dir = str(Path(target.run_dir).resolve())
        with self._long_term_memory_store_lock:
            store = self._long_term_memory_stores.get(run_dir)
            if store is None:
                store = LongTermMemoryStore(Path(run_dir))
                self._long_term_memory_stores[run_dir] = store
            return store

    @staticmethod
    def should_background_temperature_hold(arguments: dict[str, Any]) -> bool:
        hold_seconds = parse_optional_float(arguments.get("hold_seconds")) or 0.0
        settle_timeout = parse_optional_float(arguments.get("settle_timeout_seconds"))
        require_settle = bool(arguments.get("require_settle"))
        if require_settle:
            return True
        if hold_seconds > DASHBOARD_USER_TOOL_DEFAULT_TIMEOUT_SECONDS:
            return True
        if settle_timeout is not None and settle_timeout > DASHBOARD_USER_TOOL_DEFAULT_TIMEOUT_SECONDS:
            return True
        return False

    @staticmethod
    def temperature_hold_as_routine_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
        step = dict(arguments or {})
        step.setdefault("hold_seconds", 0)
        return {
            "steps": [step],
            "tolerance_c": float(step.get("tolerance_c", 0.5) or 0.5),
            "settle_timeout_seconds": float(step.get("settle_timeout_seconds", 600.0) or 600.0),
            "sample_interval_seconds": float(step.get("sample_interval_seconds", 5.0) or 5.0),
            "require_settle": bool(step.get("require_settle", False)),
            "max_samples_per_step": int(step.get("max_samples", 20) or 20),
            "stop_on_error": True,
        }

    @staticmethod
    def annotate_routed_tool_result(result: Any, original_tool: str, actual_tool: str) -> Any:
        payload = compact_tool_payload(result)
        if not isinstance(payload, dict):
            return result
        payload = dict(payload)
        payload["dashboard_routed_from_tool"] = original_tool
        payload["dashboard_actual_tool"] = actual_tool
        payload["next"] = (
            "This long temperature hold was started as a background routine; "
            "use the dashboard_operation terminal event to resume when it ends. "
            "If no observer is available, check temperature_routine_status at its recommended interval."
        )
        return replace_mcp_text_payload(result, payload)

    @staticmethod
    def dashboard_user_tool_timeout_seconds(tool: str, arguments: dict[str, Any]) -> float:
        tool = str(tool or "")
        if tool in {"load_system", "restart_system"}:
            return 900.0
        if tool in {"close_system", "capture_droplet_images", "measure_droplet_volumes", "verify_droplets"}:
            return 120.0
        if tool in {
            "plan_move",
            "plan_reservoir_extraction",
            "plan_isometric_split",
            "plan_mix",
            "plan_merge",
            "planning_job_status",
        }:
            return 180.0
        if tool in {"execute_segment_to_breakpoint", "start_execute_until_breakpoint"}:
            return 45.0
        if tool == "execution_wait_status":
            wait_seconds = parse_optional_float(arguments.get("wait_seconds")) or 0.0
            return min(60.0, max(10.0, wait_seconds + 5.0))
        if tool in {
            "set_light_state",
            "light_off",
            "configure_microscope_imaging",
            "configure_camera_imaging",
            "set_streamer_source",
            "start_visualizer",
            "stop_visualizer",
            "visualizer_frame",
            "move_stage",
            "temperature_hold",
        }:
            return 30.0
        return DASHBOARD_USER_TOOL_DEFAULT_TIMEOUT_SECONDS

    def status(self, recorder: RunRecorder | None = None, *, include_history: bool = True) -> dict[str, Any]:
        recorder = recorder or self._selected_recorder
        try:
            connection_generation = self.mcp.connection_generation
        except Exception:
            connection_generation = 0
        try:
            stale_transport_count = self.mcp.stale_transport_count
        except Exception:
            stale_transport_count = 0
        try:
            restart_requires_explicit = self.mcp.restart_requires_explicit
        except Exception:
            restart_requires_explicit = False
        try:
            lifecycle_status = self.mcp.lifecycle_status
        except Exception:
            lifecycle_status = None
        return {
            "run_id": recorder.run_id,
            "active_run_id": self._selected_recorder.run_id,
            "active_run_busy": self.run_switch_blocker() is not None,
            "read_only": recorder.run_id != self._selected_recorder.run_id,
            **({"runs": recorder.list_runs(cached=True),
                "goal": self.goal_status(run_id=recorder.run_id, recorder=recorder)} if include_history else {}),
            "now": self.now,
            "calibration": self.calibration.state() if self.calibration else {"active": False},
            "mcp": {
                "running": self.mcp.running,
                "command": self.mcp.command_line(),
                "connection_generation": connection_generation,
                "stale_transport_count": stale_transport_count,
                "restart_requires_explicit": restart_requires_explicit,
                "lifecycle": lifecycle_status,
            },
            "ai": self.ai.status(),
            "speech": {
                "enabled": self.config.speech.enabled,
                "engine": self.config.speech.engine,
                "model": self.config.speech.model,
                "language": self.config.speech.language,
                "beam_size": self.config.speech.beam_size,
                "best_of": self.config.speech.best_of,
                "temperature": self.config.speech.temperature,
                "preload": self.config.speech.preload,
                **self.audio_model_state(),
                "wake_enabled": self.config.speech.wake_enabled,
                "wake_auto_start": self.config.speech.wake_auto_start,
                "wake_word": self.config.speech.wake_word,
                "wake_language": self.config.speech.wake_language,
                "wake_auto_submit": self.config.speech.wake_auto_submit,
                "wake_command_max_seconds": self.config.speech.wake_command_max_seconds,
                "wake_silence_ms": self.config.speech.wake_silence_ms,
                "wake_initial_silence_ms": self.config.speech.wake_initial_silence_ms,
                "max_audio_seconds": self.config.speech.max_audio_seconds,
            },
            "timeline_control": self.dashboard_timeline_control(),
            "agent_busy": (
                self._agent_task is not None
                and not self._agent_task.done()
                and (self._agent_run_id is None or self._agent_run_id == recorder.run_id)
            ),
            "agent_run_id": self._agent_run_id if self._agent_run_id == recorder.run_id else None,
            "agent_queue_length": sum(
                1 for item in self._agent_queue
                if not isinstance(item, dict)
                or item.get("run_id") in {None, recorder.run_id}
            ),
            "agent_queue": [
                {"prompt": item["prompt"]}
                for item in self._agent_queue
                if isinstance(item, dict)
                and item.get("run_id") in {None, recorder.run_id}
                and isinstance(item.get("prompt"), str)
            ],
            "event_wakeups": self.active_event_wakeup_summaries(),
            "context_capture": {
                "enabled": self.context_capture_enabled,
                "default_enabled": True,
                "artifact_directory": "artifacts/model_context/rounds",
            },
            "long_term_memory": self._memory_store_for(recorder).status(),
            "live": {
                "has_runtime": bool(self.live.get("runtime")),
                "has_state": bool(self.live.get("state")),
                "has_scene": bool(self.live.get("scene", {}).get("available")),
                "has_matrix_frame": bool(self.live.get("frames", {}).get("matrix")),
                "has_streamer_frame": bool(self.live.get("frames", {}).get("streamer")),
                "streamer_frame_options": self.streamer_frame_options,
                "updated_at": self.live.get("updated_at"),
            },
        }

    def dashboard_timeline_control(self) -> dict[str, Any] | None:
        scene = self.live.get("scene") if isinstance(self.live, dict) else None
        if isinstance(scene, dict):
            timeline = scene.get("timeline")
            if isinstance(timeline, dict) and isinstance(timeline.get("control"), dict):
                return timeline["control"]
            control = scene.get("timeline_control")
            if isinstance(control, dict):
                return control
        if not self.mcp.running:
            return {
                "paused": True,
                "paused_at": None,
                "paused_reason": "mcp_not_running",
                "paused_source": "system",
                "paused_after_frame_index": None,
                "active_duration_seconds": None,
                "interval_count": 0,
                "total_paused_seconds": 0,
                "intervals": [],
                "system_loaded": False,
                "reason": "mcp_not_running",
            }
        return None

    async def ensure_mcp_started_for_tool(self, via: str, tool: str | None = None) -> bool:
        if self.mcp.running:
            return False
        await self.mcp.start()
        self.ensure_live_polling()
        self.now = "MCP server auto-started"
        await self.record_mcp_connection_event(via=via, tool=tool)
        await self.record(
            "mcp_started",
            command=self.mcp.command_line(),
            via=via,
            reason="auto_start_for_tool",
            tool=tool,
        )
        await self.broadcast_json({"type": "status", "status": await asyncio.to_thread(self.status)})
        return True

    @staticmethod
    def mcp_runtime_restarted_result(tool: str, via: str) -> dict[str, Any]:
        return {
            "ok": False,
            "isError": True,
            "reason": "mcp_runtime_restarted_recovery_required",
            "tool_not_run": tool,
            "via": via,
            "error": (
                "The dashboard MCP process was not running and has just been restarted. "
                "BoxMini must be initialized before continuing. The latest saved experiment "
                "will be restored automatically when available. Background jobs must be resumed separately."
            ),
            "recovery_steps": [
                "Check runtime_status(detail='compact'); if uninitialized, call load_system(system='boxmini', reset_matrix=false). No restoration confirmation is required.",
                "Inspect experiment_state, droplets and executor after initialization. Continue the restored plan from its saved cursor; do not recreate restored droplets.",
                "If restoration failed, resolve its reported error and retry restore_latest_experiment(). Only reconstruct from the physical matrix when no recoverable experiment exists.",
            ],
            "agent_guidance": (
                "Treat this as a runtime restart, not as a normal paused execution. "
                "Recover the saved experiment before continuing. Do not assume that a new process means the saved plan was lost."
            ),
        }

    @staticmethod
    def mcp_tool_requires_health(tool: str, arguments: dict[str, Any] | None = None) -> bool:
        if tool == "calibration_stage_jog" and isinstance(arguments, dict) and arguments.get("stop_all"):
            return False
        return tool in MCP_HEALTH_GUARDED_TOOLS

    async def mcp_health_guard_result(
        self,
        tool: str,
        via: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self.mcp_tool_requires_health(tool, arguments) or not self.mcp.running:
            return None
        # Live snapshots carry the queue worker summary. A stage move uses the
        # CRITICAL worker, so pending work in lower-priority queues need not
        # delay it behind a separate health RPC.
        live_value = getattr(self, "live", {})
        live = live_value if isinstance(live_value, dict) else {}
        runtime = live.get("runtime") if isinstance(live.get("runtime"), dict) else {}
        system = runtime.get("system") if isinstance(runtime.get("system"), dict) else {}
        queue = system.get("queue_summary") if isinstance(system.get("queue_summary"), dict) else {}
        queues = queue.get("queues") if isinstance(queue.get("queues"), dict) else {}
        critical = queues.get("CRITICAL") if isinstance(queues.get("CRITICAL"), dict) else None
        updated_at = live.get("updated_at")
        try:
            snapshot_age = time.time() - datetime.fromisoformat(str(updated_at).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError, OverflowError):
            snapshot_age = float("inf")
        try:
            queue_idle = int(queue.get("pending_commands", 0) or 0) == 0
        except (TypeError, ValueError, OverflowError):
            queue_idle = False
        motion_worker_ready = critical.get("worker_alive") is True if critical is not None else queue_idle
        if (
            via == "dashboard_user"
            and system.get("loaded") is True
            and (snapshot_age <= 2.0 or tool == "move_stage")
            and (motion_worker_ready if tool == "move_stage" else queue_idle)
        ):
            return None
        health = None
        health_attempts: list[dict[str, Any]] = []
        for attempt, timeout_seconds in enumerate(MCP_HEALTH_CHECK_TIMEOUTS_SECONDS, start=1):
            health_result = await self.safe_tool(
                "health_check", {"detail": "guard"}, timeout_seconds=timeout_seconds
            )
            health = self.normalized_health_payload(health_result)
            attempt_record: dict[str, Any] = {
                "attempt": attempt,
                "timeout_seconds": timeout_seconds,
            }
            if isinstance(health, dict):
                attempt_record.update(
                    {
                        "ok": health.get("ok"),
                        "error": health.get("error"),
                    }
                )
            else:
                attempt_record.update({"ok": False, "error": "unstructured health payload"})
            health_attempts.append(attempt_record)
            if isinstance(health, dict) and health.get("ok") is True:
                return None
        if not isinstance(health, dict):
            health = {
                "ok": False,
                "error": "health_check did not return a structured payload",
                "raw": health,
            }
        return {
            "ok": False,
            "isError": True,
            "reason": "mcp_runtime_health_failed",
            "tool_not_run": tool,
            "via": via,
            "health": health,
            "health_attempts": health_attempts,
            "error": (
                f"Refusing to run {tool}: the MCP runtime health check failed after "
                f"{len(health_attempts)} attempts. "
                "Do not continue hardware execution until the BoxMini system is restarted "
                "or the queue workers are healthy."
            ),
            "recovery_steps": [
                "Inspect health.queue_workers and health.last_error.",
                "If restarting is necessary, use restart_system(reset_matrix=false) to recover the latest saved experiment paused.",
                "After restart, inspect experiment_state and the restored execution cursor before continuing. Rebuild only when no recoverable experiment exists.",
            ],
        }

    def normalized_health_payload(self, health_result: Any) -> Any:
        raw_result = health_result.get("result") if isinstance(health_result, dict) and "result" in health_result else health_result
        roots: list[Any] = []

        def add(value: Any) -> None:
            if value is not None and not any(value is root for root in roots):
                roots.append(value)

        add(compact_tool_payload(health_result))
        for root in self.iter_payload_roots(raw_result):
            add(root)
        for root in roots:
            if isinstance(root, dict) and root.get("ok") is True:
                return root
        for root in roots:
            if isinstance(root, dict) and "ok" in root:
                return root
        for root in roots:
            if isinstance(root, dict):
                return root
        return None

    def pinned_context_roots(self) -> list[tuple[str, Path]]:
        roots: list[tuple[str, Path]] = []
        override = Path(self.config.mcp.env.get("DROPLOGIC_MCP_CONTEXT_DIR", ""))
        if override:
            roots.append(("override", override if override.is_absolute() else (HARNESS_ROOT / override).resolve()))
        roots.append(("default", DROPLOGIC_ROOT / "droplogic" / "mcp" / "context" / "boxmini"))
        return roots

    def resolve_context_file_path(self, relative_path: str) -> Path | None:
        clean_path = str(relative_path or "").strip().replace("\\", "/")
        if not clean_path:
            return None
        for _, root in self.pinned_context_roots():
            candidate = (root / clean_path).resolve()
            try:
                candidate.relative_to(root.resolve())
            except ValueError:
                continue
            if candidate.is_file():
                return candidate
        roots = self.pinned_context_roots()
        if not roots:
            return None
        return (roots[0][1].resolve() / clean_path).resolve()

    def load_pinned_context(self) -> tuple[str, dict[str, Any]]:
        sections: list[str] = []
        loaded: list[dict[str, Any]] = []
        missing: list[str] = []
        for relative_path in self.config.ai.pinned_context_files:
            clean_path = str(relative_path).strip().replace("\\", "/")
            if clean_path == "cockpit-mode.md":
                clean_path = "harness-mode.md"
            if not clean_path:
                continue
            found = None
            for source, root in self.pinned_context_roots():
                candidate = (root / clean_path).resolve()
                try:
                    candidate.relative_to(root.resolve())
                except ValueError:
                    continue
                if candidate.is_file():
                    found = (source, candidate, root.resolve())
                    break
            if found is None:
                missing.append(clean_path)
                continue
            source, path, root = found
            text = path.read_text(encoding="utf-8")
            context_text, context_metadata = compact_pinned_context_file(clean_path, text)
            loaded.append(
                {
                    "path": clean_path,
                    "source": source,
                    "root": str(root),
                    "chars": len(text),
                    **context_metadata,
                }
            )
            label = "Harness guide" if Path(clean_path).name == "agent-guide.md" else "Harness mode" if Path(clean_path).name == "harness-mode.md" else clean_path
            sections.append(f"### {label} ({source})\n{context_text.strip()}")

        metadata = {
            "files": loaded,
            "missing": missing,
            "total_chars": sum(item["chars"] for item in loaded),
            "sent_chars": sum(int(item.get("sent_chars") or item["chars"]) for item in loaded),
        }
        memory_text, memory_metadata = self._memory_store_for().context_text()
        sections.append(memory_text)
        metadata["long_term_memory"] = memory_metadata
        metadata["total_chars"] += int(memory_metadata.get("sent_chars") or len(memory_text))
        metadata["sent_chars"] += int(memory_metadata.get("sent_chars") or len(memory_text))
        context = "\n\n".join(sections)
        return context, metadata

    def available_guide_shards(self) -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for source, root in self.pinned_context_roots():
            for item in guide_shard_catalog(root):
                path = str(item.get("path") or "")
                if path and path not in merged:
                    merged[path] = {**item, "source": source, "root": str(root.resolve())}
        return [merged[path] for path in sorted(merged)]

    def guide_declaration_context(self, declaration_state: dict[str, Any]) -> str:
        shards = self.available_guide_shards()
        catalog_lines = [
            f"- {item.get('path')} | {item.get('title') or 'Untitled'} | {int(item.get('chars') or 0)} chars"
            for item in shards
            if item.get("path")
        ]
        alert = str(declaration_state.get("alert") or "").strip()
        sections = [
            "# Next-turn guide declaration",
            (
                "In every turn, include one standalone NEXT_GUIDES line in returned assistant text "
                "alongside tool calls (or structured provider metadata), not only in private thinking. Select the detailed guides "
                "needed for the NEXT reasoning turn. Rank paths from highest to lowest priority. Use exact "
                f"catalog paths and JSON syntax. Use `{NEXT_GUIDES_MARKER}: []` only when no detailed guide "
                "will be relevant next. This declaration is metadata, not a tool call or a replacement "
                "for task work. Include it alongside your normal response and next tool call. "
                "Before yielding for background work, actually arm the event wait; metadata alone "
                "does not schedule another turn."
            ),
            f'Example: {NEXT_GUIDES_MARKER}: ["agent-guide/06-planning-execution-rhythm.md", "agent-guide/07-droplets-reservoirs-injection.md"]',
            "## Available guide paths\n" + "\n".join(catalog_lines),
        ]
        if alert:
            sections.insert(1, alert)
        return "\n\n".join(sections)

    @staticmethod
    def guide_loading_status_context(metadata: dict[str, Any]) -> str:
        """Tell the agent which requested guide shards were not loaded this turn."""
        files = [item for item in metadata.get("files") or [] if isinstance(item, dict)]
        omitted = [
            str(item.get("path") or "").strip()
            for item in files
            if item.get("omitted") and str(item.get("path") or "").strip()
        ]
        missing = [
            str(path).strip()
            for path in metadata.get("missing") or []
            if str(path).strip()
        ]
        if not omitted and not missing:
            return ""

        lines = [
            "## Guide Loading Status",
            "WARNING: not every requested detailed guide was loaded for this turn.",
            "Use only the guide text that is present below; do not assume omitted rules are available.",
        ]
        if omitted:
            lines.append("Omitted because the guide expansion budget was reached: " + ", ".join(omitted))
        if missing:
            lines.append("Unavailable guide paths: " + ", ".join(missing))
        lines.append(
            "Keep the loaded guides in priority order and request omitted paths on the next turn when they are needed."
        )
        return "\n".join(lines)

    @staticmethod
    def guide_declaration_alert(
        declaration: dict[str, Any],
        allowed_paths: list[str],
    ) -> str:
        status = str(declaration.get("status") or "missing")
        invalid = list(declaration.get("invalid_paths") or [])
        reason = str(declaration.get("error") or "").strip()
        details = []
        if status == "missing":
            details.append(f"THE PREVIOUS RESPONSE OMITTED THE REQUIRED {NEXT_GUIDES_MARKER} LINE.")
        else:
            details.append(f"THE PREVIOUS {NEXT_GUIDES_MARKER} LINE WAS INVALID.")
        if reason:
            details.append(reason)
        if invalid:
            details.append("Invalid names: " + ", ".join(invalid))
        details.extend(
            [
                "Include one corrected NEXT_GUIDES line alongside your normal task response and tool calls. "
                "Do not reply with only metadata. Continue the current step, or arm the required event "
                "wait before yielding. Guide correction does not replace task execution.",
                f'Example: {NEXT_GUIDES_MARKER}: ["agent-guide/06-planning-execution-rhythm.md"]',
                "Allowed paths: " + ", ".join(allowed_paths),
            ]
        )
        return "\n".join(details)

    async def apply_agent_guide_declaration(
        self,
        guide_context_state: dict[str, Any],
        declaration_state: dict[str, Any],
        text: str,
        *,
        round_index: int,
        source: str,
    ) -> bool:
        prior_declaration = (declaration_state.get("round"), declaration_state.get("status"),
                             declaration_state.get("ranked_paths"))
        allowed_paths = [
            str(item.get("path") or "")
            for item in self.available_guide_shards()
            if item.get("path")
        ]
        declaration = parse_next_guide_declaration(text, allowed_paths)
        if declaration["status"] == "missing":
            return False

        declaration_state["round"] = round_index
        declaration_state["source"] = source
        declaration_state["status"] = declaration["status"]
        if declaration["status"] != "valid":
            declaration_state["alert"] = self.guide_declaration_alert(declaration, allowed_paths)
            await self.record(
                "guide_context_declaration_invalid",
                level="warning",
                internal=True,
                round=round_index,
                source=source,
                error=declaration.get("error"),
                invalid_paths=declaration.get("invalid_paths") or [],
            )
            return False

        ranked_paths = list(declaration["paths"])
        if (
            prior_declaration == (round_index, "valid", ranked_paths)
        ):
            return True
        if getattr(getattr(self.config, "ai", None), "context_engine", "legacy") == "heap":
            guide_metadata = {"files": [], "missing": []}
            for selected in ranked_paths:
                path = self.resolve_context_file_path(selected)
                if path and path.is_file():
                    guide_metadata["files"].append({"path": selected, "chars": len(path.read_text(encoding="utf-8"))})
                else:
                    guide_metadata["missing"].append(selected)
        else:
            _, guide_metadata = self.load_turn_guide_expansions(ranked_paths)
        effective_paths = self.effective_guide_paths_or_previous(
            guide_metadata,
            list(guide_context_state.get("paths") or []),
        )
        omitted_paths = [
            str(item.get("path") or "")
            for item in guide_metadata.get("files") or []
            if isinstance(item, dict) and item.get("omitted")
        ]
        previous = list(guide_context_state.get("paths") or [])
        guide_context_state["paths"] = effective_paths
        guide_context_state["reason"] = "Declared by the agent for its next reasoning turn."
        guide_context_state["revision"] = int(guide_context_state.get("revision") or 0) + 1
        declaration_state["alert"] = ""
        declaration_state["ranked_paths"] = ranked_paths
        event_type = "guide_context_selected" if not previous else "guide_context_changed"
        await self.record(
            event_type,
            internal=True,
            source="agent_next_guides_declaration",
            declaration_source=source,
            trigger_round=round_index,
            ranked_paths=ranked_paths,
            selected_paths=effective_paths,
            effective_paths=effective_paths,
            omitted_guide_paths=omitted_paths,
            previous_paths=previous,
            reason=guide_context_state["reason"],
            revision=guide_context_state["revision"],
            **guide_metadata,
        )
        return True

    async def record_mcp_connection_event(self, *, via: str, tool: str | None = None) -> None:
        """Record a stale transport detected by the MCP client.

        The event is diagnostic only. No replacement MCP process is started by
        the client because doing so would lose the in-memory hardware state.
        """
        consume_event = getattr(self.mcp, "consume_connection_event", None)
        event = consume_event() if consume_event is not None else None
        if not event:
            return
        await self.record(
            "mcp_connection_stale",
            via=via,
            tool=tool,
            **event,
        )

    def load_turn_guide_expansions(self, paths: list[str]) -> tuple[str, dict[str, Any]]:
        header = (
            "# Turn-Scoped Detailed Guide Expansions\n"
            "These detailed guide files were selected for this model turn only. "
            "Re-evaluate guide needs on the next turn.\n\n"
        )
        sections: list[str] = []
        loaded: list[dict[str, Any]] = []
        missing: list[str] = []
        current_chars = len(header)
        capacity_reached = False
        seen: set[str] = set()
        for raw_path in paths:
            clean_path = str(raw_path).strip().replace("\\", "/")
            if not clean_path or clean_path in seen:
                continue
            seen.add(clean_path)
            found = None
            for source, root in self.pinned_context_roots():
                candidate = (root / clean_path).resolve()
                try:
                    candidate.relative_to(root.resolve())
                except ValueError:
                    continue
                if candidate.is_file() and candidate.suffix.lower() == ".md":
                    found = (source, root.resolve(), candidate)
                    break
            if found is None:
                missing.append(clean_path)
                continue
            source, root, path = found
            text = path.read_text(encoding="utf-8").strip()
            section = f"### {clean_path}\n{text}"
            next_chars = len(section) + 2
            if capacity_reached or current_chars + next_chars > GUIDE_EXPANSION_CHAR_LIMIT:
                capacity_reached = True
                loaded.append(
                    {
                        "path": clean_path,
                        "omitted": True,
                        "reason": "guide_priority_budget_exhausted",
                        "chars": len(text),
                    }
                )
                continue
            sections.append(section)
            current_chars += next_chars
            loaded.append({"path": clean_path, "source": source, "root": str(root), "chars": len(text), "sent_chars": len(section)})
        if not sections:
            return "", {"files": loaded, "missing": missing, "sent_chars": 0}
        context = header + "\n\n".join(sections)
        return context, {
            "files": loaded,
            "missing": missing,
            "sent_chars": len(context),
        }

    async def broadcast_event(self, event: dict[str, Any]) -> None:
        message = json.dumps({"type": "event", "event": event}, ensure_ascii=True)
        stale = []
        for client in list(self.clients):
            try:
                await client.send(message)
            except Exception:
                stale.append(client)
        for client in stale:
            self.clients.discard(client)

    async def record(self, event_type: str, *, defer_notifications: bool = False, **fields: Any) -> dict[str, Any]:
        recorder = self.recorder
        fields.setdefault("run_id", recorder.run_id)
        event = recorder.append(event_type, **fields)
        if defer_notifications:
            asyncio.create_task(self.notify_recorded_event(recorder, event))
            return event
        await self.notify_recorded_event(recorder, event)
        return event

    async def record_stage_tool_call(self, call_event_id: float, **fields: Any) -> dict[str, Any]:
        recorder = self.recorder
        fields.setdefault("run_id", recorder.run_id)
        event = await asyncio.to_thread(
            recorder.append, "mcp_tool_call", t=call_event_id, **fields
        )
        asyncio.create_task(self.notify_recorded_event(recorder, event))
        return event

    async def notify_recorded_event(self, recorder: RunRecorder, event: dict[str, Any]) -> None:
        # Do not inject an event from an in-flight agent/background run into a
        # different run currently displayed in the UI.
        clients = {
            client for client in getattr(self, "clients", set())
            if getattr(self, "_dashboard_view_recorders", {}).get(client, self._selected_recorder).run_id == recorder.run_id
        }
        if clients:
            await self.broadcast_to_clients(clients, {"type": "event", "event": event}, timeout_seconds=5.0)
        await self._dispatch_event_wakeups(event)
        if event.get("type") in {"agent_prompt", "agent_steer", "ai_eval_prompt"}:
            reminder = self._webhook_handoff_tasks.pop(recorder.run_id, None)
            if reminder is not None and not reminder.done():
                reminder.cancel()
        protocol_webhook = getattr(self, "protocol_webhook", None)
        if protocol_webhook is not None and protocol_webhook.enabled:
            webhook_task = asyncio.create_task(self.notify_protocol_webhook(recorder, event))
            self._dashboard_tasks.add(webhook_task)
            webhook_task.add_done_callback(self._dashboard_tasks.discard)
        is_handoff = (
            event.get("type") == "dashboard_tool_result"
            and event.get("tool") == GOAL_USER_INPUT_TOOL
            and isinstance(event.get("result"), dict)
            and event["result"].get("handoff") is True
            and event["result"].get("ok") is True
        )
        if self.telegram.enabled and (event.get("type") == "agent_response" or is_handoff):
            telegram_task = asyncio.create_task(self.notify_telegram(recorder, event))
            self._dashboard_tasks.add(telegram_task)
            telegram_task.add_done_callback(self._dashboard_tasks.discard)

    async def notify_telegram(self, recorder: RunRecorder, event: dict[str, Any]) -> None:
        if event.get("hidden") and event.get("type") != "agent_response":
            return
        try:
            if event.get("type") == "dashboard_tool_result":
                result = event["result"]
                options = result.get("options") or []
                option_lines = "\n".join(f"{index}. {item}" for index, item in enumerate(options, 1))
                await self.telegram.send_formatted(
                    "Input required", recorder.run_id,
                    "Reply to this message to continue.",
                    fields=(("Question", str(result.get("question") or "")),
                            ("Reason", str(result.get("reason") or "")),
                            ("Options", option_lines)),
                    force_reply=True,
                )
            else:
                text = str(event.get("text") or event.get("error") or "").strip()
                if text:
                    title = "Error" if event.get("level") == "error" else "Agent response"
                    await self.telegram.send_formatted(title, recorder.run_id, text)
        except Exception:
            self.telegram.last_error = "Telegram delivery failed. Check the bot connection in Settings."

    async def send_protocol_notification(
        self, recorder: RunRecorder, *, status: str, step: int | str,
        total_steps: int | str, detail: str, snapshot_path: str | None,
    ) -> dict[str, Any]:
        webhook_delivery: dict[str, Any] = {"ok": False, "enabled": False}
        telegram_delivery: dict[str, Any] = {"ok": False, "enabled": False}
        if self.protocol_webhook.enabled:
            try:
                payload = self.protocol_webhook.build_payload(
                    protocol=self._protocol_name_from_events(recorder.events_for_run(recorder.run_id)),
                    run_id=recorder.run_id, status=status, step=step,
                    total_steps=total_steps, detail=detail, snapshot_path=snapshot_path,
                )
                webhook_delivery = await asyncio.to_thread(self.protocol_webhook._post_sync, payload)
                webhook_delivery = {key: value for key, value in webhook_delivery.items()
                                    if key != "response_body"}
            except (OSError, ValueError) as exc:
                webhook_delivery = {"ok": False, "enabled": True, "error": str(exc)}
        if self.telegram.enabled:
            labels = {
                "running": "Running", "success": "Completed", "error": "Error",
                "blocked": "Blocked", "paused": "Paused", "cancelled": "Cancelled",
            }
            try:
                await self.telegram.send_formatted(
                    "Protocol status", recorder.run_id, detail,
                    fields=(("Status", labels.get(status, status)),
                            ("Step", f"{step}/{total_steps}")),
                )
                telegram_delivery = {"ok": True, "enabled": True}
            except Exception:
                telegram_delivery = {"ok": False, "enabled": True,
                                     "error": "Telegram delivery failed. Check the bot connection in Settings."}
        success = bool(webhook_delivery.get("ok") or telegram_delivery.get("ok"))
        result = {"ok": success, "status": status,
                  "delivery": webhook_delivery, "telegram_delivery": telegram_delivery}
        if not success:
            result["error"] = "No notification channel accepted the update. Check Notifications in Settings."
        return result

    async def handle_telegram_message(self, text: str, reply_run_id: str | None) -> str | None:
        run_id = self.recorder.run_id
        if reply_run_id and reply_run_id != run_id:
            await self.telegram.send_formatted(
                "Previous run", run_id,
                "This reply belongs to another run. Send a new message to reach the active run.")
            return None
        text = text.strip()
        parts = text.split(None, 1)
        command = parts[0] if parts else ""
        argument = parts[1] if len(parts) > 1 else ""
        command = command.split("@", 1)[0].lower() if command.startswith("/") else ""
        if command in {"/start", "/help"}:
            await self.telegram.send_formatted(
                "Commands", run_id,
                "/status - Run status and matrix image\n"
                "/matrix - Current matrix image\n"
                "/runs - Five recent runs\n"
                "/model - View and change the agent model\n"
                "/goal [objective] - View or set the active run goal\n"
                "/new [name] - Create a run when the system is idle\n\n"
                "Messages and replies to requests go to the agent in the active run.")
            return None
        if command == "/status":
            await self.telegram.send_formatted("Status", run_id, self.telegram_status_text())
            await self.send_telegram_matrix(report_unavailable=True)
            return None
        if command == "/matrix":
            await self.send_telegram_matrix(report_unavailable=True)
            return None
        if command == "/runs":
            runs = self.recorder.list_runs()[:5]
            lines = [f"{'*' if item['run_id'] == run_id else '-'} {item.get('name') or 'Unnamed'}"
                     for item in runs]
            await self.telegram.send_formatted(
                "Recent runs", run_id, "\n".join(lines) or "No runs recorded yet.")
            return None
        if command == "/model":
            await self.send_telegram_model_menu()
            return None
        if command == "/goal":
            objective = argument.strip()
            if not objective:
                goal = self.goal_status()
                current = str(goal.get("objective") or "").strip()
                await self.telegram.send_formatted(
                    "Goal", run_id,
                    f"Status: {str(goal.get('status') or 'none').title()}\n"
                    f"Objective: {current or 'No goal is set.'}\n\n"
                    "Use /goal <objective> to set a goal and start the agent.",
                )
                return None
            updating = bool(self.goal_status().get("objective"))
            queued = self._agent_task is not None and not self._agent_task.done()
            try:
                await self.handle_message(None, {
                    "type": "goal_set", "run_id": run_id,
                    "objective": objective, "start_agent": False,
                })
            except (ValueError, RuntimeError) as exc:
                await self.telegram.send_formatted("Goal not set", run_id, str(exc))
                return None
            await self.queue_agent_prompt(None, objective, requested_run_id=run_id)
            await self.telegram.send_formatted(
                "Goal updated" if updating else "Goal set",
                run_id, objective,
                fields=(("Agent", "Queued after the current turn" if queued else "Started"),),
            )
            return None
        if command == "/new":
            try:
                await self.create_dashboard_run(argument.strip() or "BoxMini experiment")
            except RuntimeError as exc:
                await self.telegram.send_formatted("Run busy", run_id, str(exc))
            else:
                try:
                    await self.telegram.send_formatted(
                        "Run created", self.recorder.run_id,
                        f"Name: {self.recorder.read_metadata().get('name', 'BoxMini experiment')}\n"
                        "You can now send messages to this run.")
                except Exception:
                    self.telegram.last_error = "Telegram acknowledgement failed after creating the run."
            return None
        if command:
            await self.telegram.send_formatted(
                "Unknown command", run_id, "Use /help to see the available commands.")
            return None
        if not text:
            return None
        queued = self._agent_task is not None and not self._agent_task.done()
        await self.queue_agent_prompt(None, text, requested_run_id=run_id)
        try:
            await self.telegram.send_formatted(
                "Message queued" if queued else "Message sent", run_id,
                "The agent will receive it after its current turn." if queued else "The agent received your message.")
        except Exception:
            self.telegram.last_error = "Telegram acknowledgement failed after queueing the message."
        return None

    @staticmethod
    def telegram_profile_key(profile_id: str) -> str:
        return hashlib.sha256(profile_id.encode("utf-8")).hexdigest()[:16]

    async def send_telegram_model_menu(self, *, page: int | None = None,
                                       message_id: int | None = None) -> None:
        status = self.ai.status()
        profiles = status.get("profiles") or []
        active = status.get("active_profile") or ""
        if page is None:
            page = next((index // 8 for index, item in enumerate(profiles)
                         if item.get("id") == active), 0)
        page_count = max(1, (len(profiles) + 7) // 8)
        page = max(0, min(page, page_count - 1))
        keyboard = []
        for item in profiles[page * 8:(page + 1) * 8]:
            profile_id = str(item.get("id") or "")
            label = str(item.get("label") or item.get("model") or profile_id)
            if item.get("reasoning_effort") and item["reasoning_effort"].lower() not in label.lower():
                label += f" · {item['reasoning_effort']}"
            prefix = "✓ " if profile_id == active else "· " if item.get("configured") is False else ""
            if item.get("configured") is False:
                label += " (not configured)"
            keyboard.append([{"text": (prefix + label)[:64],
                              "callback_data": f"m:s:{self.telegram_profile_key(profile_id)}"}])
        navigation = []
        if page > 0:
            navigation.append({"text": "‹ Previous", "callback_data": f"m:p:{page - 1}"})
        if page + 1 < page_count:
            navigation.append({"text": "Next ›", "callback_data": f"m:p:{page + 1}"})
        if navigation:
            keyboard.append(navigation)
        selected = next((item for item in profiles if item.get("id") == active), {})
        current = str(selected.get("label") or selected.get("model") or active or "None")
        body = f"Active: {current}\nPage {page + 1}/{page_count}"
        if self.run_switch_blocker():
            body += "\nModel changes are unavailable while the run is busy."
        await self.telegram.send_menu("Models", self.recorder.run_id, body, keyboard,
                                      message_id=message_id)

    async def handle_telegram_callback(self, data: str, menu_run_id: str | None,
                                       message_id: int | None) -> str:
        if not menu_run_id or menu_run_id != self.recorder.run_id:
            return "This menu belongs to another run. Send /model again."
        if data.startswith("m:p:"):
            try:
                page = int(data[4:])
            except ValueError:
                return "Invalid menu."
            await self.send_telegram_model_menu(page=page, message_id=message_id)
            return ""
        if not data.startswith("m:s:"):
            return "Invalid selection."
        key = data[4:]
        profiles = self.ai.status().get("profiles") or []
        profile = next((item for item in profiles
                        if self.telegram_profile_key(str(item.get("id") or "")) == key), None)
        if profile is None:
            return "That model is no longer available. Send /model again."
        if profile.get("configured") is False:
            return "That model is not configured."
        if profile.get("id") == self.ai.status().get("active_profile"):
            return "That model is already active."
        try:
            await self.select_dashboard_ai_profile(str(profile["id"]))
        except (RuntimeError, ValueError):
            return "The model cannot be changed now. Check the run and try again."
        try:
            await self.send_telegram_model_menu(message_id=message_id)
        except Exception:
            self.telegram.last_error = "Telegram model menu could not refresh after selection."
        return f"Active model: {profile.get('label') or profile['id']}"

    def telegram_status_text(self) -> str:
        recorder = self.recorder
        goal = self.goal_status(run_id=recorder.run_id, recorder=recorder)
        live = self.live if isinstance(self.live, dict) else {}
        scene = live.get("scene") if isinstance(live.get("scene"), dict) else {}
        runtime = live.get("runtime") if isinstance(live.get("runtime"), dict) else {}
        executor = scene.get("executor") or runtime.get("executor") or {}
        planning = scene.get("planning_job") or runtime.get("planning_job") or {}
        if executor.get("is_executing"):
            plan = "Executing"
        elif planning.get("running"):
            plan = "Planning"
        else:
            plan = "Idle"
        objective = next((line.strip() for line in str(goal.get("objective") or "").splitlines()
                          if line.strip()), "No active goal")
        if len(objective) > 140:
            objective = objective[:137] + "..."
        goal_state = {"active": "Active", "paused": "Paused",
                      "complete": "Completed", "none": "No goal"}.get(
                          goal["status"], str(goal["status"]))
        return (
            f"Run: {recorder.read_metadata().get('name') or 'BoxMini experiment'}\n"
            f"Agent: {'Working' if goal['agent_busy'] else 'Idle'}"
            f" | Queue: {len(self._agent_queue)}\n"
            f"Goal: {goal_state} - {objective}\n"
            f"Hardware: {'Connected' if self.mcp.running else 'Disconnected'}"
            f" | Plan: {plan}"
        )

    async def send_telegram_matrix(self, *, report_unavailable: bool) -> None:
        run_id = self.recorder.run_id
        if not self.mcp.running:
            if report_unavailable:
                await self.telegram.send_formatted("Matrix", run_id, "The MCP is not connected.")
            return
        try:
            from backend.matrix_telegram_image import render_matrix_scene

            scene = await self.safe_dashboard_scene(
                prefer_file=True, runtime=(self.live or {}).get("runtime"),
            )
            image = await asyncio.to_thread(render_matrix_scene, scene)
            await self.telegram.send_photo(
                run_id, image, title="Matrix visualizer", mime_type="image/png",
            )
        except Exception:
            if report_unavailable:
                await self.telegram.send_formatted(
                    "Matrix", run_id, "The matrix image is currently unavailable.")

    async def list_chat_images(self, recorder: RunRecorder) -> dict[str, Any]:
        paths: list[str] = []
        for folder in ("visualizers", "chat_images"):
            root = recorder.run_dir / "artifacts" / folder
            if root.is_dir():
                paths.extend(str(path.relative_to(recorder.run_dir)).replace("\\", "/")
                             for path in sorted(root.iterdir(), key=lambda item: item.stat().st_mtime)
                             if path.is_file())

        def collect(value: Any) -> None:
            if isinstance(value, dict):
                path = value.get("path") or value.get("absolute_path")
                if isinstance(path, str):
                    paths.append(path)
                for key in ("image_artifacts", "artifact", "captures", "capture", "result"):
                    if key in value:
                        collect(value[key])
            elif isinstance(value, list):
                for item in value:
                    collect(item)

        events = await asyncio.to_thread(recorder.events_for_run, recorder.run_id, 1000)
        for event in events:
            if event.get("type") in {"mcp_tool_result", "dashboard_tool_result", "melting_curve_capture_photo", "agent_image"}:
                collect(event.get("result") or event.get("capture") or event)
        captures_root = recorder.run_dir / "captures"
        if captures_root.is_dir():
            recent_captures = heapq.nlargest(
                30,
                (path for path in captures_root.rglob("*")
                 if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png"}),
                key=lambda path: path.stat().st_mtime,
            )
            paths.extend(str(path.relative_to(recorder.run_dir)).replace("\\", "/")
                         for path in recent_captures)
        images = []
        seen = set()
        for path in reversed(paths):
            if path in seen or Path(path).suffix.lower() not in {".jpg", ".jpeg", ".png"}:
                continue
            seen.add(path)
            try:
                resolved = resolve_run_artifact_path(
                    recorder.runs_dir, recorder.run_id, path,
                    captures_dir=self.config.captures_dir,
                )
            except ValueError:
                continue
            stat = resolved.stat()
            images.append({"path": path, "name": resolved.name, "bytes": stat.st_size,
                           "modified_at": stat.st_mtime})
        images.sort(key=lambda item: item["modified_at"], reverse=True)
        images = images[:30]
        return {"ok": True, "images": images}

    async def send_chat_image(self, recorder: RunRecorder, arguments: dict[str, Any]) -> dict[str, Any]:
        source = str(arguments.get("source") or "").lower()
        caption = str(arguments.get("caption") or "").strip()[:700] or source.title()
        if source in {"matrix", "streamer"}:
            frame = await self.safe_frame(
                source, "snapshot" if source == "matrix" else "processed",
                max_width=1280, max_height=960, image_quality=82,
            )
            encoded = frame.get("base64") if isinstance(frame, dict) else None
            if not encoded:
                raise ValueError(f"No {source} image is currently available.")
            try:
                image = base64.b64decode(encoded, validate=True)
            except ValueError as exc:
                raise ValueError("The visualizer returned invalid image data.") from exc
            suffix = ".jpg"
        elif source == "artifact":
            requested = str(arguments.get("artifact_path") or "").strip()
            if not requested:
                raise ValueError("artifact_path is required for a saved image.")
            listed = await self.list_chat_images(recorder)
            if requested not in {item["path"] for item in listed["images"]}:
                raise ValueError("Image is not in this run's recorded image catalog.")
            path = resolve_run_artifact_path(
                recorder.runs_dir, recorder.run_id, requested,
                captures_dir=self.config.captures_dir,
            )
            if path.stat().st_size > 10_000_000:
                raise ValueError("The image exceeds Telegram's 10 MB photo limit.")
            image = await asyncio.to_thread(path.read_bytes)
            suffix = path.suffix.lower()
        else:
            raise ValueError("source must be matrix, streamer, or artifact.")
        mime_type = (
            "image/png" if image.startswith(b"\x89PNG\r\n\x1a\n") else
            "image/jpeg" if image.startswith(b"\xff\xd8\xff") else ""
        )
        if not mime_type or suffix not in {".jpg", ".jpeg", ".png"}:
            raise ValueError("Only PNG and JPEG image artifacts can be sent.")
        if not image or len(image) > 10_000_000:
            raise ValueError("The image exceeds Telegram's 10 MB photo limit.")
        folder = recorder.run_dir / "artifacts" / "chat_images"
        folder.mkdir(parents=True, exist_ok=True)
        relative = Path("artifacts") / "chat_images" / f"{time.time_ns()}_{source}{'.png' if mime_type == 'image/png' else '.jpg'}"
        await asyncio.to_thread((recorder.run_dir / relative).write_bytes, image)
        artifact_path = relative.as_posix()
        delivered = False
        error = ""
        if self.telegram.enabled:
            try:
                await self.telegram.send_photo(
                    recorder.run_id, image, caption=caption, mime_type=mime_type,
                    title="Result image" if source == "artifact" else f"{source.title()} image",
                )
                delivered = True
            except Exception:
                error = "Telegram could not deliver the image. Check the bot connection in Settings."
        else:
            error = "Telegram is not configured. The image was added to the dashboard conversation."
        await self.record_for_run(
            recorder.run_id, "agent_image", path=artifact_path, caption=caption,
            source=source, mime_type=mime_type, telegram_delivered=delivered,
        )
        return {"ok": delivered, "path": artifact_path,
                "telegram_delivered": delivered, **({"error": error} if error else {})}

    @staticmethod
    def _protocol_name_from_events(events: list[dict[str, Any]], fallback: str = "DropLogic protocol") -> str:
        for event in events:
            if event.get("type") not in {"goal_set", "goal_updated", "agent_prompt", "agent_steer", "ai_eval_prompt"}:
                continue
            text = str(event.get("objective") or event.get("prompt") or "").strip()
            if text:
                first = next((line.strip(" #*-\t") for line in text.splitlines() if line.strip()), "")
                return first[:120] or fallback
        return fallback

    def _webhook_event_spec(self, recorder: RunRecorder, event: dict[str, Any]) -> dict[str, Any] | None:
        event_type = str(event.get("type") or "")
        tool = str(event.get("tool") or "")
        result = event.get("result") if isinstance(event.get("result"), dict) else {}
        high_level_tools = {
            "load_system", "restart_system", "plan_move", "plan_reservoir_extraction",
            "execute_segment_to_breakpoint", "verify_droplets", "start_temperature_routine",
            "temperature_hold", "start_melting_curve_capture", "capture_droplet_images",
            "report_generate_run_report",
        }
        if event_type in {"goal_set", "goal_updated"}:
            return {"category": "start", "status": "running", "detail": "Protocol started."}
        if event_type == "goal_completed":
            return {"category": "completion", "status": "success", "detail": str(event.get("summary") or "Protocol completed.")[:500]}
        if event_type == "goal_cleared":
            return {"category": "completion", "status": "cancelled", "detail": "Protocol goal was cancelled."}
        if event_type == "goal_paused":
            return {"category": "completion", "status": "paused", "detail": "Protocol paused by the operator."}
        if event_type == "dashboard_handoff_suppressed":
            return {"category": "handoffs", "status": "running", "detail": "Routine blocker is being recovered autonomously."}
        if event_type == "dashboard_tool_result" and tool == GOAL_USER_INPUT_TOOL and result.get("handoff"):
            return {"category": "handoffs", "status": "paused", "detail": str(result.get("question") or "Operator action required.")[:500]}
        if event_type in {"agent_response", "agent_finished"} and event.get("level") == "error":
            return {"category": "errors", "status": "error", "detail": str(event.get("error") or event.get("message") or "Agent error.")[:500]}
        if event_type == "mcp_tool_result" and tool in high_level_tools:
            if event.get("ok") is False:
                return {"category": "errors", "status": "error", "detail": str(result.get("error") or f"{tool} failed.")[:500]}
            return {"category": "major_steps", "status": "running", "detail": f"Major step completed: {tool}."}
        return None

    def _automatic_webhook_category_enabled(self, category: str) -> bool:
        """Return whether an internally recorded event may be forwarded.

        Explicit dashboard_send_protocol_update calls do not use this gate.
        Keeping the policy here makes automatic delivery auditable and keeps
        initialization/tool traffic silent unless the operator opts in.
        """
        policy = self.config.protocol_webhook
        if not policy.automatic_events_enabled:
            return False
        return {
            "start": policy.notify_start,
            "major_steps": policy.notify_major_steps,
            "errors": policy.notify_errors,
            "completion": policy.notify_completion,
            "handoffs": policy.notify_handoffs,
        }.get(category, False)

    async def notify_protocol_webhook(self, recorder: RunRecorder, event: dict[str, Any]) -> None:
        if not self.protocol_webhook.enabled:
            return
        spec = self._webhook_event_spec(recorder, event)
        if spec is None:
            return
        if not self._automatic_webhook_category_enabled(str(spec.get("category") or "")):
            return
        run_id = recorder.run_id
        key = f"{run_id}:{event.get('t')}:{event.get('type')}"
        events = recorder.events_for_run(run_id)
        step = sum(
            1 for item in events
            if (item_spec := self._webhook_event_spec(recorder, item)) is not None
            and self._automatic_webhook_category_enabled(str(item_spec.get("category") or ""))
        )
        try:
            await self.protocol_webhook.send_once(
                key,
                protocol=self._protocol_name_from_events(events),
                run_id=run_id,
                status=spec["status"],
                step=step,
                total_steps="?",
                detail=spec["detail"],
            )
            if spec["status"] == "paused" and event.get("type") == "dashboard_tool_result":
                self.schedule_webhook_handoff_reminder(recorder, event)
        except Exception:
            # Webhook delivery is observability only and must never interrupt hardware.
            return

    def schedule_webhook_handoff_reminder(self, recorder: RunRecorder, event: dict[str, Any]) -> None:
        if not self._automatic_webhook_category_enabled("handoffs"):
            return
        delay = float(self.config.protocol_webhook.handoff_reminder_seconds or 0)
        if delay <= 0:
            return
        run_id = recorder.run_id
        previous = self._webhook_handoff_tasks.pop(run_id, None)
        if previous is not None and not previous.done():
            previous.cancel()
        task = asyncio.create_task(self._send_webhook_handoff_reminder(recorder, event, delay))
        self._webhook_handoff_tasks[run_id] = task
        self._dashboard_tasks.add(task)
        task.add_done_callback(self._dashboard_tasks.discard)

    async def _send_webhook_handoff_reminder(
        self, recorder: RunRecorder, event: dict[str, Any], delay: float,
    ) -> None:
        try:
            await asyncio.sleep(max(1.0, delay))
            handoff_t = float(event.get("t") or 0)
            later = recorder.events_for_run(recorder.run_id)
            if any(
                item.get("type") in {"agent_prompt", "agent_steer", "ai_eval_prompt"}
                and float(item.get("t") or 0) > handoff_t
                for item in later
            ):
                return
            events = recorder.events_for_run(recorder.run_id)
            step = sum(
                1 for item in events
                if (spec := self._webhook_event_spec(recorder, item)) is not None
                and self._automatic_webhook_category_enabled(str(spec.get("category") or ""))
            )
            await self.protocol_webhook.send_once(
                f"{recorder.run_id}:{event.get('t')}:handoff-reminder",
                protocol=self._protocol_name_from_events(events),
                run_id=recorder.run_id,
                status="paused",
                step=step,
                total_steps="?",
                detail="Reminder: operator confirmation is still required to continue the protocol.",
            )
        except asyncio.CancelledError:
            return
        except Exception:
            return

    async def record_for_run(self, run_id: str, event_type: str, **fields: Any) -> dict[str, Any]:
        """Record a background event in the run that created the work.

        Long-lived monitors can outlive the run currently selected in the UI.
        They must never append their results to whichever run happens to be
        active when the event arrives.
        """
        target_run_id = str(run_id or self.recorder.run_id)
        target_recorder = (
            self.recorder
            if target_run_id == self.recorder.run_id
            else self.recorder.open_run(target_run_id, remember_active=False)
        )
        fields.setdefault("run_id", target_run_id)
        event = target_recorder.append(event_type, **fields)
        await self.notify_recorded_event(target_recorder, event)
        return event

    def _restore_event_wakeups(self) -> None:
        """Restore unexpired subscriptions from the append-only run log."""
        now = time.time()
        for event in self.recorder.events_for_run(self.recorder.run_id):
            event_type = str(event.get("type") or "")
            if event_type == "dashboard_event_wakeup_armed":
                subscription_id = str(event.get("subscription_id") or "").strip()
                if not subscription_id:
                    continue
                expires_at = parse_optional_float(event.get("expires_at"))
                if expires_at is not None and expires_at <= now:
                    continue
                self._event_wakeups[subscription_id] = {
                    "subscription_id": subscription_id,
                    "run_id": str(event.get("run_id") or self.recorder.run_id),
                    "event_types": [str(item) for item in event.get("event_types") or [] if str(item).strip()],
                    "filter": dict(event.get("filter") or {}),
                    "conditions": list(event.get("conditions") or []),
                    "goal_event_id": event.get("goal_event_id"),
                    "instruction": str(event.get("instruction") or ""),
                    "once": bool(event.get("once", True)),
                    "max_triggers": int(event.get("max_triggers") or 1),
                    "trigger_count": 0,
                    "created_at": event.get("created_at"),
                    "listen_since_t": event.get("listen_since_t"),
                    "expires_at": expires_at,
                    "websocket": None,
                }
            elif event_type == "dashboard_event_wakeup_triggered":
                subscription_id = str(event.get("subscription_id") or "").strip()
                if subscription_id:
                    subscription = self._event_wakeups.get(subscription_id)
                    if subscription is not None:
                        trigger_count = int(event.get("trigger_count") or 0)
                        subscription["trigger_count"] = trigger_count
                        terminal_failure = (event.get("event") or {}).get("type") in {"dashboard_event_wait_timeout", "operation_monitor_failed"}
                        if subscription.get("once", True) or trigger_count >= max(1, int(subscription.get("max_triggers") or 1)) or terminal_failure:
                            self._event_wakeups.pop(subscription_id, None)
            elif event_type in {"dashboard_event_wakeup_cancelled", "dashboard_event_wakeup_expired"}:
                subscription_id = str(event.get("subscription_id") or "").strip()
                if subscription_id:
                    self._event_wakeups.pop(subscription_id, None)

    def _switch_run(self, recorder: Any) -> None:
        """Switch the active run without discarding other live subscriptions."""
        self.recorder = recorder
        self.long_term_memory = self._memory_store_for(recorder)
        recorder.catalog_roots = getattr(self, "_settings_run_roots", (recorder.runs_dir,))
        if getattr(getattr(self, "config", None), "unified_output", False):
            self.mcp.env["DROPLOGIC_OUTPUT_ROOT"] = str(recorder.run_dir)
            self.mcp.env["DROPLOGIC_CAPTURE_ROOT"] = str(run_capture_dir(recorder.runs_dir, recorder.run_id))
            log_dir = run_log_dir(recorder.runs_dir, recorder.run_id)
            self.mcp.env["DROPLOGIC_LOG_DIR"] = str(log_dir)
            self.mcp.env["DROPLOGIC_LOG_FILE"] = str(log_dir / "droplogic_debug.log")
            self.mcp.errlog_path = str(log_dir / "mcp.stderr.log")
        self._restore_event_wakeups()

    def analyze_ai_eval_run(self, run_id: str) -> dict[str, Any] | None:
        """Score a reasoning evaluation from recorded calls, independent of prose."""
        recorder = self._selected_recorder.open_run(run_id, remember_active=False)
        metadata = recorder.read_metadata()
        evaluation = metadata.get("ai_eval")
        if not isinstance(evaluation, dict):
            return None
        events = recorder.events_for_run(run_id)
        result = score_ai_eval_events(events)
        if result is None:
            return None
        evaluation["status"] = result["status"]
        evaluation["result"] = result
        metadata["ai_eval"] = evaluation
        recorder.write_metadata(metadata)
        return result


    def active_event_wakeup_summaries(self, run_id: str | None = None) -> list[dict[str, Any]]:
        """Return all unexpired subscriptions for one run in a model-safe shape."""
        target_run_id = str(run_id or self.recorder.run_id)
        now = time.time()
        summaries = []
        for subscription in self._event_wakeups.values():
            if str(subscription.get("run_id") or "") != target_run_id:
                continue
            expires_at = parse_optional_float(subscription.get("expires_at"))
            if expires_at is not None and expires_at <= now:
                continue
            summaries.append(
                {
                    "subscription_id": subscription.get("subscription_id"),
                    "event_types": list(subscription.get("event_types") or []),
                    "filter": dict(subscription.get("filter") or {}),
                    "conditions": list(subscription.get("conditions") or []),
                    "instruction": str(subscription.get("instruction") or "")[:800],
                    "once": bool(subscription.get("once", True)),
                    "max_triggers": int(subscription.get("max_triggers") or 1),
                    "trigger_count": int(subscription.get("trigger_count") or 0),
                    "created_at": subscription.get("created_at"),
                    "listen_since_t": subscription.get("listen_since_t"),
                    "expires_at": subscription.get("expires_at"),
                }
            )
        return sorted(summaries, key=lambda item: str(item.get("created_at") or ""))

    def dashboard_event_catalog(self, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return exact, documented event names available to agent wakeups."""
        arguments = arguments or {}
        category = str(arguments.get("category") or "").strip()
        entries = []
        for event_type, details in sorted(DASHBOARD_EVENT_CATALOG.items()):
            if category and str(details.get("category") or "") != category:
                continue
            entries.append({"event_type": event_type, **details})
        observed: list[str] = []
        if bool(arguments.get("include_observed", True)):
            observed = sorted(
                {
                    str(event.get("type") or "")
                    for event in self.recorder.events_for_run(self.recorder.run_id)
                    if str(event.get("type") or "").strip()
                }
            )
        return {
            "ok": True,
            "run_id": self.recorder.run_id,
            "category": category or None,
            "events": entries,
            "subscribable_event_types": [
                entry["event_type"] for entry in entries if entry.get("subscribable")
            ],
            "active_waits": self.active_event_wakeup_summaries(),
            "active_operations": self.active_operation_summaries(),
            "state_sources": STATE_SOURCES,
            "observed_event_types": observed,
            "matching": "event_types and filter fields use exact equality; dotted filter keys address nested fields.",
            "important": (
                "Only catalog event_type names are subscribable. A similarly named field inside an MCP tool result "
                "is not an event. Prefer terminal events plus operation_monitor_failed, filtered by operation_id. "
                "For any supported state field use state_changed with watch and conditions. "
                "Observers run without model calls. Every wait also wakes on timeout; verify ok/reason on wakeup."
            ),
        }

    @staticmethod
    def _event_wakeup_value(event: dict[str, Any], key: str) -> Any:
        value: Any = event
        for part in str(key).split("."):
            if not isinstance(value, dict) or part not in value:
                return None
            value = value[part]
        return value

    def _event_wakeup_matches(self, subscription: dict[str, Any], event: dict[str, Any]) -> bool:
        subscription_run = str(subscription.get("run_id") or "")
        event_run = str(event.get("run_id") or "")
        if subscription_run and event_run and subscription_run != event_run:
            return False
        if (event.get("type") == "operation_monitor_failed"
                and (subscription.get("filter") or {}).get("operation_id") == event.get("operation_id")
                and event.get("operation_id")):
            return True
        if str(event.get("type") or "") not in set(subscription.get("event_types") or []):
            return False
        filters = subscription.get("filter") or {}
        if not isinstance(filters, dict):
            return False
        if event.get("type") == "state_changed" and event.get("initial") and not subscription.get("conditions") and filters.get("initial") is not True:
            return False
        return (all(self._event_wakeup_value(event, key) == value for key, value in filters.items())
                and matches_conditions(event, subscription.get("conditions") or []))

    async def _dispatch_event_wakeups(self, event: dict[str, Any]) -> None:
        if not self._event_wakeups:
            return
        now = time.time()
        matching: list[dict[str, Any]] = []
        expired: list[str] = []
        for subscription_id, subscription in list(self._event_wakeups.items()):
            expires_at = parse_optional_float(subscription.get("expires_at"))
            if expires_at is not None and expires_at <= now:
                expired.append(subscription_id)
                continue
            if self._event_wakeup_matches(subscription, event):
                matching.append(subscription)
        for subscription_id in expired:
            subscription = self._event_wakeups.pop(subscription_id, None)
            if subscription is not None:
                # The independent observer timer delivers the timeout even if
                # no hardware/UI event arrives. Keep it armed until that tick.
                self._event_wakeups[subscription_id] = subscription
        for subscription in matching:
            await self._trigger_event_wakeup(subscription, event, queue_agent=True)

    async def _trigger_event_wakeup(
        self,
        subscription: dict[str, Any],
        event: dict[str, Any],
        *,
        queue_agent: bool,
    ) -> bool:
        """Consume one matching event and optionally enqueue a fresh agent turn."""
        subscription_id = str(subscription.get("subscription_id") or "")
        current = self._event_wakeups.get(subscription_id)
        if current is None:
            return False
        if not self.wakeup_goal_is_current(current["run_id"], current.get("goal_event_id")):
            self._event_wakeups.pop(subscription_id, None)
            await self._record_event_wakeup_lifecycle(
                "dashboard_event_wakeup_cancelled",
                current,
                reason="goal_replaced",
            )
            self.persist_event_observers()
            return False
        trigger_count = int(current.get("trigger_count") or 0) + 1
        current["trigger_count"] = trigger_count
        once = bool(current.get("once", True))
        max_triggers = max(1, int(current.get("max_triggers") or 1))
        if once or trigger_count >= max_triggers or event.get("type") in {"dashboard_event_wait_timeout", "operation_monitor_failed"}:
            self._event_wakeups.pop(subscription_id, None)
        await self._record_event_wakeup_lifecycle(
            "dashboard_event_wakeup_triggered",
            current,
            event=event,
            trigger_count=trigger_count,
            immediate=not queue_agent,
        )
        if queue_agent:
            prompt = self._event_wakeup_prompt(current, event)
            if hasattr(self, "_wakeup_outbox"):
                delivery_id = f"{subscription_id}:{trigger_count}"
                self._wakeup_outbox[delivery_id] = {"prompt": prompt, "run_id": current["run_id"], "goal_event_id": current.get("goal_event_id")}
                self.persist_event_observers()
            await self.queue_agent_prompt(
                current.get("websocket"),
                prompt,
                requested_run_id=str(current.get("run_id") or self.recorder.run_id),
                event_type="agent_event_wakeup",
            )
        self.persist_event_observers()
        return True

    @staticmethod
    def _event_wakeup_prompt(subscription: dict[str, Any], event: dict[str, Any]) -> str:
        encoded = json.dumps(event, ensure_ascii=True, default=str)
        if len(encoded) > 12000:
            encoded = encoded[:12000] + "\n...[event payload truncated by dashboard]"
        return (
            "This is a continuation of the same dashboard run and agent thread, not a new user request. "
            "Preserve the prior goal, decisions, tool results, guide choices, and execution history. "
            "Do not re-initialize, reset, delete, or otherwise restart work merely because this is a new reasoning turn.\n\n"
            "A dashboard event you explicitly asked to monitor has fired. Continue the saved request or active "
            "objective from the current authoritative state; re-check live state and do not assume the work is complete.\n\n"
            f"RUN CONTINUATION: run_id={subscription.get('run_id')}, subscription_id={subscription.get('subscription_id')}\n\n"
            f"WAKEUP INSTRUCTION:\n{subscription.get('instruction', '')}\n\n"
            f"TRIGGER EVENT:\n{encoded}"
        )

    async def _record_event_wakeup_lifecycle(
        self,
        event_type: str,
        subscription: dict[str, Any],
        **fields: Any,
    ) -> None:
        await self.record_for_run(
            str(subscription.get("run_id") or self.recorder.run_id),
            event_type,
            subscription_id=subscription.get("subscription_id"),
            event_types=subscription.get("event_types"),
            **fields,
        )

    @staticmethod
    def prompt_is_temperature_correction(prompt: str) -> bool:
        """Recognize an explicit temperature/incubation correction."""
        text = " ".join(str(prompt or "").casefold().split())
        has_temperature = any(
            marker in text
            for marker in ("incub", "temperatura", "temperature", "setpoint", "celsius", "°c", "grados")
        )
        if not has_temperature:
            return False
        has_action = any(
            marker in text
            for marker in (
                "pon", "poner", "cambia", "cambiar", "set", "change", "incub",
                "mantén", "mantener", "hold", "start", "reanuda", "reintenta",
            )
        )
        # Spanish requests often omit the unit ("incubación a 35").
        has_value = bool(
            re.search(
                r"(?:°\s*c|\bcelsius\b|\bgrados?\b|\b(?:[1-9]|[1-9][0-9]|1[0-9]{2})(?:[.,][0-9]+)?\b)",
                text,
            )
        )
        return has_action and has_value

    async def cancel_superseded_thermal_work(
        self,
        prompt: str,
        *,
        persist_goal_correction: bool = True,
    ) -> dict[str, Any] | None:
        """Cancel old thermal work before an operator temperature correction."""
        if not self.prompt_is_temperature_correction(prompt):
            return None
        run_id = self.recorder.run_id
        old_status: dict[str, Any] = {}
        active_thermal_statuses: list[dict[str, Any]] = []
        cancel_results: list[Any] = []
        # Invalidate observers synchronously before any awaited MCP call. This
        # closes the race where the old routine finishes while its status is
        # being queried and queues a stale continuation.
        thermal_types = {
            "melting_curve_capture_finished",
            "temperature_routine_finished",
            "temperature_routine_failed",
        }
        removed_subscriptions: list[dict[str, Any]] = []
        for subscription_id, subscription in list(self._event_wakeups.items()):
            if str(subscription.get("run_id") or "") != run_id:
                continue
            event_types = set(subscription.get("event_types") or [])
            if not event_types.intersection(thermal_types):
                continue
            removed = self._event_wakeups.pop(subscription_id, None)
            if removed is not None:
                removed_subscriptions.append(removed)
        self._agent_queue = [
            queued
            for queued in self._agent_queue
            if not (
                str(queued.get("run_id") or "") == run_id
                and str(queued.get("event_type") or "") == "agent_event_wakeup"
            )
        ]
        for delivery_id, item in list(getattr(self, "_wakeup_outbox", {}).items()):
            if str(item.get("run_id") or "") == run_id:
                self._wakeup_outbox.pop(delivery_id, None)
        self.persist_event_observers()
        if getattr(self.mcp, "running", False):
            for status_tool, cancel_tool in (
                ("melting_curve_capture_status", "cancel_melting_curve_capture"),
                ("temperature_routine_status", "cancel_temperature_routine"),
            ):
                status_result = await self.guarded_safe_tool(
                    status_tool, {}, via="dashboard_user.temperature_correction"
                )
                payload = compact_tool_payload(status_result)
                if not isinstance(payload, dict) or not bool(payload.get("running")):
                    continue
                active_thermal_statuses.append(payload)
                if not old_status:
                    old_status = payload
                cancel_result = await self.guarded_safe_tool(
                    cancel_tool, {}, via="dashboard_user.temperature_correction"
                )
                cancel_results.append(cancel_result)
                active_step = payload.get("active_step")
                await self.record(
                    "thermal_routine_cancelled_for_user_correction",
                    routine_id=payload.get("routine_id"),
                    status_tool=status_tool,
                    cancel_tool=cancel_tool,
                    previous_target_c=active_step.get("target_c") if isinstance(active_step, dict) else payload.get("target_c"),
                    prompt=prompt,
                    result=compact_tool_payload(cancel_result),
                )

        for subscription in removed_subscriptions:
            await self._record_event_wakeup_lifecycle(
                "dashboard_event_wakeup_cancelled",
                subscription,
                reason="superseded_by_user_temperature_correction",
            )

        if persist_goal_correction:
            goal = self.goal_status()
            if goal.get("status") == "active" and goal.get("objective"):
                await self.record(
                    "goal_updated",
                    objective=goal["objective"],
                    previous_status=goal.get("status"),
                    user_instruction=prompt,
                    reason="authoritative_temperature_correction",
                )
        return {
            "ok": True,
            "temperature_correction": True,
            "previous_routine_id": old_status.get("routine_id"),
            "previous_routine_running": bool(old_status.get("running")),
            "cancelled": bool(cancel_results),
        }

    @staticmethod
    def _event_time_value(event: dict[str, Any]) -> float:
        value = parse_optional_float(event.get("t"))
        if value is not None:
            return value
        timestamp = str(event.get("ts") or "").strip()
        if not timestamp:
            return 0.0
        try:
            return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0

    def _current_agent_turn_started_at(self, events: list[dict[str, Any]]) -> float:
        for event in reversed(events):
            if str(event.get("type") or "") == "agent_started":
                started_at = self._event_time_value(event)
                if started_at > 0:
                    return started_at
        return time.time()

    def _matching_event_since(
        self,
        subscription: dict[str, Any],
        events: list[dict[str, Any]],
        listen_since_t: float,
    ) -> dict[str, Any] | None:
        # An explicit operation ID uniquely identifies its terminal result,
        # even if it finished before the current turn. Other event waits keep
        # their turn boundary so old state changes cannot satisfy a new wait.
        operation_id = (subscription.get("filter") or {}).get("operation_id")
        terminal_types = self.operation_terminal_event_types() if operation_id else set()
        for event in reversed(events):
            if self._event_time_value(event) < listen_since_t:
                if not operation_id:
                    break
                if event.get("type") not in terminal_types:
                    continue
            if self._event_wakeup_matches(subscription, event):
                return event
        return None

    async def arm_event_wakeup(self, arguments: dict[str, Any], websocket: Any) -> dict[str, Any]:
        raw_types = arguments.get("event_types")
        if not isinstance(raw_types, list):
            return {"ok": False, "error": "event_types must be a non-empty array of exact event type strings."}
        event_types = list(dict.fromkeys(str(item).strip() for item in raw_types if str(item).strip()))
        if not event_types or len(event_types) > 8:
            return {"ok": False, "error": "event_types must contain between 1 and 8 event types."}
        unsupported = [
            event_type
            for event_type in event_types
            if event_type not in DASHBOARD_EVENT_CATALOG
            or not DASHBOARD_EVENT_CATALOG[event_type].get("subscribable")
        ]
        if unsupported:
            return {
                "ok": False,
                "error": (
                    "Unknown or non-subscribable dashboard event type(s): "
                    f"{unsupported}. Call {DASHBOARD_LIST_EVENTS_TOOL} and use exact event_type names from its catalog."
                ),
                "unsupported_event_types": unsupported,
                "subscribable_event_types": sorted(
                    event_type
                    for event_type, details in DASHBOARD_EVENT_CATALOG.items()
                    if details.get("subscribable")
                ),
                "isError": True,
            }
        if "researcher_task_finished" in event_types:
            active_goal = self.goal_status()
            if active_goal.get("status") == "active" and active_goal.get("objective"):
                return {
                    "ok": False,
                    "isError": True,
                    "error": (
                        "The acquisition goal is still active. After researcher_submit is accepted, "
                        "call dashboard_complete_goal with an explicit complete-or-partial handoff summary "
                        "before arming the researcher_task_finished wait."
                    ),
                    "required_tool": GOAL_COMPLETE_TOOL,
                }
        instruction = str(arguments.get("instruction") or "").strip()
        if not instruction:
            return {"ok": False, "error": "instruction is required so the next turn knows what to verify."}
        if len(instruction) > 4000:
            return {"ok": False, "error": "instruction exceeds the 4000-character limit."}
        filters = arguments.get("filter") or {}
        if not isinstance(filters, dict) or len(filters) > 20:
            return {"ok": False, "error": "filter must be an object with at most 20 exact field matches."}
        filters = dict(filters)
        conditions = arguments.get("conditions") or []
        watch = arguments.get("watch")
        # Named events and sampled state observations are distinct contracts.
        # Never silently add a predicate to an operation's one terminal event.
        state_watch = event_types == ["state_changed"]
        if (watch is not None or conditions) and not state_watch:
            return {
                "ok": False, "isError": True, "armed": False,
                "error_code": "invalid_event_wait_mode",
                "error": (
                    "watch and conditions are supported only with event_types=['state_changed']. "
                    "For a named completion event, omit watch and conditions and use the operation's exact filter. "
                    "No wait was armed; correct the request and continue in this turn."
                ),
            }
        watch_error = validate_watch(watch, conditions)
        if watch_error:
            return {"ok": False, "isError": True, "error": watch_error}
        events_for_run = getattr(self.recorder, "events_for_run", None)
        run_events = list(events_for_run(self.recorder.run_id)) if callable(events_for_run) else []
        operation_error = self.event_wait_operation_error(filters, run_events)
        if operation_error is not None:
            return operation_error
        timeout_seconds = parse_optional_float(arguments.get("timeout_seconds"))
        timeout_seconds = 3600.0 if timeout_seconds is None else max(1.0, min(86400.0, timeout_seconds))
        once = bool(arguments.get("once", True))
        try:
            max_triggers = int(arguments.get("max_triggers") or 1)
        except (TypeError, ValueError):
            max_triggers = 1
        max_triggers = max(1, min(20, max_triggers))
        if once:
            max_triggers = 1
        active_for_run = self.active_event_wakeup_summaries(self.recorder.run_id)
        if len(active_for_run) >= MAX_ACTIVE_EVENT_WAKEUPS_PER_RUN:
            return {
                "ok": False,
                "error": (
                    f"This run already has {len(active_for_run)} active event waits; cancel or let one expire "
                    "before arming another."
                ),
                "active_waits": active_for_run,
                "isError": True,
            }
        initial_watch_event = None
        if watch is not None:
            try:
                monitor, observed = await self.prepare_state_watch(watch, filters)
            except Exception as exc:
                return {"ok": False, "isError": True, "error": str(exc)}
            filters["operation_id"] = monitor["operation_id"]
            initial_watch_event = {"type": "state_changed", "run_id": self.recorder.run_id,
                                   **self.monitor_event_fields(monitor), "state": observed,
                                   "previous": observed, "initial": True, "t": time.time()}
        # A failed observer must wake a terminal/conditional wait too. Do not
        # apply success-only field conditions to infrastructure failures.
        run_events = list(events_for_run(self.recorder.run_id)) if callable(events_for_run) else []
        listen_since_t = self._current_agent_turn_started_at(run_events)
        latest_goal_revision = self.latest_goal_revision_event(run_events)
        goal_event_id = latest_goal_revision.get("t") if latest_goal_revision else None
        # A wait created after the previous goal already completed is a
        # standalone continuation. Explicit waits armed before completion keep
        # their goal binding and are allowed to wake normally.
        if goal_event_id is not None:
            goal_time = self._event_time_value(latest_goal_revision)
            latest_terminal = next(
                (event for event in reversed(run_events)
                 if event.get("type") in {"goal_completed", "goal_cleared"}),
                None,
            )
            if latest_terminal is not None and self._event_time_value(latest_terminal) > goal_time:
                goal_event_id = None

        subscription_id = f"wake_{uuid.uuid4().hex[:12]}"
        subscription = {
            "subscription_id": subscription_id,
            "run_id": self.recorder.run_id,
            "event_types": event_types,
            "filter": filters,
            "conditions": conditions,
            "goal_event_id": goal_event_id,
            "instruction": instruction,
            "once": once,
            "max_triggers": max_triggers,
            "trigger_count": 0,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "listen_since_t": listen_since_t,
            "expires_at": time.time() + timeout_seconds,
            "websocket": websocket,
        }
        # Record directly instead of going through ``record`` so an agent
        # cannot accidentally wake itself by subscribing to the lifecycle
        # event that confirms the subscription was armed.
        await self._record_event_wakeup_lifecycle(
            "dashboard_event_wakeup_armed",
            subscription,
            filter=filters,
            conditions=conditions,
            goal_event_id=goal_event_id,
            instruction=instruction,
            once=once,
            max_triggers=max_triggers,
            created_at=subscription["created_at"],
            listen_since_t=listen_since_t,
            expires_at=subscription["expires_at"],
        )
        self._event_wakeups[subscription_id] = subscription
        self.persist_event_observers()
        self.ensure_state_event_monitoring()
        # Re-read after recording the subscription lifecycle. A background
        # event can be appended while that await yields; scanning afterward
        # closes the gap without allowing both an immediate result and a
        # separately queued continuation for the same event.
        run_events = list(events_for_run(self.recorder.run_id)) if callable(events_for_run) else run_events
        recent_match = self._matching_event_since(subscription, run_events, listen_since_t)
        if recent_match is None and initial_watch_event is not None and self._event_wakeup_matches(subscription, initial_watch_event):
            recent_match = initial_watch_event
        if recent_match is not None and subscription_id in self._event_wakeups:
            await self._trigger_event_wakeup(subscription, recent_match, queue_agent=False)
            return {
                "ok": True,
                "armed": False,
                "triggered_immediately": True,
                "subscription_id": subscription_id,
                "run_id": self.recorder.run_id,
                "event_types": event_types,
                "filter": filters,
                "matched_event": recent_match,
                "message": (
                    "A matching event has already occurred. It is returned here for "
                    "immediate handling; no duplicate background continuation remains armed."
                ),
            }
        return {
            "ok": True,
            "armed": True,
            "subscription_id": subscription_id,
            "run_id": self.recorder.run_id,
            "event_types": event_types,
            "filter": filters,
            "once": once,
            "max_triggers": max_triggers,
            "listen_since_t": listen_since_t,
            "expires_at": subscription["expires_at"],
            "message": "The dashboard will queue a fresh agent turn when a matching event is recorded.",
        }

    async def cancel_event_wakeup(self, arguments: dict[str, Any]) -> dict[str, Any]:
        subscription_id = str(arguments.get("subscription_id") or "").strip()
        subscription = self._event_wakeups.pop(subscription_id, None)
        if subscription is None:
            return {"ok": False, "error": f"Unknown or already inactive event-wakeup subscription: {subscription_id}"}
        await self._record_event_wakeup_lifecycle(
            "dashboard_event_wakeup_cancelled",
            subscription,
            reason="cancelled_by_agent",
        )
        self.persist_event_observers()
        return {"ok": True, "cancelled": True, "subscription_id": subscription_id}

    async def cancel_run_event_wakeups(self, run_id: str, *, reason: str) -> int:
        cancelled = []
        for subscription_id, subscription in list(self._event_wakeups.items()):
            if str(subscription.get("run_id") or "") == run_id:
                self._event_wakeups.pop(subscription_id, None)
                cancelled.append(subscription)
        self._agent_queue = [
            item for item in self._agent_queue
            if not (
                isinstance(item, dict)
                and item.get("run_id") == run_id
                and item.get("event_type") == "agent_event_wakeup"
            )
        ]
        for delivery_id, item in list(getattr(self, "_wakeup_outbox", {}).items()):
            if str(item.get("run_id") or "") == run_id:
                self._wakeup_outbox.pop(delivery_id, None)
        self.persist_event_observers()
        for subscription in cancelled:
            await self._record_event_wakeup_lifecycle(
                "dashboard_event_wakeup_cancelled", subscription, reason=reason
            )
        return len(cancelled)

    async def capture_model_context(
        self,
        payload: dict[str, Any],
        metadata: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Persist the exact provider payload for one model round.

        This is deliberately a run artifact rather than an event field: full
        prompts/tool schemas can be large, while the model-response event only
        needs a stable reference and a small hover preview.
        """
        if not self.context_capture_enabled:
            return None
        rounds_dir = self.recorder.run_dir / "artifacts" / "model_context" / "rounds"
        rounds_dir.mkdir(parents=True, exist_ok=True)
        round_index = int(metadata.get("round") or 0)
        transport = safe_filename(str(metadata.get("transport") or "provider")) or "provider"
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        context_id = f"{stamp}_{round_index:03d}_{transport}_{uuid.uuid4().hex[:8]}"
        path = rounds_dir / f"{context_id}.json"
        encoded = json.dumps(payload, ensure_ascii=True, indent=2, default=str) + "\n"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(encoded, encoding="utf-8")
        temporary.replace(path)
        relative = path.relative_to(self.recorder.run_dir).as_posix()
        purpose = str(metadata.get("purpose") or "agent_turn")
        stack_key = (str(self.recorder.run_dir), transport, str(payload.get("model") or ""), purpose,
                     str(metadata.get("context_session_key") or ""), str(metadata.get("context_profile") or ""),
                     str(metadata.get("provider_base_url") or ""))
        stacks = getattr(self, "_context_capture_stacks", None)
        if stacks is None:
            stacks = self._context_capture_stacks = {}
        previous_stack = stacks.get(stack_key)
        if previous_stack is None:
            # Restore continuity after a Dashboard restart, keeping compactor
            # calls and different models/transports out of the comparison.
            for candidate in sorted(rounds_dir.glob("*.stack.json"), reverse=True):
                try:
                    saved = json.loads(candidate.read_text(encoding="utf-8"))
                    if saved.get("capture_key") == list(stack_key):
                        previous_stack = saved
                        break
                except (OSError, ValueError):
                    continue
        stack = await asyncio.to_thread(build_context_stack, payload, previous_stack, metadata.get("stack_hints"))
        stack.update({"capture_key": list(stack_key), "artifact_path": relative,
                      "previous_artifact_path": previous_stack.get("artifact_path") if previous_stack else None,
                      "purpose": purpose, "engine": metadata.get("context_engine", "legacy")})
        system_budget = metadata.get("system_budget")
        if isinstance(system_budget, dict):
            system_entries = [entry for entry in stack.get("entries", []) if entry.get("region") == "system"]
            system_tokens = sum(int(entry.get("tokens") or 0) for entry in system_entries)
            stack["budgets"] = {"system": {
                **system_budget,
                "tokens_estimate": system_tokens,
                "within_limit": system_tokens <= int(system_budget.get("token_limit") or 0),
            }}
        stack_path = path.with_suffix(".stack.json")
        stack_temp = stack_path.with_suffix(".tmp")
        stack_temp.write_text(json.dumps(stack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        stack_temp.replace(stack_path)
        if len(stacks) >= 64 and stack_key not in stacks:
            stacks.pop(next(iter(stacks)))
        stacks[stack_key] = stack
        # Keep the event lightweight: the complete payload is in the artifact;
        # only a small hover preview belongs in events.jsonl/context analysis.
        preview_limit = 360
        preview = encoded[:preview_limit].rstrip()
        if len(encoded) > preview_limit:
            preview += "\n… [preview truncated]"
        return {
            "artifact_path": relative,
            "bytes": len(encoded.encode("utf-8")),
            "round": round_index,
            "transport": transport,
            "preview": preview,
            "usage_purpose": metadata.get("purpose") or "agent_turn",
            "stack_path": stack_path.relative_to(self.recorder.run_dir).as_posix(),
            "previous_artifact_path": stack["previous_artifact_path"],
            "stable_prefix": stack["prefix"],
            "stack_tokens_estimate": stack["total_tokens_estimate"],
        }

    def maybe_start_melting_curve_monitor(
        self,
        tool: str,
        *payloads: Any,
        call_event_id: Any = None,
        via: str = "",
    ) -> None:
        if hasattr(self, "_state_monitors"):
            return  # Unified observer owns capture and terminal delivery.
        if str(tool or "") != "start_melting_curve_capture":
            return
        reference = self.extract_melting_curve_status_reference(*payloads)
        if not reference:
            return
        routine_id = str(reference.get("routine_id") or "").strip()
        metadata_path = str(reference.get("metadata_path") or "").strip()
        task_key = routine_id or metadata_path
        if not task_key:
            return
        existing = self._melting_curve_monitor_tasks.get(task_key)
        if existing is not None and not existing.done():
            return
        task = asyncio.create_task(
            self.monitor_melting_curve_capture(
                routine_id=routine_id,
                metadata_path=metadata_path,
                call_event_id=call_event_id,
                via=via,
                run_id=self.recorder.run_id,
            )
        )
        self._melting_curve_monitor_tasks[task_key] = task

    def extract_melting_curve_status_reference(self, *payloads: Any) -> dict[str, Any] | None:
        for payload in payloads:
            for root in self.iter_payload_roots(payload):
                if not isinstance(root, dict):
                    continue
                candidate = root.get("result") if isinstance(root.get("result"), dict) else root
                routine_id = str(candidate.get("routine_id") or "").strip()
                metadata_path = str(candidate.get("metadata_path") or "").strip()
                if routine_id or metadata_path:
                    return {
                        "routine_id": routine_id,
                        "metadata_path": metadata_path,
                    }
        return None

    def iter_payload_roots(self, payload: Any) -> list[Any]:
        roots: list[Any] = []

        def add(value: Any) -> None:
            if value is not None:
                roots.append(value)

        add(payload)
        compact = compact_tool_payload(payload)
        add(compact)
        if isinstance(payload, dict):
            add(payload.get("result"))
            add(self.deep_get(payload, "result.result"))
            add(self.deep_get(payload, "structuredContent"))
            add(self.deep_get(payload, "structuredContent.result"))
            add(self.deep_get(payload, "result.structuredContent"))
            add(self.deep_get(payload, "result.structuredContent.result"))
            content = payload.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        parsed = self.parse_json_object(part["text"])
                        add(parsed)
        if isinstance(compact, dict):
            add(compact.get("result"))
        return roots

    @staticmethod
    def parse_json_object(text: str) -> Any:
        value = str(text or "").strip()
        if not value or value[0] not in "{[":
            return None
        try:
            return json.loads(value)
        except Exception:
            return None

    async def monitor_melting_curve_capture(
        self,
        routine_id: str,
        metadata_path: str,
        call_event_id: Any = None,
        via: str = "",
        run_id: str = "",
    ) -> None:
        path = Path(metadata_path) if metadata_path else None
        idle_after_finished = 0
        missing_since = time.monotonic()
        while self.mcp.running:
            try:
                status = None
                if path is not None and path.is_file():
                    with path.open("r", encoding="utf-8") as handle:
                        status = json.load(handle)
                elif time.monotonic() - missing_since > 20.0:
                    payload = compact_tool_payload(await self.safe_tool("melting_curve_capture_status", {}))
                    if isinstance(payload, dict):
                        status = payload.get("result") if isinstance(payload.get("result"), dict) else payload
                if isinstance(status, dict):
                    await self.emit_melting_curve_capture_events(
                        status,
                        routine_id=routine_id or str(status.get("routine_id") or ""),
                        call_event_id=call_event_id,
                        via=via,
                        run_id=run_id,
                    )
                    if status.get("running") is False:
                        idle_after_finished += 1
                        if idle_after_finished >= 2:
                            await self.record_for_run(
                                run_id,
                                "melting_curve_capture_finished",
                                tool="start_melting_curve_capture",
                                routine_id=routine_id or status.get("routine_id"),
                                ok=bool(status.get("ok")),
                                completed=bool(status.get("completed")),
                                completed_steps=status.get("completed_steps"),
                                requested_steps=status.get("requested_steps"),
                                output_dir=status.get("output_dir"),
                                metadata_path=status.get("metadata_path") or metadata_path,
                                parent_call_event_id=call_event_id,
                                via=via,
                            )
                            break
            except Exception as exc:
                await self.record_for_run(
                    run_id,
                    "melting_curve_capture_monitor_error",
                    level="warning",
                    routine_id=routine_id,
                    metadata_path=metadata_path,
                    message=str(exc),
                    parent_call_event_id=call_event_id,
                    via=via,
                )
            await asyncio.sleep(1.0)

    async def emit_melting_curve_capture_events(
        self,
        status: dict[str, Any],
        routine_id: str = "",
        call_event_id: Any = None,
        via: str = "",
        run_id: str = "",
    ) -> None:
        results = status.get("results")
        if not isinstance(results, list):
            last = status.get("last_result")
            results = [last] if isinstance(last, dict) else []
        for step in results:
            if not isinstance(step, dict):
                continue
            capture = step.get("capture")
            if not isinstance(capture, dict):
                continue
            paths = []
            from backend.capture_manifest import read_capture_manifest
            manifest = ()
            if capture.get("metadata_path"):
                try:
                    manifest = await asyncio.to_thread(read_capture_manifest, str(capture["metadata_path"]))
                except (OSError, ValueError):
                    # A partial/unavailable manifest is retried on the next
                    # monitor tick; sample paths remain useful in the meantime.
                    pass
            details_by_path = {str(item["path"]): item for item in manifest}
            paths.extend(details_by_path)
            if capture.get("path"):
                paths.append(capture.get("path"))
            for item in capture.get("paths_sample") or []:
                if item:
                    paths.append(item)
            for raw_path in dict.fromkeys(str(item) for item in paths if str(item or "").strip()):
                capture_key = f"{routine_id}:{raw_path}"
                if capture_key in self._melting_curve_seen_captures:
                    continue
                self._melting_curve_seen_captures.add(capture_key)
                image_path = Path(raw_path)
                captured_t = time.time()
                captured_ts = datetime.now(timezone.utc).isoformat()
                if image_path.is_file():
                    try:
                        captured_t = image_path.stat().st_mtime
                        captured_ts = datetime.fromtimestamp(captured_t, timezone.utc).isoformat()
                    except Exception:
                        pass
                capture_event = {
                    "droplet_id": details_by_path.get(raw_path, {}).get("droplet_id"),
                    "channel": details_by_path.get(raw_path, {}).get("channel"),
                    "path": raw_path,
                    "absolute_path": raw_path,
                    "mime_type": capture.get("mime_type") or "image/png",
                    "source": capture.get("source") or capture.get("capture_mode") or status.get("capture_mode"),
                    "temperature_label": capture.get("temperature_label"),
                    "target_c": step.get("target_c"),
                    "step_index": step.get("index"),
                    "output_dir": capture.get("output_dir"),
                    "metadata_path": capture.get("metadata_path") or status.get("metadata_path"),
                }
                await self.record_for_run(
                    run_id,
                    "melting_curve_capture_photo",
                    t=captured_t,
                    ts=captured_ts,
                    tool="start_melting_curve_capture",
                    routine_id=routine_id or status.get("routine_id"),
                    step_index=step.get("index"),
                    target_c=step.get("target_c"),
                    temperature_label=capture.get("temperature_label"),
                    capture=capture_event,
                    result={"capture": capture_event},
                    parent_call_event_id=call_event_id,
                    via=via,
        )

    async def guarded_safe_tool(
        self,
        tool: str,
        arguments: dict[str, Any] | None = None,
        *,
        via: str,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        call = await self.record("mcp_tool_call", tool=tool, arguments=arguments or {}, via=via)
        guard_result = await self.mcp_health_guard_result(tool, via=via, arguments=arguments)
        result = guard_result if guard_result is not None else await self.safe_tool(tool, arguments, timeout_seconds=timeout_seconds, via=via)
        await self.record("mcp_tool_result", tool=tool, result=result,
                          ok=mcp_tool_call_succeeded(result), via=via, call_event_id=call["t"])
        return result

    async def call_stage_motion_tool(
        self,
        arguments: dict[str, Any],
        source: str,
        call_event_id: Any = None,
        preset_category: str = "stage",
    ) -> dict[str, Any]:
        guard_result = await self.mcp_health_guard_result("move_stage", via=source, arguments=arguments)
        if guard_result is not None:
            return guard_result
        await self.broadcast_stage_motion_start(
            arguments,
            source=source,
            call_event_id=call_event_id,
            preset_category=preset_category,
        )
        result = await self.safe_tool("move_stage", arguments, via=source)
        await self.broadcast_stage_motion_end(
            arguments,
            result=result,
            source=source,
            call_event_id=call_event_id,
            preset_category=preset_category,
        )
        return result

    def verify_droplet_ids_from_arguments(self, arguments: dict[str, Any]) -> list[int]:
        if not isinstance(arguments, dict):
            return []
        raw_ids = arguments.get("droplet_ids")
        if raw_ids is None:
            return []
        if isinstance(raw_ids, (str, int, float)):
            raw_ids = [raw_ids]
        if not isinstance(raw_ids, list):
            return []
        ids: list[int] = []
        for item in raw_ids:
            try:
                ids.append(int(item))
            except Exception:
                continue
        return ids

    def ensure_verify_droplets_save_path(
        self,
        arguments: dict[str, Any],
        source: str,
        call_event_id: Any = None,
    ) -> tuple[dict[str, Any], str | None]:
        call_arguments = dict(arguments or {})
        existing_path = str(call_arguments.get("save_frames_path") or "").strip()
        if existing_path:
            return call_arguments, None

        frame_idx = call_arguments.get("frame_idx")
        frame_label = f"frame_{frame_idx}" if frame_idx is not None else "frame_unknown"
        source_label = safe_filename(source or "verify")
        event_label = str(call_event_id).replace(".", "_") if call_event_id is not None else str(int(time.time() * 1000))
        output_dir = (
            self.recorder.run_dir
            / "artifacts"
            / "verify_droplets"
            / safe_filename(f"{source_label}_{frame_label}_{event_label}")
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        call_arguments["save_frames_path"] = str(output_dir)
        return call_arguments, str(output_dir)

    async def call_verify_droplets_observed(
        self,
        arguments: dict[str, Any],
        source: str,
        call_event_id: Any = None,
    ) -> Any:
        result, _timing = await self.call_verify_droplets_observed_timed(
            arguments,
            source=source,
            call_event_id=call_event_id,
        )
        return result

    async def call_verify_droplets_observed_timed(
        self,
        arguments: dict[str, Any],
        source: str,
        call_event_id: Any = None,
    ) -> tuple[Any, dict[str, float]]:
        arguments, auto_save_path = self.ensure_verify_droplets_save_path(
            arguments,
            source=source,
            call_event_id=call_event_id,
        )
        ids = self.verify_droplet_ids_from_arguments(arguments)
        if len(ids) <= 1:
            result, timing = await self.mcp.call_tool_timed("verify_droplets", arguments)
            await self.broadcast_verify_stage_movements(
                compact_tool_payload(result),
                source=source,
                call_event_id=call_event_id,
            )
            if ids:
                await self.refresh_live_after_stage_observation()
            payload = compact_tool_payload(result)
            if auto_save_path and isinstance(payload, dict):
                payload["dashboard_auto_save_frames_path"] = auto_save_path
                result = replace_mcp_text_payload(result, payload)
            return result, timing

        started = time.perf_counter()
        validation_results: dict[str, Any] = {}
        frame_files: dict[str, Any] = {}
        stage_movements: list[dict[str, Any]] = []
        sub_results: list[dict[str, Any]] = []
        attempts: dict[str, Any] = {}
        attempt_frame_files: dict[str, Any] = {}
        checked_droplets: list[dict[str, Any]] = []
        timings: list[dict[str, float]] = []
        overall_ok = True

        for droplet_id in ids:
            sub_arguments = dict(arguments)
            sub_arguments["droplet_ids"] = [droplet_id]
            sub_result, sub_timing = await self.mcp.call_tool_timed("verify_droplets", sub_arguments)
            sub_payload = compact_tool_payload(sub_result)
            sub_ok = mcp_tool_call_succeeded(sub_result)
            overall_ok = overall_ok and sub_ok
            timings.append(sub_timing)

            step_event = await self.record(
                "verify_droplet_step",
                tool="verify_droplets",
                droplet_id=droplet_id,
                frame_idx=arguments.get("frame_idx"),
                ok=sub_ok,
                result=compact_tool_payload(sub_result),
                parent_call_event_id=call_event_id,
                via=source,
            )
            await self.broadcast_verify_stage_movements(
                sub_payload,
                source=source,
                call_event_id=call_event_id,
                step_event_id=step_event.get("t"),
            )
            await self.refresh_live_after_stage_observation()

            if isinstance(sub_payload, dict):
                extracted_validation = sub_payload.get("validation_results")
                extracted_files = sub_payload.get("frame_files")
                if extracted_validation is None and isinstance(sub_payload.get("result"), list):
                    result_list = sub_payload.get("result") or []
                    extracted_validation = result_list[0] if len(result_list) >= 1 else None
                    extracted_files = result_list[1] if len(result_list) >= 2 else extracted_files
                if isinstance(extracted_validation, dict):
                    for key, value in extracted_validation.items():
                        validation_results[str(key)] = value
                if isinstance(extracted_files, dict):
                    for key, value in extracted_files.items():
                        frame_files[str(key)] = value
                for movement in sub_payload.get("stage_movements") or []:
                    if isinstance(movement, dict):
                        stage_movements.append(movement)
                attempts.update(sub_payload.get("attempts") or {})
                attempt_frame_files.update(sub_payload.get("attempt_frame_files") or {})
                checked_droplets.extend((sub_payload.get("droplets") or {}).get("droplets") or [])

            sub_results.append(
                {
                    "droplet_id": droplet_id,
                    "ok": sub_ok,
                    **({"error": sub_payload.get("error")} if isinstance(sub_payload, dict) and sub_payload.get("error") else {}),
                }
            )

        timing = {
            "mcp_lock_wait_seconds": round(sum(item.get("mcp_lock_wait_seconds", 0.0) for item in timings), 4),
            "mcp_call_seconds": round(sum(item.get("mcp_call_seconds", 0.0) for item in timings), 4),
            "mcp_total_seconds": round(max(0.0, time.perf_counter() - started), 4),
            "dashboard_split_calls": len(sub_results),
        }
        payload = {
            "ok": overall_ok,
            "frame_idx": arguments.get("frame_idx"),
            "droplet_ids": ids,
            "validation_results": validation_results,
            "frame_files": frame_files,
            "save_frames_path": arguments.get("save_frames_path"),
            "dashboard_auto_save_frames_path": auto_save_path,
            "stage_movements": stage_movements,
            "attempts": attempts,
            "attempt_frame_files": attempt_frame_files,
            "droplets": {"droplets": checked_droplets, "checked_count": len(checked_droplets)},
            "split_by_dashboard": True,
            "sub_results": sub_results,
        }
        return payload, timing

    async def broadcast_verify_stage_movements(
        self,
        payload: Any,
        source: str,
        call_event_id: Any = None,
        step_event_id: Any = None,
    ) -> None:
        if not isinstance(payload, dict):
            return
        movements = payload.get("stage_movements")
        if not isinstance(movements, list):
            return
        for movement in movements:
            if not isinstance(movement, dict):
                continue
            actual = self.normalize_stage_position(movement.get("actual_position"))
            target = self.normalize_stage_position(movement.get("target_position")) or actual
            position = actual or target
            if not position:
                continue
            event = await self.record(
                "stage_position",
                source="verify_droplets",
                tool="verify_droplets",
                droplet_id=movement.get("droplet_id"),
                electrode_position=movement.get("electrode_position"),
                target_position=target,
                actual_position=actual,
                position=position,
                motion_complete=movement.get("motion_complete"),
                parent_call_event_id=call_event_id,
                step_event_id=step_event_id,
                via=source,
            )
            await self.broadcast_realtime_json(
                {
                    "type": "stage_motion",
                    "phase": "end",
                    "source": "verify_droplets",
                    "call_event_id": call_event_id,
                    "event_id": event.get("t"),
                    "target_position": target,
                    "actual_position": actual,
                    "position": position,
                    "ok": movement.get("motion_complete") is not False,
                }
            )

    async def refresh_live_after_stage_observation(self) -> None:
        if not self.mcp.running:
            return
        try:
            self.live = await self.collect_live_snapshot(include_state=True, include_streamer_frame=False, prefer_scene_file=True)
            await self.broadcast_live_json({"type": "live", "live": self.live})
        except Exception as exc:
            await self.record("live_poll_error", level="warning", message=f"verify_droplets live refresh failed: {exc}")

    async def broadcast_stage_motion_start(
        self,
        arguments: dict[str, Any],
        source: str,
        call_event_id: Any = None,
        preset_category: str = "stage",
    ) -> bool:
        target = self.stage_motion_target_from_arguments(arguments, preset_category=preset_category)
        if not target:
            return False
        start = self.current_stage_position()
        wait_timeout = parse_optional_float(arguments.get("wait_timeout_seconds")) if isinstance(arguments, dict) else None
        await self.broadcast_realtime_json(
            {
                "type": "stage_motion",
                "phase": "start",
                "source": source,
                "call_event_id": call_event_id,
                "start_position": start,
                "target_position": target,
                "position": target,
                "wait_timeout_seconds": wait_timeout,
                "duration_seconds": self.estimate_stage_motion_seconds(start, target, wait_timeout),
            }
        )
        return True

    async def broadcast_stage_motion_end(
        self,
        arguments: dict[str, Any],
        result: Any = None,
        source: str = "",
        call_event_id: Any = None,
        preset_category: str = "stage",
        error: str | None = None,
    ) -> None:
        target = self.stage_motion_target_from_arguments(arguments, preset_category=preset_category)
        actual = self.stage_position_from_result(result)
        if not actual and not error:
            return
        result_payload = compact_tool_payload(result)
        queued_only = bool(self.deep_get(result_payload, "queued_only") or self.deep_get(result_payload, "result.queued_only"))
        motion_complete = self.deep_get(result_payload, "motion_complete")
        if motion_complete is None:
            motion_complete = self.deep_get(result_payload, "result.motion_complete")
        payload: dict[str, Any] = {
            "type": "stage_motion",
            "phase": "queued" if queued_only or motion_complete is False else "end",
            "source": source,
            "call_event_id": call_event_id,
            "target_position": target,
            "actual_position": actual,
            "position": actual,
            "ok": not error and mcp_tool_call_succeeded(result),
        }
        if error:
            payload["error"] = error
            payload["ok"] = False
        await self.broadcast_realtime_json(payload)

    def current_stage_position(self) -> dict[str, int] | None:
        root = self.live.get("state") if isinstance(self.live, dict) else None
        state_value = self.deep_get(root, "value") or self.deep_get(root, "result.value") or root
        return self.normalize_stage_position(self.deep_get(state_value, "xy_stage.position"))

    def stage_motion_target_from_arguments(
        self,
        arguments: dict[str, Any] | None,
        preset_category: str = "stage",
    ) -> dict[str, int] | None:
        if not isinstance(arguments, dict):
            return None
        position = self.normalize_stage_position(arguments.get("position") or arguments.get("target_position"))
        if position:
            return position
        preset_name = str(arguments.get("preset") or "").strip()
        if not preset_name:
            return None
        for category in [preset_category, "stage", "imaging"]:
            if not category:
                continue
            try:
                preset, _, _ = self.load_preset(category, preset_name)
            except Exception:
                continue
            position = self.normalize_stage_position(preset.get("position") or preset.get("stage_position"))
            if position:
                return position
        return None

    def stage_position_from_result(self, result: Any) -> dict[str, int] | None:
        payload = compact_tool_payload(result)
        roots: list[Any] = [payload]
        if isinstance(payload, dict):
            roots.extend(
                item
                for item in [
                    payload.get("result"),
                    payload.get("move_stage"),
                    self.deep_get(payload, "result.result"),
                ]
                if item is not None
            )
        for root in roots:
            position = self.normalize_stage_position(
                self.deep_get(root, "actual_position")
                or self.deep_get(root, "target_position")
                or self.deep_get(root, "position")
            )
            if position:
                return position
        return None

    @staticmethod
    def normalize_stage_position(position: Any) -> dict[str, int] | None:
        if not isinstance(position, dict):
            return None
        normalized: dict[str, int] = {}
        for axis in ("X", "Y", "Z"):
            try:
                value = float(position[axis])
            except Exception:
                continue
            if value == value and value not in {float("inf"), float("-inf")}:
                normalized[axis] = int(value)
        return normalized or None

    @staticmethod
    def deep_get(root: Any, path: str) -> Any:
        current = root
        for part in path.split("."):
            if not isinstance(current, dict):
                return None
            current = current.get(part)
        return current

    @staticmethod
    def estimate_stage_motion_seconds(
        start: dict[str, int] | None,
        target: dict[str, int] | None,
        wait_timeout: float | None = None,
    ) -> float:
        if not start or not target:
            return 1.5
        dx = float(target.get("X", start.get("X", 0)) - start.get("X", 0))
        dy = float(target.get("Y", start.get("Y", 0)) - start.get("Y", 0))
        dz = float(target.get("Z", start.get("Z", 0)) - start.get("Z", 0))
        distance = (dx * dx + dy * dy) ** 0.5 + abs(dz) * 0.25
        seconds = distance / 35000.0 if distance > 0 else 0.35
        if wait_timeout is not None and wait_timeout > 0:
            seconds = min(seconds, wait_timeout)
        return round(max(0.35, min(seconds, 12.0)), 3)

    def dashboard_tool_timing(
        self,
        result: Any = None,
        call_event: dict[str, Any] | None = None,
        mcp_timing: dict[str, Any] | None = None,
        total_seconds: float | None = None,
    ) -> dict[str, Any]:
        timing: dict[str, Any] = {}
        if isinstance(mcp_timing, dict):
            timing.update(
                {
                    key: value
                    for key, value in mcp_timing.items()
                    if key.endswith("_seconds") and isinstance(value, (int, float))
                }
            )
        if total_seconds is not None:
            timing["tool_total_seconds"] = round(max(0.0, float(total_seconds)), 4)
        queue_timing = self.stage_queue_timing_from_result(result, call_event)
        if queue_timing:
            timing.update(queue_timing)
        return timing

    def stage_queue_timing_from_result(
        self,
        result: Any,
        call_event: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = compact_tool_payload(result)
        call_at = parse_optional_float((call_event or {}).get("t"))
        update_result = self.deep_get(payload, "update_result") or self.deep_get(payload, "result.update_result")
        if isinstance(update_result, dict) and update_result.get("success") is True:
            enqueued_at = parse_optional_float(update_result.get("enqueued_at"))
            path = str(update_result.get("key") or "")
            if enqueued_at is not None and path.startswith("xy_stage.position"):
                timing: dict[str, Any] = {
                    "stage_queue_path": path,
                    "stage_queue_priority": update_result.get("priority"),
                    "stage_queue_enqueued_at": enqueued_at,
                }
                if call_at is not None:
                    timing["stage_call_to_queue_seconds"] = round(max(0.0, enqueued_at - call_at), 4)
                return timing
        queue_wait = self.deep_get(payload, "queue_wait") or self.deep_get(payload, "result.queue_wait")
        critical_queue = self.deep_get(queue_wait, "queues.CRITICAL")
        high_queue = self.deep_get(queue_wait, "queues.HIGH")
        last_command = self.deep_get(critical_queue, "last_command") or self.deep_get(high_queue, "last_command")
        if not isinstance(last_command, dict):
            return {}
        path = str(last_command.get("path") or "")
        if not path.startswith("xy_stage.position"):
            return {}
        queued_at = parse_optional_float(last_command.get("queued_at"))
        processed_at = parse_optional_float(last_command.get("processed_at"))
        now = time.time()
        if call_at is not None and (queued_at is None or queued_at < call_at):
            return {}
        timing: dict[str, Any] = {"stage_queue_path": path, "stage_queue_priority": last_command.get("priority")}
        if queued_at is not None and call_at is not None:
            timing["stage_call_to_queue_seconds"] = round(max(0.0, queued_at - call_at), 4)
        if queued_at is not None:
            timing["stage_queue_enqueued_at"] = queued_at
        if queued_at is not None and processed_at is not None:
            timing["stage_queue_processing_seconds"] = round(max(0.0, processed_at - queued_at), 4)
        if processed_at is not None:
            timing["stage_queue_to_result_seconds"] = round(max(0.0, now - processed_at), 4)
        return timing

    async def handle_ws(self, websocket: Any) -> None:
        if self.mcp.running:
            self.ensure_live_polling()
        self.clients.add(websocket)
        if not hasattr(self, "_dashboard_view_recorders"):
            self._dashboard_view_recorders = {}
        self._dashboard_view_recorders[websocket] = self._selected_recorder
        if not hasattr(self, "_dashboard_history_ids"):
            self._dashboard_history_ids = {}
        message_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        background_tasks: set[asyncio.Task[Any]] = set()

        def spawn_background(coro: Any) -> None:
            task = asyncio.create_task(coro)
            background_tasks.add(task)
            task.add_done_callback(background_tasks.discard)

        async def process_messages() -> None:
            while True:
                message = await message_queue.get()
                if message is None:
                    return
                try:
                    await self.handle_message(websocket, message)
                except Exception as exc:
                    if websocket_closed_ok(exc):
                        return
                    event = await self.record("ui_error", level="error", message=str(exc))
                    await self.safe_send(websocket, {"type": "event", "event": event})
                    if message.get("type") in {"new_run", "select_run", "start_ai_eval", "activate_run"}:
                        await self.safe_send(websocket, {
                            "type": "status_error",
                            "source": "run_history",
                            "error": str(exc),
                            "run_id": message.get("run_id"),
                        })

        message_task = asyncio.create_task(process_messages())
        try:
            await websocket.send(json.dumps({
                "type": "status",
                "status": {
                    "run_id": self._selected_recorder.run_id,
                    "active_run_id": self._selected_recorder.run_id,
                    "now": getattr(self, "now", ""),
                    "mcp": {"running": bool(getattr(getattr(self, "mcp", None), "running", False))},
                    "live": {
                        "has_runtime": bool((self.live or {}).get("runtime")),
                        "has_state": bool((self.live or {}).get("state")),
                        "has_scene": bool((self.live or {}).get("scene", {}).get("available")),
                    },
                    "loading_dashboard_history": True,
                },
            }))
            if self.live:
                asyncio.create_task(self.safe_send(websocket, {"type": "live", "live": self.live}))

            async for raw in websocket:
                try:
                    message = json.loads(raw)
                    if message.get("type") == "heartbeat":
                        spawn_background(self.safe_send(websocket, {"type": "heartbeat"}))
                    elif message.get("type") == "get_status":
                        spawn_background(self.send_dashboard_status(websocket))
                    elif message.get("type") == "get_run_loaded":
                        # History is intentionally lazy; it can contain tens of
                        # thousands of events and temperature samples.
                        spawn_background(self.send_initial_dashboard_payload(websocket, str(message.get("run_id") or "")))
                    elif (
                        message.get("type") == "mcp_tool"
                        and str(message.get("tool") or "").strip() == "move_stage"
                    ):
                        # Stage commands are latency critical. Do not queue a
                        # click behind transcript, snapshot, or planning work.
                        asyncio.create_task(self.handle_message(websocket, message))
                    else:
                        await message_queue.put(message)
                except Exception as exc:
                    if websocket_closed_ok(exc):
                        break
                    event = await self.record("ui_error", level="error", message=str(exc))
                    await self.safe_send(websocket, {"type": "event", "event": event})
        finally:
            await message_queue.put(None)
            if not message_task.done():
                message_task.cancel()
            try:
                await message_task
            except asyncio.CancelledError:
                pass
            if background_tasks:
                await asyncio.gather(*background_tasks, return_exceptions=True)
            self.clients.discard(websocket)
            self._dashboard_view_recorders.pop(websocket, None)
            self._dashboard_history_ids.pop(websocket, None)
            getattr(self, "_streamer_snapshot_clients", set()).discard(websocket)
            self._client_send_locks.pop(websocket, None)

    async def send_dashboard_status(self, websocket: Any) -> None:
        try:
            recorder = getattr(self, "_dashboard_view_recorders", {}).get(websocket, self._selected_recorder)
            status = await asyncio.to_thread(self.status) if recorder is self._selected_recorder else await asyncio.to_thread(self.status, recorder)
            await self.safe_send(websocket, {"type": "status", "status": status})
        except Exception as exc:
            if not websocket_closed_ok(exc):
                await self.safe_send(websocket, {"type": "status_error", "error": str(exc)})

    async def send_initial_dashboard_payload(self, websocket: Any, run_id: str = "") -> None:
        try:
            if not hasattr(self, "_dashboard_history_ids"):
                self._dashboard_history_ids = {}
            if run_id:
                self._dashboard_view_recorders[websocket] = self._selected_recorder.open_run(run_id, remember_active=False)
            recorder = getattr(self, "_dashboard_view_recorders", {}).get(websocket, self._selected_recorder)
            load_id = uuid.uuid4().hex
            self._dashboard_history_ids[websocket] = load_id
            payload = await asyncio.to_thread(self.run_loaded_payload, recorder=recorder, recent_only=True)
            payload["history_load_id"] = load_id
            if not self.history_view_is_current(websocket, recorder.run_id, load_id):
                return
            await self.safe_send(websocket, payload)
            await self.send_dashboard_history_supplement(recorder, load_id, websocket)
        except Exception as exc:
            if not websocket_closed_ok(exc):
                await self.safe_send(websocket, {
                    "type": "status_error",
                    "source": "run_history",
                    "error": f"Harness history load failed: {exc}",
                    "run_id": recorder.run_id if "recorder" in locals() else run_id,
                })

    async def send_dashboard_history_supplement(self, recorder, load_id: str, websocket=None) -> None:
        """Enrich the already visible conversation without resetting its scroll or live events."""
        try:
            payload = await asyncio.to_thread(self.run_loaded_payload, recorder=recorder)
            payload["type"] = "run_history_supplement"
            payload["run_id"] = recorder.run_id
            payload["history_load_id"] = load_id
            if not self.history_view_is_current(websocket, recorder.run_id, load_id):
                return
            if websocket is None:
                await self.broadcast_json(payload)
            else:
                await self.safe_send(websocket, payload)
        except Exception as exc:
            payload = {"type": "run_history_supplement", "run_id": recorder.run_id,
                       "history_load_id": load_id, "error": str(exc)}
            if websocket is None:
                await self.broadcast_json(payload)
            else:
                await self.safe_send(websocket, payload)

    async def handle_live_ws(self, websocket: Any) -> None:
        websocket_path = getattr(websocket, "path", "")
        if not websocket_path:
            websocket_path = getattr(getattr(websocket, "request", None), "path", "")
        if websocket_path == "/stage":
            await self.handle_stage_ws(websocket)
            return
        if self.mcp.running:
            self.ensure_live_polling()
        self.live_clients.add(websocket)
        try:
            if self.live:
                await self.safe_send(websocket, {"type": "live", "live": self.live})
                await self.send_current_stage_readback(websocket)
            async for raw in websocket:
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if message.get("type") == "get_live" and self.live:
                    await self.safe_send(websocket, {"type": "live", "live": self.live})
                    await self.send_current_stage_readback(websocket)
        except Exception as exc:
            if not websocket_closed_ok(exc):
                await self.record("live_ws_error", level="warning", message=str(exc))
        finally:
            self.live_clients.discard(websocket)
            self._client_send_locks.pop(websocket, None)

    async def handle_stage_ws(self, websocket: Any) -> None:
        try:
            await websocket.send('{"type":"stage_capabilities","move_stage":true}')
            self.stage_clients.add(websocket)
            async for raw in websocket:
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if message.get("type") == "get_stage":
                    asyncio.create_task(self.send_current_stage_readback(websocket))
                elif message.get("type") == "mcp_tool" and message.get("tool") == "move_stage":
                    asyncio.create_task(self.handle_message(websocket, message))
        except Exception as exc:
            if not websocket_closed_ok(exc):
                await self.record("stage_ws_error", level="warning", message=str(exc))
        finally:
            self.stage_clients.discard(websocket)
            self._client_send_locks.pop(websocket, None)

    async def run_background_dashboard_message(self, websocket: Any, message: dict[str, Any]) -> None:
        try:
            async with self._dashboard_planning_lock:
                await self.handle_message(websocket, message, background=True)
        except Exception as exc:
            msg_type = str(message.get("type") or "")
            result_type = (
                "matrix_waypoint_plan_result"
                if msg_type == "matrix_plan_waypoint_paths"
                else "matrix_selection_plan_result"
            )
            await self.record("ui_error", level="error", message=str(exc))
            await self.safe_send(
                websocket,
                {
                    "type": result_type,
                    "droplet_id": message.get("droplet_id"),
                    "result": {"ok": False, "error": str(exc)},
                }
            )

    def history_view_is_current(self, websocket: Any, run_id: str, load_id: str) -> bool:
        viewed = getattr(self, "_dashboard_view_recorders", {}).get(websocket, self._selected_recorder)
        history_ids = getattr(self, "_dashboard_history_ids", None)
        return (viewed.run_id == run_id
                and (history_ids is None or history_ids.get(websocket) == load_id))

    def run_switch_blocker(self) -> str | None:
        task = getattr(self, "_agent_task", None)
        if task is not None and not task.done():
            return "an agent is running"
        if getattr(self, "_agent_queue", []):
            return "agent work is queued"
        if getattr(self, "_event_wakeups", {}):
            return "an event continuation is armed"
        live = getattr(self, "live", None) or {}
        for key in ("scene", "runtime"):
            snapshot = live.get(key) or {}
            snapshot = snapshot.get("result", snapshot)
            if (snapshot.get("executor") or {}).get("is_executing"):
                return "hardware execution is running"
            if (snapshot.get("planning_job") or {}).get("running"):
                return "planning is running"
        return None

    def require_idle_run_switch(self) -> None:
        blocker = self.run_switch_blocker()
        if blocker:
            raise RuntimeError(f"Cannot start or activate another run while {blocker}. Historical runs can still be inspected.")

    async def select_dashboard_ai_profile(self, profile_id: str) -> dict[str, Any]:
        self.require_idle_run_switch()
        profile = self.ai.set_profile(profile_id)
        self.now = f"AI model: {profile.get('label') or profile_id}"
        await self.record("ai_profile_selected", profile=profile)
        await self.broadcast_json({"type": "status", "status": self.status(include_history=False)})
        return profile

    async def handle_message(
        self,
        websocket: Any,
        message: dict[str, Any],
        *,
        background: bool = False,
    ) -> None:
        msg_type = message.get("type")
        views = getattr(self, "_dashboard_view_recorders", {})
        viewed = views.get(websocket)
        active = getattr(self, "_selected_recorder", None)
        read_only_messages = {
            "select_run", "activate_run", "get_status", "get_live", "list_runs", "load_older_events",
            "new_run", "start_ai_eval", "rename_run", "auto_name_run", "delete_run", "delete_runs",
            "reveal_artifact", "presets_get", "download_visualizer_frame", "load_audio_model",
            "set_streamer_view", "set_streamer_snapshot_demand",
            "settings_get", "settings_save", "settings_reveal", "settings_test",
        }
        # The stage socket is separate from the harness socket, so it has no
        # browser view recorder. Require every hardware tool call to identify
        # the active run and reject stale or unbound stage commands.
        if active and msg_type == "mcp_tool":
            requested_run_id = str(message.get("run_id") or "").strip()
            if requested_run_id != active.run_id:
                raise RuntimeError(
                    "Hardware commands must target the active run. Historical runs are read-only."
                )
        if active and msg_type not in read_only_messages and (
                (viewed and viewed.run_id != active.run_id)
                or (message.get("run_id") and message["run_id"] != active.run_id)):
            raise RuntimeError("This run is no longer selected for control. Historical runs are read-only; return to the active run.")
        if msg_type in {"matrix_plan_waypoint_paths", "matrix_plan_selection_move"} and not background:
            task = asyncio.create_task(self.run_background_dashboard_message(websocket, message))
            self._dashboard_tasks.add(task)
            task.add_done_callback(self._dashboard_tasks.discard)
            return
        if msg_type == "get_status":
            await self.send_dashboard_status(websocket)
            return
        if msg_type == "get_live":
            # The dedicated live socket is preferred, but deployments behind a
            # single reverse-proxy/tunnel port may not expose it.  Allow the
            # main dashboard socket to recover the latest snapshot as a
            # explicit fallback for the latest snapshot.
            if self.live:
                await self.safe_send(websocket, {"type": "live", "live": self.live})
            return

        if msg_type in {"settings_get", "settings_save", "settings_reveal", "settings_test"}:
            if not background:
                task = asyncio.create_task(self.handle_message(websocket, message, background=True))
                self._dashboard_tasks.add(task)
                task.add_done_callback(self._dashboard_tasks.discard)
                return
            await self.handle_settings_message(websocket, message)
            return

        if msg_type == "list_runs":
            await websocket.send(json.dumps({"type": "runs", "runs": self.recorder.list_runs()}))
            return

        if msg_type == "set_ai_profile":
            # A profile switch changes the provider wire format and the
            # authoritative shared HEAP.  Treat it like run activation so a
            # live agent, hardware operation, queued turn, or event
            # continuation cannot contaminate the current run's cache.
            profile_id = str(message.get("profile_id", "")).strip()
            await self.select_dashboard_ai_profile(profile_id)
            await self.safe_send(websocket, {"type": "status", "status": self.status(include_history=False)})
            return

        if msg_type == "set_context_capture":
            self.context_capture_enabled = bool(message.get("enabled", True))
            await self.record(
                "context_capture_setting",
                enabled=self.context_capture_enabled,
                source="dashboard_ui",
            )
            await websocket.send(json.dumps({"type": "status", "status": await asyncio.to_thread(self.status)}))
            return

        if msg_type == "new_run":
            run_name = str(message.get("name") or "BoxMini experiment").strip()[:150]
            run_metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else None
            await self.create_dashboard_run(run_name, metadata=run_metadata)
            self._dashboard_view_recorders[websocket] = self._selected_recorder
            return

        if msg_type == "start_ai_eval":
            self.require_idle_run_switch()
            case_id = str(message.get("case_id") or "checkpoint_verification").strip()[:80]
            profile_id = str(message.get("profile_id") or "").strip()
            prompt = str(message.get("prompt") or "").strip()
            hardware = bool(message.get("hardware", False))
            if not prompt:
                prompt = (
                    "AI reasoning evaluation: choose one reservoir droplet, extract one droplet, and plan a "
                    "long movement far enough to require transport checkpoints. Use verify_droplets with debug=true "
                    "at the checkpoints and report what was actually observed."
                )
            if not hardware:
                prompt = (
                    "This is a trace-only AI reasoning evaluation. Do not call hardware-mutating MCP tools or move the real stage; "
                    "reason through the required sequence and explicitly state which calls would be needed, including debug=true.\n\n"
                    + prompt
                )
            if hardware:
                prompt = (
                    "This is an AI reasoning evaluation on explicitly authorized hardware. Follow the requested scenario, "
                    "use the real MCP tools, and keep verify_droplets(debug=true) enabled so the run can be audited.\n\n"
                    + prompt
                )
            if profile_id:
                if self._agent_task is not None and not self._agent_task.done():
                    raise RuntimeError("Cannot switch AI model while the agent is running.")
                self.ai.set_profile(profile_id)
            prefix = "AI TEST"
            run_name = f"{prefix} · {case_id}"
            active_profile = self.ai.status().get("profile")
            active_profile_id = active_profile.get("id") if isinstance(active_profile, dict) else None
            eval_meta = {
                "run_type": "ai_eval",
                "tags": ["ai-test", "reasoning", case_id],
                "ai_eval": {
                    "case_id": case_id,
                    "profile_id": profile_id or active_profile_id,
                    "hardware": hardware,
                    "prompt": prompt,
                    "status": "running",
                    "checks": ["reservoir extraction", "long movement", "checkpoint scheduling", "verify_droplets debug=true"],
                },
            }
            self._switch_run(RunRecorder(self.recorder.runs_dir, name=run_name, metadata=eval_meta))
            self._dashboard_view_recorders[websocket] = self._selected_recorder
            await self.record("ai_eval_started", case_id=case_id, hardware=hardware, profile_id=eval_meta["ai_eval"]["profile_id"], prompt=prompt)
            if not hardware:
                await self.record("ai_eval_mode", mode="simulation_requested", message="Evaluation was launched without hardware permission; hardware calls must be treated as unavailable.")
            self.context_capture_enabled = True
            self.now = f"AI evaluation: {case_id}"
            await self.broadcast_run_loaded()
            await self.start_agent_task(websocket, prompt, event_type="ai_eval_prompt", run_id=self.recorder.run_id)
            return

        if msg_type == "select_run":
            run_id = str(message.get("run_id", "")).strip()
            self._dashboard_view_recorders[websocket] = self._selected_recorder.open_run(run_id, remember_active=False)
            task = asyncio.create_task(self.send_initial_dashboard_payload(websocket))
            self._dashboard_tasks.add(task)
            task.add_done_callback(self._dashboard_tasks.discard)
            return

        if msg_type == "activate_run":
            self.require_idle_run_switch()
            run_id = str(message.get("run_id", "")).strip()
            self._switch_run(self._selected_recorder.open_run(run_id))
            self._dashboard_view_recorders[websocket] = self._selected_recorder
            await self.broadcast_run_loaded()
            return

        if msg_type == "load_older_events":
            viewed = self._dashboard_view_recorders.get(websocket, self._selected_recorder)
            run_id = str(message.get("run_id") or viewed.run_id).strip()
            if run_id != viewed.run_id:
                raise ValueError("Can only page events for the run currently shown in this dashboard.")
            before_t = parse_optional_float(message.get("before_t"))
            limit = int(message.get("limit") or RUN_EVENT_OLDER_LIMIT)
            recorder = viewed
            window = await asyncio.to_thread(recorder.event_window_for_run,
                run_id,
                before_t=before_t,
                limit=limit,
                omit_types=FRONTEND_OMITTED_EVENT_TYPES,
                fast_tail=True,
            )
            window["events"] = await asyncio.to_thread(attach_saved_model_contexts, window["events"], recorder.run_dir)
            await websocket.send(
                json.dumps(
                    {
                        "type": "older_events",
                        "run_id": run_id,
                        "events": window["events"],
                        "event_window": window["meta"],
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "delete_run":
            run_id = str(message.get("run_id", "")).strip()
            if not run_id:
                raise ValueError("A run_id is required.")
            if self._agent_task is not None and not self._agent_task.done() and run_id == self.recorder.run_id:
                raise RuntimeError("Cannot delete the selected run while its agent is running.")
            all_runs = self.recorder.list_runs()
            neighbor = next((run for run in all_runs if run.get("run_id") != run_id), None)
            self.recorder.delete_run(run_id, allow_active=True)
            if run_id == self.recorder.run_id and neighbor:
                self._switch_run(self.recorder.open_run(str(neighbor["run_id"])))
                await self.broadcast_run_loaded()
            else:
                await websocket.send(json.dumps({"type": "runs", "runs": self.recorder.list_runs()}))
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "delete_runs":
            run_ids = [str(item).strip() for item in message.get("run_ids", []) if str(item).strip()]
            if self._agent_task is not None and not self._agent_task.done() and self.recorder.run_id in run_ids:
                raise RuntimeError("Cannot delete the selected run while its agent is running.")
            current_run_id = self.recorder.run_id
            remaining = [run for run in self.recorder.list_runs() if run.get("run_id") not in set(run_ids)]
            self.recorder.delete_runs(run_ids, allow_active=True)
            if current_run_id in run_ids and remaining:
                self._switch_run(self.recorder.open_run(str(remaining[0]["run_id"])))
                await self.broadcast_run_loaded()
                await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
                return
            await websocket.send(json.dumps({"type": "runs", "runs": self.recorder.list_runs()}))
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "rename_run":
            run_id = str(message.get("run_id", "")).strip()
            name = str(message.get("name", "")).strip()
            self.recorder.rename_run(run_id, name)
            await websocket.send(json.dumps({"type": "runs", "runs": self.recorder.list_runs()}))
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "goal_set":
            requested_run_id = str(message.get("run_id") or "").strip()
            if not requested_run_id:
                raise RuntimeError(
                    "This dashboard page is stale and did not identify the selected run. "
                    "Reload the page before setting a goal."
                )
            if requested_run_id != self.recorder.run_id:
                raise RuntimeError(
                    "The goal was submitted for a run that is no longer selected. "
                    "Wait for the new run to finish loading, then submit the intended goal again."
                )
            objective = str(message.get("objective", "")).strip()
            if not objective:
                raise ValueError("Goal objective cannot be empty.")
            goal_max_chars = self.configured_goal_max_chars()
            if len(objective) > goal_max_chars:
                raise ValueError(f"Goal objective is too long ({len(objective)} > {goal_max_chars} characters).")
            previous = self.goal_status()
            event_type = "goal_updated" if previous.get("objective") else "goal_set"
            self.now = "Goal active"
            await self.record(
                event_type,
                objective=objective,
                previous_status=previous.get("status"),
            )
            await self.cancel_superseded_thermal_work(objective, persist_goal_correction=False)
            # Publish the authoritative goal state before starting model work.
            # Agent startup can take several seconds (or fail), and the UI
            # should not remain in the grey "No goal" state while that happens.
            await self.broadcast_json({"type": "status", "status": await asyncio.to_thread(self.status)})
            if message.get("start_agent"):
                await self.start_agent_task(
                    websocket,
                    objective,
                    event_type="agent_prompt",
                    run_id=requested_run_id,
                )
                return
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "goal_pause":
            self.require_selected_run_id(message, "pausing a goal")
            goal = self.goal_status()
            if not goal.get("objective"):
                raise RuntimeError("No goal is set.")
            self.now = "Goal paused"
            await self.record("goal_paused", objective=goal.get("objective"))
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "goal_resume":
            self.require_selected_run_id(message, "resuming a goal")
            goal = self.goal_status()
            if not goal.get("objective"):
                raise RuntimeError("No goal is set.")
            self.now = "Goal active"
            await self.record("goal_resumed", objective=goal.get("objective"))
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "goal_clear":
            self.require_selected_run_id(message, "clearing a goal")
            goal = self.goal_status()
            self.now = "Goal cleared"
            await self.record("goal_cleared", objective=goal.get("objective"))
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "auto_name_run":
            run_id = str(message.get("run_id", "")).strip()
            events = self.recorder.events_for_run(run_id)
            if not events:
                raise ValueError("Run has no events to name.")
            run_dir = self.recorder.locate_run_dir(run_id)
            model_context = build_model_context(
                events,
                run_dir=run_dir,
                max_chars=min(self.config.ai.max_context_chars, 60_000),
                target_chars=min(self.config.ai.target_context_chars, 40_000),
                recent_event_target=min(self.config.ai.recent_event_target, 80),
                large_event_chars=self.config.ai.large_event_chars,
            )
            await websocket.send(json.dumps({"type": "run_naming", "run_id": run_id, "busy": True}))
            try:
                name = await self.ai.name_run(model_context.events)
                self.recorder.rename_run(run_id, name)
                if run_id == self.recorder.run_id:
                    await self.record("run_auto_named", run_id=run_id, name=name)
                await websocket.send(
                    json.dumps(
                        {
                            "type": "run_named",
                            "run_id": run_id,
                            "name": name,
                            "runs": self.recorder.list_runs(),
                            "status": await asyncio.to_thread(self.status),
                        }
                    )
                )
            finally:
                await websocket.send(json.dumps({"type": "run_naming", "run_id": run_id, "busy": False}))
            return

        if msg_type == "start_mcp":
            await self.mcp.start(explicit=True)
            self.ensure_live_polling()
            self.now = "MCP server running"
            event = await self.record("mcp_started", command=self.mcp.command_line())
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "stop_mcp":
            await self.stop_live_polling()
            await self.mcp.stop()
            self.now = "MCP server stopped"
            await self.record("mcp_stopped")
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "presets_get":
            await websocket.send(json.dumps({"type": "presets_state", "presets": self.presets_state()}, ensure_ascii=True))
            return

        if msg_type == "preset_save":
            result = self.save_preset(
                category=str(message.get("category") or "").strip(),
                name=str(message.get("name") or "").strip(),
                value=message.get("value"),
                original_category=str(message.get("original_category") or "").strip(),
                original_name=str(message.get("original_name") or "").strip(),
            )
            if self.mcp.running:
                reload_result = await self.safe_tool("reload_presets")
                result["reload"] = compact_tool_payload(reload_result)
                if not mcp_tool_call_succeeded(reload_result):
                    result["ok"] = False
                    result["error"] = "Preset saved, but the running MCP could not reload it."
            await self.record(
                "preset_saved",
                category=result.get("category"),
                name=result.get("name"),
                config_path=result.get("config_path"),
            )
            await websocket.send(json.dumps({"type": "preset_save_result", "result": result}, ensure_ascii=True))
            await websocket.send(json.dumps({"type": "presets_state", "presets": self.presets_state()}, ensure_ascii=True))
            return

        if msg_type == "preset_apply":
            category = str(message.get("category") or "").strip()
            name = str(message.get("name") or "").strip()
            try:
                result = await self.apply_preset(category, name)
                level = None
            except Exception as exc:
                result = {
                    "ok": False,
                    "category": category,
                    "name": name,
                    "error": str(exc),
                }
                level = "error"
            event_fields = {
                "category": category,
                "name": name,
                "result": compact_tool_payload(result),
            }
            if level:
                event_fields["level"] = level
            await self.record("preset_applied", **event_fields)
            await websocket.send(json.dumps({"type": "preset_apply_result", "result": result}, ensure_ascii=True))
            if self.mcp.running and result.get("ok") is not False:
                self.live = await self.collect_live_snapshot(include_state=True)
                await self.broadcast_live_json({"type": "live", "live": self.live})
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "reveal_artifact":
            result = self.reveal_run_artifact(
                run_id=str(message.get("run_id") or self.recorder.run_id).strip(),
                path_value=str(message.get("path") or "").strip(),
                absolute_path_value=str(message.get("absolute_path") or "").strip(),
            )
            await websocket.send(json.dumps({"type": "artifact_reveal_result", "result": result}, ensure_ascii=True))
            return

        if msg_type == "mcp_tool":
            from backend.context_events import tool_context_audience
            context_audience = tool_context_audience(message.get("context_audience", "model"))
            received_at = time.perf_counter()
            tool = str(message.get("tool", "")).strip()
            arguments = message.get("arguments") or {}
            actual_tool = tool
            actual_arguments = arguments
            routed_tool = False
            if tool == "temperature_hold" and self.should_background_temperature_hold(arguments):
                actual_tool = "start_temperature_routine"
                actual_arguments = self.temperature_hold_as_routine_arguments(arguments)
                routed_tool = True
            stage_command = actual_tool == "move_stage"
            call_fields = {
                "tool": tool,
                "arguments": arguments,
                "via": "dashboard_user",
                "called_by_user": True,
                "tool_invocation_origin": "dashboard_user",
                "context_audience": context_audience,
                **(
                    {
                        "dashboard_actual_tool": actual_tool,
                        "dashboard_actual_arguments": actual_arguments,
                    }
                    if routed_tool
                    else {}
                ),
            }
            stage_call_task = None
            if stage_command:
                event = {"t": time.time()}
                stage_call_task = asyncio.create_task(
                    self.record_stage_tool_call(event["t"], **call_fields)
                )
            else:
                event = await self.record("mcp_tool_call", **call_fields)
            stage_motion_invoked = False
            mcp_started_at = None
            if stage_command:
                self._stage_command_inflight = True
            try:
                mcp_auto_started = await self.ensure_mcp_started_for_tool(
                    via="dashboard_user",
                    tool=actual_tool,
                )
                if mcp_auto_started and actual_tool in MCP_STATEFUL_EXECUTION_TOOLS:
                    result = self.mcp_runtime_restarted_result(actual_tool, via="dashboard_user")
                    mcp_timing = {}
                else:
                    guard_result = await self.mcp_health_guard_result(
                        actual_tool,
                        via="dashboard_user",
                        arguments=actual_arguments,
                    )
                    if guard_result is not None:
                        result = guard_result
                        mcp_timing = {}
                    else:
                        if actual_tool == "move_stage":
                            asyncio.create_task(self.broadcast_stage_motion_start(
                                actual_arguments,
                                source="dashboard_user",
                                call_event_id=event.get("t"),
                            ))
                            stage_motion_invoked = True
                        if actual_tool == "verify_droplets":
                            result, mcp_timing = await self.call_verify_droplets_observed_timed(
                                actual_arguments,
                                source="dashboard_user",
                                call_event_id=event.get("t"),
                            )
                        else:
                            mcp_started_at = time.perf_counter()
                            result, mcp_timing = await self._call_mcp_timed_with_initialization_progress(
                                actual_tool,
                                actual_arguments,
                                timeout_seconds=self.dashboard_user_tool_timeout_seconds(
                                    actual_tool,
                                    actual_arguments,
                                ),
                            )
                    if routed_tool:
                        result = self.annotate_routed_tool_result(result, tool, actual_tool)
                result = mark_failed_mcp_payload(result)
                result = await self.track_mcp_operation(actual_tool, result, call_event_id=event.get("t"))
                if actual_tool == "move_stage" and stage_motion_invoked:
                    await self.broadcast_stage_motion_end(
                        actual_arguments,
                        result=result,
                        source="dashboard_user",
                        call_event_id=event.get("t"),
                    )
                event_result, _, _ = self.prepare_visual_tool_result_for_model(
                    actual_tool,
                    actual_arguments,
                    result,
                    attach_for_model=False,
                    detail_ref={
                        "event_type": "mcp_tool_result",
                        "tool": tool,
                        "call_event_id": event.get("t"),
                    },
                )
                ok = mcp_tool_call_succeeded(result)
                dashboard_timing = self.dashboard_tool_timing(
                    result=result,
                    call_event=event,
                    mcp_timing=mcp_timing,
                )
                result_fields = {
                    "tool": tool,
                    "ok": ok,
                    "result": event_result,
                    "call_event_id": event.get("t"),
                    "via": "dashboard_user",
                    "called_by_user": True,
                    "tool_invocation_origin": "dashboard_user",
                    "context_audience": context_audience,
                    **(
                        {
                            "dashboard_actual_tool": actual_tool,
                            "dashboard_actual_arguments": actual_arguments,
                        }
                        if routed_tool
                        else {}
                    ),
                    **tool_context_metrics(event_result),
                }
                if dashboard_timing:
                    if stage_command and mcp_started_at is not None:
                        dashboard_timing["stage_pre_mcp_seconds"] = round(
                            max(0.0, mcp_started_at - received_at), 4
                        )
                    result_fields["dashboard_timing"] = dashboard_timing
                if stage_call_task is not None:
                    try:
                        event = await stage_call_task
                    except Exception as record_error:
                        result_fields["call_record_error"] = str(record_error)
                result_event = await self.record(
                    "mcp_tool_result",
                    **result_fields,
                )
                self.maybe_start_melting_curve_monitor(
                    actual_tool,
                    result,
                    event_result,
                    call_event_id=event.get("t"),
                    via="dashboard_user",
                )
                await websocket.send(
                    json.dumps({"type": "tool_result", "event": result_event, "result": event_result})
                )
            except Exception as exc:
                call_record_error = None
                if stage_call_task is not None:
                    try:
                        event = await stage_call_task
                    except Exception as record_error:
                        call_record_error = str(record_error)
                if actual_tool == "move_stage" and stage_motion_invoked:
                    await self.broadcast_stage_motion_end(
                        actual_arguments,
                        source="dashboard_user",
                        call_event_id=event.get("t"),
                        error=str(exc),
                    )
                result_event = await self.record(
                    "mcp_tool_result",
                    level="error",
                    tool=tool,
                    ok=False,
                    error=str(exc),
                    call_event_id=event.get("t"),
                    via="dashboard_user",
                    called_by_user=True,
                    tool_invocation_origin="dashboard_user",
                    context_audience=context_audience,
                    **({"call_record_error": call_record_error} if call_record_error else {}),
                    **(
                        {
                            "dashboard_actual_tool": actual_tool,
                            "dashboard_actual_arguments": actual_arguments,
                        }
                        if routed_tool
                        else {}
                    ),
                )
                await websocket.send(
                    json.dumps({"type": "tool_result", "event": result_event, "result": {"error": str(exc)}})
                )
            if stage_command:
                self._stage_command_inflight = False
            else:
                await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "transcribe_audio":
            await self.handle_transcribe_audio(websocket, message)
            return

        if msg_type == "load_audio_model":
            await self.handle_load_audio_model(websocket, message)
            return

        if msg_type == "download_visualizer_frame":
            visualizer = str(message.get("visualizer", "")).strip()
            frame_source = str(message.get("frame_source") or "snapshot").strip()
            result = await self.safe_tool(
                "visualizer_frame",
                {
                    "visualizer": visualizer,
                    "frame_source": frame_source,
                    "image_format": "png",
                    "include_base64": True,
                },
            )
            payload = image_payload_for_ui(result)
            frame_meta = payload if isinstance(payload, dict) else {}
            await self.record(
                "visualizer_frame_downloaded",
                visualizer=visualizer,
                frame_source=frame_source,
                frame={
                    key: value
                    for key, value in frame_meta.items()
                    if key in {"visualizer", "frame_source", "format", "mime_type", "shape", "timestamp", "path"}
                },
            )
            await websocket.send(
                json.dumps(
                    {
                        "type": "visualizer_download",
                        "visualizer": visualizer,
                        "frame_source": frame_source,
                        "frame": payload,
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "calibration_start":
            await self.start_calibration_session(websocket)
            return

        if msg_type == "calibration_close":
            restore_result = None
            if self.calibration is not None and self.mcp.running:
                previous_motion_params = self.calibration.previous_motion_params
                await self.guarded_safe_tool("calibration_stage_jog", {"stop_all": True}, via="calibration")
                if previous_motion_params:
                    restore_result = compact_tool_payload(
                        await self.guarded_safe_tool(
                            "set_stage_motion_params",
                            previous_motion_params,
                            via="calibration",
                        )
                    )
                    if isinstance(restore_result, dict) and restore_result.get("ok") is False:
                        fallback_result = compact_tool_payload(
                            await self.guarded_safe_tool(
                                "set_stage_motion_speed",
                                {"speed_key": "standard"},
                                via="calibration",
                            )
                        )
                        restore_result = {
                            "motion_params_restore": restore_result,
                            "fallback_restore": fallback_result,
                        }
                else:
                    restore_result = compact_tool_payload(
                        await self.guarded_safe_tool(
                            "set_stage_motion_speed",
                            {"speed_key": "standard"},
                            via="calibration",
                        )
                    )
            self.calibration = None
            self.streamer_frame_options = {"max_width": 720, "max_height": 460}
            self.now = "Calibration closed"
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_state",
                        "calibration": {"active": False},
                        "speed_restore_result": restore_result,
                    },
                    ensure_ascii=True,
                )
            )
            if self.mcp.running:
                self.live = await self.collect_live_snapshot(include_state=True)
                await self.broadcast_live_json({"type": "live", "live": self.live})
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "calibration_set_speed":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            speed_key = str(message.get("speed_key") or "2")
            self.calibration.set_speed(speed_key)
            result = compact_tool_payload(
                await self.guarded_safe_tool(
                    "calibration_stage_set_speed",
                    {"speed_key": self.calibration.speed_key},
                    via="calibration",
                )
            )
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_state",
                        "calibration": self.calibration.state(),
                        "speed_result": result,
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "calibration_select_mode":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            mode = str(message.get("mode") or "focus")
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_state",
                        "calibration": self.calibration.set_mode(mode),
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "calibration_hole_select":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            hole_id = str(message.get("hole_id") or "")
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_state",
                        "calibration": self.calibration.select_input_hole(hole_id),
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "calibration_hole_new":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            side = str(message.get("side") or "left")
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_state",
                        "calibration": self.calibration.create_input_hole(side=side),
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "calibration_hole_delete":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_state",
                        "calibration": self.calibration.delete_selected_input_hole(),
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "calibration_hole_update":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            calibration = self.calibration.update_selected_input_hole(
                hole_id=message.get("hole_id"),
                side=message.get("side"),
                role=message.get("role"),
                notes=message.get("notes"),
            )
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_state",
                        "calibration": calibration,
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "calibration_hole_capture":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            await self.guarded_safe_tool("calibration_stage_jog", {"stop_all": True}, via="calibration")
            fresh_position = compact_tool_payload(await self.safe_tool("calibration_stage_position"))
            position = (
                fresh_position.get("position")
                if isinstance(fresh_position, dict) and fresh_position.get("position")
                else message.get("position") or {}
            )
            calibration = self.calibration.capture_selected_input_hole_endpoint(
                str(message.get("endpoint") or ""),
                position,
            )
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_state",
                        "calibration": calibration,
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "calibration_jog":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            arguments = {
                "axis": message.get("axis"),
                "direction": int(message.get("direction") or 0),
                "stop_all": bool(message.get("stop_all", False)),
            }
            result = compact_tool_payload(
                await self.guarded_safe_tool("calibration_stage_jog", arguments, via="calibration")
            )
            position = result.get("position") if isinstance(result, dict) else None
            if position:
                self.calibration.status_message = f"Adjusting {self.calibration.current_step['label']}" if self.calibration.current_step else "Adjusting"
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_jog_result",
                        "result": result,
                        "position": position,
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "calibration_move_stage":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            position = message.get("position") or {}
            result = compact_tool_payload(
                await self.call_stage_motion_tool(
                    {
                        "position": position,
                        "wait_timeout_seconds": float(message.get("wait_timeout_seconds") or 1.2),
                        "poll_interval": 0.05,
                        "wait_for_queue": False,
                        "wait_for_completion": False,
                    },
                    source="calibration",
                )
            )
            move_failed = isinstance(result, dict) and (result.get("ok") is False or result.get("error"))
            response_position = None
            if isinstance(result, dict):
                response_position = result.get("actual_position") or result.get("position")
                if not move_failed:
                    response_position = response_position or result.get("target_position") or position
            elif not move_failed:
                response_position = position
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_move_result",
                        "result": result,
                        "position": response_position,
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "calibration_move_to_target":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            if self.calibration.mode != "focus":
                await websocket.send(
                    json.dumps(
                        {
                            "type": "calibration_state",
                            "calibration": self.calibration.state(error="Move to target is only available in focus calibration mode."),
                        },
                        ensure_ascii=True,
                    )
                )
                return
            move = await self.move_calibration_to_current_target(wait_timeout_seconds=20)
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_move_result",
                        "result": move.get("result"),
                        "position": move.get("position"),
                    },
                    ensure_ascii=True,
                )
            )
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_state",
                        "calibration": self.calibration.state(position=move.get("position")),
                    },
                    ensure_ascii=True,
                )
            )
            return

        if msg_type == "calibration_record":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            if self.calibration.mode != "focus":
                await websocket.send(
                    json.dumps(
                        {
                            "type": "calibration_state",
                            "calibration": self.calibration.state(error="Accept step is only available in focus calibration mode."),
                        },
                        ensure_ascii=True,
                    )
                )
                return
            await self.guarded_safe_tool("calibration_stage_jog", {"stop_all": True}, via="calibration")
            fresh_position = compact_tool_payload(await self.safe_tool("calibration_stage_position"))
            position = (
                fresh_position.get("position")
                if isinstance(fresh_position, dict) and fresh_position.get("position")
                else message.get("position") or {}
            )
            calibration = self.calibration.record_current_step(position)
            apply_result = None
            move = None
            if calibration.get("workflow_complete"):
                apply_result = await self.apply_calibration_to_runtime()
            else:
                move = await self.move_calibration_to_current_target(wait_timeout_seconds=20)
                calibration = self.calibration.state(position=move.get("position"))
            await self.record(
                "calibration_recorded",
                step=calibration.get("guided_index"),
                position=position,
                workflow_complete=calibration.get("workflow_complete"),
            )
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_state",
                        "calibration": calibration,
                        "apply_result": compact_tool_payload(apply_result) if apply_result else None,
                        "move_result": move.get("result") if move else None,
                    },
                    ensure_ascii=True,
                )
            )
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "calibration_save":
            if self.calibration is None:
                raise RuntimeError("No calibration session is active.")
            apply_result = None
            if self.calibration.mode == "injection_holes":
                self.calibration.save_cartridge()
                await self.record("calibration_saved", config_path=str(self.calibration.cartridge_path), kind="input_holes")
            else:
                self.calibration.save()
                apply_result = await self.apply_calibration_to_runtime()
                await self.record("calibration_saved", config_path=str(self.calibration.config_path), kind="focus")
            await websocket.send(
                json.dumps(
                    {
                        "type": "calibration_state",
                        "calibration": self.calibration.state(),
                        "apply_result": compact_tool_payload(apply_result),
                    },
                    ensure_ascii=True,
                )
            )
            if self.mcp.running:
                self.live = await self.collect_live_snapshot(include_state=True)
                await self.broadcast_live_json({"type": "live", "live": self.live})
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        if msg_type == "paint_matrix_rect":
            arguments = {
                "value": int(message.get("value", 0)),
                "row_min": int(message.get("row_min", 0)),
                "row_max": int(message.get("row_max", 0)),
                "col_min": int(message.get("col_min", 0)),
                "col_max": int(message.get("col_max", 0)),
                "wait_for_queue": False,
            }
            raw_result = mark_failed_mcp_payload(
                await self.guarded_safe_tool("set_matrix_cells", arguments, via="dashboard_matrix")
            )
            result = compact_tool_payload(raw_result)
            droplet_update_results: list[dict[str, Any]] = []
            if arguments["value"] == 0 and mcp_tool_call_succeeded(raw_result):
                droplet_update_results = await self.apply_matrix_erase_droplet_updates(
                    message.get("droplet_updates") or []
                )
                if isinstance(result, dict):
                    result["droplet_updates"] = droplet_update_results
            await websocket.send(
                json.dumps(
                    {
                        "type": "matrix_paint_result",
                        "result": result,
                    },
                    ensure_ascii=True,
                )
            )
            if self.mcp.running:
                live = await self.collect_live_snapshot(include_state=True)
                self.live = live
                await self.broadcast_live_json({"type": "live", "live": live})
            return

        if msg_type == "matrix_update_droplet_position":
            droplet_id = int(message.get("droplet_id"))
            raw_position = message.get("position") or []
            if not isinstance(raw_position, list) or len(raw_position) < 2:
                raise RuntimeError("Droplet position must be [row, col].")
            position = [int(raw_position[0]), int(raw_position[1])]
            result = compact_tool_payload(
                await self.safe_tool(
                    "update_droplet_position",
                    {
                        "droplet_id": droplet_id,
                        "position": position,
                    },
                )
            )
            await self.record("matrix_droplet_position_updated", droplet_id=droplet_id, position=position)
            await websocket.send(
                json.dumps(
                    {
                        "type": "matrix_droplet_update_result",
                        "droplet_id": droplet_id,
                        "position": position,
                        "result": result,
                    },
                    ensure_ascii=True,
                )
            )
            if self.mcp.running:
                live = await self.collect_live_snapshot(include_state=True)
                self.live = live
                await self.broadcast_live_json({"type": "live", "live": live})
            return

        if msg_type == "matrix_plan_waypoint_paths":
            droplet_id = int(message.get("droplet_id"))
            mode = str(message.get("mode") or "sipp").strip() or "sipp"
            raw_waypoints = message.get("waypoints") or []
            if not isinstance(raw_waypoints, list) or not raw_waypoints:
                raise RuntimeError("At least one waypoint is required.")
            waypoints: list[list[int]] = []
            for raw in raw_waypoints:
                if not isinstance(raw, list) or len(raw) < 2:
                    raise RuntimeError("Each waypoint must be [row, col].")
                waypoints.append([int(raw[0]), int(raw[1])])

            await self.record(
                "matrix_waypoint_plan_requested",
                droplet_id=droplet_id,
                waypoints=waypoints,
                mode=mode,
            )
            result: dict[str, Any] = {
                "ok": True,
                "droplet_id": droplet_id,
                "mode": mode,
                "waypoints": waypoints,
                "steps": [],
            }
            for index, waypoint in enumerate(waypoints, start=1):
                target_result = mark_failed_mcp_payload(
                    await self.safe_tool(
                        "update_droplet_target",
                        {"droplet_id": droplet_id, "target": waypoint},
                    )
                )
                target_payload = compact_tool_payload(target_result)
                target_ok = mcp_tool_call_succeeded(target_result)
                step: dict[str, Any] = {
                    "index": index,
                    "target": waypoint,
                    "target_ok": target_ok,
                    "target_result": target_payload,
                }
                if not target_ok:
                    result["steps"].append(step)
                    result.update(
                        {
                            "ok": False,
                            "error": "Could not update droplet target.",
                            "failed_step": step,
                        }
                    )
                    break

                plan_result = await self.plan_dashboard_move(mode)
                plan_payload = compact_tool_payload(plan_result)
                plan_ok = mcp_tool_call_succeeded(plan_result)
                step.update(
                    {
                        "plan_ok": plan_ok,
                        "plan_result": plan_payload,
                    }
                )
                result["steps"].append(step)
                if not plan_ok:
                    reason = "SIPP planning failed."
                    if isinstance(plan_payload, dict):
                        reason = str(plan_payload.get("error") or plan_payload.get("reason") or reason)
                    result.update(
                        {
                            "ok": False,
                            "error": reason,
                            "failed_step": step,
                        }
                    )
                    break

            await self.record(
                "matrix_waypoint_plan_result",
                droplet_id=droplet_id,
                ok=bool(result.get("ok")),
                waypoint_count=len(waypoints),
                error=result.get("error"),
            )
            await self.safe_send(
                websocket,
                {
                    "type": "matrix_waypoint_plan_result",
                    "droplet_id": droplet_id,
                    "result": result,
                }
            )
            if self.mcp.running:
                live = await self.collect_live_snapshot(include_state=True)
                self.live = live
                await self.broadcast_live_json({"type": "live", "live": live})
            return

        if msg_type == "matrix_plan_selection_move":
            mode = str(message.get("mode") or "sipp").strip() or "sipp"
            raw_targets = message.get("targets") or []
            if not isinstance(raw_targets, list) or not raw_targets:
                raise RuntimeError("At least one selected droplet target is required.")
            targets: list[dict[str, Any]] = []
            for index, item in enumerate(raw_targets):
                if not isinstance(item, dict):
                    raise RuntimeError(f"Target {index + 1} must be an object.")
                droplet_id = int(item.get("droplet_id", item.get("id")))
                raw_target = item.get("target") or []
                if not isinstance(raw_target, list) or len(raw_target) < 2:
                    raise RuntimeError(f"Target for droplet {droplet_id} must be [row, col].")
                targets.append(
                    {
                        "id": droplet_id,
                        "target": [int(raw_target[0]), int(raw_target[1])],
                    }
                )

            await self.record(
                "matrix_selection_plan_requested",
                targets=targets,
                mode=mode,
            )
            result: dict[str, Any] = {
                "ok": True,
                "mode": mode,
                "targets": targets,
            }
            target_result = mark_failed_mcp_payload(
                await self.safe_tool(
                    "update_droplet_targets",
                    {
                        "targets": targets,
                        "include_summary": False,
                    },
                )
            )
            target_payload = compact_tool_payload(target_result)
            target_ok = mcp_tool_call_succeeded(target_result)
            if isinstance(target_payload, dict) and target_payload.get("ok") is False:
                target_ok = False
            result["target_result"] = target_payload
            if not target_ok:
                result.update(
                    {
                        "ok": False,
                        "error": "Could not update selected droplet targets.",
                    }
                )
            else:
                plan_result = await self.plan_dashboard_move(mode)
                plan_payload = compact_tool_payload(plan_result)
                plan_ok = mcp_tool_call_succeeded(plan_result)
                result["plan_result"] = plan_payload
                if not plan_ok:
                    reason = "SIPP planning failed."
                    if isinstance(plan_payload, dict):
                        reason = str(plan_payload.get("error") or plan_payload.get("reason") or reason)
                    result.update(
                        {
                            "ok": False,
                            "error": reason,
                        }
                    )

            await self.record(
                "matrix_selection_plan_result",
                ok=bool(result.get("ok")),
                target_count=len(targets),
                error=result.get("error"),
            )
            await self.safe_send(
                websocket,
                {
                    "type": "matrix_selection_plan_result",
                    "result": result,
                }
            )
            if self.mcp.running:
                live = await self.collect_live_snapshot(include_state=True)
                self.live = live
                await self.broadcast_live_json({"type": "live", "live": live})
            return

        if msg_type == "matrix_trim_plan_tail":
            keep_frames = int(message.get("keep_frames"))
            raw_result = mark_failed_mcp_payload(
                await self.safe_tool(
                    "trim_plan_tail",
                    {"keep_frames": keep_frames},
                )
            )
            result = compact_tool_payload(raw_result)
            await self.record(
                "matrix_plan_tail_trimmed",
                keep_frames=keep_frames,
                ok=mcp_tool_call_succeeded(raw_result),
                error=result.get("error") if isinstance(result, dict) else None,
            )
            await websocket.send(
                json.dumps(
                    {
                        "type": "matrix_plan_trim_result",
                        "result": result,
                    },
                    ensure_ascii=True,
                )
            )
            if self.mcp.running:
                live = await self.collect_live_snapshot(include_state=True)
                self.live = live
                await self.broadcast_live_json({"type": "live", "live": live})
            return

        if msg_type == "set_streamer_view":
            if message.get("full_resolution"):
                self.streamer_frame_options = {"full_resolution": True}
            else:
                max_width = self.frame_option_int(message.get("max_width"), default=720, minimum=360, maximum=3200)
                max_height = self.frame_option_int(message.get("max_height"), default=460, minimum=240, maximum=2200)
                self.streamer_frame_options = {
                    "max_width": max_width,
                    "max_height": max_height,
                }
            await self.send_dashboard_status(websocket)
            return

        if msg_type == "set_streamer_snapshot_demand":
            if message.get("enabled"):
                self._streamer_snapshot_clients.add(websocket)
            else:
                self._streamer_snapshot_clients.discard(websocket)
            return

        if msg_type == "set_streamer_overlay":
            enabled = bool(message.get("enabled", True))
            if not self.mcp.running:
                await websocket.send(
                    json.dumps(
                        {
                            "type": "streamer_overlay_result",
                            "result": {"ok": False, "error": "MCP is not running."},
                        },
                        ensure_ascii=True,
                    )
                )
                return
            visualizers = self.live.get("visualizers", {}) if isinstance(self.live, dict) else {}
            streamer = visualizers.get("streamer", {}) if isinstance(visualizers, dict) else {}
            source = str(streamer.get("source") or "microscope").strip().lower()
            coordinates = streamer.get("coordinates")
            result = compact_tool_payload(
                await self.guarded_safe_tool(
                    "set_streamer_source",
                    {
                        "source": source,
                        "electrode_overlay": enabled,
                        "coordinates": bool(coordinates) if coordinates is not None else None,
                        "bring_to_front": False,
                    },
                    via="dashboard_user",
                )
            )
            await websocket.send(
                json.dumps(
                    {
                        "type": "streamer_overlay_result",
                        "result": result,
                    },
                    ensure_ascii=True,
                )
            )
            if self.mcp.running:
                live = await self.collect_live_snapshot(include_state=True)
                self.live = live
                await self.broadcast_live_json({"type": "live", "live": live})
            await websocket.send(json.dumps({"type": "status", "status": await asyncio.to_thread(self.status)}))
            return

        if msg_type == "ask_agent":
            requested_run_id = str(message.get("run_id", "")).strip()
            if requested_run_id and requested_run_id != self.recorder.run_id:
                raise RuntimeError("Historical runs are read-only. Activate this run explicitly before sending a prompt.")
            prompt = str(message.get("prompt", "")).strip()
            correction = await self.cancel_superseded_thermal_work(prompt)
            if correction and self._agent_task is not None and not self._agent_task.done():
                await self.cancel_agent("Superseded by user temperature correction")
            await self.start_agent_task(websocket, prompt, event_type="agent_prompt")
            return

        if msg_type == "steer_agent":
            requested_run_id = str(message.get("run_id", "")).strip()
            if requested_run_id and requested_run_id != self.recorder.run_id:
                raise RuntimeError("Historical runs are read-only. Activate this run explicitly before sending a prompt.")
            prompt = str(message.get("prompt", "")).strip()
            await self.cancel_superseded_thermal_work(prompt)
            if self._agent_task is not None and not self._agent_task.done():
                await self.cancel_agent("Steered by user")
            await self.start_agent_task(websocket, prompt, event_type="agent_steer")
            return

        if msg_type == "queue_agent":
            requested_run_id = str(message.get("run_id", "")).strip()
            prompt = str(message.get("prompt", "")).strip()
            await self.queue_agent_prompt(websocket, prompt, requested_run_id=requested_run_id)
            return

        if msg_type in {"stop_agent", "cancel_agent"}:
            await self.cancel_run_event_wakeups(
                self.recorder.run_id, reason="stopped_by_user"
            )
            await self.cancel_agent("Cancelled by user")
            await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})
            return

        await self.record("unknown_message", level="warning", message=message)

    async def start_calibration_session(self, websocket: Any) -> None:
        self.calibration = HarnessCalibrationSession(
            cartridge_path=self.resolve_context_file_path("cartridge.default.json"),
            context_roots=[root for _, root in self.pinned_context_roots()],
        )
        self.streamer_frame_options = {"full_resolution": True}
        self.now = "Cartridge calibration"
        await self.mcp.start()
        self.ensure_live_polling()
        await websocket.send(
            json.dumps(
                {
                    "type": "calibration_state",
                    "calibration": self.calibration.state(preparing=True),
                },
                ensure_ascii=True,
            )
        )
        await self.record("calibration_started", config_path=str(self.calibration.config_path))

        runtime_status = compact_tool_payload(await self.safe_tool("runtime_status", {"detail": "compact"}))
        system_loaded = bool(
            isinstance(runtime_status, dict)
            and (
                runtime_status.get("system", {}).get("loaded")
                or runtime_status.get("loaded")
                or runtime_status.get("system_loaded")
            )
        )
        load_result = None
        if not system_loaded:
            load_result = compact_tool_payload(await self.safe_tool("load_system", {"system": "boxmini"}))
        if self.calibration is not None:
            self.calibration.set_previous_motion_params(await self.read_stage_motion_params())

        prepare_result = await self.guarded_safe_tool(
            "configure_microscope_imaging",
            {
                "channel": "Brightfield",
                "exposure_time": 16000,
                "gain": 0,
                "coaxial_intensity": 10,
                "ring_intensity": 0,
                "auto_exposure": False,
                "restart_streamer": True,
                "bring_to_front": False,
                "stabilization_wait": 0.2,
                "queue_timeout_seconds": 10,
            },
            via="calibration",
        )
        streamer_result = compact_tool_payload(
            await self.guarded_safe_tool(
                "set_streamer_source",
                {
                    "source": "microscope",
                    "electrode_overlay": None,
                    "coordinates": True,
                    "bring_to_front": False,
                },
                via="calibration",
            )
        )
        speed_result = compact_tool_payload(
            await self.guarded_safe_tool(
                "calibration_stage_set_speed",
                {"speed_key": self.calibration.speed_key},
                via="calibration",
            )
        )
        if isinstance(prepare_result, dict) and prepare_result.get("ok") is False:
            self.calibration.status_message = "Preparation error"
            state = self.calibration.state(error=str(prepare_result.get("error") or prepare_result))
        else:
            state = self.calibration.state()
            try:
                move = await self.move_calibration_to_current_target(wait_timeout_seconds=20)
                state = self.calibration.state(position=move.get("position"))
            except Exception as exc:
                self.calibration.status_message = f"Target move failed: {exc}"
                state = self.calibration.state(error=str(exc))
        await websocket.send(
            json.dumps(
                {
                    "type": "calibration_state",
                    "calibration": state,
                    "load_result": load_result,
                    "prepare_result": compact_tool_payload(prepare_result),
                    "streamer_result": streamer_result,
                    "speed_result": speed_result,
                },
                ensure_ascii=True,
            )
        )
        if self.mcp.running:
            live = await self.collect_live_snapshot(include_state=True)
            self.live = live
            await self.broadcast_live_json({"type": "live", "live": live})
        await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})

    async def read_stage_motion_params(self) -> dict[str, float] | None:
        payload = compact_tool_payload(await self.safe_tool("stage_motion_params", {}))
        params = self.normalize_stage_motion_params(payload)
        if params:
            return params

        fallback = compact_tool_payload(
            await self.safe_tool("state_summary", {"path": "xy_stage.motion_params"})
        )
        return self.normalize_stage_motion_params(fallback)

    @staticmethod
    def normalize_stage_motion_params(payload: Any) -> dict[str, float] | None:
        roots: list[Any] = [payload]
        if isinstance(payload, dict):
            roots.extend(
                [
                    payload.get("motion_params"),
                    payload.get("value"),
                    payload.get("result"),
                ]
            )
        for root in roots:
            if not isinstance(root, dict):
                continue
            velocity = positive_float_or_none(root.get("velocity") or root.get("dMaxV"))
            acceleration = positive_float_or_none(root.get("acceleration") or root.get("dMaxA"))
            if velocity is not None and acceleration is not None:
                return {
                    "velocity": velocity,
                    "acceleration": acceleration,
                }
        return None

    async def send_calibration_state(self, websocket: Any) -> None:
        await websocket.send(
            json.dumps(
                {
                    "type": "calibration_state",
                    "calibration": self.calibration.state() if self.calibration else {"active": False},
                },
                ensure_ascii=True,
            )
        )

    async def move_calibration_to_current_target(self, wait_timeout_seconds: float = 20.0) -> dict[str, Any]:
        if self.calibration is None:
            raise RuntimeError("No calibration session is active.")
        target = self.calibration.target_for_current_step()
        if not target:
            raise RuntimeError("No calibration target is active.")

        arguments = {
            "position": target,
            "speed_key": self.calibration.speed_key,
            "wait_timeout_seconds": wait_timeout_seconds,
            "poll_interval": 0.05,
        }
        guard_result = await self.mcp_health_guard_result(
            "calibration_stage_move_to_target",
            via="calibration_target",
            arguments=arguments,
        )
        if guard_result is not None:
            self.calibration.status_message = "Target move blocked"
            return {"result": compact_tool_payload(guard_result), "position": None}
        await self.broadcast_stage_motion_start(
            arguments,
            source="calibration_target",
        )
        result = compact_tool_payload(
            await self.safe_tool("calibration_stage_move_to_target", arguments)
        )
        await self.broadcast_stage_motion_end(
            arguments,
            result=result,
            source="calibration_target",
        )
        position = None
        if isinstance(result, dict):
            position = result.get("actual_position") or result.get("target_position") or target
            if result.get("ok") is False or result.get("error"):
                position = result.get("actual_position")
                self.calibration.status_message = "Target move failed"
            elif self.calibration.current_step:
                self.calibration.status_message = f"Ready to adjust {self.calibration.current_step['label']}"
        return {"result": result, "position": position}

    async def apply_calibration_to_runtime(self) -> dict[str, Any] | None:
        if self.calibration is None or not self.mcp.running:
            return None
        return await self.safe_tool(
            "set_calibration",
            {"calibration": self.calibration.config_data.get("calibration") or {}},
        )

    def presets_state(self) -> dict[str, Any]:
        config_path = resolve_config_path()
        try:
            data = load_droplogic_config(config_path)
        except Exception as exc:
            return {
                "ok": False,
                "config_path": str(config_path),
                "presets": {},
                "error": str(exc),
            }
        presets = data.get("presets") if isinstance(data, dict) else {}
        if not isinstance(presets, dict):
            presets = {}
        presets = self.presets_with_defaults(data, presets)
        categories = []
        for category, entries in presets.items():
            if not isinstance(entries, dict):
                continue
            categories.append(
                {
                    "name": str(category),
                    "label": self.preset_category_label(category),
                    "count": len(entries),
                }
            )
        return {
            "ok": True,
            "config_path": str(config_path),
            "presets": presets,
            "categories": categories,
        }

    def presets_with_defaults(self, data: dict[str, Any], presets: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(presets)
        imaging = normalized.get("imaging")
        if not isinstance(imaging, dict):
            imaging = {}
        else:
            imaging = dict(imaging)
        for channel in self.microscope_preset_channels(data):
            key = f"microscope_{self.preset_slug(channel)}"
            imaging.setdefault(key, self.default_microscope_preset(data, channel))
        if imaging:
            normalized["imaging"] = imaging
        matrix = normalized.get("electrode_matrix")
        if not isinstance(matrix, dict):
            matrix = {}
        matrix = dict(matrix)
        initial = (data.get("electrode_matrix") or {}).get("initial_voltages")
        run_values = initial if isinstance(initial, list) and len(initial) == 9 else [60, 55, 0, 0, 55, 55, 55, 55, 55]
        matrix.setdefault("RunVoltage", {
            "values": run_values,
            "notes": "Normal matrix operation and restoration after verification.",
        })
        matrix.setdefault("StillVoltage", {
            "values": [40, 40] + run_values[2:],
            "notes": "Whole-board holding profile for stationary incubation.",
        })
        matrix.setdefault("VerifyVoltage", {
            "values": [20, 20] + run_values[2:],
            "notes": "Brief whole-board profile for droplet verification; restore the previous voltage afterwards.",
        })
        normalized["electrode_matrix"] = matrix
        return normalized

    @staticmethod
    def microscope_preset_channels(data: dict[str, Any]) -> list[str]:
        settings = data.get("microscope_settings") if isinstance(data, dict) else {}
        channels = settings.get("total_channels") if isinstance(settings, dict) else []
        if not isinstance(channels, list):
            channels = []
        seen: set[str] = set()
        result: list[str] = []
        for channel in channels:
            name = str(channel or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            result.append(name)
        return result

    @staticmethod
    def default_microscope_preset(data: dict[str, Any], channel: str) -> dict[str, Any]:
        microscope = data.get("microscope_settings") if isinstance(data, dict) else {}
        light = data.get("light_settings") if isinstance(data, dict) else {}
        microscope = microscope if isinstance(microscope, dict) else {}
        light = light if isinstance(light, dict) else {}
        return {
            "streamer_source": "microscope",
            "channel": channel,
            "microscope_settings": {
                "auto_exposure": bool(microscope.get("auto_exposure", False)),
                "exposure_time": int(microscope.get("exposure_time", 12000) or 12000),
                "gain": int(microscope.get("gain", 0) or 0),
            },
            "light_settings": {
                "coaxial_intensity": int(light.get("coaxial_intensity", 30) or 30),
                "ring_intensity": int(light.get("ring_intensity", 0) or 0),
            },
            "notes": f"Microscope {channel} inspection preset.",
        }

    def save_preset(
        self,
        category: str,
        name: str,
        value: Any,
        original_category: str = "",
        original_name: str = "",
    ) -> dict[str, Any]:
        category = self.normalize_preset_key(category, "category")
        name = self.normalize_preset_key(name, "name")
        original_category = str(original_category or "").strip()
        original_name = str(original_name or "").strip()
        if (original_category == "electrode_matrix"
                and original_name in {"RunVoltage", "StillVoltage", "VerifyVoltage"}
                and (original_category, original_name) != (category, name)):
            raise ValueError(f"The required {original_name} preset cannot be renamed.")
        if not isinstance(value, dict):
            raise ValueError("Preset value must be a JSON object.")
        if category == "electrode_matrix":
            values = value.get("values")
            if (not isinstance(values, list) or len(values) != 9
                    or any(type(item) is not int or item < 0 or item > 255 for item in values)):
                raise ValueError("Voltage presets require nine integer values from 0 to 255.")
            if name in {"RunVoltage", "StillVoltage", "VerifyVoltage"} and values[2:4] != [0, 0]:
                raise ValueError(f"{name} must keep V3 and V4 at 0 V.")

        config_path = resolve_config_path()
        data = load_droplogic_config(config_path)
        presets = data.setdefault("presets", {})
        if not isinstance(presets, dict):
            presets = {}
            data["presets"] = presets

        if original_category and original_name and (original_category != category or original_name != name):
            old_entries = presets.get(original_category)
            if isinstance(old_entries, dict):
                old_entries.pop(original_name, None)

        entries = presets.setdefault(category, {})
        if not isinstance(entries, dict):
            entries = {}
            presets[category] = entries
        entries[name] = value
        save_droplogic_config(config_path, data)
        return {
            "ok": True,
            "category": category,
            "name": name,
            "config_path": str(config_path),
        }

    @staticmethod
    def normalize_preset_key(value: str, label: str) -> str:
        key = str(value or "").strip()
        if not key:
            raise ValueError(f"Preset {label} cannot be empty.")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", key):
            raise ValueError(f"Preset {label} may only contain letters, numbers, dot, dash, and underscore.")
        return key

    @staticmethod
    def preset_category_label(category: Any) -> str:
        text = str(category or "Presets").replace("_", " ").replace("-", " ").strip()
        return text[:1].upper() + text[1:] if text else "Presets"

    @staticmethod
    def preset_slug(value: Any) -> str:
        text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip()).strip("_.-")
        return text.lower() or "preset"

    def load_preset(self, category: str, name: str) -> tuple[dict[str, Any], dict[str, Any], str]:
        state = self.presets_state()
        if not state.get("ok"):
            raise RuntimeError(str(state.get("error") or "Could not load presets."))
        presets = state.get("presets") or {}
        entries = presets.get(category)
        if not isinstance(entries, dict) or name not in entries:
            raise ValueError(f"Preset not found: {category}.{name}")
        preset = entries[name]
        if not isinstance(preset, dict):
            raise ValueError(f"Preset {category}.{name} is not a JSON object.")
        return preset, state, str(state.get("config_path") or "")

    async def apply_preset(self, category: str, name: str) -> dict[str, Any]:
        category = self.normalize_preset_key(category, "category")
        name = self.normalize_preset_key(name, "name")
        preset, _, config_path = self.load_preset(category, name)
        if not self.mcp.running:
            await self.mcp.start()
            self.ensure_live_polling()

        actions: list[dict[str, Any]] = []
        position = preset.get("position")
        if category == "stage":
            result = await self.call_stage_motion_tool(
                {"preset": name, "wait_timeout_seconds": 20.0, "poll_interval": 0.1},
                source="preset.stage",
                preset_category="stage",
            )
            actions.append({"tool": "move_stage", "arguments": {"preset": name}, "result": compact_tool_payload(result)})
        elif category == "imaging":
            streamer_source = str(preset.get("streamer_source") or "microscope").lower()
            if isinstance(position, dict):
                result = await self.call_stage_motion_tool(
                    {"position": position, "wait_timeout_seconds": 20.0, "poll_interval": 0.1},
                    source="preset.imaging",
                    preset_category="imaging",
                )
                actions.append({"tool": "move_stage", "arguments": {"position": position}, "result": compact_tool_payload(result)})
            camera_settings = preset.get("camera_settings")
            microscope_settings = preset.get("microscope_settings")
            light_settings = preset.get("light_settings") if isinstance(preset.get("light_settings"), dict) else {}
            if streamer_source == "camera" or isinstance(camera_settings, dict):
                camera_settings = camera_settings if isinstance(camera_settings, dict) else {}
                streamer_args = {
                    "source": "camera",
                    "electrode_overlay": None,
                    "bring_to_front": False,
                }
                result = await self.guarded_safe_tool(
                    "set_streamer_source",
                    streamer_args,
                    via="preset.imaging",
                )
                actions.append({"tool": "set_streamer_source", "arguments": streamer_args, "result": compact_tool_payload(result)})
                args = {
                    "exposure_time": int(camera_settings.get("exposure_time", 72000)),
                    "gain": int(camera_settings.get("gain", 0)),
                    "auto_exposure": bool(camera_settings.get("auto_exposure", False)),
                    "queue_timeout_seconds": 10.0,
                }
                result = await self.guarded_safe_tool(
                    "configure_camera_imaging",
                    args,
                    via="preset.imaging",
                )
                actions.append({"tool": "configure_camera_imaging", "arguments": args, "result": compact_tool_payload(result)})
                if light_settings:
                    light_args = self.light_args_from_preset(light_settings)
                    result = await self.guarded_safe_tool(
                        "set_light_state",
                        light_args,
                        via="preset.imaging",
                    )
                    actions.append({"tool": "set_light_state", "arguments": light_args, "result": compact_tool_payload(result)})
                result = await self.guarded_safe_tool(
                    "start_visualizer",
                    {"visualizer": "streamer"},
                    via="preset.imaging",
                )
                actions.append({"tool": "start_visualizer", "arguments": {"visualizer": "streamer"}, "result": compact_tool_payload(result)})
            else:
                microscope_settings = microscope_settings if isinstance(microscope_settings, dict) else {}
                args = {
                    "channel": str(preset.get("channel") or microscope_settings.get("current_channel") or "Brightfield"),
                    "exposure_time": int(microscope_settings.get("exposure_time", preset.get("exposure_time", 72000))),
                    "gain": int(microscope_settings.get("gain", preset.get("gain", 0))),
                    "coaxial_intensity": int(light_settings.get("coaxial_intensity", preset.get("coaxial_intensity", 4))),
                    "ring_intensity": int(light_settings.get("ring_intensity", preset.get("ring_intensity", 0))),
                    "auto_exposure": bool(microscope_settings.get("auto_exposure", preset.get("auto_exposure", False))),
                    "restart_streamer": True,
                    "bring_to_front": False,
                    "stabilization_wait": 0.2,
                    "queue_timeout_seconds": 10.0,
                }
                result = await self.guarded_safe_tool(
                    "configure_microscope_imaging",
                    args,
                    via="preset.imaging",
                )
                actions.append({"tool": "configure_microscope_imaging", "arguments": args, "result": compact_tool_payload(result)})
        elif category == "electrode_matrix":
            result = await self.guarded_safe_tool(
                "apply_voltage_preset",
                {"name": name},
                via="preset.electrode_matrix",
            )
            actions.append({"tool": "apply_voltage_preset", "arguments": {"name": name}, "result": compact_tool_payload(result)})
        else:
            return {
                "ok": False,
                "category": category,
                "name": name,
                "config_path": config_path,
                "error": f"Preset category '{category}' can be saved but cannot be applied yet.",
            }

        ok = all(mcp_tool_call_succeeded(action.get("result")) for action in actions)
        return {
            "ok": ok,
            "category": category,
            "name": name,
            "config_path": config_path,
            "preset": preset,
            "actions": actions,
        }

    @staticmethod
    def light_args_from_preset(light_settings: dict[str, Any]) -> dict[str, Any]:
        coaxial = light_settings.get("coaxial_intensity")
        ring = light_settings.get("ring_intensity")
        light_on = light_settings.get("light_on")
        if light_on is None and (int(coaxial or 0) > 0 or int(ring or 0) > 0):
            light_on = True
        args = {
            "coaxial_intensity": int(coaxial or 0),
            "ring_intensity": int(ring or 0),
            "wait_for_queue": True,
            "queue_timeout_seconds": 10.0,
        }
        if light_on is not None:
            args["light_on"] = bool(light_on)
        return args

    def frame_option_int(self, value: Any, default: int, minimum: int, maximum: int) -> int:
        try:
            parsed = int(float(value))
        except (TypeError, ValueError):
            parsed = default
        return max(minimum, min(maximum, parsed))

    def goal_status(self, run_id: str | None = None, recorder: RunRecorder | None = None) -> dict[str, Any]:
        recorder = recorder or self.recorder
        target_run_id = str(run_id or recorder.run_id)
        return goal_status_from_events(
            recorder.events_for_run(target_run_id),
            self._agent_task is not None
            and not self._agent_task.done()
            and (self._agent_run_id is None or self._agent_run_id == target_run_id),
            max_chars=self.configured_goal_max_chars(),
        )

    def configured_goal_max_chars(self) -> int:
        """Return the configured goal limit with a safe legacy fallback."""
        ai_config = getattr(getattr(self, "config", None), "ai", None)
        return normalize_goal_max_chars(getattr(ai_config, "goal_max_chars", GOAL_MAX_CHARS))

    @staticmethod
    def autonomous_goal_mode(objective: str, current_prompt: str = "") -> bool:
        """Return whether the operator explicitly asked this goal to run unattended."""
        text = " ".join((str(objective or ""), str(current_prompt or ""))).casefold()
        text = "".join(
            char for char in unicodedata.normalize("NFKD", text)
            if not unicodedata.combining(char)
        )
        markers = (
            "work autonomously", "operate autonomously", "run autonomously",
            "autonomous", "without bothering me", "do not bother me",
            "dont bother me", "don't bother me", "do not ask me again",
            "dont ask me again", "don't ask me again", "ask no more",
            "no further confirmation", "no more feedback", "no me molestes",
            "no me preguntes", "sin molestarme", "sin preguntarme",
            "de forma autonoma", "autonomamente", "continua solo",
            "sigue solo", "no consultar al operador", "no pidas confirmacion",
        )
        return any(marker in text for marker in markers)

    @staticmethod
    def safety_critical_handoff(question: str, reason: str) -> bool:
        """Allow unattended runs to stop only for an immediate physical hazard."""
        text = " ".join((str(question or ""), str(reason or ""))).casefold()
        text = "".join(
            char for char in unicodedata.normalize("NFKD", text)
            if not unicodedata.combining(char)
        )
        markers = (
            "emergency", "emergencia", "smoke", "humo", "fire", "fuego",
            "spark", "chispa", "leak", "fuga", "burn", "quemado",
            "hardware damage", "danos al hardware", "unsafe to continue",
            "inseguro continuar", "safety interlock", "interbloqueo",
            "manual injection", "inyeccion manual", "replace cartridge",
            "cambiar el cartucho", "operator must physically",
            "intervencion fisica inmediata",
        )
        return any(marker in text for marker in markers)

    @staticmethod
    def protocol_handoff_allowed(protocol_text: str, question: str, reason: str) -> bool:
        """Accept a protocol handoff only when the protocol names a human action."""
        def normalize(value: str) -> str:
            text = str(value or "").casefold()
            return "".join(
                char for char in unicodedata.normalize("NFKD", text)
                if not unicodedata.combining(char)
            )

        protocol = normalize(protocol_text)
        request = normalize(" ".join((str(question or ""), str(reason or ""))))
        protocol_markers = (
            "inject", "injection", "reagent", "manual", "operator", "user confirmation",
            "confirm injection", "inyecta", "inyeccion", "reactivo", "manual", "operador",
            "confirmacion", "cargar el cartucho", "carga manual",
        )
        request_markers = (
            "inject", "injection", "reagent", "manual", "operator", "user confirmation",
            "confirm injection", "inyecta", "inyeccion", "reactivo", "operador",
            "confirmacion", "cargar el cartucho", "carga manual",
        )
        return any(marker in protocol for marker in protocol_markers) and any(
            marker in request for marker in request_markers
        )

    def require_selected_run_id(self, message: dict[str, Any], action: str) -> str:
        requested_run_id = str(message.get("run_id") or "").strip()
        if not requested_run_id:
            raise RuntimeError(
                f"This dashboard page is stale and did not identify the selected run while {action}. "
                "Reload the page and try again."
            )
        if requested_run_id != self.recorder.run_id:
            raise RuntimeError(
                f"The request for {action} belongs to a run that is no longer selected. "
                "Wait for the selected run to finish loading and try again."
            )
        return requested_run_id

    def goal_pinned_context(self, goal: dict[str, Any], current_prompt: str = "") -> str:
        if goal.get("status") != "active" or not goal.get("objective"):
            return ""
        sections = [
                "## Active Harness Goal Completion Contract",
                "",
                "The durable objective and completion criteria are in CURRENT_STATE.PENDING_OBJECTIVE.",
                "If `timeline_status()` shows the logical timeline paused and `system_loaded` is not false, call `resume_timeline(reason=...)` once before beginning active work. If `system_loaded=false`, load the DropLogic system first; the timeline is intentionally off while no system exists.",
                "Before acting on hardware, refresh live state with `execution_status_summary()` unless a fresher tool result already proves the needed state.",
                "For multi-step goals, verify every requested stage. A partial run is not successful merely because work stopped; never claim missing branches, routing, execution, cleanup, or final state as completed. If acquisition has terminally ended and the final scientific analysis task has been accepted by researcher_submit, complete the acquisition handoff with an explicit complete-or-partial summary before waiting for the researcher.",
                "Do not count a planned-but-unexecuted segment as completed hardware work. Do not count a tool result with `ok=false`, `primitive_validation.ok=false`, `move_validation.ok=false`, or `planning_success=false` as successful progress.",
                f"For background work or asynchronous routines, call `{DASHBOARD_LIST_EVENTS_TOOL}` when needed, then use `{DASHBOARD_EVENT_WAKE_TOOL}` only with an exact catalog event type and concise verification instruction. It returns immediately and queues a fresh turn when that event is recorded, whether or not a goal is active; use `{DASHBOARD_CANCEL_EVENT_WAKE_TOOL}` to cancel it. A wakeup or `agent_finished: Done` ends only the current reasoning round, never the active objective. If a scientific researcher has accepted the final analysis task, complete the experimental goal before arming this wait; the wait remains valid after completion.",
                "Before marking the goal complete, call `pause_timeline(reason=...)` unless hardware execution is still running. This records the idle gap before the next goal without adding plan frames.",
                f"If and only if the whole acquisition goal is complete, or acquisition has terminally ended and the accepted researcher handoff is the remaining work, call `{GOAL_COMPLETE_TOOL}` with concise evidence covering the requested stages and any explicit shortfall.",
                f"If progress requires a user decision or external action, call `{GOAL_USER_INPUT_TOOL}` with the specific question and reason, then tell the user what is needed. Its result is the language-independent handoff signal. Use `{DASHBOARD_EVENT_WAKE_TOOL}` for observable background operations.",
        ]
        if self.autonomous_goal_mode(str(goal.get("objective") or ""), current_prompt):
            sections.extend(
                [
                    "## Autonomous / No-Disturb Goal Mode",
                    "The operator explicitly requested unattended progress. Do not call dashboard_request_user_input for routine extraction failures, missed verification, a lost or malformed droplet, routing difficulty, or a recoverable planning error.",
                    "Use a bounded recovery ladder: inspect the latest confirmed state, retry with a changed safe parameter or shorter cardinal segment, restore the last confirmed position when possible, and re-extract a replacement product when repeated attempts fail. Keep independent branches moving and record partial results.",
                    "A routine failure is not catastrophic. Hand off only for an operator action explicitly required by the active protocol (for example manual reagent injection), immediate safety-critical physical intervention, or irreversible hardware risk such as smoke, fire, leak, or hardware damage. Mark a protocol handoff with protocol_step=true. Background work must use dashboard_wait_for_event, never a user handoff.",
                ]
            )
        latest_instruction = str(goal.get("latest_user_instruction") or "").strip()
        if latest_instruction:
            sections.extend(
                [
                    "## Latest Authoritative Operator Correction",
                    "This correction supersedes earlier conflicting protocol parameters and must be preserved across wakeups:",
                    latest_instruction,
                ]
            )
        return "\n".join(sections)

    def goal_completion_tool(self, goal: dict[str, Any]) -> list[dict[str, Any]]:
        if goal.get("status") != "active" or not goal.get("objective"):
            return []
        return [
            {
                "name": GOAL_COMPLETE_TOOL,
                "description": (
                    "Harness internal: mark the active run goal complete when the objective has been satisfied. "
                    "Only call this after checking relevant state/results, after requested hardware execution has finished or "
                    "the final researcher analysis task has been accepted as the handoff, and when no further acquisition work "
                    "remains. Pause the timeline first when available. A terminal partial acquisition may be marked complete "
                    "only with an explicit summary of what is missing and the fact that the researcher is analyzing it."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "summary": {
                            "type": "string",
                            "description": "Short user-facing summary of what was completed.",
                        },
                        "evidence": {
                            "type": "string",
                            "description": "Brief evidence that the goal is satisfied, such as observed state, files, or tests.",
                        },
                    },
                    "required": ["summary"],
                    "additionalProperties": False,
                },
            }
        ]

    def continuation_guide_paths(self, event_type: str) -> list[str]:
        """Restore the latest NEXT_GUIDES selection for an event continuation."""
        if event_type != "agent_event_wakeup":
            return []
        allowed = {
            str(item.get("path") or "")
            for item in self.available_guide_shards()
            if item.get("path")
        }
        for event in reversed(self.recorder.events_for_run(self.recorder.run_id)):
            if event.get("type") not in {"guide_context_changed", "guide_context_selected"}:
                continue
            raw_paths = event.get("effective_paths") or event.get("selected_paths") or []
            if not isinstance(raw_paths, list):
                continue
            paths = [str(path) for path in raw_paths if str(path) in allowed]
            if paths:
                return paths
        return []

    @staticmethod
    def required_guide_context_paths(tool: str, arguments: dict[str, Any]) -> list[str]:
        """Return detailed guides that must be loaded before specialized MCP actions."""
        if tool == "measure_droplet_volumes":
            return [
                "agent-guide/04-calibration-geometry.md",
                "agent-guide/10-imaging-light-vision.md",
            ]
        if tool == "start_melting_curve_capture":
            return [
                "agent-guide/10-imaging-light-vision.md",
                "agent-guide/11-temperature.md",
            ]
        if tool in {"temperature_hold", "start_temperature_routine"}:
            return ["agent-guide/11-temperature.md"]
        if tool in {"capture_droplet_images", "inspect_droplet_images"}:
            return ["agent-guide/10-imaging-light-vision.md"]
        if tool == "set_execution_view_mode" and arguments.get("mode") == "whole_chip_camera":
            return ["agent-guide/09-execution-view-modes-diagnostics.md"]
        if (
            tool == "execute_segment_to_breakpoint"
            and arguments.get("execution_view_mode") == "whole_chip_camera"
        ):
            return ["agent-guide/09-execution-view-modes-diagnostics.md"]
        return []

    def guide_context_guard_result(
        self,
        tool: str,
        arguments: dict[str, Any],
        guide_context_state: dict[str, Any],
    ) -> dict[str, Any] | None:
        required = self.required_guide_context_paths(tool, arguments)
        loaded = set(guide_context_state.get("paths") or [])
        missing = [path for path in required if path not in loaded]
        if not missing:
            return None
        return {
            "ok": False,
            "isError": True,
            "error": (
                "Required detailed guide context is not loaded for this specialized operation. "
                "Call select_guide_context with the missing paths, then continue on the next reasoning turn."
            ),
            "tool": tool,
            "required_guide_paths": required,
            "loaded_guide_paths": list(guide_context_state.get("paths") or []),
            "missing_guide_paths": missing,
        }

    def melting_capture_workflow_required(self, prompt: str = "") -> bool:
        goal = self.goal_status()
        text = "\n".join([str(prompt or ""), str(goal.get("objective") or "")]).lower()
        return "melting" in text and any(
            marker in text for marker in ("brightfield", "fam", "image", "imaging", "capture")
        )

    def melting_capture_workflow_guard_result(
        self,
        tool: str,
        arguments: dict[str, Any],
        prompt: str = "",
    ) -> dict[str, Any] | None:
        """Prevent temperature-only or visualizer-only substitutes for image-based melting."""
        if not self.melting_capture_workflow_required(prompt):
            return None
        if tool in {"temperature_hold", "start_temperature_routine"}:
            return {
                "ok": False,
                "isError": True,
                "error": (
                    "This melting objective requires real per-step microscope images. "
                    "A temperature-only routine cannot satisfy it; start the integrated melting capture workflow."
                ),
                "tool": tool,
                "required_tool": "start_melting_curve_capture",
            }
        if tool == "plan_activation_frame" and arguments.get("event_type") == "temperature_checkpoint":
            return {
                "ok": False,
                "isError": True,
                "error": (
                    "Temperature checkpoint plan frames are not physical temperature or microscope measurements. "
                    "Use the integrated melting capture workflow instead."
                ),
                "tool": tool,
                "required_tool": "start_melting_curve_capture",
            }
        return None

    @staticmethod
    def agent_continuity_guard_result(
        state: dict[str, Any],
        tool: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Reject destructive repeats and impossible next steps within one agent request."""
        if tool == "clear_droplet_state" and (state.get("matrix_reset") or state.get("droplets_cleared")):
            return {
                "ok": False,
                "isError": True,
                "reason": "agent_state_continuity_guard",
                "tool_not_run": tool,
                "error": (
                    "Droplet and plan state was already cleared in this request. Do not clear it again; "
                    "continue with droplet creation or the existing plan."
                ),
                "required_next_tool": "create_droplet" if not state.get("droplet_created") else None,
            }
        if tool in {"plan_move", "start_plan"} and state.get("known_empty") and not state.get("droplet_created"):
            return {
                "ok": False,
                "isError": True,
                "reason": "agent_state_continuity_guard",
                "tool_not_run": tool,
                "error": "No droplet exists after the confirmed reset. Create the requested droplet first.",
                "required_next_tool": "create_droplet",
            }
        return None

    @staticmethod
    def update_agent_continuity_state(
        state: dict[str, Any],
        tool: str,
        arguments: dict[str, Any],
        result: Any,
    ) -> None:
        if not mcp_tool_call_succeeded(result):
            return
        if tool in {"load_system", "restart_system", "close_system"}:
            # MCP owns the single active system. A successful lifecycle change
            # invalidates facts about the previous system, even in this request.
            state.clear()
            if bool(arguments.get("reset_matrix")):
                state["matrix_reset"] = True
                state["known_empty"] = True
                state["droplet_created"] = False
        elif tool == "clear_droplet_state":
            state["droplets_cleared"] = True
            state["known_empty"] = True
            state["droplet_created"] = False
        elif tool == "create_droplet" or (tool == "add_droplets" and arguments.get("droplets")):
            state["droplet_created"] = True
            state["known_empty"] = False

    async def ensure_required_guide_context(
        self,
        guide_context_state: dict[str, Any],
        tool: str,
        arguments: dict[str, Any],
        *,
        trigger_round: int | None,
    ) -> dict[str, Any] | None:
        """Load deterministic per-tool guide requirements before an MCP call."""
        required = self.required_guide_context_paths(tool, arguments)
        loaded = set(guide_context_state.get("paths") or [])
        missing = [path for path in required if path not in loaded]
        if not missing:
            return None

        previous = list(guide_context_state.get("paths") or [])
        # Add the immediate tool contract without silently replacing the
        # agent's ranked selection for subsequent work. Only the normal
        # priority budget may omit the remaining, lower-priority guides.
        requested = list(dict.fromkeys([*required, *previous]))
        reason = f"Required guide context for {tool}."
        try:
            raw_result = await self.call_agent_mcp_tool(
                GUIDE_CONTEXT_TOOL,
                {"paths": requested, "reason": reason},
            )
            result = compact_tool_payload(mark_failed_mcp_payload(raw_result))
        except Exception as exc:
            result = {"ok": False, "error": str(exc), "isError": True}

        if not isinstance(result, dict) or not result.get("ok"):
            error = result.get("error") if isinstance(result, dict) else "Invalid MCP guide-selection result."
            await self.record(
                "guide_context_selection_failed",
                level="warning",
                internal=True,
                source="tool_requirement",
                trigger_tool=tool,
                trigger_round=trigger_round,
                required_paths=required,
                missing_paths=missing,
                selector_error=error,
                fallback_paths=previous,
            )
            return {
                "ok": False,
                "isError": True,
                "error": f"Unable to load required guide context for {tool}: {error}",
                "tool": tool,
                "required_guide_paths": required,
                "loaded_guide_paths": previous,
                "missing_guide_paths": missing,
            }

        selected = result.get("selected_paths")
        if not isinstance(selected, list) or not all(isinstance(path, str) for path in selected):
            return {
                "ok": False,
                "isError": True,
                "error": f"MCP returned no usable guide selection for required tool {tool}.",
                "tool": tool,
                "required_guide_paths": required,
                "loaded_guide_paths": previous,
                "missing_guide_paths": missing,
            }

        if getattr(getattr(self.config, "ai", None), "context_engine", "legacy") == "heap":
            guide_metadata = {"files": [{"path": path} for path in selected
                                         if (resolved := self.resolve_context_file_path(path)) and resolved.is_file()]}
        else:
            _, guide_metadata = self.load_turn_guide_expansions(selected)
        effective_paths = self.effective_guide_paths_or_previous(guide_metadata, previous)
        missing_effective = [path for path in required if path not in effective_paths]
        if missing_effective:
            return {
                "ok": False,
                "isError": True,
                "error": f"Required guides for {tool} were not included in the next-turn context.",
                "tool": tool,
                "required_guide_paths": required,
                "loaded_guide_paths": effective_paths,
                "missing_guide_paths": missing_effective,
                "omitted_guide_paths": [
                    str(item.get("path") or "")
                    for item in guide_metadata.get("files") or []
                    if isinstance(item, dict) and item.get("omitted")
                ],
            }

        guide_context_state["paths"] = effective_paths
        guide_context_state["reason"] = str(result.get("reason") or reason)
        guide_context_state["revision"] = int(result.get("revision") or guide_context_state.get("revision", 0) + 1)
        event_type = "guide_context_selected" if not previous else "guide_context_changed"
        await self.record(
            event_type,
            internal=True,
            source="tool_requirement",
            trigger_tool=tool,
            trigger_round=trigger_round,
            required_paths=required,
            missing_paths=missing,
            selected_paths=selected,
            effective_paths=effective_paths,
            omitted_guide_paths=[
                str(item.get("path") or "")
                for item in guide_metadata.get("files") or []
                if isinstance(item, dict) and item.get("omitted")
            ],
            previous_paths=previous,
            reason=guide_context_state["reason"],
            revision=guide_context_state["revision"],
            **guide_metadata,
        )
        return None

    @staticmethod
    def effective_guide_paths(guide_metadata: dict[str, Any]) -> list[str]:
        """Return only guide shards that were actually included in the model context."""
        paths: list[str] = []
        for item in guide_metadata.get("files") or []:
            if not isinstance(item, dict) or item.get("omitted"):
                continue
            path = str(item.get("path") or "").strip()
            if path and path not in paths:
                paths.append(path)
        return paths

    @classmethod
    def effective_guide_paths_or_previous(
        cls,
        guide_metadata: dict[str, Any],
        previous_paths: list[str],
    ) -> list[str]:
        """Keep usable prior guides when a replacement fits no guide at all.

        Expansion is an ordered prefix: once the character budget is full,
        lower-priority paths are omitted individually. A transient budget or
        file-resolution failure must not erase the guides already loaded for
        the current operational phase.
        """
        effective = cls.effective_guide_paths(guide_metadata)
        if effective or not previous_paths:
            return effective
        files = [item for item in guide_metadata.get("files") or [] if isinstance(item, dict)]
        if not files or not all(item.get("omitted") for item in files):
            return effective
        return list(dict.fromkeys(
            str(path).strip() for path in previous_paths if str(path).strip()
        ))

    async def complete_goal_from_agent(self, arguments: dict[str, Any]) -> dict[str, Any]:
        goal = self.goal_status()
        if goal.get("status") != "active" or not goal.get("objective"):
            return {"ok": False, "error": "No active goal to complete.", "isError": True}
        summary = str(arguments.get("summary") or "").strip()
        evidence = str(arguments.get("evidence") or "").strip()
        if not summary:
            return {"ok": False, "error": "summary is required.", "isError": True}
        recorder = getattr(self, "recorder", None)
        metadata = recorder.read_metadata() if recorder is not None else {}
        requirements = metadata.get("completion_requirements") or {}
        if isinstance(requirements, dict) and requirements.get("execution_in_current_run"):
            state = build_authoritative_current_state(recorder.events_for_run(recorder.run_id))
            if not state["RUN_CONTEXT"]["completed_execution_in_current_run"]:
                return {
                    "ok": False, "isError": True,
                    "error": "This run requires fresh execution. Inherited completed frames and status reads do not count; execute this run's plan and await its result before completing the goal.",
                }
        await self.record(
            "goal_completed",
            objective=goal.get("objective"),
            summary=summary,
            evidence=evidence,
            via="agent",
        )
        self.now = "Goal complete"
        await self.broadcast_json({"type": "status", "status": await asyncio.to_thread(self.status)})
        return {
            "ok": True,
            "status": "complete",
            "summary": summary,
            "evidence": evidence,
            "message": "Goal marked complete and cleared from active context.",
        }

    async def create_dashboard_run(self, name: str, *, metadata: dict[str, Any] | None = None) -> None:
        self.require_idle_run_switch()
        self._switch_run(RunRecorder(Path(self.config.runs_dir), name=name[:150], metadata=metadata))
        self.context_capture_enabled = True
        self.now = "New run"
        await self.record("cockpit_run_created")
        await self.stop_timeline_for_new_run()
        await self.broadcast_run_loaded()

    async def stop_timeline_for_new_run(self) -> None:
        if not self.mcp.running:
            await self.record(
                "timeline_default_off",
                reason="mcp_not_running",
                system_loaded=False,
                source="dashboard_run_start",
            )
            return

        status = compact_tool_payload(await self.safe_tool("timeline_status", {}))
        if isinstance(status, dict) and status.get("system_loaded") is False:
            await self.record(
                "timeline_default_off",
                reason=status.get("reason") or "no_system_loaded",
                system_loaded=False,
                source="dashboard_run_start",
                status=status,
            )
            return

        result = compact_tool_payload(
            await self.safe_tool(
                "pause_timeline",
                {"reason": "New dashboard run started; waiting for active work."},
            )
        )
        await self.record(
            "timeline_default_off",
            reason="new_run_started",
            system_loaded=True,
            source="dashboard_run_start",
            status=status if isinstance(status, dict) else None,
            result=result if isinstance(result, dict) else None,
            ok=not (isinstance(result, dict) and result.get("ok") is False),
        )

    async def start_agent_task(
        self,
        websocket: Any,
        prompt: str,
        event_type: str,
        run_id: str | None = None,
    ) -> None:
        if not prompt:
            return
        if self._agent_task is not None and not self._agent_task.done():
            await self.safe_send(
                websocket,
                {"type": "agent_result", "text": "Agent is already running. Stop or steer first."},
            )
            return
        agent_run_id = str(run_id or self.recorder.run_id)
        self._agent_run_id = agent_run_id
        self._agent_task = asyncio.create_task(
            self.run_agent_prompt(websocket, prompt, event_type, run_id=agent_run_id)
        )
        await self.safe_send(websocket, {"type": "status", "status": await asyncio.to_thread(self.status)})

    async def queue_agent_prompt(
        self,
        websocket: Any,
        prompt: str,
        requested_run_id: str = "",
        event_type: str = "agent_prompt",
    ) -> None:
        if not prompt:
            return
        run_id = requested_run_id or self.recorder.run_id
        if self._agent_task is None or self._agent_task.done():
            await self.start_agent_task(websocket, prompt, event_type=event_type, run_id=run_id)
            return

        self._agent_queue.append(
            {
                "websocket": websocket,
                "prompt": prompt,
                "event_type": event_type,
                "run_id": run_id,
            }
        )
        await self.record_for_run(
            run_id,
            "agent_queued",
            prompt=prompt,
            queued_run_id=run_id,
            queue_length=len(self._agent_queue),
        )
        await self.broadcast_json({"type": "status", "status": await asyncio.to_thread(self.status)})

    async def start_next_queued_agent_prompt(self) -> bool:
        while self._agent_queue:
            queued = self._agent_queue.pop(0)
            prompt = str(queued.get("prompt") or "").strip()
            if not prompt:
                continue
            run_id = str(queued.get("run_id") or "").strip()
            target_run_id = run_id or self.recorder.run_id
            await self.record_for_run(
                target_run_id,
                "agent_dequeued",
                prompt=prompt,
                queued_run_id=target_run_id,
                queue_length=len(self._agent_queue),
            )
            self._agent_run_id = target_run_id
            self._agent_task = asyncio.create_task(
                self.run_agent_prompt(
                    queued.get("websocket"),
                    prompt,
                    str(queued.get("event_type") or "agent_prompt"),
                    run_id=target_run_id,
                )
            )
            return True
        return False

    async def cancel_agent(self, message: str) -> None:
        task = self._agent_task
        if task is None or task.done():
            return
        run_id = self._agent_run_id
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        if run_id:
            await self.record_for_run(run_id, "agent_finished", level="warning", message=message)

    async def run_agent_prompt(
        self,
        websocket: Any,
        prompt: str,
        event_type: str,
        run_id: str | None = None,
    ) -> None:
        turn_ai = self.ai
        turn_ai_config = turn_ai.config
        dgx_eager_guides = str(turn_ai_config.provider_name or "").lower() == "dgx"
        current_task = asyncio.current_task()
        target_run_id = str(run_id or self._selected_recorder.run_id)
        agent_recorder = (
            self._selected_recorder
            if target_run_id == self._selected_recorder.run_id
            else self._selected_recorder.open_run(target_run_id, remember_active=False)
        )
        recorder_token = self._run_recorder_context.set(agent_recorder)
        try:
            if event_type == "agent_event_wakeup" and not self.acknowledge_wakeup_delivery(target_run_id, prompt):
                await self.record("dashboard_event_wakeup_skipped", reason="goal_replaced_before_delivery")
                return
            if dgx_eager_guides and turn_ai_config.context_engine != "heap":
                raise RuntimeError("DGX fixed guides require the HEAP context engine. Select HEAP in this profile.")
            await self.record(event_type, prompt=prompt)
            await self.record("agent_started", message="Thinking", ai_profile=turn_ai.status().get("profile"))
            tools: list[dict[str, Any]] = []
            try:
                await self.ensure_mcp_started_for_tool(via="agent", tool="list_tools")
                tools_result = await self.mcp.list_tools()
                await self.record_mcp_connection_event(via="agent", tool="list_tools")
                tools = tools_result.get("tools", []) if isinstance(tools_result, dict) else []
                tools = annotate_tool_catalog(tools)
                tools = filter_agent_tools(tools)
            except Exception as exc:
                # A report-only turn must remain useful when the physical MCP
                # transport is stale.  Do not restart hardware implicitly;
                # expose report tools and make the missing hardware catalog
                # explicit in the event log/context.
                await self.record(
                    "mcp_catalog_unavailable",
                    level="warning",
                    error=exception_diagnostic(exc),
                    message="Hardware MCP catalog unavailable; continuing with non-hardware tools.",
                    via="agent",
                )
            tools.extend(report_tools())
            tools.extend(run_note_tools())
            tools.extend(long_term_memory_tools())
            if self.config.researcher.get("enabled"):
                tools.extend(researcher_tools())
            # These are dashboard orchestration tools, deliberately kept
            # separate from the hardware/MCP catalog.  They let the model
            # request an asynchronous continuation without the harness
            # guessing which events matter for its objective.
            tools = [*tools, *dashboard_event_wakeup_tools()]
            tools.append(protocol_notify_tool())
            tools.append(visualizer_capture_tool())
            tools.extend(chat_image_tools())
            tools = annotate_tool_catalog(tools)
            restored_guide_paths = [] if dgx_eager_guides else self.continuation_guide_paths(event_type)
            guide_context_state: dict[str, Any] = {
                "paths": restored_guide_paths,
                "reason": "Restored from the latest NEXT_GUIDES declaration for this run continuation." if restored_guide_paths else "",
                "revision": 1 if restored_guide_paths else 0,
                "last_request_paths": [],
                "active_round": None,
            }
            if restored_guide_paths:
                await self.record(
                    "guide_context_restored",
                    internal=True,
                    source="agent_event_wakeup",
                    effective_paths=restored_guide_paths,
                    message="Latest NEXT_GUIDES selection restored for the event continuation.",
                )
            guide_declaration_state: dict[str, Any] = {
                "round": None,
                "status": "initial",
                "alert": "",
            }
            agent_continuity_state: dict[str, Any] = {}

            async def dispatch_logged_tool_call(tool: str, arguments: dict[str, Any]) -> Any:
                if tool in {LIST_IMAGES_TOOL, SEND_IMAGE_TOOL}:
                    call_event = await self.record(
                        "dashboard_tool_call", tool=tool, arguments=arguments, via="agent",
                    )
                    try:
                        result = (
                            await self.list_chat_images(agent_recorder)
                            if tool == LIST_IMAGES_TOOL else
                            await self.send_chat_image(agent_recorder, arguments)
                        )
                    except (OSError, ValueError, RuntimeError) as exc:
                        result = {"ok": False, "error": str(exc)}
                    await self.record(
                        "dashboard_tool_result", tool=tool, ok=bool(result.get("ok")),
                        result=result, call_event_id=call_event.get("t"), via="agent",
                    )
                    return result
                if tool == VISUALIZER_CAPTURE_TOOL:
                    call_event = await self.record(
                        "dashboard_tool_call", tool=tool, arguments=arguments, via="agent",
                    )
                    visualizer = str(arguments.get("visualizer") or "matrix").strip().lower()
                    if visualizer not in {"matrix", "streamer"}:
                        result = {"ok": False, "isError": True, "error": "visualizer must be matrix or streamer."}
                    else:
                        frame_source = str(arguments.get("frame_source") or ("processed" if visualizer == "streamer" else "snapshot"))
                        image_format = str(arguments.get("image_format") or ("jpg" if visualizer == "streamer" else "png"))
                        output_path = f"webhook_snapshots/{target_run_id}_{visualizer}_{time.time_ns()}.{image_format}"
                        try:
                            raw_result = await self.call_agent_mcp_tool(
                                "visualizer_frame",
                                {
                                    "visualizer": visualizer,
                                    "frame_source": frame_source,
                                    "image_format": image_format,
                                    "include_base64": False,
                                    "output_path": output_path,
                                },
                            )
                            frame = compact_tool_payload(raw_result)
                            if isinstance(frame, dict) and frame.get("path"):
                                result = {
                                    "ok": frame.get("ok", True) is not False,
                                    "visualizer": visualizer,
                                    "frame_source": frame_source,
                                    "path": frame.get("path"),
                                    "mime_type": frame.get("mime_type"),
                                    "format": frame.get("format") or image_format,
                                }
                            else:
                                result = {"ok": False, "isError": True, "error": "The visualizer did not produce a saved snapshot."}
                        except Exception as exc:
                            result = {"ok": False, "isError": True, "error": exception_diagnostic(exc)}
                    await self.record(
                        "dashboard_tool_result", tool=tool, ok=bool(result.get("ok")),
                        result=result, call_event_id=call_event.get("t"), via="agent",
                    )
                    return result
                if tool == PROTOCOL_NOTIFY_TOOL:
                    call_event = await self.record(
                        "dashboard_tool_call", tool=tool, arguments=arguments, via="agent",
                    )
                    status_value = str(arguments.get("status") or "").strip().lower()
                    allowed_statuses = {"running", "success", "error", "blocked", "paused", "cancelled"}
                    detail = str(arguments.get("detail") or "").strip()
                    snapshot_path = str(arguments.get("snapshot_path") or "").strip() or None
                    if status_value not in allowed_statuses or not detail or len(detail) > 500:
                        result = {"ok": False, "isError": True, "error": "status and a short detail are required."}
                    else:
                        result = await self.send_protocol_notification(
                            agent_recorder, status=status_value,
                            step=arguments.get("step", "?"),
                            total_steps=arguments.get("total_steps", "?"),
                            detail=detail, snapshot_path=snapshot_path,
                        )
                    await self.record(
                        "dashboard_tool_result", tool=tool, ok=bool(result.get("ok")),
                        result=result, call_event_id=call_event.get("t"), via="agent",
                    )
                    return result
                if tool in {"run_note_list", "run_note_read", "run_note_write"}:
                    call_event = await self.record("dashboard_tool_call", tool=tool, arguments=arguments, via="agent")
                    try:
                        result = await asyncio.to_thread(execute_run_note, agent_recorder.run_dir, target_run_id, tool, arguments)
                    except (ValueError, OSError, UnicodeError) as exc:
                        result = {"ok": False, "error": str(exc)}
                    await self.record("dashboard_tool_result", tool=tool, ok=result["ok"], result=result,
                                      call_event_id=call_event.get("t"), via="agent")
                    return result
                if is_memory_tool(tool):
                    call_event = await self.record(
                        "dashboard_tool_call", tool=tool,
                        arguments=redact_event_payload(arguments), via="agent",
                    )
                    try:
                        result = await asyncio.to_thread(
                            execute_long_term_memory,
                            self._memory_store_for(agent_recorder),
                            tool,
                            arguments,
                        )
                    except (ValueError, OSError, UnicodeError) as exc:
                        result = {"ok": False, "error": str(exc)}
                    await self.record("dashboard_tool_result", tool=tool, ok=result.get("ok", False),
                                      result=redact_event_payload(result),
                                      call_event_id=call_event.get("t"), via="agent")
                    return result
                if tool == "researcher_submit":
                    call_event = await self.record("dashboard_tool_call", tool=tool, arguments=arguments, via="agent")
                    try:
                        result = await self.researcher.submit(self, target_run_id, arguments.get("prompt", ""), arguments.get("session_id"))
                    except (ValueError, OSError) as exc:
                        result = {"ok": False, "error": str(exc)}
                    await self.record("dashboard_tool_result", tool=tool, ok=result.get("ok", True), result=result, call_event_id=call_event.get("t"), via="agent")
                    return result
                if tool == GUIDE_CONTEXT_TOOL:
                    call_event = await self.record(
                        "mcp_tool_call",
                        tool=tool,
                        arguments=arguments,
                        via="agent",
                    )
                    try:
                        await self.ensure_mcp_started_for_tool(via="agent", tool=tool)
                        raw_result = await self.call_agent_mcp_tool(tool, arguments)
                        raw_result = mark_failed_mcp_payload(raw_result)
                        result = compact_tool_payload(raw_result)
                        if not isinstance(result, dict):
                            result = {"ok": False, "error": "MCP returned an invalid guide selection payload.", "isError": True}
                        selected = result.get("selected_paths") if result.get("ok") else None
                        if isinstance(selected, list) and all(isinstance(path, str) for path in selected):
                            previous = list(guide_context_state["paths"])
                            _, guide_metadata = self.load_turn_guide_expansions(selected)
                            effective_paths = self.effective_guide_paths_or_previous(guide_metadata, previous)
                            guide_context_state["paths"] = effective_paths
                            guide_context_state["reason"] = str(result.get("reason") or "")
                            guide_context_state["revision"] = int(
                                result.get("revision") or guide_context_state["revision"] + 1
                            )
                            result = dict(result)
                            result["effective_paths"] = effective_paths
                            result["omitted_guide_paths"] = [
                                str(item.get("path") or "")
                                for item in guide_metadata.get("files") or []
                                if isinstance(item, dict) and item.get("omitted")
                            ]
                            await self.record(
                                "guide_context_changed",
                                selected_paths=selected,
                                effective_paths=effective_paths,
                                omitted_guide_paths=result["omitted_guide_paths"],
                                previous_paths=previous,
                                reason=guide_context_state["reason"],
                                revision=guide_context_state["revision"],
                                call_event_id=call_event.get("t"),
                            )
                        context_update = result.get("context_update")
                        if isinstance(context_update, dict) and "files" in context_update:
                            result = dict(result)
                            result["context_update"] = {
                                key: value for key, value in context_update.items() if key != "files"
                            }
                    except Exception as exc:
                        result = {"ok": False, "error": str(exc), "isError": True}
                    await self.record(
                        "mcp_tool_result",
                        tool=tool,
                        ok=bool(result.get("ok")),
                        result=result,
                        call_event_id=call_event.get("t"),
                        via="agent",
                        **tool_context_metrics(result),
                    )
                    return result

                if tool == REPORT_GENERATE_TOOL:
                    call_event = await self.record(
                        "dashboard_tool_call",
                        tool=tool,
                        arguments=arguments,
                        via="agent",
                    )
                    try:
                        requested_run_id = str(arguments.get("run_id") or target_run_id).strip()
                        if requested_run_id != target_run_id:
                            result = {
                                "ok": False,
                                "isError": True,
                                "error": "Reports may only be generated for the current agent run.",
                            }
                        else:
                            result = generate_run_report(self.recorder.run_dir, requested_run_id)
                    except Exception as exc:
                        result = {"ok": False, "isError": True, "error": exception_diagnostic(exc)}
                    await self.record(
                        "dashboard_tool_result",
                        tool=tool,
                        ok=bool(isinstance(result, dict) and result.get("ok")),
                        result=result,
                        call_event_id=call_event.get("t"),
                        via="agent",
                    )
                    return result

                if tool in {
                    DASHBOARD_LIST_EVENTS_TOOL,
                    DASHBOARD_EVENT_WAKE_TOOL,
                    DASHBOARD_CANCEL_EVENT_WAKE_TOOL,
                }:
                    call_event = await self.record(
                        "dashboard_tool_call",
                        tool=tool,
                        arguments=arguments,
                        via="agent",
                    )
                    try:
                        if tool == DASHBOARD_LIST_EVENTS_TOOL:
                            result = self.dashboard_event_catalog(arguments)
                        elif tool == DASHBOARD_EVENT_WAKE_TOOL:
                            result = await self.arm_event_wakeup(arguments, websocket)
                        else:
                            result = await self.cancel_event_wakeup(arguments)
                    except Exception as exc:
                        result = {"ok": False, "error": str(exc), "isError": True}
                    await self.record(
                        "dashboard_tool_result",
                        tool=tool,
                        ok=bool(isinstance(result, dict) and result.get("ok")),
                        result=result,
                        call_event_id=call_event.get("t"),
                        via="agent",
                        **tool_context_metrics(result),
                    )
                    return result

                if tool == GOAL_USER_INPUT_TOOL:
                    call_event = await self.record(
                        "dashboard_tool_call", tool=tool, arguments=arguments, via="agent",
                    )
                    question = str(arguments.get("question") or "").strip()
                    reason = str(arguments.get("reason") or "").strip()
                    options = arguments.get("options", [])
                    protocol_step = arguments.get("protocol_step", False)
                    if not question or len(question) > 1000 or not reason or len(reason) > 500:
                        result = {"ok": False, "isError": True, "error": "Provide a question and reason within the tool limits."}
                    elif not isinstance(options, list) or len(options) > 8 or any(
                        not isinstance(option, str) or not option.strip() or len(option) > 120 for option in options
                    ):
                        result = {"ok": False, "isError": True, "error": "options must contain at most eight short, nonempty strings."}
                    elif not isinstance(protocol_step, bool):
                        result = {"ok": False, "isError": True, "error": "protocol_step must be a boolean."}
                    else:
                        goal_for_handoff = self.goal_status(
                            run_id=target_run_id,
                            recorder=agent_recorder,
                        )
                        autonomous = self.autonomous_goal_mode(
                            str(goal_for_handoff.get("objective") or ""),
                            prompt,
                        )
                        critical = self.safety_critical_handoff(question, reason)
                        protocol_allowed = self.protocol_handoff_allowed(
                            str(goal_for_handoff.get("objective") or ""), question, reason,
                        )
                        if autonomous and not critical and not (protocol_step and protocol_allowed):
                            result = {
                                "ok": False,
                                "isError": True,
                                "handoff": False,
                                "status": "autonomy_continuation_required",
                                "question": question,
                                "reason": reason,
                                "options": [option.strip() for option in options],
                                "error": (
                                    "Autonomous/no-disturb mode is active. This is a recoverable routine blocker, "
                                    "so do not wait for the operator. Inspect the last confirmed state, retry with "
                                    "changed safe parameters or shorter segments, and re-extract a replacement when "
                                    "needed. Use handoff only for an explicitly required protocol action marked "
                                    "protocol_step=true, or for immediate safety-critical physical risk."
                                ),
                                "run_id": target_run_id,
                            }
                            await self.record(
                                "dashboard_handoff_suppressed",
                                level="warning",
                                question=question,
                                reason=reason,
                                safety_critical=False,
                                protocol_step=False,
                                run_id=target_run_id,
                            )
                        else:
                            result = {
                                "ok": True, "handoff": True, "status": "waiting_for_user",
                                "question": question, "reason": reason,
                                "options": [option.strip() for option in options],
                                "protocol_step": protocol_step,
                                "warning": (
                                    "Protocol-required operator action: keep the hardware paused, perform the "
                                    "requested manual step, then reply with confirmation to resume."
                                    if protocol_step else ""
                                ),
                                "run_id": target_run_id,
                            }
                            await self.record("agent_message", text=question, source="dashboard_handoff")
                    await self.record(
                        "dashboard_tool_result", tool=tool, ok=result["ok"], result=result,
                        call_event_id=call_event.get("t"), via="agent",
                        **tool_context_metrics(result),
                    )
                    return result

                if tool == GOAL_COMPLETE_TOOL:
                    call_event = await self.record(
                        "dashboard_tool_call",
                        tool=tool,
                        arguments=arguments,
                        via="agent",
                    )
                    result = await self.complete_goal_from_agent(arguments)
                    await self.record(
                        "dashboard_tool_result",
                        tool=tool,
                        ok=bool(result.get("ok")),
                        result=result,
                        call_event_id=call_event.get("t"),
                        via="agent",
                        **tool_context_metrics(result),
                    )
                    return result

                call_arguments, argument_overrides = self.agent_tool_arguments(tool, arguments, prompt)
                call_fields = {"tool": tool, "arguments": call_arguments, "via": "agent"}
                if argument_overrides:
                    call_fields["argument_overrides"] = argument_overrides
                call_event = await self.record("mcp_tool_call", **call_fields)
                continuity_guard_result = self.agent_continuity_guard_result(
                    agent_continuity_state,
                    tool,
                    call_arguments,
                )
                if continuity_guard_result is not None:
                    await self.record(
                        "mcp_tool_result",
                        tool=tool,
                        ok=False,
                        result=continuity_guard_result,
                        call_event_id=call_event.get("t"),
                        via="agent",
                    )
                    return continuity_guard_result
                stage_motion_invoked = False
                try:
                    tool_started = time.monotonic()
                    mcp_auto_started = await self.ensure_mcp_started_for_tool(
                        via="agent",
                        tool=tool,
                    )
                    if mcp_auto_started and tool in MCP_STATEFUL_EXECUTION_TOOLS:
                        result = self.mcp_runtime_restarted_result(tool, via="agent")
                    else:
                        guide_requirement_result = None if dgx_eager_guides else await self.ensure_required_guide_context(
                            guide_context_state,
                            tool,
                            call_arguments,
                            trigger_round=guide_context_state.get("active_round"),
                        )
                        if guide_requirement_result is not None:
                            result = guide_requirement_result
                        else:
                            health_guard_result = await self.mcp_health_guard_result(
                                tool,
                                via="agent",
                                arguments=call_arguments,
                            )
                            if health_guard_result is not None:
                                result = health_guard_result
                            else:
                                if tool == "move_stage":
                                    await self.broadcast_stage_motion_start(
                                        call_arguments,
                                        source="agent",
                                        call_event_id=call_event.get("t"),
                                    )
                                    stage_motion_invoked = True
                                if tool == "verify_droplets":
                                    result = await self.call_verify_droplets_observed(
                                        call_arguments,
                                        source="agent",
                                        call_event_id=call_event.get("t"),
                                    )
                                else:
                                    result = await self.call_agent_mcp_tool(tool, call_arguments)
                    tool_total_seconds = time.monotonic() - tool_started
                    result = mark_failed_mcp_payload(result)
                    self.update_agent_continuity_state(
                        agent_continuity_state,
                        tool,
                        call_arguments,
                        result,
                    )
                    result = await self.track_mcp_operation(tool, result, call_event_id=call_event.get("t"))
                    if tool == "move_stage" and stage_motion_invoked:
                        await self.broadcast_stage_motion_end(
                            call_arguments,
                            result=result,
                            source="agent",
                            call_event_id=call_event.get("t"),
                        )
                    event_result, model_result, attachment_details = self.prepare_visual_tool_result_for_model(
                        tool,
                        call_arguments,
                        result,
                        detail_ref={
                            "event_type": "mcp_tool_result",
                            "tool": tool,
                            "call_event_id": call_event.get("t"),
                        },
                    )
                    from backend.execution_payloads import execution_result_for_model
                    model_result = execution_result_for_model(
                        tool, model_result,
                        detail_ref={"path": "events.jsonl", "event_type": "mcp_tool_result",
                                    "tool": tool, "call_event_id": call_event.get("t")},
                    )
                    ok = mcp_tool_call_succeeded(result)
                    result_fields = {
                        "tool": tool,
                        "ok": ok,
                        "result": event_result,
                        "call_event_id": call_event.get("t"),
                        "via": "agent",
                        **tool_context_metrics(model_result),
                    }
                    dashboard_timing = self.dashboard_tool_timing(
                        result=result,
                        call_event=call_event,
                        total_seconds=tool_total_seconds,
                    )
                    if dashboard_timing:
                        result_fields["dashboard_timing"] = dashboard_timing
                    if attachment_details:
                        result_fields["model_attachments"] = attachment_details
                        result_fields.update(tool_attachment_metrics(attachment_details))
                    result_event = await self.record(
                        "mcp_tool_result",
                        **result_fields,
                    )
                    self.maybe_start_melting_curve_monitor(
                        tool,
                        result,
                        event_result,
                        call_event_id=call_event.get("t"),
                        via="agent",
                    )
                    return model_result
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if tool == "move_stage" and stage_motion_invoked:
                        await self.broadcast_stage_motion_end(
                            call_arguments,
                            source="agent",
                            call_event_id=call_event.get("t"),
                            error=str(exc),
                        )
                    await self.record(
                        "mcp_tool_result",
                        level="error",
                        tool=tool,
                        ok=False,
                        error=str(exc),
                        call_event_id=call_event.get("t"),
                        via="agent",
                    )
                    return {"error": str(exc), "isError": True}

            async def logged_tool_call(tool: str, arguments: dict[str, Any]) -> Any:
                before = len(agent_recorder.events_for_run(target_run_id))
                result = await dispatch_logged_tool_call(tool, arguments)
                if isinstance(result, dict):
                    for event in reversed(agent_recorder.events_for_run(target_run_id)[before:]):
                        if (event.get("type") in {"mcp_tool_result", "dashboard_tool_result"}
                                and event.get("tool") == tool and event.get("via") == "agent"
                                and event.get("call_event_id") is not None):
                            result = {**result, TOOL_CALL_EVENT_ID_KEY: event["call_event_id"]}
                            break
                return result

            async def logged_reasoning(text: str, round_index: int) -> None:
                if not dgx_eager_guides:
                    await self.apply_agent_guide_declaration(
                        guide_context_state, guide_declaration_state, text,
                        round_index=round_index, source="reasoning",
                    )
                await self.record(
                    "agent_thinking", text=strip_next_guides_metadata(text), round=round_index,
                    **({"guide_mode": "all"} if dgx_eager_guides else
                       {"next_guides": parse_next_guides_text(text).get("paths", [])}),
                )

            async def logged_text(text: str, round_index: int) -> None:
                if not dgx_eager_guides:
                    await self.apply_agent_guide_declaration(
                        guide_context_state, guide_declaration_state, text,
                        round_index=round_index, source="assistant_text",
                    )
                parsed = parse_next_guides_text(text)
                await self.record(
                    "agent_message", text=strip_next_guides_metadata(text), round=round_index,
                    **({"guide_mode": "all"} if dgx_eager_guides else
                       {"next_guides": parsed.get("paths", []), "next_guides_status": parsed.get("status", "missing")}),
                )

            async def logged_model_response(metrics: dict[str, Any]) -> None:
                round_index = int(metrics.get("round") or 0)
                if metrics.get("usage_purpose") == "context_summary":
                    metrics["ai_profile"] = turn_ai.status().get("profile")
                    await self.record("agent_model_response", **metrics)
                    return
                if dgx_eager_guides:
                    metrics.update(guide_paths=metrics.get("fixed_guide_paths", []),
                                   guide_context_source="dgx_fixed_prefix", guide_mode="all")
                    metrics["ai_profile"] = turn_ai.status().get("profile")
                else:
                    guide_context_state["active_round"] = round_index
                    allowed_paths = [
                        str(item.get("path") or "")
                        for item in self.available_guide_shards()
                        if item.get("path")
                    ]
                    missing_declaration = {"status": "missing", "paths": [], "invalid_paths": []}
                    guide_declaration_state.update(
                        {
                            "round": round_index,
                            "status": "missing",
                            "source": "",
                            "alert": self.guide_declaration_alert(missing_declaration, allowed_paths),
                        }
                    )
                    metadata_status = str(metrics.get("next_guides_status") or "missing")
                    metadata_paths = metrics.get("next_guides")
                    if metadata_status == "declared" and isinstance(metadata_paths, list):
                        await self.apply_agent_guide_declaration(
                            guide_context_state,
                            guide_declaration_state,
                            f"{NEXT_GUIDES_MARKER}: {json.dumps(metadata_paths, ensure_ascii=True)}",
                            round_index=round_index,
                            source=str(metrics.get("next_guides_source") or "provider_metadata"),
                        )
                    elif metadata_status == "invalid":
                        guide_declaration_state.update(
                            {
                                "status": "invalid",
                                "source": str(metrics.get("next_guides_source") or "provider_metadata"),
                                "alert": (
                                    f"THE PREVIOUS {NEXT_GUIDES_MARKER} METADATA WAS INVALID. "
                                    "Include one corrected NEXT_GUIDES JSON array line alongside normal task work; "
                                    "do not respond with only metadata or omit a required event wait."
                                ),
                            }
                        )
                    metrics["ai_profile"] = turn_ai.status().get("profile")
                    metrics["guide_paths"] = list(guide_context_state["last_request_paths"])
                    metrics["guide_context_revision"] = guide_context_state["revision"]
                    metrics["guide_context_source"] = "agent_next_guides_declaration"
                await self.record("agent_model_response", **metrics)

            async def logged_provider_retry(details: dict[str, Any]) -> None:
                await self.record("agent_provider_retry", level="warning", **details)

            async def logged_context_compaction(details: dict[str, Any]) -> None:
                await self.record("context_compacted", **details)

            active_run_id = self.recorder.run_id
            all_events = self.recorder.events_for_run(active_run_id)
            use_heap = turn_ai_config.context_engine == "heap"
            if use_heap:
                # Preserve the event source for one-time HEAP migration. Legacy
                # timeline/output/checkpoint compaction never runs on this path.
                from types import SimpleNamespace
                model_context = SimpleNamespace(events=all_events)
            else:
                # Historical memory is created only by the full-request compactor.
                # Legacy checkpoints bootstrap a restored run; they are not refreshed
                # independently ahead of the provider's persisted conversation.
                checkpoint = self.valid_context_checkpoint(all_events)
                model_events, checkpoint_details = self.events_for_model_from_checkpoint(all_events, checkpoint)
                model_context = build_model_context(
                    model_events,
                    run_dir=self.recorder.run_dir,
                    max_chars=turn_ai_config.max_context_chars,
                    target_chars=turn_ai_config.target_context_chars,
                    recent_event_target=min(turn_ai_config.recent_event_target, 80),
                    large_event_chars=turn_ai_config.large_event_chars,
                    protect_latest_tool_result=True,
                    # Only the persisted memory may replace a prefix. Uncovered
                    # events must not be dropped by a second deterministic memory.
                    retain_uncovered_history=True,
                )
                if checkpoint_details is not None:
                    await self.record("context_checkpoint_used", **checkpoint_details)
                if model_context.compacted:
                    await self.record("context_compacted", **model_context.details)

            goal = self.goal_status()
            active_objective = (
                str(goal.get("objective") or "").strip()
                if goal.get("status") == "active" and goal.get("objective")
                else str(prompt or "").strip()
            )
            objective_source = "active_goal" if goal.get("status") == "active" else "current_user_request"
            if use_heap:
                from backend.harness_context import load_harness_context
                pinned_context, pinned_context_metadata = load_harness_context(
                    self.config.ai.pinned_context_files, self.pinned_context_roots(), HARNESS_ROOT)
            else:
                pinned_context, pinned_context_metadata = self.load_pinned_context()
            goal_context = self.goal_pinned_context(goal, prompt)
            if goal_context:
                tools = [*tools, *self.goal_completion_tool(goal), goal_user_input_tool()]
                if not use_heap:
                    pinned_context = f"{goal_context}\n\n{pinned_context}" if pinned_context else goal_context
                await self.record(
                    "goal_context_used",
                    status=goal.get("status"),
                    objective_chars=len(str(goal.get("objective") or "")),
                    message="Active goal was sent outside the compactable event log.",
                )
            await self.record(
                "pinned_context_used",
                message="Pinned operating context was sent outside the compactable event log.",
                **pinned_context_metadata,
            )

            def current_pinned_context() -> str:
                # Re-read the tiny shared memory block so a note written during
                # this turn is visible to the next model round. The larger
                # pinned guide files remain locally cheap and provider-cacheable.
                refreshed_pinned_context, _ = self.load_pinned_context()
                refreshed_base_context = refreshed_pinned_context
                if goal_context:
                    refreshed_base_context = (
                        f"{goal_context}\n\n{refreshed_pinned_context}"
                        if refreshed_pinned_context
                        else goal_context
                    )
                active_guide_context, active_guide_metadata = self.load_turn_guide_expansions(guide_context_state["paths"])
                guide_context_state["paths"] = self.effective_guide_paths_or_previous(
                    active_guide_metadata,
                    guide_context_state["paths"],
                )
                guide_context_state["last_request_paths"] = list(guide_context_state["paths"])
                guide_loading_status = self.guide_loading_status_context(active_guide_metadata)
                guide_declaration_context = self.guide_declaration_context(guide_declaration_state)
                return "\n\n".join(
                    section
                    for section in [
                        refreshed_base_context,
                        active_guide_context,
                        guide_loading_status,
                        guide_declaration_context,
                    ]
                    if section
                )

            def fixed_heap_guides() -> list[dict[str, Any]]:
                from backend.dgx_context import load_fixed_guides
                return load_fixed_guides(self.available_guide_shards(), self.pinned_context_roots())

            def heap_resources() -> dict[str, Any]:
                # Read full selected resources, never the legacy per-turn char
                # projection. Paths come from the host's known shard catalog.
                known = {item["path"] for item in self.available_guide_shards()}
                guides = []
                for selected in ([] if dgx_eager_guides else guide_context_state["paths"]):
                    if selected not in known:
                        continue
                    for _source, root in self.pinned_context_roots():
                        candidate = (root / selected).resolve()
                        if candidate.is_relative_to(root.resolve()) and candidate.is_file():
                            guides.append({"path": selected, "text": candidate.read_text(encoding="utf-8")})
                            break
                guide_context_state["last_request_paths"] = [item["path"] for item in guides]
                return {"revision": guide_context_state["revision"], "guides": guides,
                        "memory": self._memory_store_for(agent_recorder).context_text()[0]}

            async def fresh_current_state() -> dict[str, Any]:
                # All provider/context engines await this callback before each
                # inference. Reads are silent and independent of agent results.
                live_for_state = await self.collect_current_state_snapshot()
                latest_goal = self.goal_status()
                is_active = latest_goal.get("status") == "active" and latest_goal.get("objective")
                state = build_authoritative_current_state(
                    self.recorder.events_for_run(active_run_id), live_for_state,
                    objective=str(latest_goal["objective"]) if is_active else str(prompt or ""),
                    objective_source="active_goal" if is_active else "current_user_request",
                )
                state["PENDING_OBJECTIVE"]["revision"] = latest_goal.get("revision")
                return state

            active_profile = turn_ai.status().get("profile")
            profile_id = str(
                active_profile.get("id") if isinstance(active_profile, dict) else turn_ai_config.active_profile or "responses"
            )
            response_context_path = (
                self.recorder.run_dir
                / "artifacts"
                / "model_context"
                / "responses"
                / f"{safe_filename(profile_id)}.json"
            )
            response = await turn_ai.ask_with_tools(
                prompt,
                model_context.events,
                tools,
                logged_tool_call,
                pinned_context=pinned_context if use_heap else current_pinned_context,
                heap_resources_provider=heap_resources if use_heap else None,
                **({'heap_fixed_guides_provider': fixed_heap_guides} if dgx_eager_guides else {}),
                heap_required_guides_provider=self.required_guide_context_paths if use_heap else None,
                heap_events_provider=lambda: self.recorder.events_for_run(active_run_id),
                heap_run_memory_path=response_context_path.parent / "run-memory.json" if use_heap else None,
                heap_run_id=active_run_id if use_heap else None,
                response_session_key=f"{self.recorder.run_id}:{profile_id}",
                response_session_path=response_context_path,
                response_session_profile_id=profile_id,
                response_context_max_chars=turn_ai_config.max_context_chars,
                current_state_provider=fresh_current_state,
                on_reasoning=logged_reasoning,
                on_text=logged_text,
                on_model_response=logged_model_response,
                on_retry=logged_provider_retry,
                # Unlimited unless the operator explicitly configures
                # COCKPIT_AI_MAX_TOOL_ROUNDS (or ai.max_tool_rounds).
                max_tool_rounds=turn_ai_config.max_tool_rounds,
                max_tool_output_chars=turn_ai_config.max_tool_output_chars,
                on_context_compacted=logged_context_compaction,
                on_context_capture=self.capture_model_context,
            )
            response_context = response.get("response_context")
            if isinstance(response_context, dict) and response_context.get("enabled"):
                context_event_type = "response_context_reset" if response_context.get("reset_reason") else "response_context_updated"
                await self.record(
                    context_event_type,
                    internal=True,
                    level="warning" if response_context.get("reset_reason") else "info",
                    artifact_path=str(response_context_path.relative_to(self.recorder.run_dir)),
                    **response_context,
                )
            raw_text = str(response.get("text", ""))
            text = strip_next_guides_metadata(raw_text)
            parsed_response_guides = parse_next_guides_text(raw_text)
            recent_events = self.recorder.events_for_run(self.recorder.run_id, limit=20)
            already_emitted = any(
                event.get("type") == "agent_message" and str(event.get("text", "")) == text
                for event in recent_events
            )
            event = await self.record(
                "agent_response",
                text=text,
                hidden=already_emitted,
                next_guides=parsed_response_guides.get("paths", []),
                next_guides_status=parsed_response_guides.get("status", "missing"),
            )
            await self.record("agent_finished", message="Done")
            if isinstance(agent_recorder.read_metadata().get("ai_eval"), dict):
                result = self.analyze_ai_eval_run(target_run_id)
                if result is not None:
                    await self.record_for_run(target_run_id, "ai_eval_result", result=result)
            await self.safe_send(

                websocket,
                {"type": "agent_result", "run_id": target_run_id, "event": event, "text": text},
            )
        except asyncio.CancelledError:
            await self.safe_send(
                websocket,
                {"type": "agent_result", "run_id": target_run_id, "text": "Stopped by user."},
            )
            raise
        except Exception as exc:
            if websocket_closed_ok(exc):
                return
            diagnostic = exception_diagnostic(exc)
            message = f"Agent failed before completing the request: {diagnostic}"
            event = await self.record(
                "agent_response",
                level="error",
                error=message,
                error_type=type(exc).__name__,
                error_repr=repr(exc),
            )
            await self.record("agent_finished", level="error", message=message)
            if isinstance(agent_recorder.read_metadata().get("ai_eval"), dict):
                result = self.analyze_ai_eval_run(target_run_id)
                if result is not None:
                    await self.record_for_run(target_run_id, "ai_eval_result", result=result)
            await self.safe_send(
                websocket,
                {"type": "agent_result", "run_id": target_run_id, "event": event, "text": message},
            )
        finally:
            self._run_recorder_context.reset(recorder_token)
            if self._agent_task is current_task:
                self._agent_task = None
                self._agent_run_id = None
                await self.start_next_queued_agent_prompt()
                await self.broadcast_json({"type": "status", "status": await asyncio.to_thread(self.status)})

    def _auxiliary_values(self, run_id: str) -> dict[str, str]:
        run_dir = self._selected_recorder.open_run(run_id, remember_active=False).run_dir
        report_dir = run_dir / "artifacts" / "report"
        report_dir.mkdir(parents=True, exist_ok=True)
        return {
            "run_id": run_id,
            "run_dir": str(run_dir),
            "report_dir": str(report_dir),
            "captures_dir": self.config.captures_dir,
        }

    @staticmethod
    def _format_auxiliary(value: str, values: dict[str, str]) -> str:
        try:
            return value.format(**values)
        except (KeyError, ValueError):
            # Configuration errors are reported at startup/turn time rather
            # than silently passing an unresolved path to a child process.
            return value

    async def auxiliary_agent_tools(self, run_id: str) -> list[dict[str, Any]]:
        """Start configured non-hardware MCPs and expose prefixed tools."""
        tools: list[dict[str, Any]] = []
        self._auxiliary_tool_routes = {}
        if not any(spec.enabled for spec in self.config.mcp.auxiliary_servers):
            return tools
        values = self._auxiliary_values(run_id)
        for spec in self.config.mcp.auxiliary_servers:
            if not spec.enabled:
                continue
            try:
                client = self._auxiliary_mcps.get(spec.id)
                if client is not None and self._auxiliary_run_ids.get(spec.id) != run_id:
                    await client.stop()
                    client = None
                if client is None:
                    args = [self._format_auxiliary(item, values) for item in spec.args]
                    env = {
                        key: self._format_auxiliary(value, values)
                        for key, value in spec.env.items()
                    }
                    cwd = self._format_auxiliary(spec.cwd, values) if spec.cwd else None
                    if cwd and not Path(cwd).is_absolute():
                        cwd = str(HARNESS_ROOT / cwd)
                    client = McpStdioClient(
                        command=spec.command,
                        args=args,
                        env=env,
                        cwd=cwd,
                        errlog_path=str(Path(values["run_dir"]) / f"{spec.id}.stderr.log"),
                    )
                    self._auxiliary_mcps[spec.id] = client
                    self._auxiliary_run_ids[spec.id] = run_id
                if not client.running:
                    await client.start()
                    await self.record(
                        "auxiliary_mcp_started",
                        server_id=spec.id,
                        run_id=run_id,
                        command=" ".join([spec.command, *[self._format_auxiliary(item, values) for item in spec.args]]),
                        via="agent",
                    )
                result = await client.list_tools()
                prefix = spec.tool_prefix or f"{spec.id}_"
                if not prefix.endswith("_"):
                    prefix += "_"
                for item in result.get("tools", []) if isinstance(result, dict) else []:
                    if not isinstance(item, dict) or not str(item.get("name") or "").strip():
                        continue
                    original_name = str(item["name"])
                    if spec.allowed_tools and original_name not in spec.allowed_tools:
                        continue
                    exposed = dict(item)
                    exposed["name"] = f"{prefix}{original_name}"
                    exposed["description"] = (
                        f"Report sandbox MCP ({spec.id}). "
                        + str(item.get("description") or "")
                    ).strip()
                    tools.append(exposed)
                    self._auxiliary_tool_routes[exposed["name"]] = (spec.id, original_name)
            except Exception as exc:
                await self.record(
                    "auxiliary_mcp_error",
                    level="warning",
                    server_id=spec.id,
                    run_id=run_id,
                    error=exception_diagnostic(exc),
                    message="Optional report MCP unavailable; hardware MCP remains isolated.",
                    via="agent",
                )
        return tools

    async def call_auxiliary_mcp_tool(self, exposed_tool: str, arguments: dict[str, Any]) -> Any:
        route = self._auxiliary_tool_routes.get(exposed_tool)
        if route is None:
            return {"ok": False, "isError": True, "error": f"Unknown auxiliary tool: {exposed_tool}"}
        server_id, original_tool = route
        client = self._auxiliary_mcps.get(server_id)
        if client is None or not client.running:
            return {
                "ok": False,
                "isError": True,
                "error": f"Auxiliary MCP {server_id} is not running.",
            }
        try:
            result = await client.call_tool(original_tool, arguments, read_timeout_seconds=120)
            return result
        except Exception as exc:
            return {"ok": False, "isError": True, "error": exception_diagnostic(exc)}

    async def stop_auxiliary_mcps(self) -> None:
        for server_id, client in list(self._auxiliary_mcps.items()):
            try:
                await client.stop()
            finally:
                self._auxiliary_mcps.pop(server_id, None)
                self._auxiliary_run_ids.pop(server_id, None)
        self._auxiliary_tool_routes = {}

    async def call_agent_mcp_tool(self, tool: str, call_arguments: dict[str, Any]) -> Any:
        mcp_auto_started = await self.ensure_mcp_started_for_tool(via="agent", tool=tool)
        if mcp_auto_started and tool in MCP_STATEFUL_EXECUTION_TOOLS:
            return self.mcp_runtime_restarted_result(tool, via="agent")

        if tool == "temperature_hold" and self.should_background_temperature_hold(call_arguments):
            actual_tool = "start_temperature_routine"
            actual_arguments = self.temperature_hold_as_routine_arguments(call_arguments)
            result = await self.mcp.call_tool(
                actual_tool,
                actual_arguments,
                read_timeout_seconds=self.dashboard_user_tool_timeout_seconds(
                    actual_tool,
                    actual_arguments,
                ),
            )
            return self.annotate_routed_tool_result(result, tool, actual_tool)

        if tool == "executor_status":
            wait_arguments = {"wait_seconds": 0.0}
            guard_result = await self.mcp_health_guard_result(
                "execution_wait_status",
                via="agent",
                arguments=wait_arguments,
            )
            if guard_result is not None:
                return self.annotate_execution_routed_tool_result(
                    guard_result,
                    original_tool=tool,
                    actual_tool="execution_wait_status",
                )
            wait_result = await self.mcp.call_tool("execution_wait_status", wait_arguments)
            wait_payload = compact_tool_payload(wait_result)
            if isinstance(wait_payload, dict) and wait_payload.get("running"):
                wait_seconds = parse_optional_float(wait_payload.get("recommended_wait_seconds"))
                if wait_seconds is None or wait_seconds <= 0:
                    wait_seconds = DEFAULT_AGENT_EXECUTION_WAIT_SECONDS
                result = await self.call_agent_execution_wait_status({"wait_seconds": wait_seconds})
                return self.annotate_execution_routed_tool_result(
                    result,
                    original_tool=tool,
                    actual_tool="execution_wait_status",
                )
            return await self.mcp.call_tool(tool, call_arguments)

        if tool == "planning_job_status":
            return await self.call_agent_planning_job_status(call_arguments)

        if tool in {"load_system", "restart_system"}:
            result, _timing = await self._call_mcp_timed_with_initialization_progress(
                tool, call_arguments,
                timeout_seconds=self.dashboard_user_tool_timeout_seconds(tool, call_arguments),
            )
            return result

        if tool != "execution_wait_status":
            return await self.mcp.call_tool(tool, call_arguments)

        return await self.call_agent_execution_wait_status(call_arguments)

    async def call_agent_planning_job_status(self, call_arguments: dict[str, Any]) -> Any:
        initial_result = await self.mcp.call_tool("planning_job_status", call_arguments)
        initial_payload = compact_tool_payload(initial_result)
        if not isinstance(initial_payload, dict) or not initial_payload.get("running"):
            return initial_result

        wait_seconds = parse_optional_float(initial_payload.get("recommended_wait_seconds"))
        if wait_seconds is None:
            wait_seconds = DEFAULT_AGENT_PLANNING_WAIT_SECONDS
        effective_wait = min(max(0.0, wait_seconds), DEFAULT_AGENT_PLANNING_WAIT_SECONDS)
        if effective_wait <= 0:
            return initial_result

        started_at = time.monotonic()
        await asyncio.sleep(effective_wait)
        mcp_auto_started = await self.ensure_mcp_started_for_tool(via="agent", tool="planning_job_status")
        if mcp_auto_started:
            return self.mcp_runtime_restarted_result("planning_job_status", via="agent")

        final_result = await self.mcp.call_tool("planning_job_status", call_arguments)
        final_payload = compact_tool_payload(final_result)
        return_reason = "timer_elapsed"
        if isinstance(final_payload, dict) and not final_payload.get("running"):
            return_reason = "planning_completed"
        return self.add_dashboard_wait_metadata(
            final_result,
            requested_wait=wait_seconds,
            effective_wait=effective_wait,
            started_at=started_at,
            return_reason=return_reason,
        )

    async def plan_dashboard_move(self, mode: str) -> Any:
        result = mark_failed_mcp_payload(
            await self.safe_tool(
                "plan_move",
                {
                    "mode": mode,
                    "remove_duplicate_frames": False,
                    "planning_timeout": 120.0,
                    "background": True,
                },
            )
        )
        payload = compact_tool_payload(result)
        if not mcp_tool_call_succeeded(result) or not isinstance(payload, dict):
            return result
        if payload.get("completed") is True and not payload.get("error"):
            return result
        if payload.get("completed") is True:
            return {
                "ok": False,
                "isError": True,
                "error": str(payload["error"]),
                "planning_job": payload,
            }
        if payload.get("running") is False:
            return {
                "ok": False,
                "isError": True,
                "error": str(payload.get("error") or "Background planning stopped before completion."),
                "planning_job": payload,
            }
        if payload.get("running") is not True and payload.get("completed") is not False:
            return result

        deadline = time.monotonic() + DASHBOARD_PLANNING_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            wait_seconds = parse_optional_float(payload.get("recommended_wait_seconds"))
            wait_seconds = DEFAULT_AGENT_PLANNING_WAIT_SECONDS if wait_seconds is None else wait_seconds
            await asyncio.sleep(min(max(0.05, wait_seconds), max(0.05, deadline - time.monotonic())))
            result = mark_failed_mcp_payload(
                await self.safe_tool(
                    "planning_job_status",
                    {},
                    timeout_seconds=30.0,
                )
            )
            payload = compact_tool_payload(result)
            if not mcp_tool_call_succeeded(result):
                return result
            if isinstance(payload, dict) and payload.get("completed") is True:
                if payload.get("error"):
                    return {
                        "ok": False,
                        "isError": True,
                        "error": str(payload["error"]),
                        "planning_job": payload,
                    }
                return result
            if isinstance(payload, dict) and payload.get("running") is False:
                return {
                    "ok": False,
                    "isError": True,
                    "error": str(payload.get("error") or "Background planning stopped before completion."),
                    "planning_job": payload,
                }

        return {
            "ok": False,
            "isError": True,
            "running": True,
            "error": "Timed out waiting for background planning to complete.",
        }

    async def call_agent_execution_wait_status(self, call_arguments: dict[str, Any]) -> Any:
        requested_wait = parse_optional_float(call_arguments.get("wait_seconds"))
        if requested_wait is None or requested_wait <= 0:
            return await self.mcp.call_tool("execution_wait_status", call_arguments)

        effective_wait = min(
            max(0.0, requested_wait),
            DEFAULT_AGENT_EXECUTION_WAIT_SECONDS,
        )
        immediate_arguments = dict(call_arguments)
        immediate_arguments["wait_seconds"] = 0.0
        started_at = time.monotonic()

        initial_result = await self.mcp.call_tool("execution_wait_status", immediate_arguments)
        initial_payload = compact_tool_payload(initial_result)
        if not isinstance(initial_payload, dict) or not initial_payload.get("running"):
            return self.add_dashboard_wait_metadata(
                initial_result,
                requested_wait=requested_wait,
                effective_wait=effective_wait,
                started_at=started_at,
                return_reason="no_running_wait",
            )

        await asyncio.sleep(effective_wait)
        mcp_auto_started = await self.ensure_mcp_started_for_tool(via="agent", tool="execution_wait_status")
        if mcp_auto_started:
            return self.mcp_runtime_restarted_result("execution_wait_status", via="agent")

        final_result = await self.mcp.call_tool("execution_wait_status", immediate_arguments)
        final_payload = compact_tool_payload(final_result)
        return_reason = "timer_elapsed"
        if isinstance(final_payload, dict) and not final_payload.get("running"):
            return_reason = "wait_completed"
        return self.add_dashboard_wait_metadata(
            final_result,
            requested_wait=requested_wait,
            effective_wait=effective_wait,
            started_at=started_at,
            return_reason=return_reason,
        )

    def annotate_execution_routed_tool_result(self, result: Any, original_tool: str, actual_tool: str) -> Any:
        payload = compact_tool_payload(result)
        if not isinstance(payload, dict):
            return result
        payload = dict(payload)
        payload["dashboard_routed_from_tool"] = original_tool
        payload["dashboard_actual_tool"] = actual_tool
        if actual_tool == "execute_segment_to_breakpoint":
            payload["next"] = (
                "Harness routed this execution command through execute_segment_to_breakpoint with "
                "wait_mode='background'. Use the returned recommended_status_call, not executor_status polling."
            )
        elif actual_tool == "execution_wait_status":
            payload["next"] = (
                "Harness routed executor_status to execution_wait_status because a background wait is active. "
                "Use recommended_status_call or wait_seconds instead of immediate executor_status polling."
            )
        return replace_mcp_text_payload(result, payload)

    def add_dashboard_wait_metadata(
        self,
        result: Any,
        requested_wait: float,
        effective_wait: float,
        started_at: float,
        return_reason: str,
    ) -> Any:
        payload = compact_tool_payload(result)
        if not isinstance(payload, dict):
            return result
        payload = dict(payload)
        status_wait = dict(payload.get("status_wait") or {})
        status_wait.update(
            {
                "requested_seconds": round(max(0.0, requested_wait), 3),
                "effective_seconds": round(max(0.0, effective_wait), 3),
                "elapsed_seconds": round(max(0.0, time.monotonic() - started_at), 3),
                "return_reason": return_reason,
                "frontend_friendly": True,
                "mcp_lock_released_during_wait": True,
            }
        )
        payload["status_wait"] = status_wait
        return replace_mcp_text_payload(result, payload)

    async def apply_matrix_erase_droplet_updates(self, updates: Any) -> list[dict[str, Any]]:
        if not isinstance(updates, list) or not updates:
            return []

        results: list[dict[str, Any]] = []
        for item in updates:
            if not isinstance(item, dict):
                results.append({"ok": False, "error": "droplet update must be an object"})
                continue
            try:
                droplet_id = int(item.get("droplet_id"))
            except Exception:
                results.append({"ok": False, "error": "droplet_id must be an integer"})
                continue

            action = str(item.get("action") or "").strip().lower()
            if action not in {"delete", "reshape"}:
                results.append({"ok": False, "droplet_id": droplet_id, "error": f"unsupported action {action!r}"})
                continue

            if action == "delete":
                delete_result = mark_failed_mcp_payload(
                    await self.safe_tool(
                        "delete_droplet",
                        {
                            "droplet_id": droplet_id,
                            "persist_electrodes": False,
                        },
                    )
                )
                results.append(
                    {
                        "ok": mcp_tool_call_succeeded(delete_result),
                        "droplet_id": droplet_id,
                        "action": "delete",
                        "delete_result": compact_tool_payload(delete_result),
                    }
                )
                continue

            try:
                origin = self.normalize_matrix_pair(item.get("origin"), "origin")
                target = self.normalize_matrix_pair(item.get("target") or origin, "target")
                shape = self.normalize_matrix_shape(item.get("shape"))
                priority = int(item.get("priority", 0) or 0)
                vital_space = int(item.get("vital_space", 1) or 1)
            except Exception as exc:
                results.append(
                    {
                        "ok": False,
                        "droplet_id": droplet_id,
                        "action": "reshape",
                        "error": str(exc),
                    }
                )
                continue

            if not shape:
                delete_result = mark_failed_mcp_payload(
                    await self.safe_tool(
                        "delete_droplet",
                        {
                            "droplet_id": droplet_id,
                            "persist_electrodes": False,
                        },
                    )
                )
                results.append(
                    {
                        "ok": mcp_tool_call_succeeded(delete_result),
                        "droplet_id": droplet_id,
                        "action": "delete_empty_shape",
                        "delete_result": compact_tool_payload(delete_result),
                    }
                )
                continue

            delete_result = mark_failed_mcp_payload(
                await self.safe_tool(
                    "delete_droplet",
                    {
                        "droplet_id": droplet_id,
                        "persist_electrodes": False,
                    },
                )
            )
            delete_ok = mcp_tool_call_succeeded(delete_result)
            entry: dict[str, Any] = {
                "ok": delete_ok,
                "droplet_id": droplet_id,
                "action": "reshape",
                "origin": origin,
                "target": target,
                "shape_size": len(shape),
                "delete_result": compact_tool_payload(delete_result),
            }
            if delete_ok:
                create_result = mark_failed_mcp_payload(
                    await self.safe_tool(
                        "create_droplet",
                        {
                            "droplet_id": droplet_id,
                            "origin": origin,
                            "target": target,
                            "shape": shape,
                            "priority": priority,
                            "vital_space": vital_space,
                        },
                    )
                )
                entry["create_result"] = compact_tool_payload(create_result)
                entry["ok"] = mcp_tool_call_succeeded(create_result)
            results.append(entry)

        await self.record(
            "matrix_erase_droplets_updated",
            updates=[
                {
                    "droplet_id": result.get("droplet_id"),
                    "action": result.get("action"),
                    "ok": result.get("ok"),
                    "shape_size": result.get("shape_size"),
                    "error": result.get("error"),
                }
                for result in results
            ],
        )
        return results

    @staticmethod
    def normalize_matrix_pair(value: Any, label: str) -> list[int]:
        if not isinstance(value, list) or len(value) < 2:
            raise ValueError(f"{label} must be [row, col].")
        return [int(value[0]), int(value[1])]

    @staticmethod
    def normalize_matrix_shape(value: Any) -> list[list[int]]:
        if not isinstance(value, list):
            raise ValueError("shape must be a list of [row_offset, col_offset] cells.")
        shape: list[list[int]] = []
        seen: set[tuple[int, int]] = set()
        for cell in value:
            if not isinstance(cell, list) or len(cell) < 2:
                raise ValueError("shape cells must be [row_offset, col_offset].")
            row = int(cell[0])
            col = int(cell[1])
            key = (row, col)
            if key in seen:
                continue
            seen.add(key)
            shape.append([row, col])
        return shape

    def agent_tool_arguments(
        self,
        tool: str,
        arguments: dict[str, Any],
        prompt: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        call_arguments = dict(arguments or {})
        overrides: dict[str, Any] = {}
        if tool == "visualizer_frame":
            requested_base64 = call_arguments.get("include_base64")
            call_arguments["include_base64"] = False
            if requested_base64 is not False:
                overrides["include_base64"] = {
                    "from": requested_base64,
                    "to": False,
                    "reason": "The dashboard reads the managed capture path instead of carrying image bytes through MCP JSON.",
                }
            visualizer = str(call_arguments.get("visualizer") or "matrix").strip().lower()
            image_format = str(call_arguments.get("image_format") or "png").strip().lower().lstrip(".")
            if visualizer == "streamer" and image_format not in {"jpg", "jpeg"}:
                overrides["image_format"] = {
                    "from": image_format,
                    "to": "jpg",
                    "reason": "Microscope frames compress far more efficiently as JPEG for model vision.",
                }
                image_format = "jpg"
            call_arguments["image_format"] = image_format
            for dimension in ("max_width", "max_height"):
                requested = parse_optional_float(call_arguments.get(dimension))
                if requested is None or requested > AGENT_VISUALIZER_MAX_DIMENSION:
                    call_arguments[dimension] = AGENT_VISUALIZER_MAX_DIMENSION
                    overrides[dimension] = {
                        "from": requested,
                        "to": AGENT_VISUALIZER_MAX_DIMENSION,
                        "reason": "Bound model-vision transfer size while retaining inspection detail.",
                    }
            if image_format in {"jpg", "jpeg"}:
                requested_quality = parse_optional_float(call_arguments.get("image_quality"))
                if requested_quality is None or requested_quality > AGENT_VISUALIZER_JPEG_QUALITY:
                    call_arguments["image_quality"] = AGENT_VISUALIZER_JPEG_QUALITY
                    overrides["image_quality"] = {
                        "from": requested_quality,
                        "to": AGENT_VISUALIZER_JPEG_QUALITY,
                        "reason": "Use a visually faithful but compact model attachment.",
                    }
            output_path = str(call_arguments.get("output_path") or "").strip()
            suffix = ".jpg" if image_format in {"jpg", "jpeg"} else f".{image_format}"
            if output_path:
                normalized_path = str(Path(output_path).with_suffix(suffix)).replace("\\", "/")
                if normalized_path != output_path:
                    overrides["output_path"] = {
                        "from": output_path,
                        "to": normalized_path,
                        "reason": "Keep the saved filename extension consistent with the encoded image.",
                    }
                output_path = normalized_path
            else:
                output_path = f"dashboard_model_frames/{uuid.uuid4().hex}{suffix}"
                overrides["output_path"] = {
                    "to": output_path,
                    "reason": "Provide a managed file path so MCP does not return inline base64.",
                }
            call_arguments["output_path"] = output_path
        if tool == "plan_move":
            if call_arguments.get("background") is not True:
                call_arguments["background"] = True
                overrides["background"] = True
            if call_arguments.get("planning_timeout") is None:
                call_arguments["planning_timeout"] = 120.0
                overrides["planning_timeout"] = 120.0
        if tool == "capture_droplet_images" and call_arguments.get("capture_source") != "pause_streamer":
            requested_source = call_arguments.get("capture_source")
            call_arguments["capture_source"] = "pause_streamer"
            overrides["capture_source"] = {
                "from": requested_source,
                "to": "pause_streamer",
                "reason": "Persisted microscope images acquire directly to avoid live-stream camera-handle contention.",
            }
        if tool == "execution_status_summary":
            for key, reason in {
                "include_visualizers": "Use visualizer_status only when visualizer metadata is specifically needed.",
                "include_planning_job": "Use planning_job_status only while a planning job is actively running.",
                "include_execution_wait": "Use execution_wait_status only while a background execution wait is actively running.",
            }.items():
                if call_arguments.get(key) is not False:
                    requested = call_arguments.get(key)
                    call_arguments[key] = False
                    overrides[key] = {
                        "from": requested,
                        "to": False,
                        "reason": reason,
                    }
        if tool == "execute_segment_to_breakpoint":
            requested_wait_mode = call_arguments.get("wait_mode")
            if requested_wait_mode != "background":
                call_arguments["wait_mode"] = "background"
                overrides["wait_mode"] = {
                    "from": requested_wait_mode,
                    "to": "background",
                    "reason": (
                        "Harness execution should not hold the MCP call lock while "
                        "frames are playing; wait with execution_wait_status instead."
                    ),
                }
        if tool == "execution_wait_status" and call_arguments.get("wait_seconds") is None:
            call_arguments["wait_seconds"] = DEFAULT_AGENT_EXECUTION_WAIT_SECONDS
            overrides["wait_seconds"] = {
                "to": DEFAULT_AGENT_EXECUTION_WAIT_SECONDS,
                "reason": (
                    "Execution waits should use a timer instead of repeated immediate "
                    "status polling."
                ),
            }
        if tool in FRAME_DELAY_AGENT_TOOLS and "frame_delay" in call_arguments:
            requested_delay = call_arguments.get("frame_delay")
            parsed_delay = parse_optional_float(requested_delay)
            custom_delay_allowed = self.agent_prompt_allows_custom_frame_delay(prompt)
            if parsed_delay is None or (
                abs(parsed_delay - DEFAULT_AGENT_FRAME_DELAY_SECONDS) > 1e-9
                and not custom_delay_allowed
            ):
                call_arguments["frame_delay"] = DEFAULT_AGENT_FRAME_DELAY_SECONDS
                overrides["frame_delay"] = {
                    "from": requested_delay,
                    "to": DEFAULT_AGENT_FRAME_DELAY_SECONDS,
                    "reason": "Default frame delay is 1.0s unless the user explicitly requests another value.",
                }
        return call_arguments, overrides

    def agent_prompt_allows_custom_frame_delay(self, prompt: str) -> bool:
        goal = self.goal_status()
        text = "\n".join(
            [
                str(prompt or ""),
                str(goal.get("objective") or ""),
            ]
        ).lower()
        patterns = [
            r"\b(?:use|set|run|execute|move|play)\b[^.\n\r]{0,80}\bframe[_\s-]*delay\b[^.\n\r]{0,40}\b\d+(?:\.\d+)?\b",
            r"\bframe[_\s-]*delay\b[^.\n\r]{0,40}\b(?:to|at|of|=)\s*\d+(?:\.\d+)?\b",
            r"\b(?:use|set|run|execute|move|play)\b[^.\n\r]{0,80}\b\d+(?:\.\d+)?\s*(?:s|sec|secs|second|seconds)\s*(?:/|per)\s*frame\b",
            r"\b(?:use|set|run|execute|move|play)\b[^.\n\r]{0,80}\b\d+(?:\.\d+)?\s*(?:fps|hz)\b",
        ]
        return any(re.search(pattern, text) for pattern in patterns)

    def reveal_run_artifact(
        self,
        run_id: str,
        path_value: str,
        absolute_path_value: str = "",
    ) -> dict[str, Any]:
        try:
            path = resolve_run_artifact_path(
                self.recorder.locate_run_dir(run_id or self.recorder.run_id).parent,
                run_id or self.recorder.run_id,
                path_value,
                absolute_path_value,
                captures_dir=getattr(self.config, "captures_dir", None),
            )
            reveal_path_in_file_manager(path)
            return {"ok": True, "path": str(path)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def prepare_visual_tool_result_for_model(
        self,
        tool: str,
        arguments: dict[str, Any],
        result: Any,
        attach_for_model: bool = True,
        detail_ref: dict[str, Any] | None = None,
    ) -> tuple[Any, Any, list[dict[str, Any]]]:
        payload = canonical_tool_payload(result)
        native_images = [block for block in mcp_content_blocks(result) if block.get("type") == "image"]
        frames = []
        for index, block in enumerate(native_images):
            mime = block.get("mimeType") or "image/png"
            frames.append({
                "base64": block.get("data"), "mime_type": mime,
                "format": "jpg" if mime == "image/jpeg" else "png",
                "visualizer": arguments.get("visualizer") or tool,
                "frame_source": f"result_{index + 1}",
                "shape": payload.get("shape") if isinstance(payload, dict) else None,
            })
        if not frames and isinstance(payload, dict) and payload.get("ok") is not False:
            if tool == "visualizer_frame" and payload.get("frame_available") is not False:
                if payload.get("base64") or payload.get("path"):
                    frames.append(payload)
            elif tool == "detect_condensates" and payload.get("save_image_path"):
                frames.append({"path": payload["save_image_path"], "visualizer": "condensates",
                               "frame_source": "annotated", "mime_type": "image/png", "format": "png"})
            elif tool == "capture_droplet_images" and arguments.get("include_images"):
                for droplet in payload.get("captures") or []:
                    for capture in droplet.get("captures") or []:
                        if capture.get("path"):
                            frames.append({**capture, "visualizer": "microscope",
                                           "frame_source": str(capture.get("channel") or "capture"),
                                           "format": Path(capture["path"]).suffix.lstrip("."),
                                           "mime_type": "image/jpeg" if Path(capture["path"]).suffix.lower() in {".jpg", ".jpeg"} else "image/png"})
        if not frames:
            model_payload = (
                project_tool_result(tool, payload, max_chars=1_800, detail_ref=detail_ref)
                if tool in {"execute_segment_to_breakpoint", "start_execute_until_breakpoint"}
                else payload
            )
            return payload, model_payload, []

        event_result = dict(payload) if isinstance(payload, dict) else {"value": payload}
        event_result.pop("base64", None)
        artifacts = []
        attachments = []
        attachment_details = []
        for frame in frames:
            try:
                artifact, image_bytes = self.write_visualizer_artifact(frame, arguments)
            except (ValueError, OSError) as exc:
                event_result.setdefault("image_delivery_errors", []).append({"error": str(exc)})
                continue
            artifacts.append(artifact)
            if attach_for_model:
                attachments.append({
                    "type": "input_image", "label": visualizer_attachment_label(frame, artifact),
                    "mime_type": artifact["mime_type"],
                    "base64": base64.b64encode(image_bytes).decode("ascii"), "artifact": artifact,
                })
                attachment_details.append({
                    "type": "input_image", "delivery": "one_shot_data_url", "artifact": artifact,
                    "mime_type": artifact["mime_type"], "bytes": len(image_bytes),
                })
        event_result["image_artifacts"] = artifacts
        if len(artifacts) == 1:
            event_result["artifact"] = artifacts[0]
        event_result["available_as_artifact"] = bool(artifacts)
        if attachments:
            event_result["sent_to_model_as_image"] = True
        model_result = (
            project_tool_result(tool, event_result, max_chars=1_800, detail_ref=detail_ref)
            if tool in {"execute_segment_to_breakpoint", "start_execute_until_breakpoint"}
            else dict(event_result)
        )
        if not isinstance(model_result, dict):
            model_result = dict(event_result)
        if attachments:
            model_result[MODEL_ATTACHMENTS_KEY] = attachments
        return event_result, model_result, attachment_details

    def write_visualizer_artifact(self, frame: dict[str, Any], arguments: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        inline_base64 = frame.get("base64")
        if isinstance(inline_base64, str) and inline_base64:
            try:
                image_bytes = base64.b64decode(inline_base64, validate=True)
            except Exception as exc:
                raise ValueError("visualizer_frame returned invalid base64") from exc
        else:
            source_path = Path(str(frame.get("path") or "")).expanduser()
            if not source_path.is_absolute():
                raise ValueError("visualizer_frame returned neither inline image bytes nor an absolute managed capture path")
            source_path = source_path.resolve()
            allowed_roots = allowed_artifact_roots(
                self.recorder.runs_dir.resolve(),
                self.recorder.run_dir.resolve(),
                getattr(self.config, "captures_dir", None),
            )
            if not any(path_is_relative_to(source_path, root) for root in allowed_roots):
                raise ValueError("visualizer_frame capture path is outside configured artifact roots")
            if not source_path.is_file():
                raise ValueError("visualizer_frame capture path does not exist")
            image_bytes = source_path.read_bytes()
        digest = hashlib.sha256(image_bytes).hexdigest()
        visualizer = safe_filename(str(frame.get("visualizer") or arguments.get("visualizer") or "visualizer"))
        source = safe_filename(str(frame.get("frame_source") or arguments.get("frame_source") or "snapshot"))
        ext = safe_filename(str(frame.get("format") or arguments.get("image_format") or "png").lstrip("."))
        if ext not in {"png", "jpg", "jpeg"}:
            ext = "png"
        artifacts_dir = self.recorder.run_dir / "artifacts" / "visualizers"
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        path = artifacts_dir / f"{stamp}_{visualizer}_{source}_{digest[:10]}.{ext}"
        path.write_bytes(image_bytes)
        try:
            relative_path = path.relative_to(self.recorder.run_dir)
        except ValueError:
            relative_path = path
        artifact = {
            "path": str(relative_path).replace("\\", "/"),
            "absolute_path": str(path),
            "sha256": digest,
            "bytes": len(image_bytes),
            "visualizer": frame.get("visualizer") or arguments.get("visualizer"),
            "frame_source": frame.get("frame_source") or arguments.get("frame_source"),
            "shape": frame.get("shape"),
            "mime_type": frame.get("mime_type") or "image/png",
        }
        return artifact, image_bytes

    async def broadcast_json(self, payload: dict[str, Any]) -> None:
        if payload.get("type") == "status":
            await asyncio.gather(*(self.send_dashboard_status(client) for client in list(self.clients)))
            return
        await self.broadcast_to_clients(self.clients, payload, timeout_seconds=5.0)

    async def broadcast_live_json(self, payload: dict[str, Any], timeout_seconds: float = 1.0) -> None:
        await self.broadcast_to_clients(self.live_clients, payload, timeout_seconds=timeout_seconds)

    async def broadcast_stage_json(self, payload: dict[str, Any], timeout_seconds: float = 0.015) -> None:
        await self.broadcast_to_clients(self.stage_clients, payload, timeout_seconds=timeout_seconds)

    async def broadcast_realtime_json(self, payload: dict[str, Any]) -> None:
        await asyncio.gather(
            self.broadcast_json(payload),
            self.broadcast_live_json(payload),
        )

    async def broadcast_to_clients(
        self,
        clients: set[Any],
        payload: dict[str, Any],
        timeout_seconds: float = 5.0,
    ) -> None:
        snapshot = list(clients)
        if not snapshot:
            return
        if payload.get("type") in {"live", "live_scene", "live_frame"}:
            chunks: list[str] = []
            next_yield = time.perf_counter() + 0.004
            for index, chunk in enumerate(json.JSONEncoder(ensure_ascii=True).iterencode(payload)):
                chunks.append(chunk)
                if index % 64 == 0 and time.perf_counter() >= next_yield:
                    await asyncio.sleep(0)
                    next_yield = time.perf_counter() + 0.004
            message = "".join(chunks)
        else:
            message = json.dumps(payload, ensure_ascii=True)

        async def send_one(client: Any) -> Any | None:
            try:
                await self.send_text(client, message, timeout_seconds=timeout_seconds)
                return None
            except Exception:
                return client

        stale = [item for item in await asyncio.gather(*(send_one(client) for client in snapshot)) if item is not None]
        for client in stale:
            clients.discard(client)
            self._client_send_locks.pop(client, None)

    async def safe_send(
        self,
        websocket: Any,
        payload: dict[str, Any],
        timeout_seconds: float | None = None,
    ) -> None:
        # Event wakeups may outlive the browser connection that armed them.
        # The agent still runs and its append-only events remain observable to
        # a later dashboard connection, so there is simply no socket to notify.
        if websocket is None:
            return
        try:
            if payload.get("type") == "status":
                viewed = getattr(self, "_dashboard_view_recorders", {}).get(websocket)
                if viewed is not None and payload.get("status", {}).get("run_id") != viewed.run_id:
                    payload = {**payload, "status": await asyncio.to_thread(self.status, viewed)}
            await self.send_text(
                websocket,
                json.dumps(payload, ensure_ascii=True),
                timeout_seconds=timeout_seconds,
            )
        except Exception as exc:
            if not websocket_closed_ok(exc):
                raise

    async def send_text(self, websocket: Any, message: str, timeout_seconds: float | None = None) -> None:
        if not hasattr(self, "_client_send_locks"):
            self._client_send_locks = {}
        lock = self._client_send_locks.get(websocket)
        if lock is None:
            lock = asyncio.Lock()
            self._client_send_locks[websocket] = lock
        async def send_locked() -> None:
            async with lock:
                await websocket.send(message)

        if timeout_seconds is None:
            await send_locked()
        else:
            await asyncio.wait_for(send_locked(), timeout=max(0.001, float(timeout_seconds)))

    async def broadcast_run_loaded(self) -> None:
        # Only the initiating client changes view. Other browsers keep their
        # conversation and scroll, including browsers viewing the former active run.
        for client in list(self.clients):
            viewed = self._dashboard_view_recorders.get(client, self._selected_recorder)
            if viewed.run_id == self._selected_recorder.run_id:
                task = asyncio.create_task(self.send_initial_dashboard_payload(client))
                self._dashboard_tasks.add(task)
                task.add_done_callback(self._dashboard_tasks.discard)
            else:
                await self.send_dashboard_status(client)
                await self.safe_send(client, {"type": "runs", "runs": self._selected_recorder.list_runs(cached=True)})

    def run_loaded_payload(self, *, recorder=None, recent_only: bool = False) -> dict[str, Any]:
        recorder = recorder or self._selected_recorder
        if recent_only:
            window = recorder.event_window_for_run(
                recorder.run_id, limit=80, omit_types=FRONTEND_OMITTED_EVENT_TYPES,
                fast_tail=True,
            )
            return {
                "type": "run_loaded", "status": self.status(recorder=recorder, include_history=False),
                "events": window["events"], "event_window": window["meta"],
                "history_pending": True,
            }
        temperature_history = recorder.read_temperature_history(
            recorder.run_id,
            max_samples=60000,
        )
        if not temperature_history.get("samples"):
            all_events = recorder.events_for_run(recorder.run_id)
            recorder.ensure_temperature_history_from_events(all_events)
            temperature_history = recorder.read_temperature_history(
                recorder.run_id,
                max_samples=60000,
            )
        window = recorder.event_window_for_run(
            recorder.run_id,
            limit=RUN_EVENT_WINDOW_LIMIT,
            omit_types=FRONTEND_OMITTED_EVENT_TYPES,
            include_initial_prompt=True,
        )
        window["events"] = attach_saved_model_contexts(
            window["events"],
            recorder.run_dir,
        )
        historical_scene = self.historical_scene_for_run(recorder.run_id)
        return {
            "type": "run_loaded",
            "status": self.status(recorder=recorder),
            "events": window["events"],
            "event_window": window["meta"],
            "timeline_photo_events": recorder.timeline_photo_events_for_run(recorder.run_id),
            "temperature_history": temperature_history,
            "historical_scene": historical_scene,
            "runs": recorder.list_runs(cached=True),
        }

    def historical_scene_for_run(self, run_id: str) -> dict[str, Any] | None:
        """Load an optional immutable scene snapshot saved with a historical run.

        Live MCP state is intentionally not reused when a historical run is
        selected.  A run may provide a compact ``artifacts/historical_scene``
        snapshot so the plan/frame view remains inspectable offline.
        """
        run_dir = self.recorder.locate_run_dir(str(run_id)).resolve()
        try:
            self.recorder._assert_safe_run_path(run_dir)
        except ValueError:
            return None
        path = run_dir / "artifacts" / "historical_scene.json"
        if not path.is_file():
            # The live MCP snapshot can remain after a dashboard restart. It is
            # only a preview for the newest run, never evidence of live hardware.
            if getattr(getattr(self, "mcp", None), "running", False):
                return None
            newest = max(
                (item for item in self.recorder.runs_dir.iterdir() if item.is_dir()),
                key=lambda item: str(self.recorder.read_metadata(item).get("created_at") or ""),
                default=None,
            )
            if newest is None or run_id != newest.name:
                return None
            configured = getattr(getattr(self, "config", None), "mcp", None)
            scene_path = (getattr(configured, "env", {}) or {}).get("DROPLOGIC_DASHBOARD_SCENE_PATH")
            if not scene_path:
                return None
            path = Path(scene_path)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict) or not payload.get("available"):
            return None
        if path.name != "historical_scene.json":
            metadata = self.recorder.read_metadata(run_dir)
            try:
                created_at = datetime.fromisoformat(str(metadata["created_at"])).timestamp()
                plan_time = payload.get("plan", {}).get("updated_at")
                executed_at = payload.get("executor", {}).get("last_applied_frame", {}).get("applied_at")
                observed_at = max(
                    (float(value) for value in (plan_time, executed_at) if value is not None),
                    default=0.0,
                )
            except (KeyError, TypeError, ValueError):
                return None
            if observed_at < created_at - 0.5:
                return None
        return payload

    async def run(self) -> None:
        await self.record("cockpit_started", host=self.config.host, port=self.config.port)
        await self.restore_event_observers()
        self.researcher.start(self)
        if self.config.speech.enabled and self.config.speech.preload:
            self._audio_preload_task = asyncio.create_task(self.preload_audio_transcriber_background())
        httpd = None
        try:
            httpd = start_http_server(self.config.host, self.config.port, self.recorder.runs_dir, captures_dir=self.config.captures_dir, researcher=self.researcher, mjpeg_port=int(self.config.mcp.env.get("DROPLOGIC_MJPEG_PORT", os.environ.get("DROPLOGIC_MJPEG_PORT", "8791"))))
            self._http_server = httpd
            httpd.output_settings = {"runs_roots": self._settings_run_roots, "capture_roots": (self.config.captures_dir,)}
            ws_port = self.config.port + 1
            live_ws_port = self.config.port + 2
            async with (
                websockets.serve(
                    self.handle_ws,
                    self.config.host,
                    ws_port,
                    max_size=None,
                ),
                websockets.serve(
                    self.handle_live_ws,
                    self.config.host,
                    live_ws_port,
                    max_size=None,
                ),
            ):
                self._telegram_running = True
                self.telegram.start()
                print(f"DropLogic Harness: http://{self.config.host}:{self.config.port}")
                print(f"DropLogic Harness WS: ws://{self.config.host}:{ws_port}")
                print(f"DropLogic Harness Live WS: ws://{self.config.host}:{live_ws_port}")
                await asyncio.Future()
        finally:
            self._telegram_running = False
            await self.telegram.close()
            if self.researcher.task is not None:
                self.researcher.task.cancel()
                await asyncio.gather(self.researcher.task, return_exceptions=True)
            if self._state_event_task is not None:
                self._state_event_task.cancel()
                await asyncio.gather(self._state_event_task, return_exceptions=True)
            if self._audio_preload_task is not None:
                self._audio_preload_task.cancel()
            if httpd is not None:
                httpd.shutdown()
                httpd.server_close()


def path_is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def allowed_artifact_roots(runs_dir: Path, run_dir: Path, captures_dir: str | None = None) -> list[Path]:
    roots = [run_dir]
    if captures_dir:
        roots.append(Path(captures_dir))
    capture_root = str(os.environ.get("DROPLOGIC_CAPTURE_ROOT") or "").strip()
    if capture_root:
        roots.append(Path(capture_root).expanduser())
    roots.append(Path.home() / "Documents" / "DropLogic" / "captures")
    unique: list[Path] = []
    for root in roots:
        try:
            resolved = root.resolve()
        except OSError:
            continue
        if any(resolved == existing for existing in unique):
            continue
        if path_is_relative_to(resolved, runs_dir) or resolved.exists():
            unique.append(resolved)
    return unique


ARTIFACT_REF_CONTAINER_KEYS = {"artifact", "artifacts", "artifact_ref", "artifact_refs", "_artifact_ref"}
CAPTURE_REF_CONTAINER_KEYS = {"capture", "captures"}
ARTIFACT_REF_SKIP_KEYS = {"arguments", "dashboard_actual_arguments", "argument_overrides"}
ARTIFACT_REF_TEXT_MAX_CHARS = 60000
RECORDED_ARTIFACT_PATH_KEYS_CACHE: dict[tuple[str, tuple[str, ...]], tuple[tuple[int, int], frozenset[str]]] = {}
RECORDED_ARTIFACT_PATH_KEYS_CACHE_LOCK = threading.Lock()


def artifact_path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def recorded_artifact_path_keys_cache_key(run_dir: Path, allowed_roots: list[Path]) -> tuple[str, tuple[str, ...]]:
    return (
        artifact_path_key(run_dir),
        tuple(artifact_path_key(root) for root in allowed_roots),
    )


def add_recorded_artifact_path_key(
    keys: set[str],
    run_dir: Path,
    value: Any,
    allowed_roots: list[Path],
) -> None:
    text = unquote(str(value or "").strip())
    if not text:
        return
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = run_dir / text
    try:
        resolved = candidate.resolve()
    except OSError:
        return
    if any(path_is_relative_to(resolved, root) for root in allowed_roots):
        keys.add(artifact_path_key(resolved))


def add_artifact_container_path_keys(
    keys: set[str],
    run_dir: Path,
    container: dict[str, Any],
    allowed_roots: list[Path],
) -> None:
    for field in ("path", "absolute_path"):
        add_recorded_artifact_path_key(keys, run_dir, container.get(field), allowed_roots)


def parsed_artifact_text(value: str) -> Any:
    text = str(value or "").strip()
    if not text or len(text) > ARTIFACT_REF_TEXT_MAX_CHARS or text[0] not in "{[":
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def collect_recorded_artifact_path_keys(
    value: Any,
    run_dir: Path,
    allowed_roots: list[Path],
    keys: set[str],
    context_key: str = "",
) -> None:
    normalized_key = str(context_key or "").lower()
    if normalized_key in ARTIFACT_REF_CONTAINER_KEYS and not isinstance(value, (dict, list)):
        add_recorded_artifact_path_key(keys, run_dir, value, allowed_roots)
        return
    if isinstance(value, list):
        for item in value:
            collect_recorded_artifact_path_keys(item, run_dir, allowed_roots, keys, normalized_key)
        return
    if not isinstance(value, dict):
        return
    if normalized_key in ARTIFACT_REF_CONTAINER_KEYS or normalized_key in CAPTURE_REF_CONTAINER_KEYS:
        add_artifact_container_path_keys(keys, run_dir, value, allowed_roots)
    if normalized_key == "content":
        parsed = parsed_artifact_text(value.get("text")) if isinstance(value.get("text"), str) else None
        if parsed is not None:
            collect_recorded_artifact_path_keys(parsed, run_dir, allowed_roots, keys)
    for child_key, child_value in value.items():
        child_context_key = str(child_key or "").lower()
        if child_context_key in ARTIFACT_REF_SKIP_KEYS:
            continue
        collect_recorded_artifact_path_keys(child_value, run_dir, allowed_roots, keys, child_context_key)


def recorded_run_artifact_path_keys(run_dir: Path, allowed_roots: list[Path]) -> set[str]:
    events_path = run_dir / "events.jsonl"
    cache_key = recorded_artifact_path_keys_cache_key(run_dir, allowed_roots)
    try:
        stat = events_path.stat()
    except OSError:
        with RECORDED_ARTIFACT_PATH_KEYS_CACHE_LOCK:
            RECORDED_ARTIFACT_PATH_KEYS_CACHE.pop(cache_key, None)
        return set()
    fingerprint = (stat.st_mtime_ns, stat.st_size)
    with RECORDED_ARTIFACT_PATH_KEYS_CACHE_LOCK:
        cached = RECORDED_ARTIFACT_PATH_KEYS_CACHE.get(cache_key)
        if cached and cached[0] == fingerprint:
            return set(cached[1])
    try:
        with events_path.open("r", encoding="utf-8") as lines:
            keys: set[str] = set()
            for line in lines:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    collect_recorded_artifact_path_keys(event, run_dir, allowed_roots, keys)
    except OSError:
        return set()
    try:
        final_stat = events_path.stat()
    except OSError:
        return keys
    if (final_stat.st_mtime_ns, final_stat.st_size) == fingerprint:
        with RECORDED_ARTIFACT_PATH_KEYS_CACHE_LOCK:
            RECORDED_ARTIFACT_PATH_KEYS_CACHE[cache_key] = (fingerprint, frozenset(keys))
    return keys


def resolve_run_artifact_path(
    runs_dir: Path,
    run_id: str,
    path_value: str,
    absolute_path_value: str = "",
    *, captures_dir: str | None = None,
) -> Path:
    # RunRecorder IDs can exceed safe_filename's 64-character artifact-name
    # limit. Validate the actual directory component instead of renaming it.
    clean_run_id = str(run_id or "").strip()
    if not clean_run_id:
        raise ValueError("Missing run id.")
    if clean_run_id in {".", ".."} or any(char in clean_run_id for char in '/\\\0:'):
        raise ValueError("Invalid run id.")
    runs_root = runs_dir.resolve()
    run_dir = (runs_root / clean_run_id).resolve()
    if not path_is_relative_to(run_dir, runs_root) or not run_dir.exists():
        raise ValueError("Run not found.")

    candidates: list[Path] = []
    for raw in (path_value, absolute_path_value):
        value = unquote(str(raw or "").strip())
        if not value:
            continue
        candidate = Path(value)
        candidates.append(candidate if candidate.is_absolute() else run_dir / value)

    allowed_roots = allowed_artifact_roots(runs_root, run_dir, captures_dir)
    recorded_external_keys: set[str] | None = None
    for candidate in candidates:
        resolved = candidate.resolve()
        if not any(path_is_relative_to(resolved, root) for root in allowed_roots):
            continue
        if not path_is_relative_to(resolved, run_dir):
            if recorded_external_keys is None:
                recorded_external_keys = recorded_run_artifact_path_keys(run_dir, allowed_roots)
            if artifact_path_key(resolved) not in recorded_external_keys:
                continue
        if resolved.exists() and resolved.is_file():
            return resolved
    raise ValueError("Artifact file not found.")


def reveal_path_in_file_manager(path: Path) -> None:
    resolved = path.resolve()
    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer.exe", f"/select,{str(resolved)}"])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(resolved)])
    else:
        subprocess.Popen(["xdg-open", str(resolved.parent)])


def start_http_server(host: str, port: int, runs_dir: Path, *, captures_dir: str | None = None, researcher=None, mjpeg_port: int = 8791) -> http.server.ThreadingHTTPServer:
    stream_activity: dict[str, dict[str, Any]] = {}
    stream_activity_lock = threading.Lock()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(FRONTEND), **kwargs)

        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if researcher is not None and researcher.handle_http(self, "GET"):
                return
            parsed = urlparse(self.path)
            if parsed.path == "/stream/streamer.mjpg":
                self.serve_streamer(parsed.query)
                return
            if parsed.path == "/captures/events":
                self.serve_capture_events(parsed.query)
                return
            if parsed.path == "/stream/streamer-status":
                stream_id = (parse_qs(parsed.query).get("id") or [""])[0]
                with stream_activity_lock:
                    activity = dict(stream_activity.get(stream_id, {}))
                upstream = http.client.HTTPConnection("127.0.0.1", mjpeg_port, timeout=1.5)
                try:
                    upstream.request("GET", "/health")
                    response = upstream.getresponse()
                    source = json.loads(response.read()) if response.status == 200 else {"available": False, "error": f"HTTP {response.status}"}
                except (OSError, http.client.HTTPException, ValueError) as exc:
                    source = {"available": False, "error": str(exc)}
                finally:
                    upstream.close()
                body = json.dumps({**({"active": False, "last_byte_at": 0} | activity), "source": source}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path == "/run-artifact":
                self.serve_run_artifact(parsed.query)
                return
            super().do_GET()

        def serve_capture_events(self, query: str) -> None:
            params = parse_qs(query)
            try:
                after = max(0, int((params.get("after") or ["0"])[0]))
                timeout = max(0.0, min(20.0, float((params.get("timeout") or ["0"])[0])))
            except (TypeError, ValueError):
                self.send_error(400, "Invalid capture event cursor")
                return
            upstream = http.client.HTTPConnection("127.0.0.1", mjpeg_port, timeout=timeout + 5)
            try:
                upstream.request("GET", "/captures/events?" + urlencode({"after": after, "timeout": timeout}))
                response = upstream.getresponse()
                body = response.read()
                self.send_response(response.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (OSError, http.client.HTTPException):
                self.send_error(502, "Capture event source unavailable")
            finally:
                upstream.close()

        def serve_streamer(self, query: str) -> None:
            def stream_unavailable() -> None:
                try:
                    self.send_error(502, "Camera stream unavailable")
                except OSError:
                    # Browser disconnects are normal while switching live streams.
                    pass

            params = parse_qs(query)
            stream_id = str((params.get("stream_id") or [""])[0])[:80]
            if stream_id:
                with stream_activity_lock:
                    stream_activity[stream_id] = {"active": True, "last_byte_at": 0,
                                                  "last_frame_at": 0, "last_frame_sequence": None,
                                                  "close_reason": ""}
                    if len(stream_activity) > 128:
                        for old_id in list(stream_activity)[:-64]:
                            stream_activity.pop(old_id, None)
            requested_source = str((params.get("source") or ["processed"])[0] or "processed").strip().lower()
            if requested_source not in {"latest", "processed", "snapshot", "raw", "camera_raw"}:
                requested_source = "processed"
            options = {"source": requested_source, "fresh": "true"}
            for key, low, high, default in (
                ("fps", 1, 60, 24),
                ("quality", 30, 95, 84),
                ("max_width", 1, 4096, None),
                ("max_height", 1, 4096, None),
            ):
                try:
                    value = int((params.get(key) or [default])[0])
                except (TypeError, ValueError):
                    value = default
                if value is not None:
                    options[key] = str(min(high, max(low, value)))
            upstream = http.client.HTTPConnection("127.0.0.1", mjpeg_port, timeout=5)
            headers_sent = False
            close_reason = "upstream_eof"
            header_tail = b""
            try:
                upstream.request("GET", "/stream/streamer.mjpg?" + urlencode(options))
                response = upstream.getresponse()
                if response.status != 200:
                    close_reason = f"upstream_http_{response.status}"
                    stream_unavailable()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Connection", "close")
                self.end_headers()
                headers_sent = True
                while True:
                    try:
                        chunk = response.read1(65536)
                    except (OSError, http.client.HTTPException):
                        close_reason = "upstream_error"
                        break
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        close_reason = "client_closed"
                        break
                    if stream_id:
                        scan = header_tail + chunk
                        sequences = [int(match[1]) for match in re.finditer(
                            rb"(?:^|\r\n)X-DropLogic-Frame-Sequence: (\d+)\r\n", scan
                        ) if match.end() > len(header_tail)]
                        header_tail = scan[-96:]
                        with stream_activity_lock:
                            if stream_id in stream_activity:
                                stream_activity[stream_id]["last_byte_at"] = time.time()
                                if sequences:
                                    stream_activity[stream_id]["last_frame_sequence"] = sequences[-1]
                                    stream_activity[stream_id]["last_frame_at"] = time.time()
            except (OSError, http.client.HTTPException):
                close_reason = "upstream_error"
                if not headers_sent:
                    stream_unavailable()
            finally:
                upstream.close()
                if stream_id:
                    with stream_activity_lock:
                        if stream_id in stream_activity:
                            stream_activity[stream_id]["active"] = False
                            stream_activity[stream_id]["close_reason"] = close_reason

        def do_POST(self) -> None:
            if researcher is not None and researcher.handle_http(self, "POST"):
                return
            self.send_error(404)

        def serve_run_artifact(self, query: str) -> None:
            params = parse_qs(query, keep_blank_values=False)
            run_id = (params.get("run_id") or [""])[0]
            path_value = (params.get("path") or [""])[0]
            absolute_path_value = (params.get("absolute_path") or [""])[0]
            try:
                settings = self.server.output_settings
                artifact_path = None
                for root in settings["runs_roots"]:
                    for capture_root in settings["capture_roots"] or (None,):
                        try:
                            artifact_path = resolve_run_artifact_path(root, run_id, path_value, absolute_path_value, captures_dir=capture_root)
                            break
                        except ValueError:
                            continue
                    if artifact_path is not None:
                        break
                if artifact_path is None:
                    raise ValueError("Artifact file not found.")
                content_type = mimetypes.guess_type(str(artifact_path))[0] or "application/octet-stream"
                data = artifact_path.read_bytes()
            except Exception as exc:
                payload = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
                self.send_response(404)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def end_headers(self) -> None:
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

    class StreamHTTPServer(http.server.ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request: Any, client_address: Any) -> None:
            error = sys.exc_info()[1]
            if isinstance(error, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
                return
            super().handle_error(request, client_address)

    httpd = StreamHTTPServer((host, port), Handler)
    httpd.output_settings = {"runs_roots": (runs_dir,), "capture_roots": (captures_dir,)}
    thread = threading.Thread(target=httpd.serve_forever, daemon=True, name="CockpitHTTP")
    thread.start()
    return httpd


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the DropLogic Harness.")
    parser.add_argument("--config", help="Path to dashboard configuration (TOML or JSON).")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config(args.config)
    app = CockpitApp(config)
    try:
        asyncio.run(app.run())
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if app._poll_task is not None:
                app._poll_task.cancel()
            if app._stream_task is not None:
                app._stream_task.cancel()
            asyncio.run(app.mcp.stop())
        except Exception:
            pass


if __name__ == "__main__":
    main()
