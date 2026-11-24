import asyncio
import http.client
from dataclasses import asdict
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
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
from backend.researcher import ResearcherBridge, resolve_settings, tools as researcher_tools
from researcher.service import Runtime, handler
from researcher.harness import Harness, NativeEvents
from scripts.start_researcher import (
    DockerCommandError,
    _credential_session_failure,
    _docker_without_credential_helper,
    exported_config,
    mount_args,
    resolve_docker_executable,
)


class ResearcherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = {"token": "test-token", "profiles": [{"id": "model", "model": "custom-model", "api_key": "private-api-secret", "base_url": "https://custom.invalid/v1", "wire_api": "responses"}], "permissions": ["read", "full"]}
        self.runtime = Runtime(self.config, self.root / "research")
        self.sid = self.runtime.session({"run_id": "run-a"})["session_id"]

    def body(self, tid="task-a", **kwargs):
        return {"task_id": tid, "session_id": self.sid, "run_id": "run-a", "profile_id": "model", "permission": "read", "prompt": "Inspect results", **kwargs}

    def test_researcher_tool_contract_explains_goal_completion_handoff(self):
        description = next(item["description"] for item in researcher_tools()
                           if item["name"] == "researcher_submit")
        self.assertIn("dashboard_complete_goal", description)
        self.assertIn("researcher is analyzing", description)

    def test_dashboard_delegation_includes_existing_protocol_notes(self):
        from backend.run_notes import execute

        run_dir = self.root / "dashboard" / "run-a"
        run_dir.mkdir(parents=True)
        execute(run_dir, "run-a", "run_note_write", {"name": "concentrations", "content": "Actual: 8 mM"})
        bridge = ResearcherBridge(SimpleNamespace(researcher={"active_profile": "model", "default_permission": "read"}), run_dir.parent)
        bridge.request = MagicMock(return_value={"session_id": self.sid, "items": []})
        bridge.api = MagicMock(return_value={"task_id": "task-a", "session_id": self.sid})
        app = SimpleNamespace(record_for_run=MagicMock(side_effect=lambda *args, **kwargs: asyncio.sleep(0)))
        asyncio.run(bridge.submit(app, "run-a", "Analyze results", self.sid))
        prompt = bridge.api.call_args.args[3]["prompt"]
        self.assertIn("/sources/dashboard/run-a/notes/", prompt)
        self.assertIn("concentrations.md", prompt)
        self.assertIn("verify measurements against original data", prompt)

    def test_dashboard_delegation_uses_current_compatible_model(self):
        run_dir = self.root / "dashboard" / "run-a"
        run_dir.mkdir(parents=True)
        bridge = ResearcherBridge(SimpleNamespace(researcher={"active_profile": "claude", "default_permission": "read"}), run_dir.parent)
        bridge.api = MagicMock(return_value={"task_id": "task-a", "session_id": self.sid})
        app = SimpleNamespace(
            ai=SimpleNamespace(status=lambda: {"active_profile": "sol", "profiles": [
                {"id": "sol", "wire_api": "responses", "configured": True}]}),
            record_for_run=MagicMock(side_effect=lambda *args, **kwargs: asyncio.sleep(0)),
        )
        asyncio.run(bridge.submit(app, "run-a", "Analyze", self.sid))
        self.assertEqual(bridge.api.call_args.args[3]["profile_id"], "sol")

        app.ai.status = lambda: {"active_profile": "dgx", "profiles": [
            {"id": "dgx", "wire_api": "chat_completions", "configured": True},
            {"id": "gpt-5-6-sol", "wire_api": "responses", "configured": True}]}
        asyncio.run(bridge.submit(app, "run-a", "Analyze", self.sid))
        self.assertEqual(bridge.api.call_args.args[3]["profile_id"], "gpt-5-6-sol")

    def test_docker_diagnostics_distinguish_credential_session_failure(self):
        error = DockerCommandError(
            ["build", "--tag", "researcher", "."], 1,
            stderr="error getting credentials - exit status 1: A specified logon session does not exist.",
        )
        self.assertTrue(_credential_session_failure(error))
        self.assertFalse(_credential_session_failure(DockerCommandError(["info"], 1, stderr="daemon is not running")))

    def test_docker_executable_prefers_path(self):
        with patch("scripts.start_researcher.shutil.which", return_value="/usr/local/bin/docker"):
            self.assertEqual(resolve_docker_executable(), "/usr/local/bin/docker")

    def test_docker_executable_finds_standard_windows_install(self):
        expected = Path(r"C:\Program Files") / "Docker" / "Docker" / "resources" / "bin" / "docker.exe"
        with (
            patch("scripts.start_researcher.shutil.which", return_value=None),
            patch("scripts.start_researcher.sys.platform", "win32"),
            patch.dict("scripts.start_researcher.os.environ", {"ProgramFiles": r"C:\Program Files"}, clear=True),
            patch("scripts.start_researcher.Path.is_file", autospec=True, side_effect=lambda path: path == expected),
        ):
            self.assertEqual(resolve_docker_executable(), str(expected))

    def test_docker_executable_returns_none_when_absent(self):
        with (
            patch("scripts.start_researcher.shutil.which", return_value=None),
            patch("scripts.start_researcher.sys.platform", "darwin"),
        ):
            self.assertIsNone(resolve_docker_executable())

    def test_clean_docker_environment_uses_resolved_executable(self):
        result = SimpleNamespace(returncode=0, stdout="npipe:////./pipe/dockerDesktopLinuxEngine\n", stderr="")
        with patch("scripts.start_researcher.subprocess.run", return_value=result) as run:
            env, config_dir = _docker_without_credential_helper({}, r"C:\Docker\docker.exe")
        self.addCleanup(shutil.rmtree, config_dir, True)
        self.assertEqual(run.call_args.args[0][0], r"C:\Docker\docker.exe")
        self.assertEqual(env["DOCKER_HOST"], "npipe:////./pipe/dockerDesktopLinuxEngine")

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

    def test_persistent_goal_lifecycle_and_prompt_context(self):
        self.assertEqual(self.runtime.goal(self.sid, "run-a")["status"], "none")
        goal = self.runtime.update_goal({"session_id": self.sid, "run_id": "run-a", "action": "set", "text": "Compare all replicates"})
        self.assertEqual(goal["status"], "active")
        self.runtime.submit(self.body())
        mocked = self.run_fake("task-a")
        instructions = mocked.return_value.run.call_args.args[1]
        request = json.loads((Path(self.root) / "research" / self.sid / "workspace" / "researcher_request.json").read_text())
        self.assertEqual(request["goal"]["text"], "Compare all replicates")
        self.assertEqual(instructions, __import__("researcher.guidelines", fromlist=["load_core_researcher_context"]).load_core_researcher_context())
        paused = self.runtime.update_goal({"session_id": self.sid, "run_id": "run-a", "action": "pause"})
        self.assertEqual(paused["status"], "paused")
        completed = self.runtime.update_goal({"session_id": self.sid, "run_id": "run-a", "action": "complete"})
        self.assertEqual(completed["status"], "completed")
        cleared = self.runtime.update_goal({"session_id": self.sid, "run_id": "run-a", "action": "clear"})
        self.assertEqual(cleared["status"], "none")
        self.assertTrue(self.runtime.store.query("SELECT * FROM events WHERE kind='goal_updated'"))

    def test_steer_queues_priority_resume_and_interrupts_only_same_session(self):
        self.runtime.submit(self.body())
        with self.runtime.store.connect() as db:
            db.execute("UPDATE tasks SET status='running' WHERE id='task-a'")
        cancel = threading.Event()
        self.runtime.active_cancel = ("task-a", cancel)
        steered = self.runtime.steer(self.body("task-b", prompt="Focus on the outlier"))
        self.assertEqual(steered["interrupted_task_id"], "task-a")
        self.assertTrue(cancel.is_set())
        queued = self.runtime.store.query("SELECT body,priority FROM tasks WHERE id='task-b'")[0]
        self.assertEqual(queued["priority"], 0)
        self.assertEqual(json.loads(queued["body"])["mode"], "steer")
        task = self.runtime.store.query("SELECT * FROM tasks WHERE id='task-b'")[0]
        with patch("researcher.service.Harness") as mocked:
            mocked.return_value.run.return_value = "continued"
            self.runtime.run_task(task, threading.Event())
        self.assertEqual(mocked.return_value.run.call_args.args[0], "Focus on the outlier")
        request = json.loads((Path(self.root) / "research" / self.sid / "workspace" / "researcher_request.json").read_text())
        self.assertEqual(request["mode"], "steer")

        other = self.runtime.session({"run_id": "run-a"})["session_id"]
        not_cancelled = threading.Event()
        self.runtime.active_cancel = ("task-a", not_cancelled)
        queued = self.runtime.steer({**self.body("task-c", prompt="Independent request"), "session_id": other})
        self.assertIsNone(queued["interrupted_task_id"])
        self.assertFalse(not_cancelled.is_set())
        stored = self.runtime.store.query("SELECT body,priority FROM tasks WHERE id='task-c'")[0]
        self.assertEqual(stored["priority"], 10)
        self.assertEqual(json.loads(stored["body"])["mode"], "queue")

    def test_permissions_enforced_by_native_harness_and_container_gate(self):
        with self.assertRaises(ValueError):
            self.runtime.submit(self.body(permission="host"))
        for wire in ("responses", "anthropic_messages"):
            profile = {**self.config["profiles"][0], "wire_api": wire}
            for permission in ("read", "full"):
                h = Harness(profile, self.root, self.root / wire, permission, lambda *a: None, lambda sid: None)
                args, env = h.command("Analyze")
                self.assertNotIn("private-api-secret", " ".join(args))
                if wire == "responses":
                    self.assertEqual("--dangerously-bypass-approvals-and-sandbox" in args, permission == "full")
                    self.assertEqual('sandbox_mode="read-only"' in args, permission == "read")
                else:
                    self.assertEqual("--dangerously-skip-permissions" in args, permission == "full")
                    if permission == "read":
                        self.assertIn("Read,Glob,Grep", args)
                    self.assertEqual(env["ANTHROPIC_BASE_URL"], "https://custom.invalid")
                with patch.dict(os.environ, {"RESEARCHER_CONTAINER": "0"}):
                    with self.assertRaises(RuntimeError):
                        h.run("Hello", "Rules", threading.Event())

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

    def test_bridge_treats_startup_disconnect_as_retryable_offline_state(self):
        cfg = CockpitConfig(runs_dir=str(self.root / "dashboard"), captures_dir=str(self.root / "captures"))
        cfg.researcher = resolve_settings({}, self.root, cfg)
        private = Path(cfg.researcher["private_dir"])
        private.mkdir(parents=True)
        (private / "token").write_text("test-token")
        bridge = ResearcherBridge(cfg, cfg.runs_dir)
        with patch("backend.researcher.urllib.request.urlopen", side_effect=http.client.RemoteDisconnected("starting")):
            with self.assertRaisesRegex(ValueError, "offline"):
                bridge.request("GET", "/status")

    def run_fake(self, tid, native_id="native-session", answer="Report created"):
        task = self.runtime.store.query("SELECT * FROM tasks WHERE id=?", (tid,))[0]
        with patch("researcher.service.Harness") as mocked:
            def run(prompt, instructions, cancel):
                mocked.call_args.args[5](native_id)
                return answer
            mocked.return_value.run.side_effect = run
            self.runtime.run_task(task, threading.Event())
            return mocked

    def test_native_session_resumes_after_restart_and_switch_bootstraps_history(self):
        self.runtime.submit(self.body(permission="full"))
        first = self.run_fake("task-a")
        self.assertIsNone(first.call_args.kwargs["session_id"])
        self.assertEqual(self.runtime.store.query("SELECT status FROM tasks")[0]["status"], "completed")
        self.runtime = Runtime(self.config, self.root / "research")
        self.runtime.submit(self.body("task-b", permission="full"))
        second = self.run_fake("task-b")
        self.assertEqual(second.call_args.kwargs["session_id"], "native-session")
        self.assertEqual(second.return_value.run.call_args.args[0], "Inspect results")
        # Changing model/endpoint/permissions cannot reuse an incompatible session.
        self.runtime.submit(self.body("task-c", permission="read"))
        third = self.run_fake("task-c", "different-native")
        self.assertIsNone(third.call_args.kwargs["session_id"])
        transcript = third.call_args.args[2] / "previous-conversation.json"
        self.assertIn("Report created", transcript.read_text())
        request = json.loads((Path(self.root) / "research" / self.sid / "workspace" / "researcher_request.json").read_text())
        self.assertEqual(request["previous_conversation_path"], str(transcript))
        self.assertIn("Report created", transcript.read_text())

    def test_accepted_model_is_frozen_and_credentials_are_not_in_task(self):
        self.runtime.submit(self.body())
        task = self.runtime.store.query("SELECT * FROM tasks")[0]
        self.assertNotIn("private-api-secret", task["body"])
        self.runtime.profiles["model"]["model"] = "changed-model"
        self.runtime.submit(self.body())
        mocked = self.run_fake("task-a")
        self.assertEqual(mocked.call_args.args[0]["model"], "custom-model")

    def test_failed_native_turn_is_not_completed_and_secret_is_redacted(self):
        self.runtime.submit(self.body())
        task = self.runtime.store.query("SELECT * FROM tasks")[0]
        with patch("researcher.service.Harness") as mocked:
            mocked.return_value.run.side_effect = RuntimeError("provider failure private-api-secret")
            self.runtime.run_task(task, threading.Event())
        row = self.runtime.store.query("SELECT * FROM tasks")[0]
        self.assertEqual(row["status"], "failed")
        self.assertNotIn("private-api-secret", row["result"])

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

    def test_terminal_observer_records_result_when_publication_fails(self):
        cfg = CockpitConfig(runs_dir=str(self.root / "dashboard"), captures_dir=str(self.root / "captures"))
        cfg.unified_output = True
        (Path(cfg.runs_dir) / "run-a").mkdir(parents=True)
        cfg.researcher = resolve_settings({}, self.root, cfg)
        terminal = {"id": "job-a", "run_id": "run-a", "session_id": self.sid, "status": "completed", "result": "Report ready"}
        events = []
        async def record(rid, kind, **fields):
            events.append({"type": kind, **fields})
        app = SimpleNamespace(recorder=SimpleNamespace(run_id="run-a", events_for_run=lambda rid: events), record_for_run=record, broadcast_json=lambda data: asyncio.sleep(0))
        bridge = ResearcherBridge(cfg, cfg.runs_dir)
        bridge.request = lambda *args: {"items": [terminal]}
        bridge.publish_artifacts = lambda *args: (_ for _ in ()).throw(OSError("broken container link"))
        async def run_observer():
            with patch("backend.researcher.asyncio.sleep", side_effect=asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    await bridge.observe(app)
        asyncio.run(run_observer())
        finished = next(event for event in events if event["type"] == "researcher_task_finished")
        self.assertTrue(finished["ok"])
        self.assertEqual(finished["publication_error"], "broken container link")

    def test_native_events_require_terminal_success_and_preserve_raw_usage(self):
        for kind in ("claude", "codex"):
            events, sessions = [], []
            stream = NativeEvents(kind, lambda k, d: events.append((k, d)), sessions.append)
            if kind == "codex":
                stream.accept({"type": "thread.started", "thread_id": "native"})
                stream.accept({"type": "error", "message": "Temporary failure; native retry"})
                stream.accept({"type": "item.completed", "item": {"type": "agent_message", "text": "Done"}})
                terminal = {"type": "turn.completed", "usage": {"input_tokens": 17, "cached_input_tokens": 12, "output_tokens": 6}}
            else:
                stream.accept({"type": "system", "subtype": "init", "session_id": "native"})
                terminal = {"type": "result", "subtype": "success", "is_error": False, "result": "Done", "usage": {"input_tokens": 17}}
            with self.assertRaises(RuntimeError):
                stream.result(0)
            stream.accept(terminal)
            self.assertEqual(stream.result(0), "Done")
            self.assertEqual(sessions, ["native"])
            self.assertEqual(next(d["usage"] for k, d in events if k == "usage"), terminal["usage"])
            with self.assertRaises(RuntimeError):
                stream.result(1)
        stream = NativeEvents("claude", lambda *a: None, lambda *a: None)
        stream.accept({"type": "result", "subtype": "error_during_execution", "is_error": True, "errors": ["API failed"]})
        with self.assertRaisesRegex(RuntimeError, "API failed"):
            stream.result(0)

    def test_only_claude_and_codex_are_exposed_and_auto_default_skips_dgx(self):
        cfg = CockpitConfig(runs_dir=str(self.root / "dashboard"), captures_dir=str(self.root / "captures"))
        cfg.ai.profiles = [
            AiProfile(id="dgx", label="DGX", model="local", wire_api="chat_completions", api_key="local"),
            AiProfile(id="claude", label="Claude", model="claude", wire_api="anthropic_messages", api_key="key"),
            AiProfile(id="codex", label="Codex", model="gpt", wire_api="responses", api_key="key"),
        ]
        cfg.ai.active_profile = "dgx"
        cfg.researcher = resolve_settings({}, self.root, cfg)
        self.assertEqual(cfg.researcher["active_profile"], "claude")
        exported = tomllib.loads(exported_config(cfg, "token"))
        self.assertEqual([p["id"] for p in exported["profiles"]], ["claude", "codex"])
        self.assertEqual([p["harness"] for p in exported["profiles"]], ["claude", "codex"])
        with self.assertRaisesRegex(ValueError, "Claude"):
            resolve_settings({"active_profile": "dgx"}, self.root, cfg)
        cfg.ai.profiles.append(AiProfile(id="gpt-5-6-sol", label="Sol", model="gpt-5.6-sol",
                                         wire_api="responses", api_key="key"))
        self.assertEqual(resolve_settings({}, self.root, cfg)["active_profile"], "gpt-5-6-sol")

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
