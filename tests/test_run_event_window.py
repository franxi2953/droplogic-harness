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


def test_fast_tail_matches_full_window_with_large_unicode_lines() -> None:
    from backend.recorder import reversed_run_lines
    with tempfile.TemporaryDirectory() as directory:
        recorder = RunRecorder(Path(directory) / "runs")
        for index in range(200):
            recorder.append("agent_message", text=f"Message {index} — 日本語 " + "x" * (70000 if index == 175 else 100))
            recorder.append("state_changed", state={"index": index})
        with (recorder.run_dir / "events.jsonl").open("ab") as stream:
            stream.write(b'\n{malformed}\n{"partial":')
        assert list(reversed_run_lines(recorder.run_dir / "events.jsonl"))[0] == b'{"partial":'
        full = recorder.event_window_for_run(recorder.run_id, limit=80, omit_types={"state_changed"})
        fast = recorder.event_window_for_run(recorder.run_id, limit=80, omit_types={"state_changed"}, fast_tail=True)
        assert fast["events"] == full["events"]
        assert fast["meta"]["has_more"] is True
        assert fast["meta"]["total_event_count"] is None
        older = recorder.event_window_for_run(recorder.run_id, limit=80, before_t=fast["meta"]["oldest_t"], omit_types={"state_changed"}, fast_tail=True)
        assert len(older["events"]) == 80
        assert older["events"][-1]["text"].startswith("Message 119")


def test_fast_tail_opens_with_windows_sharing_retry() -> None:
    from backend.recorder import reversed_run_lines
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "events.jsonl"
        path.write_text('{"type":"ok"}\n', encoding="utf-8")
        original_open = Path.open
        attempts = 0

        def flaky_open(target, *args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                error = PermissionError("sharing violation")
                error.winerror = 32
                raise error
            return original_open(target, *args, **kwargs)

        with patch("backend.recorder.Path.open", autospec=True, side_effect=flaky_open), patch("backend.recorder._is_windows_sharing_lock", return_value=True), patch("backend.recorder.time.sleep") as sleep:
            assert list(reversed_run_lines(path)) == [b'{"type":"ok"}']
        assert attempts == 2
        sleep.assert_called_once_with(0.02)


def test_recent_payload_skips_expensive_history() -> None:
    with tempfile.TemporaryDirectory() as directory:
        recorder = RunRecorder(Path(directory) / "runs")
        for index in range(150):
            recorder.append("agent_message", text=f"Recent {index}")
        app = object.__new__(CockpitApp)
        app.recorder = recorder
        calls = []
        app.status = lambda **kwargs: calls.append(kwargs) or {"run_id": kwargs["recorder"].run_id}
        with patch.object(recorder, "read_temperature_history", side_effect=AssertionError("thermal history is deferred")), patch.object(recorder, "list_runs", side_effect=AssertionError("run enumeration is deferred")), patch("backend.server.attach_saved_model_contexts", side_effect=AssertionError("context scans are deferred")):
            payload = app.run_loaded_payload(recent_only=True)
        assert len(payload["events"]) == 80
        assert payload["events"][0]["text"] == "Recent 70"
        assert payload["history_pending"] is True
        assert calls[0]["include_history"] is False


def test_recent_messages_are_sent_before_slow_history_and_stale_supplement_is_skipped() -> None:
    import asyncio

    async def exercise():
        app = object.__new__(CockpitApp)
        app._selected_recorder = SimpleNamespace(run_id="one")
        sent = []
        recent_sent = asyncio.Event()

        def payload(*, recorder, recent_only=False):
            assert recorder.run_id == "one"
            if not recent_only:
                assert recent_sent.is_set(), "History must not block the recent-message batch"
                app._selected_recorder = SimpleNamespace(run_id="two")
            return {"type": "run_loaded", "status": {"run_id": recorder.run_id}}

        async def send(_ws, message):
            sent.append(message)
            recent_sent.set()

        app.run_loaded_payload = payload
        app.safe_send = send
        await app.send_initial_dashboard_payload(object())
        assert len(sent) == 1
        assert sent[0]["type"] == "run_loaded"
        assert sent[0]["history_load_id"]

    asyncio.run(exercise())
