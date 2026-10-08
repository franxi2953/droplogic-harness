from __future__ import annotations

import json
from typing import Any

from .ai_provider import MODEL_ATTACHMENTS_KEY


def mcp_content_blocks(result: Any) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        return []
    content = result.get("content")
    nested = result.get("result")
    if content is None and isinstance(nested, dict):
        content = nested.get("content")
    return [item for item in content if isinstance(item, dict)] if isinstance(content, list) else []


def canonical_tool_payload(result: Any) -> Any:
    """Read the MCP envelope once, preserving application ``result`` fields.

    Extra text/resource blocks remain visible; image bytes are handled separately
    by the Dashboard image path and never become text in this projection.
    """
    if not isinstance(result, dict):
        return result
    def has_mcp_envelope(value):
        content = value.get("content")
        return "structuredContent" in value or isinstance(content, list) and all(
            isinstance(block, dict) and block.get("type") in {"text", "image", "audio", "resource", "resource_link"}
            for block in content)
    outer = result
    nested = result.get("result")
    safe_wrapper = "ok" in result and set(result) <= {
        "ok", "result", "error", "dashboard_timing", "provenance", "isError",
    }
    if isinstance(nested, dict) and (safe_wrapper or has_mcp_envelope(nested)):
        outer = canonical_tool_payload(nested)
        if result.get("ok") is False or result.get("isError"):
            outer = outer if isinstance(outer, dict) else {"value": outer}
            return {**outer, "isError": True, **({"error": result["error"]} if "error" in result else {})}
        return outer
    if not has_mcp_envelope(outer):
        return result
    payload = outer.get("structuredContent")
    # Recent FastMCP SDKs wrap Dict[str, Any] structured output in {result: ...}
    # while the text block still contains the unwrapped application payload.
    # Require that exact duplicate before interpreting the SDK wrapper.
    if isinstance(payload, dict) and set(payload) == {"result"}:
        for block in mcp_content_blocks(outer):
            if block.get("type") == "text":
                try:
                    if json.loads(block.get("text", "")) == payload["result"]:
                        payload = payload["result"]
                        break
                except (TypeError, ValueError):
                    pass
    extras = []
    for item in mcp_content_blocks(outer):
        if item.get("type") == "image":
            continue
        if item.get("type") == "text" and isinstance(item.get("text"), str):
            try:
                value = json.loads(item["text"])
            except json.JSONDecodeError:
                value = {"text": item["text"]}
            if payload is None:
                payload = value
            elif value != payload:
                extras.append(value)
        else:
            extras.append(item)
    if payload is None:
        payload = {}
    if extras:
        payload = dict(payload) if isinstance(payload, dict) else {"value": payload}
        payload["_mcp_additional_content"] = extras
    if result.get("isError") or outer.get("isError") or result.get("ok") is False:
        payload = dict(payload) if isinstance(payload, dict) else {"value": payload}
        payload["isError"] = True
    return payload


def compact_tool_payload(result: Any) -> Any:
    return canonical_tool_payload(result)


def image_payload_for_ui(result: Any) -> Any:
    """Adapt native MCP images to the browser's existing live-frame transport.

    This is only for UI rendering/downloads, never for model text or events.
    """
    payload = canonical_tool_payload(result)
    if isinstance(payload, dict):
        for block in mcp_content_blocks(result):
            if block.get("type") == "image":
                return {**payload, "base64": block.get("data"), "mime_type": block.get("mimeType")}
    return payload


def mcp_tool_call_succeeded(result: Any) -> bool:
    if not isinstance(result, dict):
        return True
    if result.get("isError"):
        return False
    payload = compact_tool_payload(result)
    if isinstance(payload, dict):
        if payload.get("isError") is True:
            return False
        if payload.get("ok") is False:
            return False
        for key in ("primitive_validation", "move_validation"):
            validation = payload.get(key)
            if isinstance(validation, dict) and validation.get("ok") is False:
                return False
        plan = payload.get("plan")
        if isinstance(plan, dict) and plan.get("planning_success") is False:
            return False
    return True


def mark_failed_mcp_payload(result: Any) -> Any:
    if not isinstance(result, dict):
        return result
    if result.get("isError"):
        return result
    if mcp_tool_call_succeeded(result):
        return result
    payload = compact_tool_payload(result)
    if not isinstance(payload, dict):
        return result
    marked = dict(payload)
    marked["isError"] = True
    marked.setdefault("ok", False)
    marked.setdefault(
        "error",
        "Tool returned an internal failure payload; do not treat this as successful progress.",
    )
    return replace_mcp_text_payload(result, marked)


def replace_mcp_text_payload(result: Any, payload: dict[str, Any]) -> Any:
    encoded = json.dumps(payload, ensure_ascii=True, default=str)
    if not isinstance(result, dict):
        return payload
    copy = dict(result)
    nested = copy.get("result")
    if isinstance(nested, dict) and ("content" in nested or "structuredContent" in nested):
        copy["result"] = replace_mcp_text_payload(nested, payload)
        if payload.get("isError"):
            copy["isError"] = True
        return copy
    if payload.get("isError"):
        copy["isError"] = True
    if "structuredContent" in copy:
        copy["structuredContent"] = payload
    content = copy.get("content")
    if isinstance(content, list):
        copy["content"] = [{"type": "text", "text": encoded},
                           *[item for item in content if isinstance(item, dict) and item.get("type") != "text"]]
        return copy
    if "structuredContent" in copy:
        return copy
    return payload


def visualizer_attachment_label(frame: dict[str, Any], artifact: dict[str, Any]) -> str:
    visualizer = frame.get("visualizer") or artifact.get("visualizer") or "visualizer"
    source = frame.get("frame_source") or artifact.get("frame_source") or "frame"
    shape = frame.get("shape") or artifact.get("shape")
    shape_text = f" shape={shape}" if shape else ""
    return f"{visualizer}/{source}{shape_text}"


def tool_context_metrics(result: Any) -> dict[str, Any]:
    output = json.dumps(tool_metric_payload(result), ensure_ascii=True, default=str)
    chars = len(output)
    return {
        "model_output_chars": chars,
        "estimated_model_output_tokens": max(1, (chars + 3) // 4),
    }


def tool_metric_payload(result: Any) -> Any:
    if not isinstance(result, dict) or MODEL_ATTACHMENTS_KEY not in result:
        return result
    copy = dict(result)
    copy.pop(MODEL_ATTACHMENTS_KEY, None)
    return copy


def tool_attachment_metrics(attachments: list[dict[str, Any]]) -> dict[str, Any]:
    image_count = 0
    byte_count = 0
    for attachment in attachments:
        if attachment.get("type") != "input_image":
            continue
        image_count += 1
        try:
            byte_count += int(attachment.get("bytes") or 0)
        except (TypeError, ValueError):
            pass
    if not image_count and not byte_count:
        return {}
    return {
        "model_attachment_count": len(attachments),
        "model_image_count": image_count,
        "model_attachment_bytes": byte_count,
    }
