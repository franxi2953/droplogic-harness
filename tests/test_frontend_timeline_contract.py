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


def test_timeline_exposes_distinct_frame_and_time_axes() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    ruler = source[source.index("function drawTimelineRuler"):source.index("function drawTimelineTimeCursor")]
    time_axis = source[source.index("function drawTimelineTimeAxis"):source.index("function formatRelativeSeconds")]
    assert 'ctx.fillText("FRAME", layout.left - 6, frameAxisY)' in ruler
    assert "ctx.fillText(`F${frame + 1}`, x, frameAxisY - 7)" in ruler
    assert 'ctx.fillText("TIME", layout.left - 6, y)' in time_axis
    assert "const x = layout.left + layout.trackWidth * progress" in time_axis
    assert "const time = timelineTimeForX(layout, x)" in time_axis


def test_temperature_timeline_excludes_projected_routine_setpoints() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    assert 'if (sample?.source === "routine_plan") continue;' in source
    assert 'const projectedTarget = sample?.source === "routine_plan";' in source
    assert "!projectedTarget && isValidTemperatureTarget(targetValue)" in source
    assert "function plannedTemperatureRoutineStorageSamples" not in source


def test_temperature_timeline_canonicalizes_observed_routine_steps() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    assert "function canonicalRoutineTargetMarkers(" in source
    assert 'const key = `${routineId}:${stepIndex}`' in source
    assert "markers.push(...canonicalRoutineTargetMarkers(state.events || [], scene, stopMarkers))" in source
    assert "for (const marker of canonicalRoutineTargetMarkers(events || [], null))" in source
    assert "timelineRoutineTargetMarkersFromEvent" not in source


def test_state_summary_exposes_streamer_production_health() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    assert "item.frame_metrics" in source
    assert "metrics?.capture_fps" in source
    assert "metrics?.processed_fps" in source
    assert "metrics?.raw_frame_age_seconds" in source
    assert "metrics?.processing_backlog_frames" in source


def test_timeline_tool_hover_uses_time_while_plan_hover_uses_frame_duration() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    span_text = source[source.index("function timelineEventSpanText"):source.index("function timelineEventMetaLines")]
    assert "event?.time_based && timelineHasFiniteNumber(event?.start_time)" in span_text
    assert "near frame" in span_text
    assert "${frameCount} frames" in span_text


def test_timeline_scale_toggle_and_frame_viewport_contract() -> None:
    html = (APP_JS.parent / "index.html").read_text(encoding="utf-8")
    source = APP_JS.read_text(encoding="utf-8")
    assert 'data-timeline-scale="time"' in html
    assert 'data-timeline-scale="frames"' in html
    assert "function setTimelineScaleMode" in source
    assert "state.timeline.frameZoom" in source
    assert 'layout?.scaleMode === "frames"' in source
    assert "visibleFrameSpan" in source


def test_frame_scale_cursor_uses_exact_click_coordinate() -> None:
    source = APP_JS.read_text(encoding="utf-8")
    cursor_source = (APP_JS.parent / "js" / "timeline-cursor.js").read_text(encoding="utf-8")
    selection = source[source.index("function selectTimelineFrameFromEvent"):source.index("function scheduleTimelineHoverFromEvent")]
    dynamic = source[source.index("function drawTimelineDynamicCursors"):source.index("function updateTimelineLightweightControls")]
    assert "const frameCoordinate = timelineFrameForX(layout, pointerX)" in selection
    assert "state.timeline.selectedFrameCoordinate = frameCoordinate" in selection
    assert 'if (layout.scaleMode === "frames")' in dynamic
    assert "state.timeline.selectedFrameCoordinate" in dynamic
    assert "const visibleEnd = layout.frameEndExclusive" in cursor_source


def test_live_and_planned_cursors_mark_boundaries_after_frames() -> None:
    source = APP_JS.read_text(encoding="utf-8")

    live_coordinate = source[source.index("function liveFrameCoordinate"):source.index("function timelineFrameCount")]
    render = source[source.index("function renderPlanTimeline"):source.index("function renderTimelineOverlayMenu")]
    selection = source[source.index("function syncTimelineSelection"):source.index("function liveFrameIndex")]
    executed_region = source[source.index("function drawTimelineExecutedRegion"):source.index("function drawTimelineEvents")]

    assert "executor?.current_frame" in live_coordinate
    assert "executor?.frames_executed" in live_coordinate
    assert "Number(executor.last_applied_frame.index) + 1" in live_coordinate
    assert "Number(executor.last_frame.index) + 1" in live_coordinate
    assert "return clamp(Number(value), 0, count)" in live_coordinate
    assert 'drawTimelineCursor(ctx, layout, count, "rgba(191, 90, 242, 0.96)", true, "planned")' in render
    assert "const executed = liveFrameCoordinate(scene)" in render
    assert "state.timeline.selectedFrame = liveFrame" in selection
    assert "state.timeline.selectedFrameCoordinate = liveCoordinate" in selection
    assert "const liveFrame = liveFrameCoordinate(scene)" in executed_region
