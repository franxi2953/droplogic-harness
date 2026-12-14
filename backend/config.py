from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .output_layout import data_root


HARNESS_ROOT = Path(__file__).resolve().parents[1]
GITHUB_ROOT = HARNESS_ROOT.parent
DROPLOGIC_ROOT = Path(os.environ.get("DROPLOGIC_REPO") or next(
    (str(path) for path in (GITHUB_ROOT / "DropLogic", GITHUB_ROOT / "droplogic") if path.is_dir()),
    str(GITHUB_ROOT / "DropLogic"),
))
HARNESS_CONTEXT_ROOT = HARNESS_ROOT / "context" / "boxmini"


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
    # Reuse the Harness environment so the installed MCP package is available
    # on every platform without a separate launcher or interpreter setting.
    command: str = field(default_factory=lambda: sys.executable)
    args: list[str] = field(
        default_factory=lambda: [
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
    # Responses only. Claude keeps explicit cache_control boundaries.
    responses_cache_mode: str | None = None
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
    # Deprecated switch retained only to read old primary configurations.
    # Separate API files are never loaded.
    external_files_enabled: bool = False
    active_profile: str | None = None
    profiles: list[AiProfile] = field(default_factory=list)
    # Authoritative harness-wide input budget. Every provider profile uses
    # the same ceiling so switching transports cannot silently change the
    # amount of context retained. 130k is the largest practical shared value
    # below the DGX 131,072-token window while leaving gateway/output headroom.
    max_context_tokens: int | None = 130_000
    # Goal input is bounded in characters before it enters SYSTEM.
    goal_max_chars: int = 10_000
    # Base SYSTEM budget. The initial goal's measured tokens are added once at
    # run start and the resulting limit remains fixed for that HEAP session.
    system_token_limit: int = 8_000
    # Shared append-only Harness context. Legacy is retained for comparison.
    context_engine: str = "heap"
    heap_compact_tokens: int = 100_000
    # Compatible Responses gateways must explicitly support the new markers.
    heap_responses_explicit_cache: bool = False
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
    responses_cache_mode: str | None = None
    # Supported GPT-5.6/6 Responses models: keep explicit history endpoints
    # before replaceable guides/state. Disable for gateways rejecting the API.
    responses_explicit_cache_enabled: bool = True
    # Keep the harness compaction policy provider-neutral. Native Responses
    # compaction is an explicit opt-in because compatible gateways may reject it.
    native_response_compaction_enabled: bool = False
    native_response_compaction_threshold: int = 200_000
    pinned_context_files: list[str] = field(
        default_factory=lambda: ["agent-guide.md", "harness-mode.md", "cartridge.default.json"]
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
class ProtocolWebhookConfig:
    enabled: bool = False
    # Automatic event forwarding is deliberately opt-in. Explicit calls to
    # dashboard_send_protocol_update and the Settings test are unaffected.
    automatic_events_enabled: bool = False
    notify_start: bool = True
    notify_major_steps: bool = True
    notify_errors: bool = True
    notify_completion: bool = True
    notify_handoffs: bool = True
    url: str = ""
    secret: str = ""
    secret_env: str = "PROTOCOL_WEBHOOK_SECRET"
    timeout_seconds: float = 15.0
    max_image_bytes: int = 8_000_000
    handoff_reminder_seconds: float = 900.0


@dataclass
class TelegramConfig:
    enabled: bool = False
    bot_token: str = ""
    chat_id: str = ""


@dataclass
class CockpitConfig:
    config_path: str | None = field(default=None, repr=False)
    history_runs_dirs: list[str] = field(default_factory=list)
    host: str = "127.0.0.1"
    port: int = 8787
    data_root: str = field(default_factory=lambda: str(data_root()))
    unified_output: bool = True
    runs_dir: str = field(default_factory=lambda: str(data_root() / "Runs"))
    logs_dir: str | None = field(default_factory=lambda: str(data_root() / ".runtime" / "dashboard" / "logs"))
    runtime_dir: str = field(default_factory=lambda: str(data_root() / ".runtime" / "dashboard"))
    captures_dir: str = field(default_factory=lambda: str(data_root() / "Runs"))
    live_frame_interval_seconds: float = 0.33
    live_scene_interval_seconds: float = 0.05
    live_streamer_interval_seconds: float = 0.12
    live_state_interval_seconds: float = 1.0
    mcp: McpConfig = field(default_factory=McpConfig)
    ai: AiConfig = field(default_factory=AiConfig)
    speech: SpeechConfig = field(default_factory=SpeechConfig)
    protocol_webhook: ProtocolWebhookConfig = field(default_factory=ProtocolWebhookConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    researcher: dict[str, Any] = field(default_factory=dict)


def load_config(path: str | None = None, *, raw_config: dict[str, Any] | None = None,
                apply_environment: bool = True) -> CockpitConfig:
    configured_path = path or os.environ.get("COCKPIT_CONFIG")
    if configured_path:
        config_path = Path(configured_path)
    else:
        # A private full configuration is preferred when present.  Keep the
        # versioned example as a zero-setup fallback for existing installs.
        config_path = next((HARNESS_ROOT / name for name in
                            ("config.toml", "config.local.json", "config.example.toml")
                            if (HARNESS_ROOT / name).exists()), HARNESS_ROOT / "config.example.toml")
    if not config_path.is_absolute():
        config_path = HARNESS_ROOT / config_path
    raw = load_json(config_path) if raw_config is None else raw_config

    mcp_raw = raw.get("mcp", {}) if isinstance(raw, dict) else {}
    ai_raw = raw.get("ai", {}) if isinstance(raw, dict) else {}
    speech_raw = raw.get("speech", {}) if isinstance(raw, dict) else {}
    notifications_raw = raw.get("notifications", {}) if isinstance(raw, dict) else {}
    webhook_raw = raw.get("protocol_webhook", {}) if isinstance(raw, dict) else {}
    if not isinstance(webhook_raw, dict) or not webhook_raw:
        webhook_raw = notifications_raw.get("protocol_webhook", {}) if isinstance(notifications_raw, dict) else {}
    if not isinstance(webhook_raw, dict):
        webhook_raw = {}
    telegram_raw = raw.get("telegram", {}) if isinstance(raw, dict) else {}
    if not isinstance(telegram_raw, dict):
        telegram_raw = {}
    cfg = CockpitConfig(
        host=str(raw.get("host", "127.0.0.1")),
        port=int(raw.get("port", 8787)),
        runs_dir=str(raw.get("runs_dir", CockpitConfig().runs_dir)),
        live_frame_interval_seconds=float(raw.get("live_frame_interval_seconds", 0.33)),
        live_scene_interval_seconds=float(raw.get("live_scene_interval_seconds", 0.05)),
        live_streamer_interval_seconds=float(raw.get("live_streamer_interval_seconds", 0.12)),
        live_state_interval_seconds=float(raw.get("live_state_interval_seconds", 1.0)),
        mcp=McpConfig(
            command=str(mcp_raw.get("command", McpConfig().command)),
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
            external_files_enabled=False,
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
            goal_max_chars=int(ai_raw.get("goal_max_chars", 10_000)),
            system_token_limit=int(ai_raw.get("system_token_limit", 8_000)),
            max_context_chars=int(ai_raw.get("max_context_chars", 300_000)),
            context_engine=str(ai_raw.get("context_engine", "heap")),
            heap_compact_tokens=int(ai_raw.get("heap_compact_tokens", 100_000)),
            heap_responses_explicit_cache=bool(ai_raw.get("heap_responses_explicit_cache", False)),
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
            responses_explicit_cache_enabled=bool(ai_raw.get("responses_explicit_cache_enabled", True)),
            responses_cache_mode=ai_raw.get("responses_cache_mode"),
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
        protocol_webhook=ProtocolWebhookConfig(
            enabled=bool(webhook_raw.get("enabled", False)),
            automatic_events_enabled=bool(webhook_raw.get("automatic_events_enabled", False)),
            notify_start=bool(webhook_raw.get("notify_start", True)),
            notify_major_steps=bool(webhook_raw.get("notify_major_steps", True)),
            notify_errors=bool(webhook_raw.get("notify_errors", True)),
            notify_completion=bool(webhook_raw.get("notify_completion", True)),
            notify_handoffs=bool(webhook_raw.get("notify_handoffs", True)),
            url=str(webhook_raw.get("url", "")),
            secret=str(webhook_raw.get("secret", "")),
            secret_env=str(webhook_raw.get("secret_env", "PROTOCOL_WEBHOOK_SECRET")),
            timeout_seconds=float(webhook_raw.get("timeout_seconds", 15.0)),
            max_image_bytes=int(webhook_raw.get("max_image_bytes", 8_000_000)),
            handoff_reminder_seconds=float(webhook_raw.get("handoff_reminder_seconds", 900.0)),
        ),
        telegram=TelegramConfig(
            enabled=bool(telegram_raw.get("enabled", False)),
            bot_token=str(telegram_raw.get("bot_token", "")),
            chat_id=str(telegram_raw.get("chat_id", "")),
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
    # Credentials and profiles share the primary private configuration.
    inline_keys = ai_raw.get("api_keys") if isinstance(ai_raw, dict) else None
    if isinstance(inline_keys, dict):
        apply_ai_auth(cfg.ai, {"api_keys": inline_keys})
    if apply_environment:
        apply_env_overrides(cfg)
    apply_output_paths(cfg, raw.get("paths", {}), config_path.parent)
    finalize_ai_profiles(cfg.ai)
    from .researcher import resolve_settings
    cfg.researcher = resolve_settings(raw.get("researcher", {}), config_path.parent, cfg)
    cfg.config_path = str(config_path.resolve())
    cfg.history_runs_dirs = [str((config_path.parent / Path(expand_path(str(p)))).resolve())
                             for p in raw.get("history_runs_dirs", [])]
    legacy_runs = Path(cfg.data_root) / "Experiments"
    if cfg.unified_output and legacy_runs.is_dir() and str(legacy_runs) not in cfg.history_runs_dirs:
        cfg.history_runs_dirs.append(str(legacy_runs))
    return cfg


def apply_output_paths(cfg: CockpitConfig, paths: dict[str, Any], base: Path) -> None:
    """Resolve operator output destinations once, before starting any process.

    TOML/JSON path-table values override legacy output environment settings.
    This does not load DropLogic or give agents access to these directories.
    """
    def absolute(value):
        path = Path(expand_path(str(value)) or str(value))
        return str((path if path.is_absolute() else base / path).resolve())

    shared_root = paths.get("root")
    if shared_root is not None:
        cfg.data_root = absolute(shared_root)
        cfg.unified_output = True
    shared = Path(cfg.data_root)
    # Harness is the canonical product name. Read the legacy dashboard table
    # as a migration alias so existing private configs keep working.
    legacy_dashboard = paths.get("dashboard", {})
    harness = paths.get("harness", {})
    if not isinstance(legacy_dashboard, dict):
        legacy_dashboard = {}
    if not isinstance(harness, dict):
        harness = {}
    dashboard = {**legacy_dashboard, **harness}
    droplogic = paths.get("droplogic", {})
    if shared_root is None and (dashboard or droplogic or cfg.runs_dir != str(shared / "Runs")):
        # Explicit older configurations continue to use their chosen locations.
        cfg.unified_output = False
    for name, values, allowed in (
        ("harness", dashboard, {"root", "runs", "logs", "runtime"}),
        ("droplogic", droplogic, {"root", "captures", "logs", "runtime"}),
    ):
        if not isinstance(values, dict) or set(values) - allowed:
            raise ValueError(f"Invalid paths.{name}; allowed keys: {sorted(allowed)}")
    dash_root = absolute(dashboard["root"]) if dashboard.get("root") else None
    if cfg.unified_output and not dash_root:
        cfg.runs_dir = str(shared / "Runs")
        # Keep the operator-facing layout compact and predictable.  Runtime
        # details remain separated by owner, while every destination is still
        # visibly rooted under the one folder shown in Settings.
        new_logs = shared / "Logs" / "Harness"
        old_logs = shared / "Logs" / "Dashboard"
        new_runtime = shared / "Runtime" / "Harness"
        old_runtime = shared / "Runtime" / "Dashboard"
        # Keep existing installations readable while new roots use Harness names.
        cfg.logs_dir = str(old_logs if old_logs.exists() and not new_logs.exists() else new_logs)
        cfg.runtime_dir = str(old_runtime if old_runtime.exists() and not new_runtime.exists() else new_runtime)
    for key in ("runs", "logs", "runtime"):
        value = dashboard.get(key)
        if value is not None or dash_root:
            setattr(cfg, f"{key}_dir", absolute(value) if value is not None else str(Path(dash_root) / key))
    # Scene producer and consumer must share the very same path.
    if dashboard.get("runtime") is not None or dash_root or cfg.unified_output:
        cfg.mcp.env["DROPLOGIC_HARNESS_SCENE_PATH"] = str(Path(cfg.runtime_dir) / "dashboard_scene.json")
        cfg.mcp.env["DROPLOGIC_DASHBOARD_SCENE_PATH"] = cfg.mcp.env["DROPLOGIC_HARNESS_SCENE_PATH"]
    env_names = {"root": "DROPLOGIC_OUTPUT_ROOT", "captures": "DROPLOGIC_CAPTURE_ROOT",
                 "logs": "DROPLOGIC_LOG_DIR", "runtime": "DROPLOGIC_RUNTIME_DIR"}
    explicit_drop_root = bool(droplogic.get("root"))
    drop_root = absolute(droplogic["root"]) if explicit_drop_root else (str(shared) if shared_root is not None else None)
    for key, env_name in env_names.items():
        if key in droplogic:
            cfg.mcp.env[env_name] = absolute(droplogic[key])
        elif drop_root and key != "root":
            if explicit_drop_root:
                derived = Path(drop_root) / key
            else:
                derived = {
                    "captures": Path(drop_root) / "Captures",
                    "logs": Path(drop_root) / "Logs" / "DropLogic",
                    "runtime": Path(drop_root) / "Runtime" / "DropLogic",
                }[key]
            cfg.mcp.env[env_name] = str(derived)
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
        responses_cache_mode=raw.get("responses_cache_mode"),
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
    cfg.protocol_webhook.url = os.environ.get("PROTOCOL_WEBHOOK_URL", cfg.protocol_webhook.url)
    cfg.protocol_webhook.secret_env = os.environ.get(
        "PROTOCOL_WEBHOOK_SECRET_ENV", cfg.protocol_webhook.secret_env
    )
    cfg.protocol_webhook.enabled = parse_bool(
        os.environ.get("PROTOCOL_WEBHOOK_ENABLED"), cfg.protocol_webhook.enabled
    )
    cfg.protocol_webhook.automatic_events_enabled = parse_bool(
        os.environ.get("PROTOCOL_WEBHOOK_AUTOMATIC_EVENTS_ENABLED"),
        cfg.protocol_webhook.automatic_events_enabled,
    )
    cfg.protocol_webhook.timeout_seconds = float(
        os.environ.get("PROTOCOL_WEBHOOK_TIMEOUT_SECONDS", cfg.protocol_webhook.timeout_seconds)
    )
    cfg.protocol_webhook.handoff_reminder_seconds = float(
        os.environ.get(
            "PROTOCOL_WEBHOOK_HANDOFF_REMINDER_SECONDS",
            cfg.protocol_webhook.handoff_reminder_seconds,
        )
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
    cfg.ai.goal_max_chars = int(os.environ.get("COCKPIT_AI_GOAL_MAX_CHARS", cfg.ai.goal_max_chars))
    cfg.ai.system_token_limit = int(os.environ.get("COCKPIT_AI_SYSTEM_TOKEN_LIMIT", cfg.ai.system_token_limit))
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
    cfg.ai.context_engine = os.environ.get("HARNESS_CONTEXT_ENGINE", cfg.ai.context_engine)
    if cfg.ai.context_engine not in {"heap", "legacy"}:
        raise ValueError("context_engine must be 'heap' or 'legacy'")
    if cfg.ai.heap_compact_tokens < 8_000:
        raise ValueError("heap_compact_tokens must reserve at least 8000 input tokens")
    if cfg.ai.anthropic_cache_mode not in {"static_prefix", "automatic", "explicit"}:
        raise ValueError("anthropic_cache_mode must be 'static_prefix', 'automatic' or 'explicit'")
    cfg.ai.responses_prompt_cache_key_enabled = parse_bool(
        os.environ.get("COCKPIT_AI_RESPONSES_PROMPT_CACHE_KEY_ENABLED"),
        cfg.ai.responses_prompt_cache_key_enabled,
    )
    cfg.ai.responses_explicit_cache_enabled = parse_bool(
        os.environ.get("COCKPIT_AI_RESPONSES_EXPLICIT_CACHE_ENABLED"),
        cfg.ai.responses_explicit_cache_enabled,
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
    env.setdefault("DROPLOGIC_MCP_CONTEXT_DIR", str(HARNESS_CONTEXT_ROOT))
    env.setdefault("DROPLOGIC_COCKPIT_URL", f"http://{cfg.host}:{cfg.port}")
    default_scene_path = str(HARNESS_ROOT / "runtime" / "dashboard_scene.json")
    scene_path_value = env.get("DROPLOGIC_HARNESS_SCENE_PATH") or env.get("DROPLOGIC_DASHBOARD_SCENE_PATH") or default_scene_path
    # Harness is the canonical name; retain the old variable as a wire-compatible alias.
    env["DROPLOGIC_HARNESS_SCENE_PATH"] = scene_path_value
    env["DROPLOGIC_DASHBOARD_SCENE_PATH"] = scene_path_value
    scene_interval = env.get("DROPLOGIC_HARNESS_SCENE_INTERVAL_SECONDS") or env.get("DROPLOGIC_DASHBOARD_SCENE_INTERVAL_SECONDS") or str(cfg.live_scene_interval_seconds)
    env["DROPLOGIC_HARNESS_SCENE_INTERVAL_SECONDS"] = scene_interval
    env["DROPLOGIC_DASHBOARD_SCENE_INTERVAL_SECONDS"] = scene_interval
    state_interval = env.get("DROPLOGIC_HARNESS_STATE_INTERVAL_SECONDS") or env.get("DROPLOGIC_DASHBOARD_STATE_INTERVAL_SECONDS") or str(cfg.live_state_interval_seconds)
    env["DROPLOGIC_HARNESS_STATE_INTERVAL_SECONDS"] = state_interval
    env["DROPLOGIC_DASHBOARD_STATE_INTERVAL_SECONDS"] = state_interval
    context_dir = Path(env["DROPLOGIC_MCP_CONTEXT_DIR"])
    if not context_dir.is_absolute():
        context_dir = (HARNESS_ROOT / context_dir).resolve()
    env["DROPLOGIC_MCP_CONTEXT_DIR"] = str(context_dir)
    scene_path = Path(env["DROPLOGIC_DASHBOARD_SCENE_PATH"])
    if not scene_path.is_absolute():
        scene_path = (HARNESS_ROOT / scene_path).resolve()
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
                responses_cache_mode=ai.responses_cache_mode,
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
    if profile.responses_cache_mode is None:
        # HEAP uses one explicit Responses contract for every development
        # profile. A per-profile selection still takes precedence for a
        # deliberate compatibility comparison.
        legacy = "explicit" if (fallback.responses_explicit_cache_enabled or fallback.heap_responses_explicit_cache) else "implicit"
        profile.responses_cache_mode = fallback.responses_cache_mode or legacy
    if profile.responses_cache_mode not in {"implicit", "explicit"}:
        raise ValueError("Responses cache mode must be implicit or explicit.")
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
    ai.responses_cache_mode = profile.responses_cache_mode
    # max_context_tokens is a harness-wide ceiling, not active-profile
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
        "responses_cache_mode": ai.responses_cache_mode,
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
        "responses_cache_mode": profile.responses_cache_mode,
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
