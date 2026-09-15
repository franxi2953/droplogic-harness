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


def test_timeline_keeps_execution_markers_alongside_plan_primitives() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    assert '|| timelineToolIsExecution(String(runEvent?.tool || "").toLowerCase())' in source


def test_timeline_renders_semantic_tool_events_as_hoverable_markers() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    assert "function timelineMarkerLabel(event)" in source
    assert "const semanticMarker = Boolean(" in source
    assert "const visualW = semanticMarker ? 1.5 : rawVisualW" in source
    assert "const hitW = Math.max(18, clippedW)" in source
    assert "if (!semanticMarker && clippedW > 54)" in source
    assert "label: eventLabel" in source


def test_timeline_wheel_zoom_anchors_to_cursor_through_time_warp() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    assert "function timelineZoomOffsetForAnchor(" in source
    assert "oldLayout.timeWarp" in source
    assert "const warpedAnchor = timelineWarpedTimeForReal(warp, anchor)" in source
    assert "if (ratioAtOffset(middle) > targetRatio) low = middle" in source


def test_timeline_events_take_hover_priority_over_background_time_gaps() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    idle_gap = source[source.index("function drawTimelineIdleGaps"):source.index("function timelineOverlayData")]
    stop_markers = source[source.index("function drawTimelineStopMarkers"):source.index("function drawTimelineStopCap")]
    assert "z: 1" in idle_gap
    assert "z: 2" in stop_markers
    assert "z: 10" in source[source.index("function drawTimelineEvents"):source.index("function timelineMarkerLabel")]


def test_timeline_distinguishes_failed_tool_events() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    assert "const failed = event?.ok === false" in source
    assert "`tool_error_${tool}`" in source
    assert "`Failed · ${formatTimelineEventType(tool)}`" in source
    assert 'key.includes("tool_error")' in source
