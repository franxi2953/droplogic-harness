"""Operator settings. Secrets travel only over the requesting UI connection."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
import os
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .atomic_state import write_atomic_text
from .config import HARNESS_ROOT, CockpitConfig, AiProfile, load_config, load_json

def secret_key(key: str) -> bool:
    return bool(re.search(r"(^|_)(secret|token|password|api_key|credential)(_|$)", key, re.I)) and not key.endswith(("_env", "_id", "_file", "_tokens", "_enabled"))


def mask_secrets(value: Any, path: tuple = (), secret_parent: bool = False) -> tuple[Any, list[list]]:
    secrets = []
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            masked, found = mask_secrets(item, (*path, key), secret_parent or key == "api_keys" or secret_key(key))
            result[key] = masked
            secrets.extend(found)
        return result, secrets
    if isinstance(value, list):
        result = []
        for index, item in enumerate(value):
            masked, found = mask_secrets(item, (*path, index), secret_parent)
            result.append(masked)
            secrets.extend(found)
        return result, secrets
    if secret_parent:
        return None, [list(path)]
    return value, []


def at_path(value: Any, path: list) -> Any:
    for key in path:
        value = value[key]
    return value


def restore_unchanged_secrets(submitted: dict, original: dict) -> dict:
    """Null means keep; an explicitly empty string clears a stored secret.

    Profile identity is used instead of array position, so deleting/reordering
    profiles can never transfer another model's credentials.
    """
    result = copy.deepcopy(submitted)
    old_profiles = {p["id"]: p for p in original.get("ai", {}).get("profiles", [])}
    for profile in result.get("ai", {}).get("profiles", []):
        old = old_profiles.get(profile.get("id"), {})
        if profile.get("api_key") is None:
            profile["api_key"] = old.get("api_key")
    _, paths = mask_secrets(original)
    for path in paths:
        if path[:2] == ["ai", "profiles"]:
            continue
        try:
            if at_path(result, path) is None:
                parent = at_path(result, path[:-1])
                parent[path[-1]] = at_path(original, path)
        except (KeyError, IndexError, TypeError):
            pass
    return result


def toml_document(raw: dict) -> str:
    """Serialize JSON-shaped settings as TOML, omitting optional nulls."""
    def encode(value):
        if isinstance(value, str):
            return json.dumps(value, ensure_ascii=False)
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)) and math.isfinite(value):
            return str(value)
        if isinstance(value, list):
            return "[" + ", ".join(encode(item) for item in value if item is not None) + "]"
        if isinstance(value, dict):
            return "{ " + ", ".join(f"{json.dumps(str(k))} = {encode(v)}" for k, v in value.items() if v is not None) + " }"
        raise ValueError("Settings must contain JSON values and finite numbers.")

    lines = ["# Saved by DropLogic Harness Settings. Private credentials: do not commit this file."]
    def table(values, path=()):
        if path:
            lines.extend(["", "[" + ".".join(json.dumps(k) for k in path) + "]"])
        for key, value in values.items():
            if value is not None and not isinstance(value, dict):
                lines.append(f"{json.dumps(str(key))} = {encode(value)}")
        for key, value in values.items():
            if isinstance(value, dict):
                table(value, (*path, key))
    table(raw)
    return "\n".join(lines) + "\n"


def effective_document(config: CockpitConfig) -> dict:
    path = Path(config.config_path or HARNESS_ROOT / "config.example.toml")
    raw = load_json(path)
    result = copy.deepcopy(raw)
    effective = asdict(config)
    for key in ("host", "port", "live_frame_interval_seconds", "live_scene_interval_seconds", "live_streamer_interval_seconds", "live_state_interval_seconds", "mcp", "speech", "protocol_webhook", "telegram"):
        result[key] = effective[key]
    result["ai"] = {**result.get("ai", {}), **effective["ai"]}
    for key in ("external_files_enabled", "ai_config_file", "ai_auth_file"):
        result["ai"].pop(key, None)
    # Runtime-selected model fields are profile state, not shared defaults.
    # Avoid letting an active model's credential fill a different empty profile.
    for key in ("api_key", "model", "base_url", "provider_name", "wire_api", "reasoning_effort", "reasoning_summary", "reasoning_context", "responses_cache_mode", "chat_template_kwargs"):
        result["ai"].pop(key, None)
    original_profiles = {p.get("id"): p for p in raw.get("ai", {}).get("profiles", [])}
    for profile in result["ai"]["profiles"]:
        original = original_profiles.get(profile["id"], {})
        # Shared keys stay shared. Do not materialize their resolved value as
        # a per-profile override, which would hide edits to ai.api_keys.
        if (profile.get("api_key_id") or profile.get("api_key_env")) and not original.get("api_key"):
            profile["api_key"] = None
    old_paths = result.get("paths", {})
    result["paths"] = {**old_paths,
        "dashboard": {"runs": config.runs_dir, "logs": config.logs_dir, "runtime": config.runtime_dir},
        "droplogic": {**old_paths.get("droplogic", {}), "captures": config.captures_dir,
                       "logs": config.mcp.env.get("DROPLOGIC_LOG_DIR", str(Path(config.data_root) / ".runtime/droplogic/logs")),
                       "runtime": config.mcp.env.get("DROPLOGIC_RUNTIME_DIR", str(Path(config.data_root) / ".runtime/droplogic"))},
    }
    if config.unified_output:
        result["paths"]["root"] = config.data_root
    researcher = dict(config.researcher)
    researcher["sources"] = [s for s in researcher.get("sources", []) if s.get("id") not in {"dashboard", "captures"}]
    result["researcher"] = {**result.get("researcher", {}), **researcher}
    return result


def revision_for(path: Path, document: dict) -> str:
    disk = path.read_bytes() if path.exists() else b""
    return hashlib.sha256(disk + json.dumps(document, sort_keys=True).encode()).hexdigest()


def validate_settings(raw: dict, path: Path) -> CockpitConfig:
    if not isinstance(raw, dict):
        raise ValueError("Settings must be an object.")
    cache_mode = raw.get("ai", {}).get("responses_cache_mode")
    if cache_mode not in {None, "implicit", "explicit"}:
        raise ValueError("Responses cache mode must be implicit or explicit.")
    profiles = raw.get("ai", {}).get("profiles", [])
    if not isinstance(profiles, list) or not profiles:
        raise ValueError("Configure at least one model profile.")
    ids = [p.get("id") for p in profiles]
    if any(not isinstance(i, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", i) for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("Model profile IDs must be unique and contain only letters, numbers, underscores and hyphens.")
    if raw.get("ai", {}).get("active_profile") not in ids:
        raise ValueError("Select an existing default model profile.")
    for p in profiles:
        if p.get("wire_api") not in {"responses", "anthropic_messages", "chat_completions"}:
            raise ValueError(f"Unsupported API format for {p['id']}.")
        if p.get("base_url"):
            url = urlparse(p["base_url"])
            if url.scheme not in {"http", "https"} or not url.netloc or url.username or url.password:
                raise ValueError(f"Invalid API base URL for {p['id']}.")
    hook = raw.get("protocol_webhook", {})
    if hook.get("url"):
        url = urlparse(hook["url"])
        if url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None:
            raise ValueError("The protocol webhook requires an HTTPS URL without embedded credentials.")
    telegram = raw.get("telegram", {})
    if telegram.get("enabled") and (
        not telegram.get("bot_token") or not re.fullmatch(r"[1-9]\d*", str(telegram.get("chat_id", "")))
    ):
        raise ValueError("Telegram needs a bot token and a positive private chat ID.")
    def finite(value):
        if isinstance(value, dict):
            for v in value.values(): finite(v)
        elif isinstance(value, list):
            for v in value: finite(v)
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Numbers must be finite.")
    finite(raw)
    cfg = load_config(str(path), raw_config=raw, apply_environment=False)
    for name in ("live_frame_interval_seconds", "live_scene_interval_seconds", "live_streamer_interval_seconds", "live_state_interval_seconds"):
        if getattr(cfg, name) <= 0: raise ValueError(f"{name} must be greater than zero.")
    if not 1024 <= cfg.port <= 65533: raise ValueError("Harness port must be between 1024 and 65533.")
    if cfg.ai.max_context_tokens is not None and cfg.ai.max_context_tokens < 1000:
        raise ValueError("Context budget must be at least 1000 tokens.")
    if cfg.ai.goal_max_chars <= 0:
        raise ValueError("Goal character limit must be greater than zero.")
    if cfg.ai.system_token_limit <= 0:
        raise ValueError("SYSTEM token limit must be greater than zero.")
    if cfg.ai.anthropic_cache_ttl not in {"5m", "1h"}:
        raise ValueError("Anthropic cache TTL must be 5m or 1h.")
    if cfg.ai.anthropic_cache_mode not in {"static_prefix", "automatic", "explicit"}:
        raise ValueError("Unsupported Anthropic cache mode.")
    if cfg.ai.target_context_chars <= 0 or cfg.ai.max_context_chars < cfg.ai.target_context_chars:
        raise ValueError("Context target must be positive and no larger than the maximum.")
    if cfg.protocol_webhook.timeout_seconds <= 0 or cfg.protocol_webhook.handoff_reminder_seconds < 0:
        raise ValueError("Webhook timeout must be positive; reminder interval cannot be negative.")
    return cfg


class SettingsMixin:
    def settings_state(self) -> dict:
        document = effective_document(self.config)
        path = Path(self.config.config_path or HARNESS_ROOT / "config.example.toml")
        masked, secrets = mask_secrets(document)
        return {"config": masked, "secret_paths": secrets,
                "configured_secret_paths": [p for p in secrets if at_path(document, p)],
                "revision": revision_for(path, document), "config_path": str(path),
                "telegram_status": {"running": bool(getattr(getattr(self, "telegram", None), "task", None)
                                        and not self.telegram.task.done()),
                                    "error": getattr(getattr(self, "telegram", None), "last_error", "")},
                "profile_template": asdict(AiProfile(id="new-model", label="New model", wire_api="responses")),
                "restart_fields": ["host", "port", "mcp", "researcher.port", "researcher.private_dir"],
                "message": "Save applies APIs, models, notifications and output folders without restarting hardware. Connection ports and the MCP launch command apply on their next explicit start."}

    def settings_candidate(self, message: dict) -> tuple[dict, CockpitConfig, Path]:
        old = effective_document(self.config)
        path = Path(self.config.config_path or HARNESS_ROOT / "config.example.toml")
        if message.get("revision") != revision_for(path, old):
            raise ValueError("Configuration changed since this page loaded. Reload Settings before saving.")
        raw = restore_unchanged_secrets(message.get("config", {}), old)
        if raw.get("protocol_webhook", {}).get("url", "") != old["protocol_webhook"]["url"]:
            raise ValueError("Set the webhook destination in the private configuration and restart the Harness.")
        for key in ("external_files_enabled", "ai_config_file", "ai_auth_file"):
            raw.setdefault("ai", {}).pop(key, None)
        # Settings' run catalog records prior roots without moving live files.
        roots = list(dict.fromkeys([*old.get("history_runs_dirs", []), str(self.recorder.runs_dir)]))
        raw["history_runs_dirs"] = roots
        return raw, validate_settings(raw, path), path

    async def handle_settings_message(self, websocket: Any, message: dict) -> None:
        kind = message.get("type")
        response_type = {"settings_get": "settings_state", "settings_save": "settings_save_result",
                         "settings_reveal": "settings_secret", "settings_test": "settings_test_result"}[kind]
        try:
            if kind == "settings_get":
                response = {"type": response_type, **self.settings_state()}
            elif kind == "settings_reveal":
                state = self.settings_state()
                path = message.get("path")
                if message.get("revision") != state["revision"] or path not in state["secret_paths"]:
                    raise ValueError("Reload Settings before revealing this secret.")
                response = {"type": response_type, "path": path,
                            "value": at_path(effective_document(self.config), path)}
            else:
                if not hasattr(self, "_settings_lock"):
                    self._settings_lock = asyncio.Lock()
                async with self._settings_lock:
                    raw, candidate, path = self.settings_candidate(message)
                    if kind == "settings_test":
                        result = await self.test_settings_connection(candidate, message)
                        response = {"type": response_type, "target": message.get("target"),
                                    "profile_id": message.get("profile_id"), **result}
                    else:
                        # Validate/create output folders before committing the config.
                        for folder in (candidate.runs_dir, candidate.logs_dir, candidate.runtime_dir, candidate.captures_dir):
                            if folder: Path(folder).mkdir(parents=True, exist_ok=True)
                        destination = path
                        if path.name == "config.example.toml":
                            destination = path.with_name("config.toml")
                        text = toml_document(raw) if destination.suffix == ".toml" else json.dumps(raw, ensure_ascii=False, indent=2)
                        # Verify serialization round-trips before replacing the private file.
                        if destination.suffix == ".toml":
                            import tomllib
                            tomllib.loads(text)
                        if destination.exists():
                            backup = destination.with_name(destination.name + ".settings-backup")
                            write_atomic_text(backup, destination.read_text(encoding="utf-8-sig"))
                            if os.name != "nt": backup.chmod(0o600)
                        write_atomic_text(destination, text)
                        if os.name != "nt": destination.chmod(0o600)
                        candidate.config_path = str(destination)
                        applied = await self.apply_live_settings(candidate, raw)
                        response = {"type": response_type, "ok": True, **self.settings_state(), **applied}
            # Never append settings, request bodies, test headers or revealed
            # credentials to events.jsonl or model context.
            await self.safe_send(websocket, response)
        except Exception as exc:
            # Do not echo network exceptions which may include signed URLs or keys.
            error = str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: Settings operation failed."
            await self.safe_send(websocket, {"type": response_type, "ok": False, "error": error,
                                             "target": message.get("target"), "profile_id": message.get("profile_id")})

    async def test_settings_connection(self, candidate: CockpitConfig, message: dict) -> dict:
        target = message.get("target")
        if target == "telegram":
            from .telegram_bridge import TelegramBridge
            bridge = TelegramBridge(candidate.telegram, Path(candidate.runtime_dir), self.handle_telegram_message)
            return await bridge.test_connection()
        if target == "webhook":
            from .webhook import ProtocolWebhook
            hook = candidate.protocol_webhook
            notifier = ProtocolWebhook(url=hook.url, secret=hook.secret, secret_env=hook.secret_env,
                                       timeout_seconds=hook.timeout_seconds)
            return await notifier.send(protocol="DropLogic notification test", run_id="settings-test",
                                       status="running", step=0, total_steps=0,
                                       detail="Test notification sent from Harness Settings.")
        if target not in {"api", "explicit_cache"}: raise ValueError("Unknown connection test.")
        from .config import select_ai_profile
        select_ai_profile(candidate.ai, str(message.get("profile_id") or ""))
        cfg = candidate.ai
        if not cfg.base_url or not cfg.model or not cfg.api_key:
            raise ValueError("Set an API URL, model and key before testing.")
        if target == "explicit_cache":
            from .prompt_cache import test_explicit_cache_support
            return await test_explicit_cache_support(cfg)
        import httpx
        headers = {"Authorization": "Bearer " + cfg.api_key, "Content-Type": "application/json"}
        if cfg.wire_api == "anthropic_messages":
            endpoint = "messages"
            headers.update({"anthropic-version": "2023-06-01", "x-api-key": cfg.api_key})
            body = {"model": cfg.model, "max_tokens": 32, "messages": [{"role": "user", "content": "Reply with OK."}]}
        elif cfg.wire_api == "chat_completions":
            endpoint = "chat/completions"
            body = {"model": cfg.model, "max_tokens": 32, "messages": [{"role": "user", "content": "Reply with OK."}]}
        else:
            endpoint = "responses"
            body = {"model": cfg.model, "input": "Reply with OK.", "max_output_tokens": 32}
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            response = await client.post(cfg.base_url.rstrip("/") + "/" + endpoint, headers=headers, json=body)
        try: data = response.json()
        except ValueError: data = None
        success = response.is_success and isinstance(data, dict) and not data.get("error")
        success = success and bool(data.get("id") or data.get("choices") or data.get("content") or data.get("output"))
        return {"ok": bool(success), "status_code": response.status_code,
                "message": "Model responded successfully." if success else "API rejected the request or did not return a model response. Check URL, key, model and API format."}

    async def apply_live_settings(self, candidate: CockpitConfig, raw: dict) -> dict:
        from .ai_provider import AiProvider
        from .telegram_bridge import TelegramBridge
        from .webhook import ProtocolWebhook
        previous = self.config
        old_ai = self.ai
        self.config = candidate
        # An in-flight AI coroutine retains its old provider; new turns use
        # this one. Never change a provider's model halfway through a request.
        self.ai = AiProvider(candidate.ai)
        # Preserve provider sessions and calibrated token estimates. An
        # unrelated folder/webhook edit must not erase conversation continuity.
        for name in ("_response_context_sessions", "_anthropic_transcripts", "_context_calibrations"):
            setattr(self.ai, name, getattr(old_ai, name, {}))
        hook = candidate.protocol_webhook
        roots = tuple(Path(p) for p in [candidate.runs_dir, candidate.captures_dir,
                                      str(self.recorder.runs_dir), HARNESS_ROOT])
        self.protocol_webhook = ProtocolWebhook(url=hook.url if hook.enabled else "", secret=hook.secret,
            secret_env=hook.secret_env, timeout_seconds=hook.timeout_seconds,
            max_image_bytes=hook.max_image_bytes, allowed_roots=roots)
        if previous.telegram != candidate.telegram or previous.runtime_dir != candidate.runtime_dir:
            await self.telegram.close()
            self.telegram = TelegramBridge(
                candidate.telegram, Path(candidate.runtime_dir), self.handle_telegram_message,
                self.handle_telegram_callback,
            )
            if self._telegram_running:
                self.telegram.start()
        # Preserve append-only live runs in their original folder; new runs
        # use the saved destination, while the catalog can still read both.
        self._settings_run_roots = tuple(dict.fromkeys([Path(candidate.runs_dir),
                                      *[Path(p) for p in raw.get("history_runs_dirs", [])]]))
        self._selected_recorder.catalog_roots = self._settings_run_roots
        httpd = getattr(self, "_http_server", None)
        if httpd is not None:
            old_captures = httpd.output_settings.get("capture_roots", ())
            httpd.output_settings = {"runs_roots": self._settings_run_roots,
                "capture_roots": tuple(dict.fromkeys([candidate.captures_dir, *old_captures]))}
        self.mcp.command = candidate.mcp.command
        self.mcp.args = list(candidate.mcp.args)
        self.mcp.env = dict(candidate.mcp.env)
        self.mcp.errlog_path = str(Path(candidate.logs_dir or candidate.runs_dir) / "mcp.stderr.log")
        self.mcp.run_output_provider = lambda: self.settings_output_destinations()
        if candidate.unified_output:
            self.mcp.env["DROPLOGIC_OUTPUT_ROOT"] = str(self._selected_recorder.run_dir)
            self.mcp.env["DROPLOGIC_CAPTURE_ROOT"] = str(self._selected_recorder.run_dir / "captures")
            self.mcp.env["DROPLOGIC_LOG_DIR"] = str(self._selected_recorder.run_dir / "logs")
            self.mcp.env["DROPLOGIC_LOG_FILE"] = str(self._selected_recorder.run_dir / "logs" / "droplogic_debug.log")
            self.mcp.errlog_path = str(self._selected_recorder.run_dir / "logs" / "mcp.stderr.log")
        # MCP applies configure_run_output before its next normal tool call.
        # Existing capture routines keep the paths they already allocated.
        self.researcher.settings = {**self.researcher.settings, **{k: v for k, v in candidate.researcher.items()
            if k in {"enabled", "permissions", "default_permission", "active_profile", "request_timeout_seconds"}}}
        # Existing Docker mounts cannot be changed on a running container.
        # Credentials/settings have a live reload endpoint; folder/mount
        # changes take effect on its next explicit service start.
        if asdict(previous.speech) != asdict(candidate.speech):
            self._audio_transcriber = None
        deferred = []
        if (previous.host, previous.port) != (candidate.host, candidate.port):
            deferred.append("Harness listen address/port: next dashboard start")
        if asdict(previous.mcp) != asdict(candidate.mcp):
            deferred.append("MCP launch command/environment: next explicit MCP start; output destinations apply now")
        if any(previous.researcher.get(k) != candidate.researcher.get(k) for k in ("port", "private_dir")):
            deferred.append("Results Analysis connection port/private directory: next service start")
        if any(previous.researcher.get(k) != candidate.researcher.get(k) for k in ("sources", "runs_dir", "memory", "cpus")):
            deferred.append("Results Analysis Docker folders/mounts/resources: next explicit container start")
        if hook.enabled and not self.protocol_webhook.enabled:
            deferred.append("Protocol notifications are enabled but require a secret before they can be sent")
        if candidate.researcher.get("enabled") and (Path(self.researcher.settings["private_dir"]) / "token").is_file():
            try:
                await asyncio.to_thread(self.researcher.request, "POST", "/configure", {
                    "profiles": [asdict(p) for p in candidate.ai.profiles],
                    **{k: candidate.researcher[k] for k in ("permissions", "default_permission", "active_profile", "request_timeout_seconds")}})
            except Exception:
                deferred.append("Results Analysis did not accept live model settings; apply them on the next explicit container start")
        await self.broadcast_json({"type": "status", "status": self.status()})
        return {"message": "Settings saved and applied. New AI turns and captures use the updated configuration.",
                "deferred": deferred}

    def settings_output_destinations(self) -> tuple[str, str]:
        from .output_layout import run_capture_dir, run_log_dir
        if self.config.unified_output:
            # A live run stays where it was created.
            return str(run_capture_dir(self.recorder.runs_dir, self.recorder.run_id)), str(run_log_dir(self.recorder.runs_dir, self.recorder.run_id))
        return self.config.captures_dir, self.config.mcp.env.get("DROPLOGIC_LOG_DIR", str(self.config.logs_dir))
