"""Persistent local session API and a single scientific agent worker.

This module is launched by Docker only. Harness never imports it to execute tools.
"""
import hmac
import hashlib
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

from .guidelines import load_core_researcher_context
from .harness import Harness
from .profiles import supported_profiles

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
            CREATE TABLE IF NOT EXISTS native_sessions(session_id TEXT PRIMARY KEY, fingerprint TEXT, native_id TEXT);
            CREATE TABLE IF NOT EXISTS goals(session_id TEXT PRIMARY KEY, text TEXT NOT NULL, status TEXT NOT NULL, updated REAL NOT NULL);
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(tasks)")}
            if "priority" not in columns:
                db.execute("ALTER TABLE tasks ADD COLUMN priority INTEGER NOT NULL DEFAULT 10")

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
        self.profiles = {p["id"]: p for p in supported_profiles(config.get("profiles", []))}
        self.active_cancel = None
        self.steer_requests = set()
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        for task in self.store.query("SELECT * FROM tasks WHERE status='running'"):
            self.store.finish(task, "interrupted", "Container restarted during this request. Send a new message to continue.")

    def public(self):
        return {"online": True, "profiles": [{"id": p["id"], "label": p.get("label", p["id"]), "model": p.get("model"),
                 "wire_api": p.get("wire_api"), "harness": p["harness"], "configured": bool(p.get("api_key") and p.get("base_url") and p.get("model"))} for p in self.profiles.values()],
                "permissions": self.config.get("permissions", ["read", "full"]), "default_profile": self.config.get("active_profile"),
                "default_permission": self.config.get("default_permission", "full")}

    def configure(self, body):
        """Update credentials for future requests without cancelling a task."""
        profiles = body.get("profiles")
        if not isinstance(profiles, list) or any(not isinstance(p, dict) for p in profiles):
            raise ValueError("profiles must be a list of model profiles")
        permissions = body.get("permissions", self.config.get("permissions", ["read", "full"]))
        if not permissions or set(permissions) - {"read", "full"}:
            raise ValueError("Invalid permissions")
        selected = {p["id"]: p for p in supported_profiles(profiles)}
        with self.lock:
            self.profiles = selected
            self.config = {**self.config, **{k: body[k] for k in
                ("active_profile", "default_permission", "request_timeout_seconds") if k in body},
                "permissions": permissions}
        return {"ok": True}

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

    def session_owned(self, sid, rid=None):
        sid = identifier(sid)
        rows = self.store.query("SELECT id,run_id FROM sessions WHERE id=?", (sid,))
        if not rows or (rid is not None and rows[0]["run_id"] != identifier(rid)):
            raise ValueError("Session does not belong to this dashboard run")
        return rows[0]

    def goal(self, sid, rid=None):
        self.session_owned(sid, rid)
        rows = self.store.query("SELECT text,status,updated FROM goals WHERE session_id=?", (sid,))
        return rows[0] if rows else {"text": "", "status": "none", "updated": None}

    def update_goal(self, body):
        sid = identifier(body["session_id"])
        self.session_owned(sid, body["run_id"])
        action = str(body.get("action") or "").strip().lower()
        current = self.goal(sid)
        now = time.time()
        if action == "set":
            text = str(body.get("text") or "").strip()
            if not text or len(text) > 20000:
                raise ValueError("Goal must contain 1–20000 characters")
            status = "active"
            with self.store.connect() as db:
                db.execute("INSERT INTO goals VALUES(?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET text=excluded.text,status=excluded.status,updated=excluded.updated",
                           (sid, text, status, now))
        elif action in {"pause", "resume", "complete"}:
            if current["status"] == "none":
                raise ValueError("Set a goal before changing its status")
            status = {"pause": "paused", "resume": "active", "complete": "completed"}[action]
            text = current["text"]
            with self.store.connect() as db:
                db.execute("UPDATE goals SET status=?,updated=? WHERE session_id=?", (status, now, sid))
        elif action == "clear":
            text, status = "", "none"
            with self.store.connect() as db:
                db.execute("DELETE FROM goals WHERE session_id=?", (sid,))
        else:
            raise ValueError("Unknown goal action")
        result = {"text": text, "status": status, "updated": now}
        self.store.event(sid, "goal", "goal_updated", {"action": action, **result})
        return result

    def submit(self, body):
        tid, sid, rid = (identifier(body[k]) for k in ("task_id", "session_id", "run_id"))
        if not self.store.query("SELECT id FROM sessions WHERE id=? AND run_id=?", (sid, rid)):
            raise ValueError("Session does not belong to this dashboard run")
        profile = self.profiles.get(body.get("profile_id"))
        if not profile or not all(profile.get(k) for k in ("api_key", "base_url", "model")):
            raise ValueError("Select a configured Claude/Anthropic or Codex/Responses profile, then restart Docker")
        if body.get("permission") not in self.config.get("permissions", ["read", "full"]):
            raise ValueError("Permission is not allowed by config.toml")
        prompt = str(body.get("prompt", "")).strip()
        if not prompt or len(prompt) > 100000:
            raise ValueError("Prompt must contain 1–100000 characters")
        mode = str(body.get("mode") or "queue")
        if mode not in {"queue", "steer"}:
            raise ValueError("Unknown request mode")
        normalized = {k: body[k] for k in ("task_id", "session_id", "run_id", "profile_id", "permission")}
        normalized["mode"] = mode
        normalized["prompt"] = prompt
        with self.store.connect() as db:
            old = db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
            if old:
                old_body = json.loads(old["body"])
                old_body.pop("effective_profile", None)
                old_body.setdefault("mode", "queue")
                if old_body != normalized:
                    raise ValueError("Task ID already used for another request")
                return {"task_id": tid, "status": old["status"], "session_id": sid}
            normalized["effective_profile"] = {k: v for k, v in profile.items() if k not in {"api_key", "api_key_env", "api_key_id"}}
            encoded = json.dumps(normalized, sort_keys=True)
            priority = 0 if mode == "steer" else 10
            db.execute("INSERT INTO tasks(id,session_id,run_id,status,body,created,finished,result,priority) VALUES(?,?,?,?,?,?,?,?,?)",
                       (tid, sid, rid, "queued", encoded, time.time(), None, None, priority))
            db.execute("INSERT INTO events(session_id,task_id,kind,data,created) VALUES(?,?,?,?,?)", (sid, tid, "prompt", encoded, time.time()))
        return {"task_id": tid, "session_id": sid, "status": "queued", "mode": mode}

    def steer(self, body):
        interrupted = None
        with self.lock:
            if self.active_cancel:
                active_id, active_cancel = self.active_cancel
                rows = self.store.query("SELECT session_id,status FROM tasks WHERE id=?", (active_id,))
                if (rows and rows[0]["session_id"] == body["session_id"] and rows[0]["status"] == "running"
                        and not active_cancel.is_set()):
                    interrupted = active_id
            mode = "steer" if interrupted else "queue"
            result = self.submit({**body, "mode": mode})
            if interrupted:
                self.steer_requests.add(active_id)
                active_cancel.set()
        if interrupted:
            self.store.event(body["session_id"], result["task_id"], "steer_requested", {"interrupted_task_id": interrupted})
        return {**result, "interrupted_task_id": interrupted}

    def cancel(self, tid):
        with self.lock:
            if self.active_cancel and self.active_cancel[0] == tid:
                self.steer_requests.discard(tid)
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
                rows = self.store.query("SELECT * FROM tasks WHERE status='queued' ORDER BY priority,created,rowid LIMIT 1")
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
                    self.steer_requests.discard(task["id"])
                    self.active_cancel = None

    def run_task(self, task, cancel):
        body = json.loads(task["body"])
        sid, tid = task["session_id"], task["id"]
        folder = self.store.root / sid
        secrets = [p.get("api_key") for p in self.profiles.values()] + [self.config.get("token")]
        def scrub(value):
            if isinstance(value, str):
                for secret in secrets:
                    if secret and len(secret) > 4:
                        value = value.replace(secret, "[redacted]")
                return value
            if isinstance(value, dict):
                return {k: scrub(v) for k, v in value.items()}
            if isinstance(value, list):
                return [scrub(v) for v in value]
            return value
        def emit(kind, data):
            self.store.event(sid, tid, kind, scrub(data))
        status, result = "failed", "Request failed"
        try:
            if body["profile_id"] not in self.profiles:
                raise ValueError("Queued profile is no longer supported. Select Claude or Codex and submit a new request.")
            frozen = body.get("effective_profile", self.profiles[body["profile_id"]])
            profile = {**frozen, "api_key": self.profiles[body["profile_id"]]["api_key"]}
            identity = {k: v for k, v in profile.items() if k not in {"api_key", "api_key_env", "api_key_id"}}
            fingerprint = hashlib.sha256(json.dumps([identity, body["permission"]], sort_keys=True).encode()).hexdigest()
            binding = self.store.query("SELECT * FROM native_sessions WHERE session_id=?", (sid,))
            native_id = binding[0]["native_id"] if binding and binding[0]["fingerprint"] == fingerprint else None
            state_dir = folder / ".harness" / fingerprint
            state_dir.mkdir(parents=True, exist_ok=True)
            prompt = body["prompt"]
            if body.get("mode") == "steer":
                prompt = "The operator interrupted the previous turn with this steering update. Continue the same analysis session and follow it now:\n\n" + prompt
            if not native_id:
                # Legacy/cross-provider turns stay available without a custom
                # compactor. The native agent can read this complete transcript.
                history = [{"task_id": p["id"], "status": p["status"], "prompt": json.loads(p["body"])["prompt"],
                            "response": p["result"] or ""} for p in self.store.query(
                            "SELECT * FROM tasks WHERE session_id=? AND finished IS NOT NULL AND id!=? ORDER BY created,rowid", (sid, tid))]
                if history:
                    history_path = state_dir / "previous-conversation.json"
                    history_path.write_text(json.dumps(scrub(history), ensure_ascii=False, indent=2), encoding="utf-8")
                    prompt = f"Read the previous conversation at {history_path} before continuing this analysis.\n\n" + prompt
            def save_session(native_id):
                identifier(native_id)
                with self.store.connect() as db:
                    db.execute("INSERT INTO native_sessions VALUES(?,?,?) ON CONFLICT(session_id) DO UPDATE SET fingerprint=excluded.fingerprint,native_id=excluded.native_id",
                               (sid, fingerprint, native_id))
            goal = self.goal(sid)
            goal_context = ""
            if goal["status"] == "active":
                goal_context = f"\nPersistent analysis goal: {goal['text']}\nUse each turn to advance this goal and state clearly what remains."
            elif goal["status"] == "paused":
                goal_context = f"\nPaused analysis goal (context only; do not advance unless asked): {goal['text']}"
            instructions = load_core_researcher_context() + "\n\n" + f"""You are the DropLogic scientific analysis agent, running inside a Docker container.
Harness experiment: {task['run_id']}. Workspace: {folder / 'workspace'}.
Publish the operator-facing final report and key figures directly in the top level of {folder / 'artifacts'}.
Use clear names such as `results_summary.md`, `scientific_report.pdf`, `incubation_fluorescence.svg`,
`melting_curves.svg`, and `melting_peaks.svg`. Put detailed audits, raw-derived tables and reproducible
code below clearly named `figures/`, `data/`, `technical/` or `code/` subfolders. Do not bury the only
report or the only useful figure several levels below the artifact root. Do not create symlinks to source
files; cite source paths in a manifest instead, because the host may not be able to resolve container links.
Original experiment data is read-only under /sources/dashboard/{task['run_id']} and /sources/captures, plus configured extra sources.
Harness agent protocol notes and corrections, when present, are under /sources/dashboard/{task['run_id']}/notes/. Read relevant notes as context, distinguish planned from actual values, and verify measurements against original data.
Analysis sessions and outputs are under /runs. Label the originating experiment when consulting another session.
Use the built-in tools of your harness for shell execution, file editing and analysis. Permissions for this request: {body['permission']}.
Never invent measurements. Source folders are live: distinguish incomplete experiments and report limitations.
Scientific Python packages and PDF utilities are installed. Finish analysis commands before reporting completion.
The report is scientific and operator-facing: start with objective, acquisition status, the main findings,
condition-level comparisons, deviations that affect interpretation, and the recommended next action. Keep
the opening report concise and readable; do not turn it into a chronological tool transcript or a per-droplet
inventory. If the user request asks for per-ID plots, exhaustive audits or machine-readable manifests, satisfy
that requirement under `technical/`, `data/`, `figures/` or an appendix while keeping aggregate, condition-level
figures and conclusions at the artifact root. Keep electrode coordinates, droplet IDs, tool calls, queue details
and per-file audit counts out of the opening narrative unless they change the scientific conclusion.
Use Python with Matplotlib and the Core Researcher figure style and palette above. Produce compact, legible figures
that can be used in a paper: fluorescence growth over incubation time, melting fluorescence versus temperature,
and derivative or peak plots when the measurements support them. Prefer one comparison figure per scientific
question over dozens of nearly identical panels. Open or render every key figure after creating it and inspect
the result for readable labels, legends, scales, clipping and actual signal; do not report a plot as useful
without checking the generated image. Build and validate image ROIs from the available brightfield
and fluorescence evidence when possible; do not require pre-existing ROI metadata. If a quantitative curve is
not defensible after attempting segmentation, registration, background subtraction and QC, provide a useful
qualitative/contact-sheet figure and state the exact exclusion reason rather than drawing a blank placeholder.
Preserve useful methods and intermediate results in workspace files. Final response should explain findings,
limitations and artifact paths, while the top-level report remains concise.
Never put credentials or secrets in outputs.{goal_context}"""
            emit("started", {"profile_id": body["profile_id"], "permission": body["permission"]})
            harness = Harness(profile, folder / "workspace", state_dir, body["permission"], emit, save_session,
                              session_id=native_id, timeout=self.config.get("request_timeout_seconds", 7200))
            result = harness.run(prompt, instructions, cancel)
            status = "cancelled" if cancel.is_set() else "completed"
            if status == "cancelled":
                result = "Interrupted by steering request" if tid in self.steer_requests else "Cancelled by user"
        except InterruptedError:
            status, result = "cancelled", "Interrupted by steering request" if tid in self.steer_requests else "Cancelled by user"
        except Exception as exc:
            cancelled = "Interrupted by steering request" if tid in self.steer_requests else "Cancelled by user"
            status, result = ("cancelled", cancelled) if cancel.is_set() else ("failed", str(exc))
        finally:
            self.store.finish(task, status, scrub(result))

    def get(self, path, query):
        if path == "/status":
            return self.public()
        if path == "/sessions":
            return {"items": self.store.query("SELECT * FROM sessions WHERE run_id=? ORDER BY created", (identifier(query["run_id"][0]),))}
        if path == "/goal":
            return self.goal(query["session_id"][0], query.get("run_id", [None])[0])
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
                    elif url.path == "/steer":
                        result = runtime.steer(body)
                    elif url.path == "/goal":
                        result = runtime.update_goal(body)
                    elif url.path == "/configure":
                        result = runtime.configure(body)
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
    with open(os.environ.get("RESEARCHER_CONFIG", "/config/config.toml"), "rb") as f:
        config = tomllib.load(f)
    runtime = Runtime(config)
    threading.Thread(target=runtime.worker, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8790), handler(runtime)).serve_forever()


if __name__ == "__main__":
    main()
