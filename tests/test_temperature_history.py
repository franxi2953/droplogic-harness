from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.recorder import append_temperature_sample_to_file, temperature_samples_from_events


def test_temperature_history_does_not_treat_routine_schedule_as_observed_setpoints() -> None:
    events = [
        {
            "type": "mcp_tool_call",
            "tool": "start_melting_curve_capture",
            "t": 1_000.0,
            "arguments": {
                "start_c": 44,
                "end_c": 51,
                "step_c": 1,
                "hold_seconds": 300,
            },
        },
        {
            "type": "temperature_sample",
            "t": 1_005.0,
            "measured_c": 43.9,
            "target_c": 44,
            "source": "live_poll",
        },
        {
            "type": "temperature_sample",
            "t": 1_605.0,
            "measured_c": 45.0,
            "target_c": 45,
            "source": "live_poll",
        },
    ]

    samples = temperature_samples_from_events(events)

    assert [sample.get("target_c") for sample in samples] == [44, 45]
    assert all(sample.get("source") != "routine_plan" for sample in samples)


def test_repeated_routine_snapshots_emit_one_monotonic_target_per_step() -> None:
    events = [
        {
            "type": "state_changed",
            "source": "melting_curve",
            "operation_id": "op-1",
            "routine_id": "curve-1",
            "t": 100.0,
            "state": {
                "routine_id": "curve-1",
                "current_step_index": 0,
                "active_step": {"index": 0, "target_c": 50.0},
                "last_sample": {"elapsed_seconds": 0.0, "temperature_c": 49.8},
            },
        },
        {
            "type": "state_changed",
            "source": "melting_curve",
            "operation_id": "op-1",
            "routine_id": "curve-1",
            "t": 110.0,
            "state": {
                "routine_id": "curve-1",
                "current_step_index": 0,
                "active_step": {"index": 0, "target_c": 50.0},
                "last_sample": {"elapsed_seconds": 10.0, "temperature_c": 50.0},
            },
        },
        {
            "type": "state_changed",
            "source": "melting_curve",
            "operation_id": "op-1",
            "routine_id": "curve-1",
            "t": 120.0,
            "state": {
                "routine_id": "curve-1",
                "current_step_index": 1,
                "active_step": {"index": 1, "target_c": 51.0},
                "last_sample": {"elapsed_seconds": 0.0, "temperature_c": 50.1},
            },
        },
        {
            "type": "mcp_tool_result",
            "tool": "melting_curve_capture_status",
            "t": 200.0,
            "result": {
                "routine_id": "curve-1",
                "results": [
                    {"index": 0, "target_c": 50.0, "samples": [{"elapsed_seconds": 10.0, "temperature_c": 50.0}]},
                    {"index": 1, "target_c": 51.0, "samples": [{"elapsed_seconds": 10.0, "temperature_c": 51.0}]},
                ],
            },
        },
    ]

    samples = temperature_samples_from_events(events)
    targets = [sample for sample in samples if sample.get("target_c") is not None]

    assert [(sample["step_index"], sample["target_c"]) for sample in targets] == [(0, 50.0), (1, 51.0)]
    assert [sample["t"] for sample in targets] == [100.0, 120.0]
    assert all(sample["routine_id"] == "curve-1" for sample in targets)


def test_appending_temperature_sample_keeps_history_atomic_and_updates_timestamp() -> None:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "temperature_history.json"
        path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "run_id": "run-1",
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "updated_at": "2026-01-01T00:00:00+00:00",
                    "samples": [{"t": 1.0, "temperature_c": 25.0}],
                }
            ),
            encoding="utf-8",
        )

        append_temperature_sample_to_file(path, {"t": 2.0, "temperature_c": 25.1})

        payload = json.loads(path.read_text(encoding="utf-8"))
        assert [sample["t"] for sample in payload["samples"]] == [1.0, 2.0]
        assert payload["updated_at"] != "2026-01-01T00:00:00+00:00"
