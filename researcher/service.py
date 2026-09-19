"""Persistent local session API and a single scientific agent worker.

This module is launched by Docker only. Dashboard never imports it to execute tools.
"""
import hmac
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import tomllib
from urllib.parse import parse_qs, urlparse
import uuid

from .execution import Execution, TOOLS
from .providers import Provider

TERMINAL = {"completed", "failed", "cancelled", "interrupted"}


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", value):
        raise ValueError("Invalid identifier")
    return value


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / ".researcher.sqlite3"
        with self.connect() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, run_id TEXT, title TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, session_id TEXT, run_id TEXT, status TEXT, body TEXT, created REAL, finished REAL, result TEXT);
            CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, task_id TEXT, kind TEXT, data TEXT, created REAL);
            CREATE INDEX IF NOT EXISTS session_events ON events(session_id, seq);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def query(self, sql, args=()):
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, args)]

    def event(self, session, task, kind, data):
        with self.connect() as db:
            db.execute("INSERT INTO events(session_id,task_id,kind,data,created) VALUES(?,?,?,?,?)",
                       (session, task, kind, json.dumps(data), time.time()))

    def finish(self, task, status, result):
        with self.connect() as db:
            changed = db.execute("UPDATE tasks SET status=?,result=?,finished=? WHERE id=? AND status IN ('running','queued')",
                                 (status, result, time.time(), task["id"])).rowcount
            if changed:
                db.execute("INSERT INTO events(session_id,task_id,kind,data,created) VALUES(?,?,?,?,?)",
                           (task["session_id"], task["id"], status, json.dumps({"text": result}), time.time()))


class Runtime:
    def __init__(self, config, root="/runs"):
        self.config, self.store = config, Store(root)
        self.profiles = {p["id"]: p for p in config.get("profiles", [])}
        self.active_cancel = None
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        for task in self.store.query("SELECT * FROM tasks WHERE status='running'"):
            self.store.finish(task, "interrupted", "Container restarted during this request. Send a new message to continue.")

    def public(self):
        return {"online": True, "profiles": [{"id": p["id"], "label": p.get("label", p["id"]), "model": p.get("model"),
                 "wire_api": p.get("wire_api"), "configured": bool(p.get("api_key") and p.get("base_url") and p.get("model"))} for p in self.profiles.values()],
                "permissions": self.config.get("permissions", ["read", "full"]), "default_profile": self.config.get("active_profile"),
                "default_permission": self.config.get("default_permission", "full")}

    def session(self, body):
        run_id = identifier(body["run_id"])
        sid = uuid.uuid4().hex
        title = str(body.get("title") or "Analysis session")[:150]
        with self.store.connect() as db:
            db.execute("INSERT INTO sessions VALUES(?,?,?,?)", (sid, run_id, title, time.time()))
        folder = self.store.root / sid
        (folder / "workspace").mkdir(parents=True)
        (folder / "artifacts").mkdir()
        (folder / "session.json").write_text(json.dumps({"session_id": sid, "dashboard_run_id": run_id, "title": title}), encoding="utf-8")
        return {"session_id": sid, "run_id": run_id}

    def submit(self, body):
        tid, sid, rid = (identifier(body[k]) for k in ("task_id", "session_id", "run_id"))
        if not self.store.query("SELECT id FROM sessions WHERE id=? AND run_id=?", (sid, rid)):
            raise ValueError("Session does not belong to this dashboard run")
        profile = self.profiles.get(body.get("profile_id"))
        if not profile or not all(profile.get(k) for k in ("api_key", "base_url", "model")):
            raise ValueError("Configure this model's endpoint and API key in config.toml, then restart Docker")
        if body.get("permission") not in self.config.get("permissions", ["read", "full"]):
            raise ValueError("Permission is not allowed by config.toml")
        prompt = str(body.get("prompt", "")).strip()
        if not prompt or len(prompt) > 100000:
            raise ValueError("Prompt must contain 1–100000 characters")
        normalized = {k: body[k] for k in ("task_id", "session_id", "run_id", "profile_id", "permission")}
        normalized["prompt"] = prompt
        with self.store.connect() as db:
            old = db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
            if old:
                old_body = json.loads(old["body"])
                old_body.pop("effective_profile", None)
                if old_body != normalized:
                    raise ValueError("Task ID already used for another request")
                return {"task_id": tid, "status": old["status"], "session_id": sid}
            normalized["effective_profile"] = {k: v for k, v in profile.items() if k not in {"api_key", "api_key_env", "api_key_id"}}
            encoded = json.dumps(normalized, sort_keys=True)
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?)", (tid, sid, rid, "queued", encoded, time.time(), None, None))
            db.execute("INSERT INTO events(session_id,task_id,kind,data,created) VALUES(?,?,?,?,?)", (sid, tid, "prompt", encoded, time.time()))
        return {"task_id": tid, "session_id": sid, "status": "queued"}

    def cancel(self, tid):
        with self.lock:
            if self.active_cancel and self.active_cancel[0] == tid:
                self.active_cancel[1].set()
                return {"status": "cancel_requested"}
            rows = self.store.query("SELECT * FROM tasks WHERE id=?", (identifier(tid),))
            if not rows:
                raise ValueError("Task not found")
            if rows[0]["status"] == "queued":
                self.store.finish(rows[0], "cancelled", "Cancelled before execution")
            return {"status": self.store.query("SELECT status FROM tasks WHERE id=?", (tid,))[0]["status"]}

    def worker(self):
        while not self.stopping.wait(.25):
            with self.lock:
                rows = self.store.query("SELECT * FROM tasks WHERE status='queued' ORDER BY created,rowid LIMIT 1")
                if not rows:
                    continue
                task = rows[0]
                cancel = threading.Event()
                self.active_cancel = (task["id"], cancel)
                with self.store.connect() as db:
                    db.execute("UPDATE tasks SET status='running' WHERE id=?", (task["id"],))
            try:
                self.run_task(task, cancel)
            finally:
                with self.lock:
                    self.active_cancel = None

    def run_task(self, task, cancel):
        body = json.loads(task["body"])
        sid, tid = task["session_id"], task["id"]
        folder = self.store.root / sid
        def emit(kind, data):
            # Scrub configured credentials before persistence or display.
            encoded = json.dumps(data)
            for profile in self.profiles.values():
                secret = profile.get("api_key", "")
                if len(secret) > 4:
                    encoded = encoded.replace(secret, "[redacted]")
            self.store.event(sid, tid, kind, json.loads(encoded))
        execution = Execution(folder / "workspace", body["permission"], cancel, self.config.get("exec_timeout", 600))
        status, result = "failed", "Request failed"
        try:
            emit("started", {"profile_id": body["profile_id"], "permission": body["permission"]})
            history = []
            for previous in self.store.query("SELECT * FROM tasks WHERE session_id=? AND finished IS NOT NULL ORDER BY created,rowid", (sid,)):
                history.extend([{"role": "user", "content": json.loads(previous["body"])["prompt"]},
                                {"role": "assistant", "content": f"[{previous['status']}] {previous['result'] or ''}"}])
            history.append({"role": "user", "content": body["prompt"]})
            system = f"""You are the DropLogic scientific analysis agent. Work on the user's scientific question using the container tools.
Dashboard run: {task['run_id']}. Current workspace: {folder / 'workspace'}. Publish reports, figures, CSV and code in {folder / 'artifacts'}.
Experiment files are mounted read-only under /sources/dashboard/{task['run_id']} and /sources/captures (and any configured extra sources).
All analysis sessions and their outputs are accessible under /runs. You may inspect previous runs when useful; label which experiment each result describes.
You have {body['permission']} tool permissions. Full mode allows any shell/Python command INSIDE this container and writes to all /runs sessions.
Never change original measurements. Mounted source folders are live, so distinguish incomplete experiments. Do not invent measurements or claim an analysis succeeded without evidence.
Use numpy, scipy, pandas, matplotlib, Pillow, scikit-image, sklearn, reportlab and pypdf as needed. Produce readable plots and PDF reports when requested.
For long commands, poll process until exit before declaring completion. Final response must summarize findings, limitations, and relative artifact paths.
Persistent conversation records final responses between turns; retain methods/intermediate results in workspace files. Read these when resuming.
Never put credentials or secrets in outputs. Report missing data or tool failures explicitly."""
            tools = TOOLS if body["permission"] == "full" else TOOLS[:2]
            profile = {**body.get("effective_profile", self.profiles[body["profile_id"]]), "api_key": self.profiles[body["profile_id"]]["api_key"]}
            provider = Provider(profile, system, history, tools, emit)
            for _ in range(int(self.config.get("max_rounds", 80))):
                if cancel.is_set():
                    raise InterruptedError("Cancelled by user")
                text, calls = provider.step()
                if cancel.is_set():
                    raise InterruptedError("Cancelled by user")
                if text:
                    emit("message", {"text": text})
                if not calls:
                    if any(p["process"].poll() is None for p in execution.processes.values()):
                        raise RuntimeError("Agent ended while a command was still running; stopped remaining processes")
                    if not text.strip():
                        raise RuntimeError("Model returned an empty final response")
                    status, result = "completed", text
                    break
                results = []
                for call in calls:
                    emit("tool_started", {"name": call["name"], "arguments": call["arguments"]})
                    try:
                        args = json.loads(call["arguments"]) if isinstance(call["arguments"], str) else call["arguments"]
                        output = execution.call(call["name"], args)
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        output = {"error": str(exc)}
                    encoded = json.dumps(output, ensure_ascii=False)[:35000]
                    emit("tool_finished", {"name": call["name"], "text": encoded, "ok": not (isinstance(output, dict) and "error" in output)})
                    results.append((call["id"], encoded))
                provider.results(results)
            else:
                raise RuntimeError("Tool round limit reached; send a new message to continue")
        except InterruptedError:
            status, result = "cancelled", "Cancelled by user"
        except Exception as exc:
            status, result = ("cancelled", "Cancelled by user") if cancel.is_set() else ("failed", str(exc))
        finally:
            execution.close()
            for profile in self.profiles.values():
                secret = profile.get("api_key", "")
                if len(secret) > 4:
                    result = result.replace(secret, "[redacted]")
            self.store.finish(task, status, result)

    def get(self, path, query):
        if path == "/status":
            return self.public()
        if path == "/sessions":
            return {"items": self.store.query("SELECT * FROM sessions WHERE run_id=? ORDER BY created", (identifier(query["run_id"][0]),))}
        if path == "/tasks":
            columns = "SELECT id,session_id,run_id,status,created,finished,result FROM tasks"
            if query.get("run_id"):
                return {"items": self.store.query(columns + " WHERE run_id=? ORDER BY created DESC", (identifier(query["run_id"][0]),))}
            return {"items": self.store.query(columns + " ORDER BY created DESC")}
        if path == "/events":
            sid = identifier(query["session_id"][0])
            rows = self.store.query("SELECT * FROM events WHERE session_id=? AND seq>? ORDER BY seq LIMIT 200", (sid, int(query.get("after", [0])[0])))
            for r in rows:
                r["data"] = json.loads(r["data"])
            return {"items": rows}
        raise ValueError("Unknown endpoint")


def handler(runtime):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, payload):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_request(self):
            if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + runtime.config["token"]):
                self.respond(401, {"error": "Unauthorized"})
                return
            try:
                url = urlparse(self.path)
                if self.command == "GET":
                    result = runtime.get(url.path, parse_qs(url.query))
                else:
                    size = int(self.headers.get("Content-Length", 0))
                    if size < 1 or size > 150000:
                        raise ValueError("Invalid request size")
                    body = json.loads(self.rfile.read(size))
                    if url.path == "/sessions":
                        result = runtime.session(body)
                    elif url.path == "/tasks":
                        result = runtime.submit(body)
                    elif url.path == "/cancel":
                        result = runtime.cancel(body["task_id"])
                    else:
                        raise ValueError("Unknown endpoint")
                self.respond(200, result)
            except (ValueError, KeyError, TypeError) as exc:
                self.respond(400, {"error": str(exc)})
            except Exception:
                self.respond(500, {"error": "Researcher service error; inspect container logs"})
        do_GET = handle_request
        do_POST = handle_request
    return Handler


def main():
    if os.environ.get("RESEARCHER_CONTAINER") != "1" or not Path("/.dockerenv").exists():
        raise SystemExit("Start this service with the Researcher Docker launcher")
    with open("/config/config.toml", "rb") as f:
        config = tomllib.load(f)
    runtime = Runtime(config)
    threading.Thread(target=runtime.worker, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8790), handler(runtime)).serve_forever()


if __name__ == "__main__":
    main()
