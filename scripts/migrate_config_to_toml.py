"""Merge existing dashboard/API configuration into a private TOML file.

Run from the repository: python scripts/migrate_config_to_toml.py --source
config.local.json --output config.toml. Refuses to overwrite existing files.
No credentials or configuration content are printed. No hardware is initialized.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
import re
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import AiConfig, CockpitConfig, SpeechConfig, COCKPIT_ROOT, load_config


def to_toml(data):
    """Serialize the JSON-compatible dashboard schema, omitting null defaults."""
    lines = []

    def key_text(key):
        return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key, ensure_ascii=False)

    def scalar(value):
        if isinstance(value, dict):
            return "{ " + ", ".join(key_text(key) + " = " + scalar(item)
                                     for key, item in value.items() if item is not None) + " }"
        if isinstance(value, list):
            return "[" + ", ".join(scalar(item) for item in value) + "]"
        if isinstance(value, (str, bool, int, float)):
            return json.dumps(value, ensure_ascii=False, allow_nan=False)
        raise ValueError(f"Unsupported TOML value type: {type(value).__name__}")

    def table(values, prefix=(), array=False):
        if prefix:
            path = ".".join(key_text(key) for key in prefix)
            lines.extend(["", ("[[" if array else "[") + path + ("]]" if array else "]")])
        nested = []
        for key, value in values.items():
            if value is None:
                continue
            if key == "chat_template_kwargs":
                if value:
                    lines.append(key_text(key) + " = " + scalar(value))
            elif isinstance(value, dict) or (isinstance(value, list) and value and isinstance(value[0], dict)):
                nested.append((key, value))
            else:
                lines.append(key_text(key) + " = " + scalar(value))
        for key, value in nested:
            if isinstance(value, dict):
                table(value, prefix + (key,))
            else:
                for item in value:
                    table(item, prefix + (key,), array=True)

    table(data)
    return "\n".join(lines) + "\n"


def migrate(source, destination):
    cfg = load_config(source)
    data = asdict(cfg)
    data.pop("config_path", None)
    # Resolved built-in sources are implicit; serializing them would duplicate IDs.
    data["researcher"]["sources"] = [s for s in data["researcher"].get("sources", []) if s["id"] not in {"dashboard", "captures"}]
    data["ai"]["external_files_enabled"] = False
    # The loader resolved credentials/defaults into every profile. These fields
    # now describe the active model at runtime, not shared AI configuration.
    for key in ("ai_config_file", "ai_auth_file", "base_url", "model", "provider_name",
                "wire_api", "reasoning_effort", "reasoning_summary", "reasoning_context",
                "chat_template_kwargs", "api_key"):
        data["ai"].pop(key, None)
    # Omit unchanged advanced defaults to keep the file editable.
    always_ai = {"enabled", "active_profile", "external_files_enabled", "max_context_tokens",
                 "anthropic_cache_ttl", "anthropic_cache_mode", "profiles"}
    ai_defaults = asdict(AiConfig())
    data["ai"] = {key: value for key, value in data["ai"].items()
                  if key in always_ai or value != ai_defaults.get(key)}

    def existing_path(value):
        path = Path(os.path.expandvars(os.path.expanduser(str(value))))
        return str((path if path.is_absolute() else COCKPIT_ROOT / path).resolve())

    runs = existing_path(cfg.runs_dir)
    scene = cfg.mcp.env.get("DROPLOGIC_DASHBOARD_SCENE_PATH")
    data["paths"] = {
        "dashboard": {"runs": runs, "logs": existing_path(cfg.logs_dir or runs),
                      "runtime": str(Path(scene).parent) if scene else existing_path(cfg.runtime_dir)},
        "droplogic": {"captures": existing_path(cfg.captures_dir)},
    }
    for key, env in (("logs", "DROPLOGIC_LOG_DIR"), ("runtime", "DROPLOGIC_RUNTIME_DIR")):
        if cfg.mcp.env.get(env):
            data["paths"]["droplogic"][key] = existing_path(cfg.mcp.env[env])
    for key in ("runs_dir", "logs_dir", "runtime_dir", "captures_dir"):
        data.pop(key, None)
    defaults = asdict(CockpitConfig())
    speech_defaults = asdict(SpeechConfig())
    data["speech"] = {key: value for key, value in data["speech"].items()
                      if key in {"enabled", "preload"} or value != speech_defaults.get(key)}
    scalars = {key: value for key, value in data.items()
               if not isinstance(value, dict)
               and (key in {"host", "port"} or value != defaults.get(key))}
    data = {**scalars, "paths": data["paths"], "ai": data["ai"],
            "mcp": data["mcp"], "speech": data["speech"]}
    text = ("# Private Dashboard configuration. Do not commit credentials.\n"
            "# [ai] holds common settings; active_profile selects a [[ai.profiles]] id.\n"
            "# Each [[ai.profiles]] starts a new model; inline kwargs belong to that model.\n"
            + to_toml(data))
    import tomllib
    tomllib.loads(text)  # Validate before writing any configuration.
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    print(f"Created private configuration: {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--output", default="config.toml")
    args = parser.parse_args()
    migrate(args.source, args.output)
