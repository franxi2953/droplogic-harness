from __future__ import annotations

import asyncio
import sys
import json
import tempfile
import time
from pathlib import Path
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.modules.setdefault("httpx", types.ModuleType("httpx"))
from backend.live_snapshot import (
    LIVE_TIMELINE_FRAME_SAMPLE_LIMIT,
    LiveSnapshotMixin,
    scene_snapshot_key,
    scene_session_mismatch_fallback_is_fresh,
)


class FakeLiveSnapshot(LiveSnapshotMixin):
    pass


class StreamerSnapshotLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_stage_loop_sends_each_new_real_readback(self) -> None:
        class RunningFourTimes:
            checks = 0

            @property
            def running(self) -> bool:
                self.checks += 1
                return self.checks <= 4

        app = FakeLiveSnapshot()
        app.mcp = RunningFourTimes()
        app.config = SimpleNamespace(mcp=SimpleNamespace(env={
            "DROPLOGIC_DASHBOARD_SCENE_PATH": "/tmp/dashboard_scene.json"}))
        app.live = {"runtime": {"session_id": "current"}}
        app.stage_clients = {object()}
        first = {"session_id": "current", "observed_at": time.time(),
                 "position": {"X": 10, "Y": 20, "Z": 30}}
        second = {**first, "observed_at": first["observed_at"] + 0.001}
        samples = iter((first, first, second, second))
        sent = []

        async def read(_path):
            return next(samples)

        async def broadcast(payload, **_kwargs):
            sent.append(payload["readback"])

        app.read_stage_readback_async = read
        app.broadcast_stage_json = broadcast
        await app.stage_readback_loop()
        self.assertEqual(sent, [first, second])

    async def test_stage_file_read_uses_dedicated_executor(self) -> None:
        app = FakeLiveSnapshot()
        app._poll_task = None
        with tempfile.TemporaryDirectory() as temp_dir:
            stage_path = Path(temp_dir) / "stage_readback.json"
            stage_path.write_text('{"position":{"X":1,"Y":2,"Z":3}}', encoding="utf-8")
            readback = await asyncio.wait_for(app.read_stage_readback_async(stage_path), 0.5)
            self.assertEqual(readback["position"], {"X": 1, "Y": 2, "Z": 3})
            self.assertEqual(app._stage_read_executor._thread_name_prefix, "dashboard-stage-read")
        await app.stop_live_polling()

    async def test_new_live_client_receives_only_fresh_current_stage_readback(self) -> None:
        app = FakeLiveSnapshot()
        app.live = {"runtime": {"session_id": "current"}}
        app._poll_task = None
        sent = []

        async def send(_websocket, message, **_kwargs):
            sent.append(message)

        app.safe_send = send
        with tempfile.TemporaryDirectory() as temp_dir:
            scene_path = Path(temp_dir) / "dashboard_scene.json"
            stage_path = scene_path.with_name("stage_readback.json")
            app.config = SimpleNamespace(mcp=SimpleNamespace(env={
                "DROPLOGIC_DASHBOARD_SCENE_PATH": str(scene_path)}))
            readback = {"session_id": "current", "observed_at": time.time(),
                        "position": {"X": 10, "Y": 20, "Z": 30}}
            stage_path.write_text(json.dumps(readback), encoding="utf-8")
            await app.send_current_stage_readback(object())
            self.assertEqual(sent[0]["readback"], readback)
            stage_path.write_text(json.dumps({**readback, "session_id": "old"}), encoding="utf-8")
            await app.send_current_stage_readback(object())
            self.assertEqual(len(sent), 1)
        await app.stop_live_polling()
        self.assertIsNone(app._stage_read_executor)

    async def test_state_poll_reuses_recent_scene_from_scene_loop(self) -> None:
        app = FakeLiveSnapshot()
        app.config = SimpleNamespace(live_state_interval_seconds=1.0, live_scene_interval_seconds=0.1)
        scene = {"available": True, "session_id": "s",
                 "dashboard_snapshot_mtime": time.time(), "timeline": {"frames": []}}
        app.live = {"runtime": {"session_id": "s"}, "scene": scene, "frames": {}}

        async def unexpected_read(**_kwargs):
            raise AssertionError("recent scene should be reused")

        app.read_dashboard_scene_snapshot_async = unexpected_read
        snapshot = await app.collect_live_snapshot(include_state=False, include_streamer_frame=False,
                                                   prefer_scene_file=True)

        self.assertIs(snapshot["scene"], scene)

    async def test_available_scene_sends_lightweight_state(self) -> None:
        class RunningOnce:
            checks = 0

            @property
            def running(self) -> bool:
                self.checks += 1
                return self.checks == 1

        app = FakeLiveSnapshot()
        app.mcp = RunningOnce()
        app.config = SimpleNamespace(live_state_interval_seconds=1.0, live_frame_interval_seconds=0.05)
        app.live = {}
        app._direct_stream_available = True
        app._streamer_snapshot_clients = set()
        sent = []
        app.collect_live_snapshot = lambda **_kwargs: self._snapshot()
        app.merge_newer_live_frames = lambda live, _previous: live
        app.record_live_temperature_sample = lambda _live: self._snapshot()
        app.broadcast_live_json = lambda message: self._capture(sent, message)

        await app.live_poll_loop()

        self.assertEqual(sent[0]["type"], "live_state")
        self.assertNotIn("scene", sent[0]["live"])
        self.assertEqual(sent[0]["live"]["state"], {"temperature": 27})

    @staticmethod
    async def _snapshot():
        return {"scene": {"available": True, "plan": {"actions": [1]}}, "state": {"temperature": 27}}

    @staticmethod
    async def _capture(sent, message):
        sent.append(message)

    async def test_direct_stream_does_not_repeat_base64_in_live_state(self) -> None:
        class RunningOnce:
            checks = 0

            @property
            def running(self) -> bool:
                self.checks += 1
                return self.checks == 1

        app = FakeLiveSnapshot()
        app.mcp = RunningOnce()
        app.config = SimpleNamespace(live_state_interval_seconds=1.0, live_frame_interval_seconds=0.05)
        app.live = {}
        app._direct_stream_available = True
        app._streamer_snapshot_clients = set()
        sent = []

        async def collect_live_snapshot(**_kwargs):
            return {"frames": {"streamer": {"base64": "encoded-frame"}, "matrix": {"index": 4}}}

        async def broadcast(message):
            sent.append(message)

        app.collect_live_snapshot = collect_live_snapshot
        app.merge_newer_live_frames = lambda live, _previous: live
        app.record_live_temperature_sample = lambda _live: collect_live_snapshot()
        app.broadcast_live_json = broadcast
        await app.live_poll_loop()

        self.assertEqual(app.live["frames"]["streamer"]["base64"], "encoded-frame")
        self.assertNotIn("streamer", sent[0]["live"]["frames"])
        self.assertEqual(sent[0]["live"]["frames"]["matrix"], {"index": 4})

    async def test_direct_stream_skips_unrequested_snapshots(self) -> None:
        class RunningOnce:
            checks = 0

            @property
            def running(self) -> bool:
                self.checks += 1
                return self.checks == 1

        async def fail_collect() -> dict[str, object]:
            raise AssertionError("snapshot should not be captured")

        async def no_sleep(_seconds: float) -> None:
            return None

        app = FakeLiveSnapshot()
        app.mcp = RunningOnce()
        app.config = SimpleNamespace(live_state_interval_seconds=1.0)
        app._direct_stream_available = True
        app._streamer_snapshot_clients = set()
        app.collect_streamer_frame = fail_collect

        with patch("backend.live_snapshot.asyncio.sleep", new=no_sleep):
            await app.streamer_frame_loop()


class LiveSceneMergeTests(unittest.TestCase):
    def test_stage_readback_accepts_only_fresh_current_session_coordinates(self) -> None:
        readback = {"session_id": "current", "observed_at": time.time(),
                    "position": {"X": 10, "Y": 20, "Z": 30}}
        self.assertTrue(FakeLiveSnapshot.valid_stage_readback(readback, "current"))
        self.assertFalse(FakeLiveSnapshot.valid_stage_readback(readback, "old"))
        self.assertFalse(FakeLiveSnapshot.valid_stage_readback(
            {**readback, "observed_at": time.time() - 1}, "current"))
        self.assertFalse(FakeLiveSnapshot.valid_stage_readback(
            {**readback, "observed_at": time.time() - 0.2}, "current"))
        self.assertFalse(FakeLiveSnapshot.valid_stage_readback(
            {**readback, "read_started_at": time.time() - 0.2}, "current"))
        self.assertFalse(FakeLiveSnapshot.valid_stage_readback(
            {**readback, "position": {"X": 10, "Y": 20}}, "current"))

    def test_unchanged_scene_file_is_parsed_once(self) -> None:
        app = FakeLiveSnapshot()
        app.config = SimpleNamespace(mcp=SimpleNamespace(env={}),
                                     live_state_interval_seconds=1.0, live_scene_interval_seconds=0.1)
        app.attach_cartridge_metadata = lambda scene: scene
        app.dashboard_coordinate_mapping = lambda: None
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "dashboard_scene.json"
            path.write_text(json.dumps({"available": True, "session_id": "s", "revision": "r1"}),
                            encoding="utf-8")
            app.config.mcp.env["DROPLOGIC_DASHBOARD_SCENE_PATH"] = str(path)
            with patch("backend.live_snapshot.json.load", wraps=json.load) as load:
                first = app.read_dashboard_scene_snapshot(runtime_session_id="s")
                second = app.read_dashboard_scene_snapshot(runtime_session_id="s")

            self.assertEqual(load.call_count, 1)
            self.assertEqual(first["revision"], second["revision"])

    def test_scene_key_ignores_publisher_timestamp_but_tracks_revision(self) -> None:
        scene = {"session_id": "s", "revision": "r1", "updated_at": 1.0,
                 "frame": {"index": 3, "summary": {"active_mask_sha256": "mask"}}}
        later = {**scene, "updated_at": 2.0}
        changed = {**later, "revision": "r2"}

        self.assertEqual(scene_snapshot_key(scene), scene_snapshot_key(later))
        self.assertNotEqual(scene_snapshot_key(scene), scene_snapshot_key(changed))

    def test_scene_key_ignores_stage_readback_between_unchanged_frames(self) -> None:
        scene = {"session_id": "s", "revision": "r1", "frame": {"index": 3},
                 "state": {"value": {"xy_stage": {"position": {"X": 10, "Y": 20, "Z": 30}}}}}
        moved = {**scene, "state": {"value": {"xy_stage": {
            "position": {"X": 11, "Y": 20, "Z": 30}}}}}
        self.assertEqual(scene_snapshot_key(scene), scene_snapshot_key(moved))

    def test_live_scene_merge_uses_runtime_state_and_visualizers_from_scene(self) -> None:
        scene = {
            "available": True,
            "session_id": "session-1",
            "runtime": {"session_id": "session-1", "system": {"loaded": True}},
            "state": {"value": {"electrode_matrix": {"voltage_status": {"display": "40 V x4"}}}},
            "visualizers": {"streamer": {"available": True}},
        }

        live = FakeLiveSnapshot().merge_live_scene({"runtime": {"session_id": "old"}}, scene)

        self.assertEqual(live["runtime"]["session_id"], "session-1")
        self.assertEqual(live["state"]["value"]["electrode_matrix"]["voltage_status"]["display"], "40 V x4")
        self.assertTrue(live["visualizers"]["streamer"]["available"])


class LiveSceneCompactionTests(unittest.TestCase):
    def test_compacted_scene_keeps_original_frame_count_on_reuse(self) -> None:
        scene = {"timeline": {"frames": [{"index": i} for i in range(160)],
                              "live_frames_compacted": True, "live_frame_count": 1600}}

        self.assertIs(FakeLiveSnapshot().compact_live_scene(scene), scene)
        self.assertEqual(scene["timeline"]["live_frame_count"], 1600)

    def test_heavy_timeline_frames_are_sampled_for_live_scene(self) -> None:
        frames = [
            {
                "index": index,
                "event_id": f"event-{index // 5}",
                "event_type": "move",
                "active_droplet_ids": [index % 7],
                "summary": {
                    "active_count": (index % 4) + 1,
                    "active_mask_sha256": f"active-{index}",
                    "matrix_values_sha256": f"values-{index}",
                    "rows": {"0": [1] * 128},
                },
            }
            for index in range(500)
        ]
        scene = {
            "available": True,
            "frame": {"index": 250, "count": len(frames)},
            "executor": {"current_frame": 251},
            "timeline": {
                "available": True,
                "frame_count": len(frames),
                "detailed_frame_limit": 500,
                "frames": frames,
            },
        }

        compact = FakeLiveSnapshot().compact_live_scene(scene)
        timeline = compact["timeline"]
        compact_frames = timeline["frames"]
        indices = [frame["index"] for frame in compact_frames]

        self.assertLess(len(compact_frames), len(frames))
        self.assertLessEqual(len(compact_frames), LIVE_TIMELINE_FRAME_SAMPLE_LIMIT)
        self.assertTrue(timeline["live_frames_sampled"])
        self.assertEqual(timeline["live_frame_count"], len(frames))
        self.assertEqual(timeline["live_frames_sent"], len(compact_frames))
        self.assertEqual(timeline["live_frames_omitted"], len(frames) - len(compact_frames))
        self.assertEqual(timeline["encoding"], "sampled_compact_frame_index")
        self.assertEqual(timeline["live_frame_lookup"], "exact_index")
        self.assertIn(0, indices)
        self.assertIn(250, indices)
        self.assertIn(499, indices)
        self.assertTrue(all("rows" not in frame.get("summary", {}) for frame in compact_frames))
        self.assertTrue(any(frame.get("summary", {}).get("active_count") for frame in compact_frames))

    def test_small_timeline_is_left_unchanged(self) -> None:
        scene = {
            "available": True,
            "timeline": {
                "available": True,
                "frame_count": 2,
                "frames": [{"index": 0}, {"index": 1}],
            },
        }

        self.assertIs(FakeLiveSnapshot().compact_live_scene(scene), scene)


class SceneSessionFallbackTests(unittest.TestCase):
    def test_session_mismatch_fallback_requires_fresh_snapshot(self) -> None:
        scene = {
            "available": True,
            "session_id": "next-session",
            "dashboard_snapshot_mtime": 1000.0,
        }

        self.assertTrue(
            scene_session_mismatch_fallback_is_fresh(
                scene,
                runtime={
                    "session_id": "old-session",
                    "system": {"loaded": True},
                    "dashboard_live_captured_ts": 999.5,
                },
                runtime_session_id="old-session",
                loop_started_at=999.0,
                max_age_seconds=5.0,
                now=1001.0,
            )
        )

    def test_session_mismatch_fallback_rejects_stale_snapshot(self) -> None:
        scene = {
            "available": True,
            "session_id": "previous-session",
            "dashboard_snapshot_mtime": 990.0,
        }

        self.assertFalse(
            scene_session_mismatch_fallback_is_fresh(
                scene,
                runtime={"session_id": "active-session", "system": {"loaded": True}},
                runtime_session_id="active-session",
                loop_started_at=995.0,
                max_age_seconds=5.0,
                now=1001.0,
            )
        )

    def test_session_mismatch_fallback_rejects_snapshot_older_than_runtime_poll(self) -> None:
        scene = {
            "available": True,
            "session_id": "previous-session",
            "dashboard_snapshot_mtime": 1000.0,
        }

        self.assertFalse(
            scene_session_mismatch_fallback_is_fresh(
                scene,
                runtime={
                    "session_id": "active-session",
                    "system": {"loaded": True},
                    "dashboard_live_captured_ts": 1000.5,
                },
                runtime_session_id="active-session",
                loop_started_at=999.0,
                max_age_seconds=5.0,
                now=1001.0,
            )
        )

    def test_session_mismatch_fallback_rejects_no_system_runtime(self) -> None:
        scene = {
            "available": True,
            "session_id": "next-session",
            "dashboard_snapshot_mtime": 1000.0,
        }

        self.assertFalse(
            scene_session_mismatch_fallback_is_fresh(
                scene,
                runtime={"session_id": "old-session", "system": {"loaded": False}},
                runtime_session_id="old-session",
                loop_started_at=999.0,
                max_age_seconds=5.0,
                now=1001.0,
            )
        )


class LiveSceneSnapshotFileTests(unittest.TestCase):
    def test_read_dashboard_scene_snapshot_rejects_stale_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = f"{temp_dir}/dashboard_scene.json"
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"available": True, "session_id": "session-1"}, handle)

            app = FakeLiveSnapshot()
            app.config = SimpleNamespace(
                live_state_interval_seconds=1.0,
                live_scene_interval_seconds=0.1,
                mcp=SimpleNamespace(env={"DROPLOGIC_DASHBOARD_SCENE_PATH": path}),
            )
            old_time = 1000.0
            import os

            os.utime(path, (old_time, old_time))

            scene = app.read_dashboard_scene_snapshot(runtime_session_id="session-1")

            self.assertFalse(scene["available"])
            self.assertEqual(scene["reason"], "scene_snapshot_stale")
            self.assertGreater(scene["dashboard_snapshot_age_seconds"], scene["dashboard_snapshot_max_age_seconds"])


if __name__ == "__main__":
    unittest.main()
