from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import websockets
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend.config import load_config
    from backend.server import CockpitApp, MCP_STATEFUL_EXECUTION_TOOLS, start_http_server
    from backend.tool_payloads import mcp_tool_call_succeeded, canonical_tool_payload, mcp_content_blocks
    from backend.agent_tools import REPORT_GENERATE_TOOL, report_tools, annotate_tool_catalog, filter_agent_tools
    from backend.long_term_memory import execute as execute_long_term_memory, is_memory_tool, redact_event_payload, tools as long_term_memory_tools
    from backend.reporting import generate_run_report
else:
    from .config import load_config
    from .server import CockpitApp, MCP_STATEFUL_EXECUTION_TOOLS, start_http_server
    from .tool_payloads import mcp_tool_call_succeeded, canonical_tool_payload, mcp_content_blocks
    from .agent_tools import REPORT_GENERATE_TOOL, report_tools, annotate_tool_catalog, filter_agent_tools
    from .long_term_memory import execute as execute_long_term_memory, is_memory_tool, redact_event_payload, tools as long_term_memory_tools
    from .reporting import generate_run_report


INSTRUCTIONS = """
DropLogic Harness MCP proxy.

Use the exposed DropLogic tools normally. This proxy forwards calls to the real
DropLogic MCP server, records the run, and renders the matrix/streamer visualizers
in the Harness browser. In Harness mode, OpenCV visualizer windows are disabled;
use execution_status_summary and visualizer_frame for visual feedback. A bounded
LONG_TERM_MEMORY scratchpad is available through long_term_memory_edit. It is
isolated to the current Harness session/run, attached before CURRENT_STATE on
every model turn, not cached, and limited to 1,000 estimated tokens. Use it only for important
durable facts, decisions, preferences, or stable constraints that future turns
should recover to keep focus. Remove entries when they stop mattering so stale
memories do not pull focus. Pass the revision from the latest memory block to
replace it; empty content clears it. Live state and newer user instructions
take precedence.
""".strip()


async def ensure_mcp_started(app: CockpitApp) -> bool:
    if app.mcp.running:
        return False
    await app.mcp.start()
    app.ensure_live_polling()
    app.now = "MCP server running through cockpit proxy"
    await app.record_mcp_connection_event(via="cockpit_proxy", tool="start")
    await app.record("mcp_started", command=app.mcp.command_line(), via="cockpit_proxy")
    return True


def as_call_tool_result(result: Any) -> types.CallToolResult:
    payload = canonical_tool_payload(result)
    content = mcp_content_blocks(result)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=True, separators=(",", ":"))),
                 *[block for block in content if block.get("type") == "image"]],
        structuredContent=payload if isinstance(payload, dict) else None,
        isError=not mcp_tool_call_succeeded(result),
    )


def error_result(message: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)],
        isError=True,
    )


async def run_proxy(config_path: str | None = None) -> None:
    config = load_config(config_path)
    app = CockpitApp(config)
    await app.record("cockpit_proxy_started", host=config.host, port=config.port)

    server = Server(
        "DropLogic Harness",
        version="0.1.0",
        instructions=INSTRUCTIONS,
        website_url=f"http://{config.host}:{config.port}",
    )

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        await ensure_mcp_started(app)
        result = await app.mcp.list_tools()
        await app.record_mcp_connection_event(via="cockpit_proxy", tool="list_tools")
        tools = [types.Tool.model_validate(item) for item in
                 filter_agent_tools(annotate_tool_catalog(result.get("tools", [])))]
        tools.extend(types.Tool.model_validate(item) for item in report_tools())
        tools.extend(types.Tool.model_validate(item) for item in long_term_memory_tools())
        return tools

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        if is_memory_tool(name):
            call_event = await app.record(
                "dashboard_tool_call", tool=name,
                arguments=redact_event_payload(arguments), via="cockpit_proxy",
            )
            try:
                result = await asyncio.to_thread(execute_long_term_memory, app.long_term_memory, name, arguments)
            except (ValueError, OSError, UnicodeError) as exc:
                result = {"ok": False, "error": str(exc)}
            await app.record("dashboard_tool_result", tool=name, ok=result.get("ok", False),
                             result=redact_event_payload(result),
                             call_event_id=call_event.get("t"), via="cockpit_proxy")
            return as_call_tool_result(result)

        mcp_auto_started = await ensure_mcp_started(app)
        actual_name = name
        actual_arguments = arguments
        routed_tool = False
        if name == "temperature_hold" and app.should_background_temperature_hold(arguments):
            actual_name = "start_temperature_routine"
            actual_arguments = app.temperature_hold_as_routine_arguments(arguments)
            routed_tool = True
        call_event = await app.record(
            "mcp_tool_call",
            tool=name,
            arguments=arguments,
            via="cockpit_proxy",
            **(
                {
                    "dashboard_actual_tool": actual_name,
                    "dashboard_actual_arguments": actual_arguments,
                }
                if routed_tool
                else {}
            ),
        )
        try:
            if name == REPORT_GENERATE_TOOL:
                result = generate_run_report(app.recorder.run_dir, app.recorder.run_id)
            elif mcp_auto_started and actual_name in MCP_STATEFUL_EXECUTION_TOOLS:
                result = app.mcp_runtime_restarted_result(actual_name, via="cockpit_proxy")
            else:
                guard_result = await app.mcp_health_guard_result(
                    actual_name,
                    via="cockpit_proxy",
                    arguments=actual_arguments,
                )
                if guard_result is not None:
                    result = guard_result
                elif actual_name == "verify_droplets":
                    result = await app.call_verify_droplets_observed(
                        actual_arguments,
                        source="cockpit_proxy",
                        call_event_id=call_event.get("t"),
                    )
                else:
                    result = await app.mcp.call_tool(
                        actual_name,
                        actual_arguments,
                        read_timeout_seconds=app.dashboard_user_tool_timeout_seconds(
                            actual_name,
                            actual_arguments,
                        ),
                    )
            if routed_tool:
                result = app.annotate_routed_tool_result(result, name, actual_name)
            ok = mcp_tool_call_succeeded(result)
            event_result, _, _ = app.prepare_visual_tool_result_for_model(
                actual_name, actual_arguments, result, attach_for_model=False,
            )
            await app.record(
                "mcp_tool_result",
                tool=name,
                ok=ok,
                result=event_result,
                call_event_id=call_event.get("t"),
                via="cockpit_proxy",
                **(
                    {
                        "dashboard_actual_tool": actual_name,
                        "dashboard_actual_arguments": actual_arguments,
                    }
                    if routed_tool
                    else {}
                ),
            )
            app.maybe_start_melting_curve_monitor(
                actual_name,
                result,
                call_event_id=call_event.get("t"),
                via="cockpit_proxy",
            )
            return as_call_tool_result(result)
        except Exception as exc:
            await app.record(
                "mcp_tool_result",
                level="error",
                tool=name,
                ok=False,
                error=str(exc),
                call_event_id=call_event.get("t"),
                via="cockpit_proxy",
                **(
                    {
                        "dashboard_actual_tool": actual_name,
                        "dashboard_actual_arguments": actual_arguments,
                    }
                    if routed_tool
                    else {}
                ),
            )
            return error_result(str(exc))

    httpd = None
    ws_server = None
    live_ws_server = None
    try:
        app.researcher.start(app)
        mcp_env = getattr(getattr(config, "mcp", None), "env", {}) or {}
        httpd = start_http_server(config.host, config.port, app.recorder.runs_dir, captures_dir=getattr(config, "captures_dir", None), researcher=app.researcher, mjpeg_port=int(mcp_env.get("DROPLOGIC_MJPEG_PORT", os.environ.get("DROPLOGIC_MJPEG_PORT", "8791"))))
        ws_port = config.port + 1
        live_ws_port = config.port + 2
        ws_server = await websockets.serve(
            app.handle_ws,
            config.host,
            ws_port,
            max_size=None,
        )
        live_ws_server = await websockets.serve(
            app.handle_live_ws,
            config.host,
            live_ws_port,
            max_size=None,
        )
        await ensure_mcp_started(app)
        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options(),
            )
    finally:
        if app.researcher.task is not None:
            app.researcher.task.cancel()
            await asyncio.gather(app.researcher.task, return_exceptions=True)
        await app.stop_live_polling()
        await app.mcp.stop()
        for active_server in (ws_server, live_ws_server):
            if active_server is not None:
                active_server.close()
        for active_server in (ws_server, live_ws_server):
            if active_server is not None:
                await active_server.wait_closed()
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the DropLogic Harness MCP proxy.")
    parser.add_argument("--config", help="Path to dashboard configuration (TOML or JSON).")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    try:
        asyncio.run(run_proxy(args.config))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
