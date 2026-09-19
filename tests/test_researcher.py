import asyncio
from dataclasses import asdict
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import tomllib
import unittest
from unittest.mock import patch, MagicMock
from types import SimpleNamespace
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from backend.config import CockpitConfig, AiProfile, load_config
from backend.researcher import ResearcherBridge, resolve_settings
from researcher.service import Runtime, handler
from researcher.execution import Execution, TOOLS
from researcher.providers import Provider
from scripts.start_researcher import exported_config, mount_args


class ResearcherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = {"token": "test-token", "profiles": [{"id": "model", "model": "custom-model", "api_key": "private-api-secret", "base_url": "https://custom.invalid/v1", "wire_api": "chat_completions"}], "permissions": ["read", "full"]}
        self.runtime = Runtime(self.config, self.root / "research")
        self.sid = self.runtime.session({"run_id": "run-a"})["session_id"]

    def body(self, tid="task-a", **kwargs):
        return {"task_id": tid, "session_id": self.sid, "run_id": "run-a", "profile_id": "model", "permission": "read", "prompt": "Inspect results", **kwargs}

    def test_persistence_idempotence_and_cross_run_isolation(self):
        self.runtime.submit(self.body())
        self.runtime.submit(self.body())
        self.assertEqual(len(self.runtime.store.query("SELECT * FROM tasks")), 1)
        with self.assertRaises(ValueError):
            self.runtime.submit(self.body(prompt="Different"))
        with self.assertRaises(ValueError):
            self.runtime.submit(self.body("other", run_id="run-b"))
        restart = Runtime(self.config, self.root / "research")
        self.assertEqual(restart.get("/tasks", {})["items"][0]["status"], "queued")

    def test_restart_marks_running_interrupted_without_replay(self):
        self.runtime.submit(self.body())
        with self.runtime.store.connect() as db:
            db.execute("UPDATE tasks SET status='running'")
        restarted = Runtime(self.config, self.root / "research")
        self.assertEqual(restarted.get("/tasks", {})["items"][0]["status"], "interrupted")
        self.assertEqual(restarted.get("/events", {"session_id": [self.sid]})["items"][-1]["kind"], "interrupted")

    def test_cancel_queued_and_terminal_are_stable(self):
        self.runtime.submit(self.body())
        self.assertEqual(self.runtime.cancel("task-a")["status"], "cancelled")
        self.runtime.cancel("task-a")
        events = self.runtime.store.query("SELECT * FROM events WHERE kind='cancelled'")
        self.assertEqual(len(events), 1)

    def test_permissions_enforced_not_just_hidden(self):
        execution = Execution(self.root, "read", threading.Event())
        for name, args in [("write_file", {"path": "bad.txt", "content": "bad"}), ("exec", {"command": "true"}), ("process", {"process_id": "unknown"})]:
            with self.assertRaises(PermissionError):
                execution.call(name, args)
        self.assertFalse((self.root / "bad.txt").exists())
        with self.assertRaises(ValueError):
            self.runtime.submit(self.body(permission="host"))
        with patch.dict(os.environ, {"RESEARCHER_CONTAINER": "0"}):
            full = Execution(self.root, "full", threading.Event())
            with self.assertRaises(RuntimeError):
                full.call("exec", {"command": "true"})

    def test_api_auth_and_public_profiles_never_contain_credentials(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.runtime))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/status"
        with self.assertRaises(HTTPError) as exc:
            urlopen(url)
        self.assertEqual(exc.exception.code, 401)
        exc.exception.close()
        with urlopen(Request(url, headers={"Authorization": "Bearer test-token"})) as response:
            data = response.read().decode()
        self.assertNotIn("private-api-secret", data)
        self.assertNotIn("test-token", data)

    def test_worker_executes_tools_and_persists_final_and_history(self):
        output = self.root / "research" / self.sid / "artifacts" / "table.csv"
        self.runtime.submit(self.body(permission="full"))
        task = self.runtime.store.query("SELECT * FROM tasks")[0]
        with patch("researcher.service.Provider") as mocked:
            mocked.return_value.step.side_effect = [("Creating a table", [{"id": "call-1", "name": "write_file", "arguments": {"path": str(output), "content": "value\n42\n"}}]), ("Table written: artifacts/table.csv", [])]
            self.runtime.run_task(task, threading.Event())
        self.assertEqual(output.read_text(), "value\n42\n")
        self.assertEqual(self.runtime.store.query("SELECT status FROM tasks")[0]["status"], "completed")
        self.runtime.submit(self.body("task-b"))
        task = self.runtime.store.query("SELECT * FROM tasks WHERE id='task-b'")[0]
        with patch("researcher.service.Provider") as mocked:
            mocked.return_value.step.return_value = ("Continued", [])
            self.runtime.run_task(task, threading.Event())
            history = mocked.call_args.args[2]
            self.assertIn("Table written", history[1]["content"])

    def test_accepted_model_is_frozen_and_credentials_are_not_in_task(self):
        self.runtime.submit(self.body())
        task = self.runtime.store.query("SELECT * FROM tasks")[0]
        self.assertNotIn("private-api-secret", task["body"])
        self.runtime.profiles["model"]["model"] = "changed-model"
        self.runtime.submit(self.body())
        with patch("researcher.service.Provider") as mocked:
            mocked.return_value.step.return_value = ("Done", [])
            self.runtime.run_task(task, threading.Event())
            self.assertEqual(mocked.call_args.args[0]["model"], "custom-model")

    def test_terminal_observer_delivers_to_origin_and_deduplicates_after_restart(self):
        cfg = CockpitConfig(runs_dir=str(self.root / "dashboard"), captures_dir=str(self.root / "captures"))
        (Path(cfg.runs_dir) / "run-a").mkdir(parents=True)
        cfg.researcher = resolve_settings({}, self.root, cfg)
        terminal = {"id": "job-a", "run_id": "run-a", "session_id": self.sid, "status": "completed", "result": "Report ready"}
        events, notifications = [], []
        async def record(rid, kind, **fields):
            self.assertEqual(rid, "run-a")
            events.append({"type": kind, **fields})
        async def broadcast(data):
            notifications.append(data)
        app = SimpleNamespace(recorder=SimpleNamespace(run_id="run-b", events_for_run=lambda rid: events), record_for_run=record, broadcast_json=broadcast)
        async def run_observer():
            for _ in range(2):
                bridge = ResearcherBridge(cfg, cfg.runs_dir)
                bridge.request = lambda *args: {"items": [terminal]}
                with patch("backend.researcher.asyncio.sleep", side_effect=asyncio.CancelledError):
                    with self.assertRaises(asyncio.CancelledError):
                        await bridge.observe(app)
        asyncio.run(run_observer())
        self.assertEqual(len(events), 1)
        self.assertEqual(len(notifications), 1)
        self.assertEqual(notifications[0]["run_id"], "run-a")

    def test_provider_protocols_replay_native_tool_blocks(self):
        for wire in ("responses", "anthropic_messages", "chat_completions"):
            with self.subTest(wire=wire):
                profile = {**self.config["profiles"][0], "wire_api": wire}
                agent = Provider(profile, "Analyze", [{"role": "user", "content": "go"}], TOOLS[:2], lambda *a: None)
                if wire == "responses":
                    response = {"output": [{"type": "reasoning", "id": "rs", "encrypted_content": "opaque", "summary": []}, {"type": "function_call", "call_id": "c", "name": "list_files", "arguments": '{"path":"/runs"}'}]}
                elif wire == "anthropic_messages":
                    response = {"content": [{"type": "thinking", "thinking": "summary", "signature": "signature"}, {"type": "tool_use", "id": "c", "name": "list_files", "input": {"path": "/runs"}}]}
                else:
                    response = {"choices": [{"message": {"role": "assistant", "content": "", "reasoning_content": "summary", "tool_calls": [{"id": "c", "type": "function", "function": {"name": "list_files", "arguments": '{"path":"/runs"}'}}]}}]}
                transport = SimpleNamespace(Client=MagicMock(), Timeout=MagicMock())
                with patch("researcher.providers.httpx", transport):
                    transport.Client.return_value.__enter__.return_value.post.return_value = SimpleNamespace(status_code=200, is_error=False, json=lambda: response)
                    text, calls = agent.step()
                self.assertEqual(calls[0]["id"], "c")
                agent.results([("c", "[]")])
                payload = agent.payload()
                serialized = json.dumps(payload)
                self.assertIn("function_call_output" if wire == "responses" else "tool_result" if wire == "anthropic_messages" else "tool_call_id", serialized)
                self.assertIn("opaque" if wire == "responses" else "signature" if wire == "anthropic_messages" else "reasoning_content", serialized)

    def test_export_toml_and_mount_boundaries(self):
        cfg = CockpitConfig(runs_dir=str(self.root / "dashboard"), captures_dir=str(self.root / "captures"))
        cfg.ai.profiles = [AiProfile(id="model", label="Custom", api_key="sensitive", base_url="https://custom.invalid/v1", model="test")]
        cfg.researcher = resolve_settings({}, self.root, cfg)
        data = tomllib.loads(exported_config(cfg, "token-value"))
        self.assertEqual(data["profiles"][0]["api_key"], "sensitive")
        self.assertNotIn("mcp", data)
        args = mount_args(cfg.researcher, self.root / "private.toml")
        specs = args[1::2]
        self.assertEqual(len([s for s in specs if not s.endswith(",readonly")]), 1)
        self.assertTrue(any("target=/runs" in s for s in specs))
        for invalid in [self.root, Path.home(), Path("/")]:
            with self.assertRaises(ValueError):
                resolve_settings({"sources": [{"id": "bad", "path": str(invalid)}]}, self.root, cfg)
        with self.assertRaises(ValueError):
            resolve_settings({"runs_dir": str(self.root / "dashboard" / "shared")}, self.root, cfg)

    def test_file_browser_rejects_traversal_symlinks_and_other_run(self):
        cfg = CockpitConfig(runs_dir=str(self.root / "dashboard"), captures_dir=str(self.root / "captures"))
        (Path(cfg.runs_dir) / "run-a").mkdir(parents=True)
        cfg.researcher = resolve_settings({}, self.root, cfg)
        bridge = ResearcherBridge(cfg, cfg.runs_dir)
        with self.assertRaises(ValueError):
            bridge.file_path({"run_id": ["run-a"], "path": ["../../secret"]})
        with self.assertRaises(ValueError):
            bridge.file_path({"run_id": ["missing"]})
        (Path(cfg.runs_dir) / "run-a" / "escape").symlink_to(self.root)
        with self.assertRaises(ValueError):
            bridge.file_path({"run_id": ["run-a"], "path": ["escape"]})


if __name__ == "__main__":
    unittest.main()
