"""MCP output integration without changing provider history/compaction rules."""
import asyncio
import base64
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import mcp
import websockets
import pytest

from backend.agent_tools import annotate_tool_catalog, filter_agent_tools
from backend.ai_provider import (MODEL_ATTACHMENTS_KEY, anthropic_attachment_blocks,
                                 model_attachment_messages, pop_model_attachments)
from backend.mcp_client import mcp_result_to_json
from backend.recorder import RunRecorder
from backend.server import CockpitApp
from backend.tool_payloads import canonical_tool_payload, image_payload_for_ui, mark_failed_mcp_payload, mcp_tool_call_succeeded


def test_application_result_field_does_not_hide_verification_or_counts():
    payload = {"ok": True, "result": {"1": ["a"]}, "detection_count": 100,
               "validation_results": {"7": None}, "stage_movements": [{"droplet_id": 7}]}
    assert canonical_tool_payload(payload) is payload
    assert canonical_tool_payload({"result": [True, "evidence.jpg"], "validation_results": {"7": True}})["validation_results"] == {"7": True}


def test_application_content_field_is_not_an_mcp_envelope():
    guide = {"ok": True, "path": "agent-guide/safety.md", "content": "Never move an unverified droplet."}
    assert canonical_tool_payload(guide) is guide
    wire = {"content": [{"type": "text", "text": json.dumps(guide)}]}
    assert canonical_tool_payload(wire) == guide
    assert canonical_tool_payload(canonical_tool_payload(wire)) == guide
    document = {"content": [{"section": "scientific evidence"}], "revision": 2}
    assert canonical_tool_payload(document) is document


def test_mcp_and_dashboard_envelopes_are_deduplicated_without_losing_extra_text():
    payload = {"ok": False, "error": "camera unavailable"}
    wire = {"content": [{"type": "text", "text": json.dumps(payload)}], "structuredContent": payload}
    assert canonical_tool_payload(wire) == payload
    wrapped = {"ok": True, "result": wire, "provenance": {}, "dashboard_timing": {}}
    assert canonical_tool_payload(wrapped) == payload
    assert not mcp_tool_call_succeeded(wrapped)
    wire["content"].append({"type": "text", "text": "retry after reconnect"})
    assert canonical_tool_payload(wire)["_mcp_additional_content"] == [{"text": "retry after reconnect"}]
    assert not mcp_tool_call_succeeded(wire)


def test_legacy_safe_status_wrapper_remains_readable():
    assert canonical_tool_payload({"ok": True, "result": {"running": True, "routine_id": "old"}})["running"] is True


def test_fastmcp_structured_result_wrapper_is_one_copy_and_keeps_failure():
    payload = {"ok": False, "system_loaded": False, "error": "stage offline"}
    wire = {"content": [{"type": "text", "text": json.dumps(payload)}], "structuredContent": {"result": payload}}
    assert canonical_tool_payload(wire) == payload
    assert not mcp_tool_call_succeeded(wire)
    application = {"result": {"7": True}}
    assert canonical_tool_payload({"content": [{"type": "text", "text": json.dumps(application)}], "structuredContent": application}) == application


def test_nested_mcp_failure_keeps_outer_error_flag_and_payload():
    result = {"ok": True, "result": {"content": [{"type": "text", "text": '{"ok":false,"error":"serial timeout"}'}]}}
    marked = mark_failed_mcp_payload(result)
    assert marked["isError"] is True
    assert canonical_tool_payload(marked)["error"] == "serial timeout"
    assert not mcp_tool_call_succeeded(marked)


def test_sdk_model_dump_also_removes_duplicate_structured_copy():
    payload = {"ok": True, "frame_idx": 3}
    model = SimpleNamespace(model_dump=lambda **kw: {
        "content": [{"type": "text", "text": json.dumps(payload)}], "structuredContent": payload})
    result = mcp_result_to_json(model)
    assert "structuredContent" not in result
    assert canonical_tool_payload(result) == payload
    if hasattr(mcp.types.CallToolResult, "model_validate"):
        actual = mcp.types.CallToolResult(
            content=[mcp.types.TextContent(type="text", text=json.dumps(payload))], structuredContent=payload)
        assert "structuredContent" not in mcp_result_to_json(actual)


def test_tool_audience_filter_respects_metadata_and_old_server_fallback():
    catalog = [
        {"name": "bring_visualizer_to_front"}, {"name": "advanced_drop_call"},
        {"name": "future_ui_tool", "_meta": {"droplogic/exposure": {"harness": False, "kind": "ui"}}},
        {"name": "verify_droplets", "_meta": {"droplogic/exposure": {"harness": True, "kind": "harness"}}},
        {"name": "move_stage"},
    ]
    annotated = annotate_tool_catalog(catalog)
    assert len(annotated) == len(catalog)  # UI can still call every original tool.
    assert [tool["name"] for tool in filter_agent_tools(annotated)] == ["verify_droplets", "move_stage"]
    assert [tool["name"] for tool in filter_agent_tools(catalog)] == ["verify_droplets", "move_stage"]
    internal = annotate_tool_catalog([{"name": "dashboard_scene"}, {"name": "calibration_stage_jog"}])
    assert all(tool["_meta"]["droplogic/exposure"] == {"harness": False, "kind": "ui"} for tool in internal)


def app_for_images(tmp_path):
    app = object.__new__(CockpitApp)
    app.recorder = RunRecorder(tmp_path / "runs")
    captures = tmp_path / "captures"
    captures.mkdir()
    app.config = SimpleNamespace(captures_dir=str(captures))
    return app


def test_native_mcp_images_go_to_both_provider_image_channels_and_not_event_text(tmp_path):
    app = app_for_images(tmp_path)
    encoded = base64.b64encode(b"image-bytes").decode()
    payload = {"ok": True, "detection_count": 100, "result": {"group": ["sample"]}}
    result = {"content": [{"type": "text", "text": json.dumps(payload)},
                          {"type": "image", "data": encoded, "mimeType": "image/png"}], "structuredContent": payload}
    event, model, details = app.prepare_visual_tool_result_for_model("any_new_image_tool", {}, result)
    assert event["detection_count"] == 100
    assert event["result"] == payload["result"]
    assert "base64" not in json.dumps(event)
    assert encoded not in json.dumps(event)
    text, attachments = pop_model_attachments(model)
    assert MODEL_ATTACHMENTS_KEY not in text
    assert len(attachments) == len(details) == 1
    assert (app.recorder.run_dir / event["artifact"]["path"]).read_bytes() == b"image-bytes"
    openai = model_attachment_messages("any_new_image_tool", "call", attachments)
    assert openai[0]["content"][1]["type"] == "input_image"
    anthropic = anthropic_attachment_blocks("any_new_image_tool", "call", attachments)
    assert anthropic[1]["type"] == "image"
    assert anthropic[1]["source"]["data"] == encoded


def test_volume_measurement_uses_health_calibration_and_imaging_contracts():
    assert CockpitApp.mcp_tool_requires_health("measure_droplet_volumes", {})
    assert CockpitApp.dashboard_user_tool_timeout_seconds("measure_droplet_volumes", {}) == 120
    assert CockpitApp.required_guide_context_paths("measure_droplet_volumes", {}) == [
        "agent-guide/04-calibration-geometry.md", "agent-guide/10-imaging-light-vision.md",
    ]


def test_proxy_preserves_native_images_and_omits_pretty_duplicate_json():
    if not hasattr(mcp.types.CallToolResult, "model_validate"):
        pytest.skip("Optional real MCP SDK unavailable in this test process")
    from backend.mcp_proxy import as_call_tool_result
    payload = {"ok": True, "detection_count": 3}
    image = {"type": "image", "data": base64.b64encode(b"bytes").decode(), "mimeType": "image/png"}
    result = as_call_tool_result({"content": [{"type": "text", "text": json.dumps(payload)}, image], "structuredContent": payload})
    assert [item.type for item in result.content] == ["text", "image"]
    assert "data" not in result.content[0].text
    assert result.content[1].data == image["data"]


def test_capture_images_use_paths_by_default_and_native_attachments_when_requested(tmp_path):
    app = app_for_images(tmp_path)
    path = Path(app.config.captures_dir) / "frame.png"
    path.write_bytes(b"image-bytes")
    payload = {"ok": True, "metadata_path": "metadata.json", "captures": [
        {"droplet_id": 7, "captures": [{"channel": "FAM", "path": str(path)}]}]}
    _, model, details = app.prepare_visual_tool_result_for_model("capture_droplet_images", {}, payload)
    assert not details
    assert MODEL_ATTACHMENTS_KEY not in model
    _, model, details = app.prepare_visual_tool_result_for_model("capture_droplet_images", {"include_images": True}, payload)
    assert len(details) == 1
    assert MODEL_ATTACHMENTS_KEY in model


def test_browser_frame_adapter_reads_native_image_without_changing_model_payload():
    result = {"ok": True, "result": {"content": [
        {"type": "text", "text": '{"ok":true,"frame_available":true}'},
        {"type": "image", "data": "aW1hZ2U=", "mimeType": "image/png"}]}}
    assert image_payload_for_ui(result)["base64"] == "aW1hZ2U="
    assert "base64" not in canonical_tool_payload(result)
    app = object.__new__(CockpitApp)
    app.safe_tool = AsyncMock(return_value=result)
    frame = asyncio.run(app.safe_frame("matrix", "snapshot", 520, 360))
    assert frame["base64"] == "aW1hZ2U="


def test_bad_image_delivery_does_not_erase_scientific_outcome(tmp_path):
    app = app_for_images(tmp_path)
    payload = {"ok": True, "detection_count": 12}
    result = {"content": [{"type": "text", "text": json.dumps(payload)},
                          {"type": "image", "data": "invalid base64", "mimeType": "image/png"}]}
    event, model, details = app.prepare_visual_tool_result_for_model("detect_condensates", {}, result)
    assert event["detection_count"] == 12
    assert event["image_delivery_errors"]
    assert not details
    assert MODEL_ATTACHMENTS_KEY not in model


def test_split_verification_preserves_tri_state_and_evidence_once():
    app = object.__new__(CockpitApp)
    app.ensure_verify_droplets_save_path = lambda args, **kw: (args, None)
    app.verify_droplet_ids_from_arguments = lambda args: [7, 8]
    app.record = AsyncMock(return_value={"t": 1})
    app.broadcast_verify_stage_movements = AsyncMock()
    app.refresh_live_after_stage_observation = AsyncMock()
    def response(i, value):
        return {"ok": True, "validation_results": {str(i): value}, "frame_files": {str(i): "last.jpg"},
                "attempts": {str(i): [False, True, False]}, "attempt_frame_files": {str(i): ["a", "b", "c"]},
                "droplets": {"droplets": [{"id": i, "verified": value}]}}
    app.mcp = SimpleNamespace(call_tool_timed=AsyncMock(side_effect=[(response(7, True), {}), (response(8, None), {})]))
    payload, _ = asyncio.run(app.call_verify_droplets_observed_timed({"droplet_ids": [7, 8]}, "test"))
    assert payload["validation_results"] == {"7": True, "8": None}
    assert payload["attempt_frame_files"]["7"] == ["a", "b", "c"]
    assert [d["verified"] for d in payload["droplets"]["droplets"]] == [True, None]
    assert "result" not in payload
    assert all("payload" not in sub for sub in payload["sub_results"])
