from pathlib import Path


APP_JS = Path(__file__).resolve().parents[1] / "frontend" / "app.js"


def test_timeline_keeps_history_separate_from_current_plan_epoch() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    assert "function timelineHistoricalRunEvents()" in source
    assert "for (const runEvent of timelineHistoricalRunEvents())" in source
    assert "const activePlanEvents = new Set(timelineActiveRunEvents())" in source
    assert "protocol_reset_boundary" in source


def test_timeline_includes_protocol_lifecycle_mutations() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    for tool in (
        "load_system",
        "restart_system",
        "set_matrix_cells",
        "clear_droplet_state",
        "create_droplet",
        "add_droplets",
        "delete_droplet",
        "update_droplet_target",
        "update_droplet_targets",
        "set_execution_view_mode",
    ):
        assert f'"{tool}"' in source

