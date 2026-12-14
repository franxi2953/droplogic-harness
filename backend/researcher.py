"""Host bridge: lifecycle configuration, file viewer and terminal event delivery.

No model-generated command ever executes here. Only Docker runs the harness.
"""
import asyncio
import http.client
import json
import mimetypes
from pathlib import Path
import re
import shutil
import tempfile
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urlparse


def resolve_settings(raw, base, config):
    def absolute(value):
        from .config import expand_path
        p = Path(expand_path(str(value)))
        return str((p if p.is_absolute() else base / p).resolve())
    permissions = raw.get("permissions", ["read", "full"])
    if not permissions or set(permissions) - {"read", "full"}:
        raise ValueError("researcher.permissions must contain read and/or full")
    default = raw.get("default_permission", permissions[-1])
    if default not in permissions:
        raise ValueError("researcher.default_permission must be allowed")
    port = int(raw.get("port", 8790))
    if port in {config.port, config.port + 1, config.port + 2} or not 1024 <= port <= 65535:
        raise ValueError("researcher.port must be an unused port between 1024 and 65535")
    from .config import HARNESS_ROOT
    dashboard_runs = Path(config.runs_dir)
    if not dashboard_runs.is_absolute():
        dashboard_runs = HARNESS_ROOT / dashboard_runs
    sources = [{"id": "dashboard", "path": str(dashboard_runs.resolve())}]
    if not config.unified_output:
        sources.append({"id": "captures", "path": absolute(config.captures_dir)})
    for source in raw.get("sources", []):
        name = source.get("id", "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or name in {"run", "research", "recorded", *[s["id"] for s in sources]}:
            raise ValueError("Researcher sources need unique alphanumeric IDs")
        sources.append({"id": name, "path": absolute(source["path"])})
    default_runs = Path(config.data_root) / ".researcher" / "runs" if config.unified_output else "output/researcher/runs"
    default_private = Path(config.data_root) / ".runtime" / "researcher" if config.unified_output else "runtime/researcher"
    runs = absolute(raw.get("runs_dir", default_runs))
    private = absolute(raw.get("private_dir", default_private))
    # The credential/control directory must not be inside an agent data mount.
    try:
        home = Path.home().resolve()
    except RuntimeError:
        home = None
    for mount in [runs, *[s["path"] for s in sources]]:
        p = Path(mount)
        if p == p.parent or (home is not None and p == home) or p == base.resolve():
            raise ValueError("Researcher mounts must be specific output folders, not a drive, home or repository")
        if Path(private).is_relative_to(p) or p.is_relative_to(Path(private)):
            raise ValueError("researcher.private_dir must be outside all data mounts")
    if any(Path(runs).is_relative_to(Path(s["path"])) or Path(s["path"]).is_relative_to(Path(runs)) for s in sources):
        raise ValueError("Researcher writable runs must not overlap read-only sources")
    from dataclasses import asdict
    from researcher.profiles import supported_profiles
    profiles = supported_profiles([asdict(p) for p in config.ai.profiles])
    available = {p["id"] for p in profiles}
    active_profile = raw.get("active_profile")
    if active_profile and active_profile not in available:
        raise ValueError("researcher.active_profile must select Claude (anthropic_messages) or Codex (responses)")
    if not active_profile:
        active_profile = config.ai.active_profile if config.ai.active_profile in available else next(
            (p["id"] for p in profiles if p["id"].lower().endswith("-sol") and p.get("api_key")), None)
        if not active_profile:
            active_profile = next((p["id"] for p in profiles if p.get("api_key")), profiles[0]["id"] if profiles else None)
    timeout = int(raw.get("request_timeout_seconds", 7200))
    if timeout < 0:
        raise ValueError("researcher.request_timeout_seconds must be nonnegative (0 means unlimited)")
    return {"enabled": bool(raw.get("enabled", True)), "port": port, "runs_dir": runs, "private_dir": private,
            "sources": sources, "permissions": permissions, "default_permission": default,
            "active_profile": active_profile,
            "memory": str(raw.get("memory", "4g")), "cpus": float(raw.get("cpus", 2)),
            "request_timeout_seconds": timeout}


def tools():
    return [{"name": "researcher_submit", "description": "Delegate scientific results analysis, plots, QC calculations, and requested PDF/report artifacts to the Docker agent after acquisition is complete. Returns immediately with a task ID. Once the task is accepted, mark the experimental goal complete with dashboard_complete_goal and state that the researcher is analyzing the results; then arm dashboard_wait_for_event using dashboard_operation. On wakeup verify terminal status and artifacts. Original measurements are read-only. Permissions/model come from operator configuration.",
             "inputSchema": {"type": "object", "properties": {"prompt": {"type": "string"}, "session_id": {"type": "string"}}, "required": ["prompt"]}}]


class ResearcherBridge:
    def __init__(self, config, runs_dir):
        self.settings = config.researcher
        self.runs_dir = Path(runs_dir)
        self.unified_output = bool(getattr(config, "unified_output", False))
        self.task = None

    def request(self, method, path, body=None):
        if not self.settings.get("enabled"):
            raise ValueError("Results Analysis is disabled in config.toml")
        token_path = Path(self.settings["private_dir"]) / "token"
        if not token_path.is_file():
            raise ValueError("Researcher has not started. Start Docker and run python scripts/start_researcher.py from the Harness repository root.")
        token = token_path.read_text().strip()
        req = urllib.request.Request(f"http://127.0.0.1:{self.settings['port']}{path}",
                                     data=json.dumps(body).encode() if body is not None else None, method=method,
                                     headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=8) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            try:
                message = json.load(exc).get("error", "Researcher request failed")
            except Exception:
                message = "Researcher request failed"
            raise ValueError(message) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
            raise ValueError("Researcher is offline. Start Docker and run python scripts/start_researcher.py from the Harness repository root.") from None

    def validate_run(self, rid):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", str(rid)) or not (self.runs_dir / rid).is_dir():
            raise ValueError("Harness run not found")
        return rid

    def api(self, method, path, query, body):
        if method == "GET" and path == "/status":
            return self.request(method, path)
        rid = self.validate_run((body or {}).get("run_id") or query.get("run_id", [""])[0])
        if path == "/sessions":
            return self.request(method, path + ("?" + urlencode({"run_id": rid}) if method == "GET" else ""), body)
        sessions = self.request("GET", "/sessions?" + urlencode({"run_id": rid}))["items"]
        if path in {"/events", "/tasks", "/steer", "/goal"} and (body or {}).get("session_id", query.get("session_id", [""])[0]) not in {s["id"] for s in sessions}:
            raise ValueError("Session does not belong to this run")
        if path == "/events" and method == "GET":
            return self.request(method, "/events?" + urlencode({"session_id": query["session_id"][0], "after": query.get("after", [0])[0]}))
        if path == "/tasks" and method == "POST":
            return self.request(method, path, body)
        if path == "/steer" and method == "POST":
            return self.request(method, path, body)
        if path == "/goal":
            if method == "GET":
                return self.request(method, path + "?" + urlencode({"session_id": query["session_id"][0], "run_id": rid}))
            return self.request(method, path, body)
        if path == "/cancel" and method == "POST":
            task = next((t for t in self.request("GET", "/tasks")["items"] if t["id"] == body.get("task_id") and t["run_id"] == rid), None)
            if not task:
                raise ValueError("Task does not belong to this run")
            return self.request(method, path, body)
        if path == "/run-tasks" and method == "GET":
            return self.request("GET", "/tasks?" + urlencode({"run_id": rid}))
        raise ValueError("Unknown analysis endpoint")

    async def submit(self, app, run_id, prompt, session_id=None):
        import uuid
        self.validate_run(run_id)
        notes_dir = self.runs_dir / run_id / "notes"
        if notes_dir.is_dir() and not notes_dir.is_symlink():
            names = sorted(path.name for path in notes_dir.glob("*.md") if path.is_file() and not path.is_symlink())
            if names:
                prompt += ("\n\nHarness protocol notes for this experiment are under "
                           f"/sources/dashboard/{run_id}/notes/. Read the relevant files before analysis: "
                           + ", ".join(names) + ". Treat notes as context and verify measurements against original data.")
        if not session_id:
            sessions = await asyncio.to_thread(self.request, "GET", "/sessions?" + urlencode({"run_id": run_id}))
            if sessions["items"]:
                session_id = sessions["items"][-1]["id"]
            else:
                created = await asyncio.to_thread(self.request, "POST", "/sessions", {"run_id": run_id})
                session_id = created["session_id"]
        profile_id = self.settings["active_profile"]
        ai = getattr(app, "ai", None)
        if ai is not None:
            dashboard = ai.status()
            active = dashboard.get("active_profile")
            supported = [profile for profile in dashboard.get("profiles", [])
                         if profile.get("configured") and profile.get("wire_api") in {"responses", "anthropic_messages"}]
            matching = next((profile for profile in supported if profile.get("id") == active), None)
            fallback = next((profile for profile in supported
                             if str(profile.get("id") or "").lower().endswith("-sol")), None)
            profile_id = (matching or fallback or {}).get("id") or profile_id
        body = {"task_id": uuid.uuid4().hex, "session_id": session_id, "run_id": run_id, "prompt": prompt,
                "profile_id": profile_id, "permission": self.settings["default_permission"]}
        result = await asyncio.to_thread(self.api, "POST", "/tasks", {}, body)
        await app.record_for_run(run_id, "researcher_task_submitted", **result)
        return {**result, "dashboard_operation": {"event_types": ["researcher_task_finished"], "filter": {"task_id": result["task_id"]},
                "instruction": "After researcher_submit is accepted, complete the experimental goal with dashboard_complete_goal, then arm dashboard_wait_for_event and end this turn. On wakeup report the analysis result and artifacts."}}

    def start(self, app):
        if self.settings.get("enabled") and self.task is None:
            self.task = asyncio.create_task(self.observe(app))

    def publish_artifacts(self, run_id: str, session_id: str) -> list[dict]:
        """Copy finished Docker outputs into the immutable experiment record."""
        run_id = self.validate_run(run_id)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", session_id):
            raise ValueError("Invalid analysis session ID")
        source_session = Path(self.settings["runs_dir"]) / session_id
        source = source_session / "artifacts"
        if (not source.is_dir() or source.is_symlink() or source_session.is_symlink()
                or not source.resolve().is_relative_to(Path(self.settings["runs_dir"]).resolve())):
            return []
        target_session = self.runs_dir / run_id / "analysis" / session_id
        target = target_session / "artifacts"
        if target_session.is_symlink() or target.is_symlink() or not target.resolve().is_relative_to((self.runs_dir / run_id).resolve()):
            raise ValueError("Analysis output destination escapes the experiment")
        published = []
        source_root = source.resolve()
        for item in sorted(source.rglob("*")):
            # Linux Docker symlinks can appear on the Windows bind mount as
            # broken reparse points. They are source references, not
            # deliverables; skip them without aborting publication of reports.
            try:
                if item.is_symlink() or not item.is_file():
                    continue
                resolved = item.resolve(strict=False)
                if not resolved.is_relative_to(source_root):
                    continue
            except (OSError, RuntimeError):
                continue
            relative = item.relative_to(source)
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.is_symlink() or not destination.parent.resolve().is_relative_to(target.resolve()):
                raise ValueError("Analysis output destination escapes the experiment")
            if not destination.is_file() or destination.stat().st_size != item.stat().st_size or destination.stat().st_mtime_ns != item.stat().st_mtime_ns:
                with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".publish-", delete=False) as temporary:
                    temp_path = Path(temporary.name)
                    try:
                        with item.open("rb") as source_file:
                            shutil.copyfileobj(source_file, temporary, length=1024 * 1024)
                    except BaseException:
                        temp_path.unlink(missing_ok=True)
                        raise
                shutil.copystat(item, temp_path)
                temp_path.replace(destination)
            published.append({"path": (Path("analysis") / session_id / "artifacts" / relative).as_posix(),
                              "bytes": item.stat().st_size})
        metadata = source_session / "session.json"
        if metadata.is_file() and not metadata.is_symlink() and metadata.stat().st_size < 8192:
            target_session.mkdir(parents=True, exist_ok=True)
            metadata_target = target_session / "session.json"
            if metadata_target.is_symlink():
                raise ValueError("Analysis session metadata destination is a symlink")
            shutil.copy2(metadata, metadata_target)
        return published

    async def observe(self, app):
        # Scan persisted terminal tasks on every connection, independent of the visible run.
        seen = {}
        while True:
            try:
                data = await asyncio.to_thread(self.request, "GET", "/tasks")
                grouped = {}
                for task in data["items"]:
                    if task["status"] in {"completed", "failed", "cancelled", "interrupted"}:
                        grouped.setdefault(task["run_id"], []).append(task)
                for rid, tasks in grouped.items():
                    if not (self.runs_dir / rid).is_dir():
                        continue
                    if rid not in seen:
                        seen[rid] = {e.get("task_id") for e in app.recorder.events_for_run(rid) if e.get("type") == "researcher_task_finished"}
                    recorded = seen[rid]
                    for task in tasks:
                        if task["id"] not in recorded:
                            published, publish_error = [], None
                            if self.unified_output:
                                try:
                                    published = await asyncio.to_thread(self.publish_artifacts, rid, task["session_id"])
                                except (OSError, ValueError, RuntimeError) as exc:
                                    # A terminal researcher result must remain
                                    # observable even if one artifact cannot be
                                    # copied to the host run. The task's own
                                    # workspace remains available for review.
                                    publish_error = str(exc)[:2000]
                            await app.record_for_run(rid, "researcher_task_finished", task_id=task["id"], session_id=task["session_id"],
                                                      status=task["status"], ok=task["status"] == "completed", summary=(task["result"] or "")[:12000],
                                                      published_artifacts=published, publication_error=publish_error)
                            recorded.add(task["id"])
                            await app.broadcast_json({"type": "researcher_notification", "run_id": rid, "task": task})
            except (ValueError, OSError):
                pass
            await asyncio.sleep(3)

    def file_path(self, query):
        rid = self.validate_run(query.get("run_id", [""])[0])
        published = self.runs_dir / rid / "analysis"
        result_candidates = [path / "artifacts" for path in published.iterdir()] if published.is_dir() else []
        result_candidates = [path for path in result_candidates
                             if path.parent.is_dir() and not path.parent.is_symlink()
                             and path.is_dir() and not path.is_symlink()]
        results_root = max(result_candidates, key=lambda path: path.stat().st_mtime_ns, default=published)
        roots = {"run": self.runs_dir / rid,
                 "results": results_root,
                 "research": published if self.unified_output else Path(self.settings["runs_dir"])}
        roots.update({s["id"]: Path(s["path"]) for s in self.settings["sources"] if s["id"] != "dashboard"})
        per_run_captures = self.runs_dir / rid / "captures"
        roots["recorded"] = per_run_captures if self.unified_output else roots["captures"]
        root = roots.get(query.get("root", ["run"])[0])
        if root is None:
            raise ValueError("Unknown source")
        root = root.resolve()
        path = (root / query.get("path", [""])[0]).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Path is outside the selected source")
        if query.get("root", [""])[0] == "recorded" and path.is_file() and not self.recorded_path(rid, path, root):
            raise ValueError("Capture is not recorded in this experiment")
        return root, path

    def recorded_path(self, rid, path, root):
        from .server import artifact_path_key, recorded_run_artifact_path_keys
        run_dir = self.runs_dir / rid
        keys = recorded_run_artifact_path_keys(run_dir, [run_dir, root])
        key = artifact_path_key(path)
        return key in keys or (path.is_dir() and any(Path(k).is_relative_to(Path(key)) for k in keys))

    def handle_http(self, handler, method):
        url = urlparse(handler.path)
        if not url.path.startswith("/analysis/"):
            return False
        def respond(code, data):
            encoded = json.dumps(data).encode()
            handler.send_response(code)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(encoded)))
            handler.end_headers()
            handler.wfile.write(encoded)
        try:
            origin = handler.headers.get("Origin")
            if (origin and urlparse(origin).netloc != handler.headers.get("Host")) or handler.headers.get("Sec-Fetch-Site") == "cross-site":
                respond(403, {"error": "Cross-origin analysis requests are not allowed"})
                return True
            query = parse_qs(url.query, keep_blank_values=True)
            if url.path in {"/analysis/files", "/analysis/content"} and method == "GET":
                root, path = self.file_path(query)
                if url.path.endswith("/files"):
                    entries = []
                    if path.exists():
                        for p in sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                            if not p.resolve().is_relative_to(root) or p.name.startswith("."):
                                continue
                            if query.get("root", [""])[0] == "recorded" and not self.recorded_path(query["run_id"][0], p, root):
                                continue
                            entry = {"name": p.name, "path": p.relative_to(root).as_posix(), "directory": p.is_dir(), "bytes": p.stat().st_size}
                            if query.get("root", [""])[0] == "research" and path == root and p.is_dir():
                                metadata = p / "session.json"
                                try:
                                    if metadata.resolve().is_relative_to(root) and metadata.stat().st_size < 8192:
                                        details = json.loads(metadata.read_text(encoding="utf-8"))
                                        entry["label"] = str(details.get("title") or p.name)
                                        entry["description"] = str(details.get("dashboard_run_id") or "")
                                except (OSError, ValueError, AttributeError):
                                    pass
                            entries.append(entry)
                            if len(entries) >= 2000:
                                break
                    respond(200, {"items": entries, "sources": [{"id": "results", "label": "Results (latest analysis)"}, {"id": "run", "label": "This experiment"}, {"id": "recorded", "label": "Captures from this run"}, {"id": "research", "label": "Analysis sessions"},
                              *[{"id": s["id"], "label": s["id"]} for s in self.settings["sources"] if s["id"] != "dashboard"]]})
                else:
                    self.serve_file(handler, path, query)
                return True
            body = None
            if method == "POST":
                size = int(handler.headers.get("Content-Length", 0))
                if not 0 < size <= 150000:
                    raise ValueError("Invalid request size")
                body = json.loads(handler.rfile.read(size))
            if not url.path.startswith("/analysis/api/"):
                raise ValueError("Unknown analysis endpoint")
            result = self.api(method, url.path[len("/analysis/api"):], query, body)
            respond(200, result)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            respond(400, {"error": str(exc)})
        return True

    @staticmethod
    def serve_file(handler, path, query):
        if not path.is_file():
            raise ValueError("File not found")
        size = path.stat().st_size
        start, end, code = 0, size - 1, 200
        range_header = handler.headers.get("Range")
        if range_header:
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", range_header)
            if not match or int(match[1]) >= size:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{size}")
                handler.end_headers()
                return
            start = int(match[1])
            end = min(int(match[2]) if match[2] else end, end)
            if end < start:
                raise ValueError("Invalid range")
            code = 206
        mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        safe_inline = mime in {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml"}
        if not safe_inline and not query.get("download"):
            mime = "text/plain; charset=utf-8"
        handler.send_response(code)
        handler.send_header("Content-Type", mime)
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Content-Security-Policy", "sandbox; default-src 'none'; style-src 'unsafe-inline'")
        disposition = "attachment" if query.get("download") else "inline"
        filename = re.sub(r'[^A-Za-z0-9_.-]', '_', path.name)
        handler.send_header("Content-Disposition", f'{disposition}; filename="{filename}"')
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Content-Length", str(max(0, end - start + 1)))
        if code == 206:
            handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        handler.end_headers()
        with path.open("rb") as stream:
            stream.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = stream.read(min(left, 65536))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                left -= len(chunk)
