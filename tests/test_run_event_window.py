from __future__ import annotations

import tempfile
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.recorder import RunRecorder, read_run_text
from backend.server import CockpitApp, FRONTEND_OMITTED_EVENT_TYPES


def test_autonomous_mode_requires_explicit_no_disturb_language() -> None:
    assert CockpitApp.autonomous_goal_mode("Move the droplet autonomously")
    assert CockpitApp.autonomous_goal_mode("Continúa de forma autónoma y no me preguntes")
    assert not CockpitApp.autonomous_goal_mode("Move the droplet and report failures")


def test_autonomous_mode_only_allows_safety_critical_handoff() -> None:
    assert CockpitApp.safety_critical_handoff("Stop", "Smoke detected near the cartridge")
    assert CockpitApp.safety_critical_handoff("Need help", "manual injection is required")
    assert not CockpitApp.safety_critical_handoff(
        "Which reservoir should I use?", "droplet verification failed"
    )
    assert CockpitApp.protocol_handoff_allowed(
        "The operator will inject four reagents and confirm injection.",
        "Please inject the reagents now",
        "Manual reagent loading is required by the protocol",
    )
    assert not CockpitApp.protocol_handoff_allowed(
        "Move the droplet autonomously",
        "Which reservoir should I use?",
        "Verification failed",
    )


def test_long_run_window_keeps_messages_and_compact_photo_history() -> None:
    with tempfile.TemporaryDirectory() as directory:
        recorder = RunRecorder(Path(directory) / "runs")
        recorder.append("agent_prompt", prompt="Run the protocol")
        for index in range(600):
            recorder.append("state_changed", source="melting_curve", state={"index": index})
            recorder.append(
                "melting_curve_capture_photo",
                tool="start_melting_curve_capture",
                capture={
                    "path": f"images/{index}.png",
                    "absolute_path": f"C:/captures/{index}.png",
                    "mime_type": "image/png",
                    "source": "scope",
                    "unused_large_field": "x" * 1000,
                },
            )
        recorder.append("agent_response", text="Protocol complete")

        app = object.__new__(CockpitApp)
        app.recorder = recorder
        app.status = lambda recorder=None: {"run_id": recorder.run_id}
        app.historical_scene_for_run = lambda _run_id: None
        with patch.object(recorder, "read_temperature_history", return_value={"samples": [{"t": 1}]}):
            payload = app.run_loaded_payload()

        assert [event["type"] for event in payload["events"]] == ["agent_prompt", "agent_response"]
        assert payload["event_window"]["has_more"] is False
        assert len(payload["timeline_photo_events"]) == 600
        assert payload["timeline_photo_events"][0]["capture"]["path"] == "images/0.png"
        assert "unused_large_field" not in payload["timeline_photo_events"][0]["capture"]
        assert "created_at" in payload["runs"][0]


def test_run_loaded_window_keeps_initial_agent_prompt_visible() -> None:
    with tempfile.TemporaryDirectory() as directory:
        recorder = RunRecorder(Path(directory) / "runs")
        recorder.append("cockpit_run_created")
        recorder.append("agent_prompt", prompt="AI TEST: continue autonomously")
        for index in range(500):
            recorder.append("agent_message", text=f"Progress {index}")

        app = object.__new__(CockpitApp)
        app.recorder = recorder
        app.status = lambda recorder=None: {"run_id": recorder.run_id}
        app.historical_scene_for_run = lambda _run_id: None
        with patch.object(recorder, "read_temperature_history", return_value={"samples": []}):
            payload = app.run_loaded_payload()

        assert payload["events"][0]["type"] == "agent_prompt"
        assert payload["events"][0]["prompt"] == "AI TEST: continue autonomously"
        assert payload["event_window"]["has_more"] is True


def test_older_event_pages_skip_background_observations() -> None:
    with tempfile.TemporaryDirectory() as directory:
        recorder = RunRecorder(Path(directory) / "runs")
        for index in range(450):
            recorder.append("agent_message", text=f"Step {index}")
            recorder.append("state_changed", source="execution", state={"index": index})
        latest = recorder.event_window_for_run(
            recorder.run_id, limit=420, omit_types=FRONTEND_OMITTED_EVENT_TYPES,
        )
        older = recorder.event_window_for_run(
            recorder.run_id, before_t=latest["meta"]["oldest_t"],
            limit=260, omit_types=FRONTEND_OMITTED_EVENT_TYPES,
        )
        assert len(latest["events"]) == 420
        assert latest["meta"]["has_more"] is True
        assert len(older["events"]) == 30
        assert all(event["type"] == "agent_message" for event in older["events"])


def test_stopped_mcp_exposes_only_current_runs_saved_scene_as_preview() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        recorder = RunRecorder(root / "runs")
        created_at = datetime.fromisoformat(recorder.read_metadata()["created_at"]).timestamp()
        scene_path = root / "dashboard_scene.json"
        scene_path.write_text(json.dumps({
            "available": True,
            "plan": {"frame_count": 997, "updated_at": created_at + 10},
            "executor": {"last_applied_frame": {"applied_at": created_at + 20}},
        }), encoding="utf-8")
        app = object.__new__(CockpitApp)
        app.recorder = recorder
        app.mcp = SimpleNamespace(running=False)
        app.config = SimpleNamespace(mcp=SimpleNamespace(env={
            "DROPLOGIC_DASHBOARD_SCENE_PATH": str(scene_path),
        }))

        assert app.historical_scene_for_run(recorder.run_id)["plan"]["frame_count"] == 997
        older_id = recorder.run_id
        app.recorder = RunRecorder(root / "runs")
        assert app.historical_scene_for_run(older_id) is None
        scene_path.write_text(json.dumps({
            "available": True,
            "plan": {"frame_count": 997, "updated_at": created_at - 100},
        }), encoding="utf-8")
        assert app.historical_scene_for_run(app.recorder.run_id) is None


def test_run_log_reader_retries_transient_windows_sharing_lock() -> None:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "events.jsonl"
        path.write_text('{"type":"ok"}\n', encoding="utf-8")
        real_read = path.read_text
        attempts = 0

        def flaky_read(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                error = PermissionError("sharing violation")
                error.winerror = 32
                raise error
            return real_read(*args, **kwargs)

        with patch("backend.recorder.Path.read_text", autospec=True, side_effect=lambda target, *args, **kwargs: flaky_read(*args, **kwargs)), patch("backend.recorder._is_windows_sharing_lock", return_value=True), patch("backend.recorder.time.sleep") as sleep:
            assert read_run_text(path) == '{"type":"ok"}\n'
        assert attempts == 2
        sleep.assert_called_once_with(0.02)


def test_run_summary_cache_reuses_unchanged_log_and_refreshes_after_append() -> None:
    with tempfile.TemporaryDirectory() as directory:
        recorder = RunRecorder(Path(directory) / "runs")
        recorder.append("agent_prompt", prompt="Before")
        original_read = read_run_text
        reads = []

        def counted_read(path):
            reads.append(path)
            return original_read(path)

        with patch("backend.recorder.read_run_text", side_effect=counted_read):
            first = recorder.list_runs()[0]
            second = recorder.list_runs()[0]
            assert first == second
            assert len(reads) == 1
            recorder.append("agent_response", text="After")
            third = recorder.list_runs()[0]

        assert len(reads) == 2
        assert third["event_count"] == 2
        assert third["preview"] == "After"


def test_run_loaded_payload_stays_on_original_run_during_switch() -> None:
    with tempfile.TemporaryDirectory() as directory:
        runs_dir = Path(directory) / "runs"
        first = RunRecorder(runs_dir, name="First")
        first.append("agent_message", text="First run")
        second = RunRecorder(runs_dir, name="Second")
        second.append("agent_message", text="Second run")
        app = object.__new__(CockpitApp)
        app.recorder = first
        app.status = lambda recorder=None: {"run_id": recorder.run_id}
        app.historical_scene_for_run = lambda _run_id: None
        original_read = first.read_temperature_history

        def switch_during_read(*args, **kwargs):
            app.recorder = second
            return original_read(*args, **kwargs)

        with patch.object(first, "read_temperature_history", side_effect=switch_during_read):
            payload = app.run_loaded_payload()

        assert payload["status"]["run_id"] == first.run_id
        assert payload["event_window"]["run_id"] == first.run_id
        assert [event["text"] for event in payload["events"]] == ["First run"]
