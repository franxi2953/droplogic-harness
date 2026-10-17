from __future__ import annotations

import asyncio
import sys
import types
from types import SimpleNamespace

sys.modules.setdefault("httpx", types.ModuleType("httpx"))

from backend.live_snapshot import LiveSnapshotMixin
from backend.context_builder import build_authoritative_current_state


class FakeLive(LiveSnapshotMixin):
    def __init__(self, plan_result):
        self.live = {}
        self.mcp = SimpleNamespace(running=True)
        self.config = SimpleNamespace(live_state_interval_seconds=1.0, live_scene_interval_seconds=0.1)
        self.plan_result = plan_result
        self.calls = []

    async def safe_dashboard_scene(self, **_kwargs):
        return {
            "available": True,
            "runtime": {"system": {"loaded": True}},
            "state": {},
            "visualizers": {},
            # The scene has no timeline/event index yet.
            "plan": {"frame_count": 2},
        }

    async def safe_tool(self, tool, arguments=None, timeout_seconds=None, via="automatic"):
        self.calls.append((tool, arguments, via))
        if tool == "plan_summary":
            return {"ok": True, "result": self.plan_result}
        return {"ok": True, "result": {}}

    def streamer_snapshots_requested(self):
        return False


async def collect(app, *, force=False):
    return await app.collect_live_snapshot(
        include_state=True,
        include_streamer_frame=False,
        force_plan_refresh=force,
    )


def test_plan_summary_fills_missing_scene_timeline():
    app = FakeLive({
        "available": True,
        "frame_count": 2,
        "events": [
            [0, "INIT", {"frame_span": [0, 0]}],
            [1, "MOVE", {"frame_span": [1, 1]}],
        ],
    })
    snapshot = asyncio.run(collect(app))
    calls = [call for call in app.calls if call[0] == "plan_summary"]
    assert calls == [("plan_summary", {"detail": "full"}, "dashboard_live_poll")]
    assert snapshot["plan"]["plan"]["events"]
    assert snapshot["plan_observation"]["status"] == "fresh"
    assert snapshot["plan_observation"]["complete"] is True


def test_complete_plan_is_reused_without_polling_every_frame():
    app = FakeLive({
        "available": True,
        "frame_count": 1,
        "events": [[0, "INIT", {"frame_span": [0, 0]}]],
    })
    first = asyncio.run(collect(app))
    app.live = first
    app.calls.clear()
    second = asyncio.run(collect(app))
    assert not [call for call in app.calls if call[0] == "plan_summary"]
    assert second["plan_observation"]["status"] == "fresh"


def test_polled_plan_is_current_state_and_not_tool_history():
    live = {
        "updated_at": "2026-10-12T14:00:02Z",
        "runtime": {"system": {"loaded": True}},
        "scene": {"available": True},
        "plan": {
            "plan": {
                "available": True,
                "frame_count": 2,
                "events": [
                    [0, "INIT", {"frame_span": [0, 0]}],
                    [1, "MOVE", {"frame_span": [1, 1]}],
                ],
            },
            "dashboard_live_captured_at": "2026-10-12T14:00:03Z",
        },
        "plan_observation": {
            "status": "fresh",
            "source": "dashboard_live_poll:plan_summary",
            "observed_at": "2026-10-12T14:00:03Z",
            "complete": True,
        },
    }
    state = build_authoritative_current_state([], live)
    plan = state["CURRENT_STATE_ESSENTIAL"]["TIMELINE"]["PLAN"]["value"]
    assert plan["tasks"][-1] == {"action": "move", "frames": [1, 1]}
    assert state["LATEST_TOOL_RESULT"] is None
    assert state["CURRENT_STATE_ESSENTIAL"]["live_observation"]["plan"]["source"] == "dashboard_live_poll:plan_summary"
