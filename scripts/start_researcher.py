"""Start/update the managed Docker runtime. Credentials are never command arguments."""
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import COCKPIT_ROOT, load_config
from backend.researcher import ResearcherBridge
from researcher.profiles import supported_profiles


class DockerCommandError(RuntimeError):
    """A Docker CLI command failed with actionable diagnostics."""

    def __init__(self, args, returncode, stdout="", stderr=""):
        self.args_list = list(args)
        self.returncode = returncode
        self.stdout = stdout or ""
        self.stderr = stderr or ""
        detail = (self.stderr.strip() or self.stdout.strip() or "no diagnostic output")
        super().__init__(f"docker {' '.join(self.args_list)} failed with exit code {returncode}: {detail}")


def _credential_session_failure(error: DockerCommandError) -> bool:
    text = f"{error.stdout}\n{error.stderr}".lower()
    return "error getting credentials" in text or "logon session does not exist" in text


def resolve_docker_executable():
    """Find Docker without requiring a newly opened Windows shell."""
    executable = shutil.which("docker")
    if executable:
        return executable

    if sys.platform == "win32":
        candidates = []
        for variable in ("ProgramFiles", "ProgramW6432"):
            root = os.environ.get(variable)
            if root:
                candidates.append(
                    Path(root) / "Docker" / "Docker" / "resources" / "bin" / "docker.exe"
                )
        candidates.append(
            Path(r"C:\Program Files\Docker\Docker\resources\bin\docker.exe")
        )
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return None


def _docker_without_credential_helper(base_env, docker_executable="docker"):
    """Return an env using the active Linux Desktop daemon without desktop.exe creds."""
    env = dict(base_env)
    context = subprocess.run(
        [docker_executable, "context", "inspect", "desktop-linux", "--format", "{{.Endpoints.docker.Host}}"],
        check=False,
        text=True,
        capture_output=True,
        env=base_env,
        timeout=30,
    )
    endpoint = context.stdout.strip()
    if context.returncode != 0 or not endpoint:
        raise DockerCommandError(
            ["context", "inspect", "desktop-linux"], context.returncode,
            context.stdout, context.stderr,
        )
    config_dir = Path(tempfile.mkdtemp(prefix="droplogic-docker-config-"))
    (config_dir / "config.json").write_text(
        json.dumps({"auths": {}, "currentContext": "desktop-linux"}), encoding="utf-8"
    )
    env["DOCKER_CONFIG"] = str(config_dir)
    env["DOCKER_HOST"] = endpoint
    return env, config_dir


def _existing_researcher_image(docker):
    result = docker(
        "image", "ls", "--filter", "reference=droplogic-researcher:*",
        "--format", "{{.Repository}}:{{.Tag}}\\t{{.CreatedAt}}", capture=True,
        check=False,
    )
    candidates = []
    for line in (result.stdout or "").splitlines():
        image, _, created = line.partition("\t")
        if image.startswith("droplogic-researcher:") and image != "droplogic-researcher:<none>":
            candidates.append((created, image))
    return max(candidates, default=("", ""))[1]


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
    values = {k: settings[k] for k in ("permissions", "default_permission", "active_profile", "request_timeout_seconds")}
    values["token"] = token
    lines = [f"{key} = {toml_value(value)}" for key, value in values.items() if value is not None]
    for fields in supported_profiles([asdict(p) for p in config.ai.profiles]):
        lines.append("\n[[profiles]]")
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
    docker_executable = resolve_docker_executable()
    if docker_executable is None:
        raise SystemExit(
            "Results Analysis requires the Docker CLI. It was not found on PATH or in "
            "Docker Desktop's standard installation directory. Start Docker Desktop, "
            "then reopen PowerShell or add Docker's resources\\bin directory to PATH."
        )

    docker_env = os.environ.copy()

    def docker(*args, capture=False, check=True, env=None, timeout=60):
        try:
            result = subprocess.run(
                [docker_executable, *args], check=False, text=True, capture_output=capture,
                env=env or docker_env, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise SystemExit(
                f"Docker command timed out after {timeout}s: docker {' '.join(args)}"
            ) from exc
        except OSError as exc:
            raise SystemExit(f"Docker CLI could not be started: {exc}") from exc
        if check and result.returncode:
            raise DockerCommandError(args, result.returncode, result.stdout, result.stderr)
        return result

    try:
        docker("info", "--format", "{{.ServerVersion}} {{.OSType}}", capture=True)
    except DockerCommandError as exc:
        raise SystemExit(
            "Docker CLI is installed but the Linux daemon/context is unavailable. "
            f"Check Docker Desktop and `docker context ls`. Details: {exc}"
        ) from exc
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
        cached_image = docker("image", "inspect", image, capture=True, check=False)
        if cached_image.returncode == 0:
            print(f"Using cached Results Analysis image {image}", flush=True)
        else:
            print(f"Building Results Analysis image {image}; this can take several minutes", flush=True)
            try:
                docker("build", "--tag", image, str(context), capture=True, timeout=600)
            except DockerCommandError as exc:
                if not _credential_session_failure(exc):
                    raise SystemExit(f"Researcher image build failed. Docker is installed, but the build failed: {exc}") from exc
                # Docker Desktop's credential helper can require an interactive Windows
                # logon session. Public base images do not need it, so retry without it.
                print("Docker credentials unavailable; retrying public image build", flush=True)
                try:
                    clean_env, clean_config = _docker_without_credential_helper(
                        docker_env, docker_executable
                    )
                    try:
                        docker("build", "--tag", image, str(context), capture=True, env=clean_env, timeout=600)
                    finally:
                        shutil.rmtree(clean_config, ignore_errors=True)
                except DockerCommandError as retry_exc:
                    fallback = _existing_researcher_image(docker)
                    if not fallback:
                        raise SystemExit(
                            "Researcher image build failed after retrying without Docker's credential helper. "
                            f"Docker is installed; inspect the registry/network error: {retry_exc}"
                        ) from retry_exc
                    image = fallback
                    print(
                        "Researcher build could not refresh public base images in this non-interactive "
                        f"Docker Desktop session; using existing validated image {image}. "
                        f"Original error: {retry_exc}",
                        file=sys.stderr,
                    )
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
