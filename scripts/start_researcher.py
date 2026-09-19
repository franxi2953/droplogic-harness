"""Start/update the managed Docker runtime. Credentials are never command arguments."""
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import COCKPIT_ROOT, load_config
from backend.researcher import ResearcherBridge


def toml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(json.dumps(k) + " = " + toml_value(v) for k, v in value.items() if v is not None) + " }"
    return json.dumps(str(value), ensure_ascii=False)


def exported_config(config, token):
    settings = config.researcher
    values = {k: settings[k] for k in ("permissions", "default_permission", "active_profile", "exec_timeout", "max_rounds")}
    values["token"] = token
    lines = [f"{key} = {toml_value(value)}" for key, value in values.items() if value is not None]
    for profile in config.ai.profiles:
        lines.append("\n[[profiles]]")
        fields = asdict(profile)
        fields["max_context_tokens"] = min(profile.max_context_tokens or 122000, config.ai.max_context_tokens or 122000)
        lines.extend(f"{key} = {toml_value(value)}" for key, value in fields.items() if value is not None)
    return "\n".join(lines) + "\n"


def mount_args(settings, config_file):
    mounts = [(settings["runs_dir"], "/runs", False), (str(config_file), "/config/config.toml", True)]
    mounts += [(s["path"], "/sources/" + s["id"], True) for s in settings["sources"]]
    args = []
    for source, target, readonly in mounts:
        if "," in source:
            raise ValueError("Docker mount paths cannot contain commas")
        args.extend(["--mount", f"type=bind,source={source},target={target}" + (",readonly" if readonly else "")])
    return args


def main():
    config = load_config()
    settings = config.researcher
    if not settings["enabled"]:
        print("Results Analysis disabled in config.toml")
        return
    private = Path(settings["private_dir"])
    private.mkdir(parents=True, exist_ok=True)
    token_path = private / "token"
    if not token_path.exists():
        token_path.write_text(secrets.token_urlsafe(32), encoding="utf-8")
        token_path.chmod(0o600)
    token = token_path.read_text().strip()
    content = exported_config(config, token)
    context = COCKPIT_ROOT / "researcher"
    digest = hashlib.sha256(content.encode() + json.dumps(settings, sort_keys=True).encode())
    for path in sorted(context.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            digest.update(path.relative_to(context).as_posix().encode())
            digest.update(path.read_bytes())
    revision = digest.hexdigest()
    name = "droplogic-researcher-" + hashlib.sha256(str(COCKPIT_ROOT).encode()).hexdigest()[:10]
    def docker(*args, capture=False, check=True):
        return subprocess.run(["docker", *args], check=check, text=True, capture_output=capture)
    try:
        docker("info", "--format", "{{.ServerVersion}}", capture=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        raise SystemExit("Results Analysis requires Docker Desktop with Linux containers. Start Docker Desktop and rerun start.ps1.")
    existing = docker("inspect", "--format", '{{index .Config.Labels "droplogic.revision"}}', name, capture=True, check=False)
    bridge = ResearcherBridge(config, Path(config.runs_dir))
    if existing.returncode == 0 and existing.stdout.strip() != revision:
        # Do not terminate accepted work just because Dashboard is relaunched.
        try:
            tasks = bridge.request("GET", "/tasks")["items"]
        except ValueError:
            running = docker("inspect", "--format", "{{.State.Running}}", name, capture=True).stdout.strip()
            if running == "true":
                raise SystemExit("Researcher is running but unavailable; cannot safely update it. Inspect Docker logs before retrying.")
            tasks = []
        if any(t["status"] in {"queued", "running"} for t in tasks):
            print("Researcher has active jobs; keeping the current container. Configuration changes apply on the next idle restart.")
            return
        docker("stop", "--time", "15", name, capture=True)
        docker("rm", name, capture=True)
        existing = None
    if existing is None or existing.returncode != 0:
        for directory in [settings["runs_dir"], *[s["path"] for s in settings["sources"]]]:
            Path(directory).mkdir(parents=True, exist_ok=True)
        config_file = private / "config.toml"
        config_file.write_text(content, encoding="utf-8")
        config_file.chmod(0o600)
        image = "droplogic-researcher:" + revision[:12]
        docker("build", "--tag", image, str(context))
        docker("run", "--detach", "--name", name, "--label", "droplogic.revision=" + revision,
               "--restart", "unless-stopped", "--init", "--security-opt", "no-new-privileges:true",
               "--memory", settings["memory"], "--cpus", str(settings["cpus"]), "--pids-limit", "256",
               "--publish", f"127.0.0.1:{settings['port']}:8790", *mount_args(settings, config_file), image, capture=True)
    else:
        docker("start", name, capture=True)
    for _ in range(60):
        try:
            bridge.request("GET", "/status")
            print(f"Results Analysis ready (Docker: {name})")
            return
        except ValueError:
            time.sleep(1)
    raise SystemExit("Researcher did not become ready. Inspect docker logs " + name)


if __name__ == "__main__":
    main()
