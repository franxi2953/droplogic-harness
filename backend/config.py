from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


COCKPIT_ROOT = Path(__file__).resolve().parents[1]
GITHUB_ROOT = COCKPIT_ROOT.parent
DROPLOGIC_ROOT = Path(os.environ.get("DROPLOGIC_REPO", GITHUB_ROOT / "DropLogic"))
COCKPIT_CONTEXT_ROOT = COCKPIT_ROOT / "context" / "boxmini"


def expand_path(value: str | None) -> str | None:
    if not value:
        return value
    expanded = os.path.expandvars(value)
    expanded = os.path.expanduser(expanded)
    return expanded


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    if path.suffix.lower() == ".toml":
        import tomllib
        with path.open("rb") as handle:
            return tomllib.load(handle)
    with path.open("r", encoding="utf-8-sig") as handle:
        return json.load(handle)


@dataclass
class McpConfig:
    command: str = "py"
    args: list[str] = field(
        default_factory=lambda: [
            "-3.13",
            "-m",
            "droplogic.mcp.server",
            "--transport",
            "stdio",
            "--allow-real-hardware",
            "--config",
            "config.json",
        ]
    )
    env: dict[str, str] = field(
        default_factory=lambda: {
            "PYTHONPATH": ".",
            "DROPLOGIC_LOG_DIR": "%LOCALAPPDATA%/DropLogic/logs",
        }
    )


@dataclass
class AuxiliaryMcpConfig:
    id: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    enabled: bool = False
    tool_prefix: str = "report_"
    allowed_tools: list[str] = field(default_factory=list)


@dataclass
class AiProfile:
    id: str
    label: str
    base_url: str | None = None
    model: str | None = None
    provider_name: str | None = None
    wire_api: str = "responses"
    reasoning_effort: str | None = None
    reasoning_summary: str | None = None
    reasoning_context: str | None = None
    max_context_tokens: int | None = None
    # Extra OpenAI-compatible request fields used by local runtimes. Qwen3.6
    # uses chat_template_kwargs to enable and preserve its thinking channel.
    chat_template_kwargs: dict[str, Any] = field(default_factory=dict)
    api_key: str | None = None
    api_key_id: str | None = None
    api_key_env: str | None = None


@dataclass
class AiConfig:
    enabled: bool = True
    base_url: str | None = None
    model: str | None = None
    provider_name: str | None = None
    wire_api: str = "responses"
    reasoning_effort: str | None = None
    reasoning_summary: str | None = "auto"
    reasoning_context: str | None = None
    chat_template_kwargs: dict[str, Any] = field(default_factory=dict)
    api_key: str | None = None
    # Single local source of truth for model endpoints, profiles, and keys.
    ai_config_file: str = "backend/apis.local.json"
    ai_auth_file: str = "backend/ai_auth.local.json"
    # When false, the primary Cockpit config is self-contained: profiles and
    # ``api_keys`` are read only from that file (or from per-profile
    # ``api_key``/``api_key_env`` values).  The legacy split files remain the
    # default for existing installations.
    external_files_enabled: bool = True
    active_profile: str | None = None
    profiles: list[AiProfile] = field(default_factory=list)
    # Authoritative dashboard-wide input budget. Every provider profile uses
    # the same ceiling so switching from DGX to a larger cloud model cannot
    # silently grow requests beyond the smallest supported context window.
    max_context_tokens: int | None = 122_000
    # Pre-budget cap used while constructing the event snapshot. The complete
    # serialized provider request is checked again against max_context_tokens;
    # that final token budget is authoritative.
    max_context_chars: int = 300_000
    target_context_chars: int = 40_000
    recent_event_target: int = 80
    large_event_chars: int = 6_000
    max_tool_output_chars: int = 4_000
    # Optional safety cap for agent tool rounds. None means the model may
    # continue until it stops requesting tools; set a positive value for an
    # explicit per-request cap.
    max_tool_rounds: int | None = None
    ai_context_summary_enabled: bool = True
    ai_context_summary_trigger_chars: int = 120_000
    ai_context_summary_max_chars: int = 12_000
    # Claude Messages only: immutable transcript prefix, explicit breakpoints,
    # and a fresh current-state/guide suffix after the reusable prefix.
    anthropic_prompt_cache_enabled: bool = True
    anthropic_cache_ttl: str = "1h"
    anthropic_cache_mode: str = "static_prefix"
    # Responses API: group requests from one run/profile so compatible
    # gateways can route an append-only conversation to the same prompt cache.
    responses_prompt_cache_key_enabled: bool = True
    # Keep the dashboard compaction policy provider-neutral. Native Responses
    # compaction is an explicit opt-in because compatible gateways may reject it.
    native_response_compaction_enabled: bool = False
    native_response_compaction_threshold: int = 200_000
    pinned_context_files: list[str] = field(
        default_factory=lambda: ["agent-guide.md", "cockpit-mode.md", "cartridge.default.json"]
    )


@dataclass
class SpeechConfig:
    enabled: bool = True
    engine: str = "faster_whisper"
    model: str = "large-v3-turbo"
    device: str = "auto"
    compute_type: str = "int8"
    language: str | None = None
    vad_filter: bool = True
    beam_size: int = 1
    best_of: int = 1
    temperature: float = 0.0
    condition_on_previous_text: bool = False
    preload: bool = False
    wake_enabled: bool = True
    wake_auto_start: bool = False
    wake_word: str = "BoxMini"
    wake_language: str | None = None
    wake_auto_submit: bool = True
    wake_command_max_seconds: int = 24
    wake_silence_ms: int = 1200
    wake_initial_silence_ms: int = 5000
    initial_prompt: str | None = (
        "DropLogic BoxMini laboratory control. Common words: BoxMini, DropLogic, "
        "dashboard, droplet, droplets, reservoir, injection, extraction, cartridge, "
        "whole cartridge, whole chip, matrix, electrodes, streamer, visualizer, "
        "Brightfield, FAM, coaxial, ring light, exposure, analog gain, stage, X axis, "
        "Y axis, Z axis, temperature, melting probes, IVT, TX TL, MCP."
    )
    hotwords: str | None = (
        "BoxMini DropLogic droplet droplets reservoir injection extraction cartridge "
        "whole cartridge whole chip matrix electrodes streamer visualizer Brightfield "
        "FAM coaxial ring light exposure analog gain stage temperature melting probes "
        "IVT TX TL MCP"
    )
    max_audio_seconds: int = 90
    max_audio_bytes: int = 25_000_000


@dataclass
class CockpitConfig:
    host: str = "127.0.0.1"
    port: int = 8787
    runs_dir: str = "runs"
    logs_dir: str | None = None
    runtime_dir: str = "runtime"
    captures_dir: str = field(default_factory=lambda: str(Path.home() / "Documents" / "DropLogic" / "captures"))
    live_frame_interval_seconds: float = 0.33
    live_scene_interval_seconds: float = 0.1
    live_streamer_interval_seconds: float = 0.12
    live_state_interval_seconds: float = 1.0
    mcp: McpConfig = field(default_factory=McpConfig)
    ai: AiConfig = field(default_factory=AiConfig)
    speech: SpeechConfig = field(default_factory=SpeechConfig)
    researcher: dict[str, Any] = field(default_factory=dict)


def load_config(path: str | None = None) -> CockpitConfig:
    configured_path = path or os.environ.get("COCKPIT_CONFIG")
    if configured_path:
        config_path = Path(configured_path)
    else:
        # A private full configuration is preferred when present.  Keep the
        # versioned example as a zero-setup fallback for existing installs.
        config_path = next((COCKPIT_ROOT / name for name in
                            ("config.toml", "config.local.json", "config.example.toml")
                            if (COCKPIT_ROOT / name).exists()), COCKPIT_ROOT / "config.example.toml")
    if not config_path.is_absolute():
        config_path = COCKPIT_ROOT / config_path
    raw = load_json(config_path)

    mcp_raw = raw.get("mcp", {}) if isinstance(raw, dict) else {}
    ai_raw = raw.get("ai", {}) if isinstance(raw, dict) else {}
    speech_raw = raw.get("speech", {}) if isinstance(raw, dict) else {}
    cfg = CockpitConfig(
        host=str(raw.get("host", "127.0.0.1")),
        port=int(raw.get("port", 8787)),
        runs_dir=str(raw.get("runs_dir", "runs")),
        live_frame_interval_seconds=float(raw.get("live_frame_interval_seconds", 0.33)),
        live_scene_interval_seconds=float(raw.get("live_scene_interval_seconds", 0.1)),
        live_streamer_interval_seconds=float(raw.get("live_streamer_interval_seconds", 0.12)),
        live_state_interval_seconds=float(raw.get("live_state_interval_seconds", 1.0)),
        mcp=McpConfig(
            command=str(mcp_raw.get("command", "py")),
            args=[str(item) for item in mcp_raw.get("args", McpConfig().args)],
            env={str(k): str(v) for k, v in mcp_raw.get("env", McpConfig().env).items()},
        ),
        ai=AiConfig(
            enabled=bool(ai_raw.get("enabled", True)),
            base_url=ai_raw.get("base_url"),
            model=ai_raw.get("model"),
            provider_name=ai_raw.get("provider_name"),
            wire_api=str(ai_raw.get("wire_api", "responses")),
            reasoning_effort=ai_raw.get("reasoning_effort"),
            reasoning_summary=ai_raw.get("reasoning_summary", "auto"),
            reasoning_context=ai_raw.get("reasoning_context"),
            chat_template_kwargs=(
                dict(ai_raw["chat_template_kwargs"])
                if isinstance(ai_raw.get("chat_template_kwargs"), dict)
                else {}
            ),
            api_key=ai_raw.get("api_key"),
            ai_config_file=str(ai_raw.get("ai_config_file", "backend/apis.local.json")),
            ai_auth_file=str(ai_raw.get("ai_auth_file", "backend/ai_auth.local.json")),
            external_files_enabled=bool(ai_raw.get("external_files_enabled", True)),
            active_profile=ai_raw.get("active_profile") or ai_raw.get("active_profile_id"),
            profiles=[
                parse_ai_profile(item)
                for item in ai_raw.get("profiles", [])
                if isinstance(item, dict)
            ],
            max_context_tokens=(
                int(ai_raw["max_context_tokens"])
                if ai_raw.get("max_context_tokens") is not None
                else AiConfig().max_context_tokens
            ),
            max_context_chars=int(ai_raw.get("max_context_chars", 300_000)),
            target_context_chars=int(ai_raw.get("target_context_chars", 40_000)),
            recent_event_target=int(ai_raw.get("recent_event_target", 80)),
            large_event_chars=int(ai_raw.get("large_event_chars", 6_000)),
            max_tool_output_chars=int(ai_raw.get("max_tool_output_chars", 4_000)),
            max_tool_rounds=parse_optional_int(ai_raw.get("max_tool_rounds")),
            ai_context_summary_enabled=bool(ai_raw.get("ai_context_summary_enabled", True)),
            ai_context_summary_trigger_chars=int(ai_raw.get("ai_context_summary_trigger_chars", 120_000)),
            ai_context_summary_max_chars=int(ai_raw.get("ai_context_summary_max_chars", 12_000)),
            anthropic_prompt_cache_enabled=bool(ai_raw.get("anthropic_prompt_cache_enabled", True)),
            anthropic_cache_ttl=str(ai_raw.get("anthropic_cache_ttl", "1h")),
            anthropic_cache_mode=str(ai_raw.get("anthropic_cache_mode", "static_prefix")),
            responses_prompt_cache_key_enabled=bool(
                ai_raw.get("responses_prompt_cache_key_enabled", True)
            ),
            native_response_compaction_enabled=bool(ai_raw.get("native_response_compaction_enabled", False)),
            native_response_compaction_threshold=int(ai_raw.get("native_response_compaction_threshold", 200_000)),
            pinned_context_files=[
                str(item)
                for item in ai_raw.get(
                    "pinned_context_files",
                    AiConfig().pinned_context_files,
                )
            ],
        ),
        speech=SpeechConfig(
            enabled=bool(speech_raw.get("enabled", True)),
            engine=str(speech_raw.get("engine", "faster_whisper")),
            model=str(speech_raw.get("model", "large-v3-turbo")),
            device=str(speech_raw.get("device", "auto")),
            compute_type=str(speech_raw.get("compute_type", "int8")),
            language=speech_raw.get("language"),
            vad_filter=bool(speech_raw.get("vad_filter", True)),
            beam_size=int(speech_raw.get("beam_size", 1)),
            best_of=int(speech_raw.get("best_of", 1)),
            temperature=float(speech_raw.get("temperature", 0.0)),
            condition_on_previous_text=bool(speech_raw.get("condition_on_previous_text", False)),
            preload=bool(speech_raw.get("preload", SpeechConfig().preload)),
            wake_enabled=bool(speech_raw.get("wake_enabled", True)),
            wake_auto_start=bool(speech_raw.get("wake_auto_start", False)),
            wake_word=str(speech_raw.get("wake_word", "BoxMini")),
            wake_language=speech_raw.get("wake_language"),
            wake_auto_submit=bool(speech_raw.get("wake_auto_submit", True)),
            wake_command_max_seconds=int(speech_raw.get("wake_command_max_seconds", 24)),
            wake_silence_ms=int(speech_raw.get("wake_silence_ms", 1200)),
            wake_initial_silence_ms=int(speech_raw.get("wake_initial_silence_ms", 5000)),
            initial_prompt=speech_raw.get("initial_prompt", SpeechConfig().initial_prompt),
            hotwords=speech_raw.get("hotwords", SpeechConfig().hotwords),
            max_audio_seconds=int(speech_raw.get("max_audio_seconds", 90)),
            max_audio_bytes=int(speech_raw.get("max_audio_bytes", 25_000_000)),
        ),
    )
    # Inline credentials are supported for a single, private configuration
    # file.  They are applied before the optional legacy files so that the
    # latter can still fill missing keys without replacing explicit values.
    inline_keys = ai_raw.get("api_keys") if isinstance(ai_raw, dict) else None
    if isinstance(inline_keys, dict):
        apply_ai_auth(cfg.ai, {"api_keys": inline_keys})
    apply_dashboard_ai_files(cfg.ai)
    apply_env_overrides(cfg)
    apply_output_paths(cfg, raw.get("paths", {}), config_path.parent)
    finalize_ai_profiles(cfg.ai)
    from .researcher import resolve_settings
    cfg.researcher = resolve_settings(raw.get("researcher", {}), config_path.parent, cfg)
    return cfg


def apply_output_paths(cfg: CockpitConfig, paths: dict[str, Any], base: Path) -> None:
    """Resolve operator output destinations once, before starting any process.

    TOML/JSON path-table values override legacy output environment settings.
    This does not load DropLogic or give agents access to these directories.
    """
    def absolute(value):
        path = Path(expand_path(str(value)) or str(value))
        return str((path if path.is_absolute() else base / path).resolve())

    dashboard = paths.get("dashboard", {})
    droplogic = paths.get("droplogic", {})
    for name, values, allowed in (
        ("dashboard", dashboard, {"root", "runs", "logs", "runtime"}),
        ("droplogic", droplogic, {"root", "captures", "logs", "runtime"}),
    ):
        if not isinstance(values, dict) or set(values) - allowed:
            raise ValueError(f"Invalid paths.{name}; allowed keys: {sorted(allowed)}")
    dash_root = absolute(dashboard["root"]) if dashboard.get("root") else None
    for key in ("runs", "logs", "runtime"):
        value = dashboard.get(key)
        if value is not None or dash_root:
            setattr(cfg, f"{key}_dir", absolute(value) if value is not None else str(Path(dash_root) / key))
    # Scene producer and consumer must share the very same path.
    if dashboard.get("runtime") is not None or dash_root:
        cfg.mcp.env["DROPLOGIC_DASHBOARD_SCENE_PATH"] = str(Path(cfg.runtime_dir) / "dashboard_scene.json")
    env_names = {"root": "DROPLOGIC_OUTPUT_ROOT", "captures": "DROPLOGIC_CAPTURE_ROOT",
                 "logs": "DROPLOGIC_LOG_DIR", "runtime": "DROPLOGIC_RUNTIME_DIR"}
    drop_root = absolute(droplogic["root"]) if droplogic.get("root") else None
    for key, env_name in env_names.items():
        if key in droplogic:
            cfg.mcp.env[env_name] = absolute(droplogic[key])
        elif drop_root and key != "root":
            cfg.mcp.env[env_name] = str(Path(drop_root) / key)
    # An explicit logs directory supersedes an inherited per-file override.
    if drop_root or "logs" in droplogic:
        cfg.mcp.env["DROPLOGIC_LOG_FILE"] = str(Path(cfg.mcp.env["DROPLOGIC_LOG_DIR"]) / "droplogic_debug.log")
    cfg.captures_dir = cfg.mcp.env.get("DROPLOGIC_CAPTURE_ROOT") or os.environ.get("DROPLOGIC_CAPTURE_ROOT") or cfg.captures_dir


def apply_output_paths(cfg: CockpitConfig, paths: dict[str, Any], base: Path) -> None:
    """Resolve operator output destinations once, before starting any process.

    TOML/JSON path-table values override legacy output environment settings.
    This does not load DropLogic or give agents access to these directories.
    """
    def absolute(value):
        path = Path(expand_path(str(value)) or str(value))
        return str((path if path.is_absolute() else base / path).resolve())

    dashboard = paths.get("dashboard", {})
    droplogic = paths.get("droplogic", {})
    for name, values, allowed in (
        ("dashboard", dashboard, {"root", "runs", "logs", "runtime"}),
        ("droplogic", droplogic, {"root", "captures", "logs", "runtime"}),
    ):
        if not isinstance(values, dict) or set(values) - allowed:
            raise ValueError(f"Invalid paths.{name}; allowed keys: {sorted(allowed)}")
    dash_root = absolute(dashboard["root"]) if dashboard.get("root") else None
    for key in ("runs", "logs", "runtime"):
        value = dashboard.get(key)
        if value is not None or dash_root:
            setattr(cfg, f"{key}_dir", absolute(value) if value is not None else str(Path(dash_root) / key))
    # Scene producer and consumer must share the very same path.
    if dashboard.get("runtime") is not None or dash_root:
        cfg.mcp.env["DROPLOGIC_DASHBOARD_SCENE_PATH"] = str(Path(cfg.runtime_dir) / "dashboard_scene.json")
    env_names = {"root": "DROPLOGIC_OUTPUT_ROOT", "captures": "DROPLOGIC_CAPTURE_ROOT",
                 "logs": "DROPLOGIC_LOG_DIR", "runtime": "DROPLOGIC_RUNTIME_DIR"}
    drop_root = absolute(droplogic["root"]) if droplogic.get("root") else None
    for key, env_name in env_names.items():
        if key in droplogic:
            cfg.mcp.env[env_name] = absolute(droplogic[key])
        elif drop_root and key != "root":
            cfg.mcp.env[env_name] = str(Path(drop_root) / key)
    # An explicit logs directory supersedes an inherited per-file override.
    if drop_root or "logs" in droplogic:
        cfg.mcp.env["DROPLOGIC_LOG_FILE"] = str(Path(cfg.mcp.env["DROPLOGIC_LOG_DIR"]) / "droplogic_debug.log")
    cfg.captures_dir = cfg.mcp.env.get("DROPLOGIC_CAPTURE_ROOT") or os.environ.get("DROPLOGIC_CAPTURE_ROOT") or cfg.captures_dir


def parse_ai_profile(raw: dict[str, Any]) -> AiProfile:
    model = raw.get("model")
    profile_id = str(raw.get("id") or raw.get("profile_id") or profile_id_from_model(model) or "model")
    return AiProfile(
        id=profile_id,
        label=str(raw.get("label") or raw.get("name") or profile_id),
        base_url=raw.get("base_url"),
        model=str(model) if model else None,
        provider_name=raw.get("provider_name"),
        wire_api=str(raw.get("wire_api", "responses")),
        reasoning_effort=raw.get("reasoning_effort"),
        reasoning_summary=raw.get("reasoning_summary"),
        reasoning_context=raw.get("reasoning_context"),
        max_context_tokens=(
            int(raw["max_context_tokens"])
            if raw.get("max_context_tokens") is not None
            else None
        ),
        chat_template_kwargs=(
            dict(raw["chat_template_kwargs"])
            if isinstance(raw.get("chat_template_kwargs"), dict)
            else {}
        ),
        api_key=raw.get("api_key"),
        api_key_id=raw.get("api_key_id") or raw.get("key_id"),
        api_key_env=raw.get("api_key_env"),
    )


def apply_dashboard_ai_files(ai: AiConfig) -> None:
    if not ai.external_files_enabled:
        return
    explicit_config_path = os.environ.get("DASHBOARD_APIS_FILE") or os.environ.get("DASHBOARD_AI_CONFIG")
    config_path = resolve_dashboard_path(
        explicit_config_path or ai.ai_config_file,
        default_filename="apis.local.json",
    )
    raw_config = load_json(config_path)
    # Keep existing installations working while the unified APIs file becomes
    # the canonical configuration.
    if not raw_config and not explicit_config_path and config_path.name == "apis.local.json":
        raw_config = load_json(
            resolve_dashboard_path(
                "backend/ai_config.local.json",
                default_filename="ai_config.local.json",
            )
        )
    if raw_config:
        if "enabled" in raw_config:
            ai.enabled = bool(raw_config["enabled"])
        ai.base_url = raw_config.get("base_url", ai.base_url)
        ai.model = raw_config.get("model", ai.model)
        ai.provider_name = raw_config.get("provider_name", ai.provider_name)
        ai.wire_api = str(raw_config.get("wire_api", ai.wire_api))
        ai.reasoning_effort = raw_config.get("reasoning_effort", ai.reasoning_effort)
        ai.reasoning_summary = raw_config.get("reasoning_summary", ai.reasoning_summary)
        ai.reasoning_context = raw_config.get("reasoning_context", ai.reasoning_context)
        if raw_config.get("max_context_tokens") is not None:
            ai.max_context_tokens = int(raw_config["max_context_tokens"])
        ai.api_key = raw_config.get("api_key", ai.api_key)
        if isinstance(raw_config.get("chat_template_kwargs"), dict):
            ai.chat_template_kwargs = dict(raw_config["chat_template_kwargs"])
        ai.native_response_compaction_enabled = bool(
            raw_config.get("native_response_compaction_enabled", ai.native_response_compaction_enabled)
        )
        ai.anthropic_prompt_cache_enabled = bool(
            raw_config.get("anthropic_prompt_cache_enabled", ai.anthropic_prompt_cache_enabled)
        )
        ai.anthropic_cache_ttl = str(raw_config.get("anthropic_cache_ttl", ai.anthropic_cache_ttl))
        ai.anthropic_cache_mode = str(raw_config.get("anthropic_cache_mode", ai.anthropic_cache_mode))
        ai.responses_prompt_cache_key_enabled = bool(
            raw_config.get(
                "responses_prompt_cache_key_enabled",
                ai.responses_prompt_cache_key_enabled,
            )
        )
        ai.native_response_compaction_threshold = int(
            raw_config.get("native_response_compaction_threshold", ai.native_response_compaction_threshold)
        )
        ai.active_profile = raw_config.get("active_profile") or raw_config.get("active_profile_id") or ai.active_profile
        if isinstance(raw_config.get("profiles"), list):
            ai.profiles = [
                parse_ai_profile(item)
                for item in raw_config["profiles"]
                if isinstance(item, dict)
            ]

        inline_keys = raw_config.get("api_keys")
        if isinstance(inline_keys, dict):
            apply_ai_auth(ai, {"api_keys": inline_keys})

    auth = load_json(
        resolve_dashboard_path(
            os.environ.get("DASHBOARD_AI_AUTH", ai.ai_auth_file),
            default_filename="ai_auth.local.json",
        )
    )
    apply_ai_auth(ai, auth)


def apply_env_overrides(cfg: CockpitConfig) -> None:
    cfg.host = os.environ.get("COCKPIT_HOST", cfg.host)
    cfg.port = int(os.environ.get("COCKPIT_PORT", cfg.port))
    cfg.runs_dir = os.environ.get("COCKPIT_RUNS_DIR", cfg.runs_dir)
    cfg.live_frame_interval_seconds = float(
        os.environ.get("COCKPIT_LIVE_FRAME_INTERVAL_SECONDS", cfg.live_frame_interval_seconds)
    )
    cfg.live_scene_interval_seconds = float(
        os.environ.get("COCKPIT_LIVE_SCENE_INTERVAL_SECONDS", cfg.live_scene_interval_seconds)
    )
    cfg.live_streamer_interval_seconds = float(
        os.environ.get("COCKPIT_LIVE_STREAMER_INTERVAL_SECONDS", cfg.live_streamer_interval_seconds)
    )
    cfg.live_state_interval_seconds = float(
        os.environ.get("COCKPIT_LIVE_STATE_INTERVAL_SECONDS", cfg.live_state_interval_seconds)
    )
    cfg.ai.base_url = os.environ.get("COCKPIT_AI_BASE_URL", cfg.ai.base_url)
    cfg.ai.model = os.environ.get("COCKPIT_AI_MODEL", cfg.ai.model)
    cfg.ai.provider_name = os.environ.get("COCKPIT_AI_PROVIDER_NAME", cfg.ai.provider_name)
    cfg.ai.wire_api = os.environ.get("COCKPIT_AI_WIRE_API", cfg.ai.wire_api)
    cfg.ai.reasoning_effort = os.environ.get("COCKPIT_AI_REASONING_EFFORT", cfg.ai.reasoning_effort)
    cfg.ai.reasoning_summary = os.environ.get("COCKPIT_AI_REASONING_SUMMARY", cfg.ai.reasoning_summary)
    cfg.ai.reasoning_context = os.environ.get("COCKPIT_AI_REASONING_CONTEXT", cfg.ai.reasoning_context)
    chat_template_kwargs_json = os.environ.get("COCKPIT_AI_CHAT_TEMPLATE_KWARGS_JSON")
    if chat_template_kwargs_json:
        try:
            parsed_chat_template_kwargs = json.loads(chat_template_kwargs_json)
            if isinstance(parsed_chat_template_kwargs, dict):
                cfg.ai.chat_template_kwargs = parsed_chat_template_kwargs
        except json.JSONDecodeError:
            pass
    cfg.ai.ai_config_file = os.environ.get(
        "DASHBOARD_APIS_FILE",
        os.environ.get("DASHBOARD_AI_CONFIG", cfg.ai.ai_config_file),
    )
    cfg.ai.ai_auth_file = os.environ.get("DASHBOARD_AI_AUTH", cfg.ai.ai_auth_file)
    cfg.ai.active_profile = os.environ.get("COCKPIT_AI_PROFILE", cfg.ai.active_profile)
    profiles_json = os.environ.get("COCKPIT_AI_PROFILES_JSON")
    if profiles_json:
        try:
            parsed_profiles = json.loads(profiles_json)
            if isinstance(parsed_profiles, list):
                cfg.ai.profiles = [parse_ai_profile(item) for item in parsed_profiles if isinstance(item, dict)]
        except json.JSONDecodeError:
            pass
    cfg.ai.max_context_chars = int(os.environ.get("COCKPIT_AI_MAX_CONTEXT_CHARS", cfg.ai.max_context_chars))
    cfg.ai.target_context_chars = int(
        os.environ.get("COCKPIT_AI_TARGET_CONTEXT_CHARS", cfg.ai.target_context_chars)
    )
    max_context_tokens = os.environ.get("COCKPIT_AI_MAX_CONTEXT_TOKENS")
    if max_context_tokens is not None:
        cfg.ai.max_context_tokens = int(max_context_tokens)
    cfg.ai.recent_event_target = int(os.environ.get("COCKPIT_AI_RECENT_EVENT_TARGET", cfg.ai.recent_event_target))
    cfg.ai.large_event_chars = int(os.environ.get("COCKPIT_AI_LARGE_EVENT_CHARS", cfg.ai.large_event_chars))
    cfg.ai.max_tool_output_chars = int(
        os.environ.get("COCKPIT_AI_MAX_TOOL_OUTPUT_CHARS", cfg.ai.max_tool_output_chars)
    )
    cfg.ai.max_tool_rounds = parse_optional_int(
        os.environ.get("COCKPIT_AI_MAX_TOOL_ROUNDS"),
        cfg.ai.max_tool_rounds,
    )
    cfg.ai.ai_context_summary_enabled = parse_bool(
        os.environ.get("COCKPIT_AI_CONTEXT_SUMMARY_ENABLED"),
        cfg.ai.ai_context_summary_enabled,
    )
    cfg.ai.ai_context_summary_trigger_chars = int(
        os.environ.get("COCKPIT_AI_CONTEXT_SUMMARY_TRIGGER_CHARS", cfg.ai.ai_context_summary_trigger_chars)
    )
    cfg.ai.ai_context_summary_max_chars = int(
        os.environ.get("COCKPIT_AI_CONTEXT_SUMMARY_MAX_CHARS", cfg.ai.ai_context_summary_max_chars)
    )
    cfg.ai.native_response_compaction_enabled = parse_bool(
        os.environ.get("COCKPIT_AI_NATIVE_RESPONSE_COMPACTION_ENABLED"),
        cfg.ai.native_response_compaction_enabled,
    )
    cfg.ai.anthropic_prompt_cache_enabled = parse_bool(
        os.environ.get("COCKPIT_AI_ANTHROPIC_PROMPT_CACHE_ENABLED"), cfg.ai.anthropic_prompt_cache_enabled
    )
    cfg.ai.anthropic_cache_ttl = os.environ.get("COCKPIT_AI_ANTHROPIC_CACHE_TTL", cfg.ai.anthropic_cache_ttl)
    if cfg.ai.anthropic_cache_ttl not in {"5m", "1h"}:
        raise ValueError("anthropic_cache_ttl must be '5m' or '1h'")
    cfg.ai.anthropic_cache_mode = os.environ.get("COCKPIT_AI_ANTHROPIC_CACHE_MODE", cfg.ai.anthropic_cache_mode)
    if cfg.ai.anthropic_cache_mode not in {"static_prefix", "automatic", "explicit"}:
        raise ValueError("anthropic_cache_mode must be 'static_prefix', 'automatic' or 'explicit'")
    cfg.ai.responses_prompt_cache_key_enabled = parse_bool(
        os.environ.get("COCKPIT_AI_RESPONSES_PROMPT_CACHE_KEY_ENABLED"),
        cfg.ai.responses_prompt_cache_key_enabled,
    )
    cfg.ai.native_response_compaction_threshold = int(
        os.environ.get(
            "COCKPIT_AI_NATIVE_RESPONSE_COMPACTION_THRESHOLD",
            cfg.ai.native_response_compaction_threshold,
        )
    )
    pinned_context_files = os.environ.get("COCKPIT_AI_PINNED_CONTEXT_FILES")
    if pinned_context_files:
        cfg.ai.pinned_context_files = [item.strip() for item in pinned_context_files.split(",") if item.strip()]

    cfg.speech.enabled = parse_bool(os.environ.get("DASHBOARD_SPEECH_ENABLED"), cfg.speech.enabled)
    cfg.speech.engine = os.environ.get("DASHBOARD_SPEECH_ENGINE", cfg.speech.engine)
    cfg.speech.model = os.environ.get("DASHBOARD_SPEECH_MODEL", cfg.speech.model)
    cfg.speech.device = os.environ.get("DASHBOARD_SPEECH_DEVICE", cfg.speech.device)
    cfg.speech.compute_type = os.environ.get("DASHBOARD_SPEECH_COMPUTE_TYPE", cfg.speech.compute_type)
    cfg.speech.language = os.environ.get("DASHBOARD_SPEECH_LANGUAGE", cfg.speech.language)
    cfg.speech.vad_filter = parse_bool(os.environ.get("DASHBOARD_SPEECH_VAD_FILTER"), cfg.speech.vad_filter)
    cfg.speech.beam_size = int(os.environ.get("DASHBOARD_SPEECH_BEAM_SIZE", cfg.speech.beam_size))
    cfg.speech.best_of = int(os.environ.get("DASHBOARD_SPEECH_BEST_OF", cfg.speech.best_of))
    cfg.speech.temperature = float(os.environ.get("DASHBOARD_SPEECH_TEMPERATURE", cfg.speech.temperature))
    cfg.speech.condition_on_previous_text = parse_bool(
        os.environ.get("DASHBOARD_SPEECH_CONDITION_ON_PREVIOUS_TEXT"),
        cfg.speech.condition_on_previous_text,
    )
    cfg.speech.preload = parse_bool(os.environ.get("DASHBOARD_SPEECH_PRELOAD"), cfg.speech.preload)
    cfg.speech.wake_enabled = parse_bool(os.environ.get("DASHBOARD_SPEECH_WAKE_ENABLED"), cfg.speech.wake_enabled)
    cfg.speech.wake_auto_start = parse_bool(
        os.environ.get("DASHBOARD_SPEECH_WAKE_AUTO_START"),
        cfg.speech.wake_auto_start,
    )
    cfg.speech.wake_word = os.environ.get("DASHBOARD_SPEECH_WAKE_WORD", cfg.speech.wake_word)
    cfg.speech.wake_language = os.environ.get("DASHBOARD_SPEECH_WAKE_LANGUAGE", cfg.speech.wake_language)
    cfg.speech.wake_auto_submit = parse_bool(
        os.environ.get("DASHBOARD_SPEECH_WAKE_AUTO_SUBMIT"),
        cfg.speech.wake_auto_submit,
    )
    cfg.speech.wake_command_max_seconds = int(
        os.environ.get("DASHBOARD_SPEECH_WAKE_COMMAND_MAX_SECONDS", cfg.speech.wake_command_max_seconds)
    )
    cfg.speech.wake_silence_ms = int(
        os.environ.get("DASHBOARD_SPEECH_WAKE_SILENCE_MS", cfg.speech.wake_silence_ms)
    )
    cfg.speech.wake_initial_silence_ms = int(
        os.environ.get("DASHBOARD_SPEECH_WAKE_INITIAL_SILENCE_MS", cfg.speech.wake_initial_silence_ms)
    )
    cfg.speech.initial_prompt = os.environ.get("DASHBOARD_SPEECH_INITIAL_PROMPT", cfg.speech.initial_prompt)
    cfg.speech.hotwords = os.environ.get("DASHBOARD_SPEECH_HOTWORDS", cfg.speech.hotwords)
    cfg.speech.max_audio_seconds = int(
        os.environ.get("DASHBOARD_SPEECH_MAX_AUDIO_SECONDS", cfg.speech.max_audio_seconds)
    )
    cfg.speech.max_audio_bytes = int(
        os.environ.get("DASHBOARD_SPEECH_MAX_AUDIO_BYTES", cfg.speech.max_audio_bytes)
    )

    env = {}
    for key, value in cfg.mcp.env.items():
        env[key] = expand_path(value) or value
    env.setdefault("PYTHONPATH", str(DROPLOGIC_ROOT))
    env.setdefault("DROPLOGIC_COCKPIT_MODE", "1")
    env.setdefault("DROPLOGIC_VISUALIZER_HEADLESS", "1")
    env.setdefault("DROPLOGIC_MCP_CONTEXT_DIR", str(COCKPIT_CONTEXT_ROOT))
    env.setdefault("DROPLOGIC_COCKPIT_URL", f"http://{cfg.host}:{cfg.port}")
    env.setdefault("DROPLOGIC_DASHBOARD_SCENE_PATH", str(COCKPIT_ROOT / "runtime" / "dashboard_scene.json"))
    env.setdefault("DROPLOGIC_DASHBOARD_SCENE_INTERVAL_SECONDS", str(cfg.live_scene_interval_seconds))
    env.setdefault("DROPLOGIC_DASHBOARD_STATE_INTERVAL_SECONDS", str(cfg.live_state_interval_seconds))
    context_dir = Path(env["DROPLOGIC_MCP_CONTEXT_DIR"])
    if not context_dir.is_absolute():
        context_dir = (COCKPIT_ROOT / context_dir).resolve()
    env["DROPLOGIC_MCP_CONTEXT_DIR"] = str(context_dir)
    scene_path = Path(env["DROPLOGIC_DASHBOARD_SCENE_PATH"])
    if not scene_path.is_absolute():
        scene_path = (COCKPIT_ROOT / scene_path).resolve()
    env["DROPLOGIC_DASHBOARD_SCENE_PATH"] = str(scene_path)
    cfg.mcp.env = env

    if cfg.ai.base_url:
        cfg.ai.base_url = cfg.ai.base_url.rstrip("/")


def finalize_ai_profiles(ai: AiConfig) -> None:
    if ai.base_url:
        ai.base_url = ai.base_url.rstrip("/")

    if not ai.profiles and (ai.model or ai.base_url or ai.api_key):
        ai.profiles.append(
            AiProfile(
                id=profile_id_from_model(ai.model or "model"),
                label=str(ai.model or "AI Model"),
                base_url=ai.base_url,
                model=ai.model,
                provider_name=ai.provider_name,
                wire_api=ai.wire_api,
                reasoning_effort=ai.reasoning_effort,
                reasoning_summary=ai.reasoning_summary,
                reasoning_context=ai.reasoning_context,
                max_context_tokens=ai.max_context_tokens,
                chat_template_kwargs=dict(ai.chat_template_kwargs),
                api_key=ai.api_key,
            )
        )

    for profile in ai.profiles:
        resolve_ai_profile(profile, ai)

    if not ai.active_profile:
        configured = next((profile for profile in ai.profiles if ai_profile_configured(profile)), None)
        claude = next((
            profile for profile in ai.profiles
            if ai_profile_configured(profile)
            and "claude" in f"{profile.id} {profile.label} {profile.model}".lower()
        ), None)
        ai.active_profile = (claude or configured or ai.profiles[0]).id if ai.profiles else None
    select_ai_profile(ai, ai.active_profile, raise_on_missing=False)


def resolve_dashboard_path(value: str | None, default_filename: str) -> Path:
    if not value:
        return COCKPIT_ROOT / "backend" / default_filename
    path = Path(expand_path(value) or value)
    if path.is_absolute():
        return path
    return COCKPIT_ROOT / path


def apply_ai_auth(ai: AiConfig, auth: dict[str, Any]) -> None:
    keys = auth.get("api_keys") if isinstance(auth.get("api_keys"), dict) else auth
    if not isinstance(keys, dict):
        return
    for profile in ai.profiles:
        candidates = [
            profile.api_key_id,
            profile.id,
            profile.model,
            profile.label,
        ]
        for candidate in candidates:
            if candidate and candidate in keys and not profile.api_key:
                profile.api_key = str(keys[candidate])
                break
    if not ai.api_key:
        for key in ("default", ai.active_profile, ai.model):
            if key and key in keys:
                ai.api_key = str(keys[key])
                break


def resolve_ai_profile(profile: AiProfile, fallback: AiConfig) -> None:
    fill_profile_field(profile, "base_url", fallback.base_url)
    fill_profile_field(profile, "provider_name", fallback.provider_name)
    fill_profile_field(profile, "wire_api", fallback.wire_api)
    fill_profile_field(profile, "reasoning_effort", fallback.reasoning_effort)
    fill_profile_field(profile, "reasoning_summary", fallback.reasoning_summary)
    fill_profile_field(profile, "reasoning_context", fallback.reasoning_context)
    if not profile.chat_template_kwargs and fallback.chat_template_kwargs:
        profile.chat_template_kwargs = dict(fallback.chat_template_kwargs)
    if profile.api_key_env and not profile.api_key:
        profile.api_key = os.environ.get(profile.api_key_env)
    if profile.base_url:
        profile.base_url = profile.base_url.rstrip("/")
    if not profile.reasoning_summary:
        profile.reasoning_summary = fallback.reasoning_summary


def fill_profile_field(profile: AiProfile, field_name: str, value: str | None) -> None:
    if getattr(profile, field_name) in {None, ""} and value not in {None, ""}:
        setattr(profile, field_name, value)


def select_ai_profile(
    ai: AiConfig,
    profile_id: str | None,
    raise_on_missing: bool = True,
) -> dict[str, Any]:
    profile = find_ai_profile(ai, profile_id)
    if profile is None:
        if raise_on_missing:
            raise ValueError(f"AI profile not found: {profile_id}")
        return active_ai_profile_public(ai)
    # finalize_ai_profiles resolves shared defaults once, before active runtime
    # fields change. Resolving again here leaks the previous model's settings
    # (notably chat_template_kwargs) into a newly selected profile.
    ai.active_profile = profile.id
    ai.base_url = profile.base_url
    ai.model = profile.model
    ai.provider_name = profile.provider_name
    ai.wire_api = profile.wire_api
    ai.reasoning_effort = profile.reasoning_effort
    ai.reasoning_summary = profile.reasoning_summary
    ai.reasoning_context = profile.reasoning_context
    # max_context_tokens is a dashboard-wide ceiling, not active-profile
    # state. A profile may advertise a tighter model limit, but selecting a
    # profile must never remove or enlarge the common dashboard budget.
    ai.chat_template_kwargs = dict(profile.chat_template_kwargs)
    ai.api_key = profile.api_key
    return ai_profile_public(
        profile,
        active=True,
        dashboard_max_context_tokens=ai.max_context_tokens,
    )


def find_ai_profile(ai: AiConfig, profile_id: str | None) -> AiProfile | None:
    return find_ai_profile_in_list(ai.profiles, profile_id)


def find_ai_profile_in_list(profiles: list[AiProfile], profile_id: str | None) -> AiProfile | None:
    if not profile_id:
        return None
    return next((profile for profile in profiles if profile.id == profile_id), None)


def ai_profiles_public(ai: AiConfig) -> list[dict[str, Any]]:
    return [
        ai_profile_public(
            profile,
            active=profile.id == ai.active_profile,
            dashboard_max_context_tokens=ai.max_context_tokens,
        )
        for profile in ai.profiles
    ]


def active_ai_profile_public(ai: AiConfig) -> dict[str, Any]:
    profile = find_ai_profile(ai, ai.active_profile)
    if profile is not None:
        return ai_profile_public(
            profile,
            active=True,
            dashboard_max_context_tokens=ai.max_context_tokens,
        )
    return {
        "id": ai.active_profile,
        "label": ai.model or "AI",
        "provider": ai.provider_name,
        "base_url": ai.base_url,
        "model": ai.model,
        "wire_api": ai.wire_api,
        "reasoning_effort": ai.reasoning_effort,
        "reasoning_summary": ai.reasoning_summary,
        "reasoning_context": ai.reasoning_context,
        "max_context_tokens": ai.max_context_tokens,
        "chat_template_kwargs": dict(ai.chat_template_kwargs),
        "configured": bool(ai.enabled and ai.api_key and ai.base_url and ai.model),
        "active": True,
        "has_api_key": bool(ai.api_key),
    }


def ai_profile_public(
    profile: AiProfile,
    active: bool = False,
    dashboard_max_context_tokens: int | None = None,
) -> dict[str, Any]:
    limits = [
        int(value)
        for value in (dashboard_max_context_tokens, profile.max_context_tokens)
        if isinstance(value, (int, float)) and int(value) > 0
    ]
    return {
        "id": profile.id,
        "label": profile.label,
        "provider": profile.provider_name,
        "base_url": profile.base_url,
        "model": profile.model,
        "wire_api": profile.wire_api,
        "reasoning_effort": profile.reasoning_effort,
        "reasoning_summary": profile.reasoning_summary,
        "reasoning_context": profile.reasoning_context,
        "max_context_tokens": min(limits) if limits else None,
        "dashboard_max_context_tokens": dashboard_max_context_tokens,
        "profile_max_context_tokens": profile.max_context_tokens,
        "chat_template_kwargs": dict(profile.chat_template_kwargs),
        "api_key_id": profile.api_key_id,
        "configured": ai_profile_configured(profile),
        "active": active,
        "has_api_key": bool(profile.api_key),
    }


def ai_profile_configured(profile: AiProfile) -> bool:
    return bool(profile.api_key and profile.base_url and profile.model)


def profile_id_from_model(model: Any) -> str:
    text = str(model or "").strip().lower()
    cleaned = []
    previous_dash = False
    for char in text:
        if char.isalnum():
            cleaned.append(char)
            previous_dash = False
        elif not previous_dash:
            cleaned.append("-")
            previous_dash = True
    return "".join(cleaned).strip("-") or "model"


def parse_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def parse_optional_int(value: Any, default: int | None = None) -> int | None:
    """Parse a positive integer cap; explicit unlimited values disable it."""
    if value is None:
        return default
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"", "none", "null", "unlimited", "off", "false", "0"}:
            return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else None
