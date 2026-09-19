"""Run official Claude Code/Codex CLIs. Tool execution belongs to those CLIs.

The bridge forwards native JSON events, records session IDs and supervises the
process. It never interprets tool arguments or makes a model API request.
"""
from collections import deque
import json
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import threading
import time

from .profiles import harness_for


class NativeEvents:
    def __init__(self, harness, emit, save_session):
        self.harness, self.emit, self.save_session = harness, emit, save_session
        self.final = ""
        self.completed = False
        self.failure = None
        self.messages = set()
        self.last_message = None

    def message(self, text, ident=None):
        if text and (ident is None or ident not in self.messages):
            self.emit("message", {"text": text})
            self.last_message = text
            if ident:
                self.messages.add(ident)

    def accept(self, event):
        # Preserve provider-specific data for diagnosis without inventing usage.
        self.emit("harness_event", {"harness": self.harness, "event": event})
        kind = event.get("type")
        if self.harness == "codex":
            if kind == "thread.started":
                self.save_session(event["thread_id"])
            elif kind == "turn.completed":
                self.completed = True
                self.failure = None  # Native retries may emit error before recovery.
                self.emit("usage", {"harness": "codex", "usage": event.get("usage", {})})
            elif kind in {"turn.failed", "error"}:
                error = event.get("error") or event.get("message") or "Codex turn failed"
                self.failure = error.get("message", str(error)) if isinstance(error, dict) else str(error)
                self.emit("harness_diagnostic", {"harness": "codex", "text": self.failure})
            elif kind in {"item.started", "item.updated", "item.completed"}:
                item = event.get("item", {})
                item_type = item.get("type")
                if kind == "item.completed" and item_type == "agent_message":
                    self.final = item.get("text", "")
                    self.message(self.final, item.get("id"))
                elif kind == "item.completed" and item_type == "reasoning":
                    self.emit("thinking", {"text": item.get("text", "")})
                elif item_type in {"command_execution", "file_change", "mcp_tool_call", "web_search"}:
                    if kind == "item.started":
                        self.emit("tool_started", {"name": item_type, "arguments": item, "id": item.get("id")})
                    elif kind == "item.completed":
                        self.emit("tool_finished", {"name": item_type, "id": item.get("id"),
                                  "ok": item.get("status") != "failed" and item.get("exit_code", 0) in {None, 0},
                                  "text": json.dumps(item, ensure_ascii=False)})
        else:
            if kind == "system" and event.get("subtype") == "init":
                self.save_session(event["session_id"])
            elif kind == "stream_event":
                delta = event.get("event", {}).get("delta", {})
                if delta.get("type") == "text_delta":
                    self.emit("message_delta", {"text": delta.get("text", "")})
                elif delta.get("type") == "thinking_delta":
                    self.emit("thinking_delta", {"text": delta.get("thinking", "")})
            elif kind == "assistant":
                message = event.get("message", {})
                for index, block in enumerate(message.get("content", [])):
                    if block.get("type") == "text":
                        self.message(block.get("text", ""), (message.get("id"), index, block.get("text")))
                    elif block.get("type") == "thinking":
                        self.emit("thinking", {"text": block.get("thinking", "")})
                    elif block.get("type") == "tool_use":
                        self.emit("tool_started", {"name": block.get("name"), "id": block.get("id"),
                                                   "arguments": block.get("input", {})})
            elif kind == "user":
                content = event.get("message", {}).get("content", [])
                for block in content if isinstance(content, list) else []:
                    if block.get("type") == "tool_result":
                        self.emit("tool_finished", {"name": block.get("tool_use_id"), "ok": not block.get("is_error"),
                                                   "text": json.dumps(block.get("content"), ensure_ascii=False)})
            elif kind == "result":
                if event.get("session_id"):
                    self.save_session(event["session_id"])
                self.completed = event.get("subtype") == "success" and not event.get("is_error")
                self.final = event.get("result") or ""
                if not self.completed:
                    self.failure = "; ".join(map(str, event.get("errors", []))) or self.final or event.get("subtype", "Claude turn failed")
                self.emit("usage", {"harness": "claude", "usage": event.get("usage", {}),
                                    "model_usage": event.get("modelUsage", {}),
                                    "estimated_cost_usd": event.get("total_cost_usd")})
            elif kind == "system" and event.get("subtype") == "api_retry":
                self.emit("retry", event)

    def result(self, returncode):
        if returncode or not self.completed or self.failure or not self.final.strip():
            raise RuntimeError(self.failure or f"{self.harness} exited without a successful final result (exit {returncode})")
        if self.last_message != self.final:
            self.message(self.final)
        return self.final


class Harness:
    def __init__(self, profile, workspace, state_dir, permission, emit, save_session,
                 session_id=None, timeout=7200):
        self.profile, self.workspace = profile, Path(workspace)
        self.state_dir, self.permission = Path(state_dir), permission
        self.kind = harness_for(profile)
        if not self.kind:
            raise ValueError("Researcher supports only Claude (anthropic_messages) and Codex (responses)")
        if permission not in {"read", "full"}:
            raise ValueError("Unknown harness permission")
        if session_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", session_id):
            raise ValueError("Invalid native session ID")
        self.session_id, self.timeout = session_id, timeout
        self.emit = emit
        self.events = NativeEvents(self.kind, emit, save_session)

    def command(self, instructions):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        # Do not inherit provider credentials/config from a different harness.
        for key in list(env):
            if key.startswith(("ANTHROPIC_", "OPENAI_", "CODEX_", "CLAUDE_")):
                env.pop(key)
        model, url = self.profile["model"], self.profile["base_url"].rstrip("/")
        effort = self.profile.get("reasoning_effort")
        if self.kind == "codex":
            env["CODEX_HOME"] = str(self.state_dir)
            env["RESEARCHER_MODEL_API_KEY"] = self.profile["api_key"]
            args = ["codex", "exec"]
            if self.session_id:
                args += ["resume"]
            args += ["--json", "--skip-git-repo-check", "--model", model]
            if self.permission == "full":
                args += ["--dangerously-bypass-approvals-and-sandbox"]
            overrides = {
                "model_provider": "researcher",
                "model_providers.researcher.name": "Dashboard researcher",
                "model_providers.researcher.base_url": url,
                "model_providers.researcher.env_key": "RESEARCHER_MODEL_API_KEY",
                "model_providers.researcher.wire_api": "responses",
                "developer_instructions": instructions,
                "approval_policy": "never",
            }
            if self.permission == "read":
                overrides["sandbox_mode"] = "read-only"
            if effort:
                overrides["model_reasoning_effort"] = effort
            for key, value in overrides.items():
                args += ["-c", key + "=" + json.dumps(value)]
            if self.session_id:
                args.append(self.session_id)
            args.append("-")
        else:
            # Anthropic SDK appends /v1/messages; Dashboard profiles include /v1.
            env["ANTHROPIC_BASE_URL"] = url[:-3] if url.endswith("/v1") else url
            env["ANTHROPIC_API_KEY"] = self.profile["api_key"]
            env["CLAUDE_CONFIG_DIR"] = str(self.state_dir)
            env["DISABLE_AUTOUPDATER"] = "1"
            args = ["claude", "--bare", "--print", "--output-format", "stream-json", "--verbose",
                    "--include-partial-messages", "--model", model, "--append-system-prompt", instructions]
            if self.permission == "full":
                args += ["--dangerously-skip-permissions"]
            else:
                args += ["--permission-mode", "dontAsk", "--tools", "Read,Glob,Grep", "--allowedTools", "Read,Glob,Grep"]
            if effort:
                args += ["--effort", effort]
            if self.session_id:
                args += ["--resume", self.session_id]
        return args, env

    def run(self, prompt, instructions, cancel):
        if os.environ.get("RESEARCHER_CONTAINER") != "1" or not Path("/.dockerenv").exists():
            raise RuntimeError("Official harness execution requires the researcher Docker container")
        if os.geteuid() == 0:
            raise RuntimeError("Researcher must run as a non-root container user")
        if cancel.is_set():
            raise InterruptedError("Cancelled")
        args, env = self.command(instructions)
        started = time.monotonic()
        process = subprocess.Popen(args, cwd=self.workspace, env=env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        events = queue.Queue(maxsize=256)
        diagnostics = deque(maxlen=30)

        def stdout():
            try:
                while line := process.stdout.readline(2_000_001):
                    if len(line) > 2_000_000:
                        events.put(("error", "Harness JSON event exceeded 2 MB"))
                        return
                    events.put(("line", line.decode("utf-8", errors="replace")))
            finally:
                events.put(("end", None))

        def stderr():
            while chunk := process.stderr.read1(4096):
                diagnostics.append(chunk.decode("utf-8", errors="replace"))

        def stdin():
            try:
                process.stdin.write(prompt.encode("utf-8"))
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass

        threads = [threading.Thread(target=fn, daemon=True) for fn in (stdout, stderr, stdin)]
        for thread in threads:
            thread.start()
        self.emit("harness_started", {"harness": self.kind, "resumed": bool(self.session_id), "permission": self.permission})
        try:
            ended = False
            while not ended or process.poll() is None:
                if cancel.is_set():
                    raise InterruptedError("Cancelled by user")
                if self.timeout and time.monotonic() - started > self.timeout:
                    raise TimeoutError(f"{self.kind} exceeded researcher.request_timeout_seconds={self.timeout}")
                try:
                    kind, value = events.get(timeout=.1)
                except queue.Empty:
                    continue
                if kind == "end":
                    ended = True
                elif kind == "error":
                    raise RuntimeError(value)
                else:
                    try:
                        event = json.loads(value)
                    except ValueError:
                        raise RuntimeError("Harness returned invalid JSON; inspect its stderr") from None
                    if not isinstance(event, dict):
                        raise RuntimeError("Harness returned a non-object JSON event")
                    self.events.accept(event)
            return self.events.result(process.wait())
        finally:
            # Give the official CLI time to persist cancellation and stop tools.
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            # Release any producer blocked on a full queue after cancellation.
            cleanup_deadline = time.monotonic() + 5
            while any(t.is_alive() for t in threads) and time.monotonic() < cleanup_deadline:
                try:
                    events.get(timeout=.05)
                except queue.Empty:
                    pass
                for thread in threads:
                    thread.join(timeout=.05)
            for stream, thread in ((process.stdout, threads[0]), (process.stderr, threads[1]), (process.stdin, threads[2])):
                if not thread.is_alive():
                    stream.close()
            if diagnostics:
                self.emit("harness_diagnostic", {"harness": self.kind, "text": "".join(diagnostics)[-16000:]})
