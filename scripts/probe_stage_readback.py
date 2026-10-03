"""Measure real dashboard stage readback delivery without moving hardware."""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

import websockets


async def probe(host: str, port: int, seconds: float, start_mcp: bool,
                runtime_status: bool, load_boxmini: bool, small_move: bool, stop_mcp: bool) -> None:
    async with websockets.connect(f"ws://{host}:{port + 1}/ws", max_size=None) as control:
        initial = json.loads(await asyncio.wait_for(control.recv(), 5))
        print(json.dumps({"initial_status": initial.get("status", {})}, default=str))
        if start_mcp and not initial.get("status", {}).get("mcp", {}).get("running"):
            await control.send(json.dumps({"type": "start_mcp"}))
            while True:
                message = json.loads(await asyncio.wait_for(control.recv(), 30))
                if message.get("type") == "status":
                    print(json.dumps({"mcp_running": message.get("status", {}).get("mcp", {}).get("running")}))
                    break
        if stop_mcp:
            await control.send(json.dumps({"type": "stop_mcp"}))
            while True:
                message = json.loads(await asyncio.wait_for(control.recv(), 30))
                if message.get("type") == "status":
                    print(json.dumps({"mcp_running": message.get("status", {}).get("mcp", {}).get("running")}))
                    return
        if runtime_status:
            await control.send(json.dumps({"type": "mcp_tool", "tool": "runtime_status",
                                           "arguments": {"detail": "full"}}))
            while True:
                message = json.loads(await asyncio.wait_for(control.recv(), 30))
                if message.get("type") == "tool_result" and message.get("event", {}).get("tool") == "runtime_status":
                    result = (message.get("result") or {}).get("structuredContent", {}).get("result", {})
                    print(json.dumps({"runtime_status": {"session_id": result.get("session_id"),
                                                         "loaded": result.get("system", {}).get("loaded"),
                                                         "queues": result.get("system", {}).get("queues"),
                                                         "last_error": result.get("last_error")}}, default=str)[:6000])
                    break
        if load_boxmini:
            await control.send(json.dumps({"type": "mcp_tool", "tool": "load_system",
                                           "arguments": {"system": "boxmini", "reset_matrix": False}}))
            while True:
                message = json.loads(await asyncio.wait_for(control.recv(), 120))
                if message.get("type") == "tool_result" and message.get("event", {}).get("tool") == "load_system":
                    result = message.get("result") or {}
                    structured = result.get("structuredContent", {}).get("result", {})
                    print(json.dumps({"load_boxmini": {"ok": message.get("event", {}).get("ok"),
                                                       "system": structured.get("system"),
                                                       "error": message.get("event", {}).get("error")}}, default=str))
                    break
        async with websockets.connect(f"ws://{host}:{port + 2}/live", max_size=None) as live:
            if small_move:
                readback = json.loads(Path("runtime/stage_readback.json").read_text(encoding="utf-8"))
                start = readback["position"]
                if time.time() - readback["observed_at"] > 0.5 or not (100 <= start["X"] <= 107800):
                    raise RuntimeError(f"Expected fresh stage with room for a bounded X move: {readback}")

                async def move_to(x: int) -> None:
                    target = {**start, "X": x}
                    sent_at = time.time()
                    await control.send(json.dumps({"type": "mcp_tool", "tool": "move_stage",
                                                   "arguments": {"position": target, "wait_for_queue": False,
                                                                 "wait_for_completion": False}}))
                    first_changed = None
                    while time.time() - sent_at < 10:
                        message = json.loads(await asyncio.wait_for(live.recv(), 10))
                        if message.get("type") != "stage_readback":
                            continue
                        sample = message["readback"]
                        if sample.get("session_id") != readback["session_id"]:
                            continue
                        if sample["position"]["X"] != start["X"] and first_changed is None:
                            first_changed = sample
                            print(json.dumps({"first_changed_x": sample["position"]["X"],
                                              "command_to_first_read_ms": round((time.time() - sent_at) * 1000, 2),
                                              "readback_to_ws_ms": round((time.time() - sample["observed_at"]) * 1000, 2)}))
                        if abs(sample["position"]["X"] - x) <= 2:
                            print(json.dumps({"target_x": x, "readback_x": sample["position"]["X"],
                                              "command_to_target_ms": round((time.time() - sent_at) * 1000, 2)}))
                            return
                    raise TimeoutError(f"No readback at X={x}")

                try:
                    await move_to(start["X"] + 100)
                finally:
                    await move_to(start["X"])
                return
            deadline = time.monotonic() + seconds
            samples = []
            while time.monotonic() < deadline:
                try:
                    message = json.loads(await asyncio.wait_for(live.recv(), min(0.5, deadline - time.monotonic())))
                except asyncio.TimeoutError:
                    continue
                if message.get("type") != "stage_readback":
                    continue
                readback = message["readback"]
                samples.append({
                    "position": readback.get("position"),
                    "session_id": readback.get("session_id"),
                    "age_ms": round((time.time() - readback["observed_at"]) * 1000, 2),
                })
            print(json.dumps({"readback_count": len(samples), "samples": samples[-20:]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--start-mcp", action="store_true")
    parser.add_argument("--runtime-status", action="store_true")
    parser.add_argument("--load-boxmini", action="store_true")
    parser.add_argument("--small-move", action="store_true")
    parser.add_argument("--stop-mcp", action="store_true")
    args = parser.parse_args()
    asyncio.run(probe(args.host, args.port, args.seconds, args.start_mcp,
                      args.runtime_status, args.load_boxmini, args.small_move, args.stop_mcp))
