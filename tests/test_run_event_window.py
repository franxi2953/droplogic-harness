from __future__ import annotations

import tempfile
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.recorder import RunRecorder
from backend.server import CockpitApp, FRONTEND_OMITTED_EVENT_TYPES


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
        app.status = lambda: {"run_id": recorder.run_id}
        app.historical_scene_for_run = lambda _run_id: None
        with patch.object(recorder, "read_temperature_history", return_value={"samples": [{"t": 1}]}):
            payload = app.run_loaded_payload()

        assert [event["type"] for event in payload["events"]] == ["agent_prompt", "agent_response"]
        assert payload["event_window"]["has_more"] is False
        assert len(payload["timeline_photo_events"]) == 600
        assert payload["timeline_photo_events"][0]["capture"]["path"] == "images/0.png"
        assert "unused_large_field" not in payload["timeline_photo_events"][0]["capture"]
        assert "created_at" in payload["runs"][0]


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
