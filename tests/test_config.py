from __future__ import annotations

import json
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.config import AiConfig, McpConfig, active_ai_profile_public, load_config, select_ai_profile


class CockpitConfigTests(unittest.TestCase):
    def test_default_mcp_reuses_running_python_environment(self):
        with patch.dict("os.environ", {}, clear=True):
            cfg = load_config(raw_config={"ai": {"external_files_enabled": False}})
        self.assertEqual(McpConfig().command, sys.executable)
        self.assertEqual(cfg.mcp.command, sys.executable)
        self.assertEqual(cfg.mcp.args, [
            "-m", "droplogic.mcp.server", "--transport", "stdio",
            "--allow-real-hardware", "--config", "config.json",
        ])

    def test_explicit_mcp_interpreter_and_hardware_config_are_preserved(self):
        args = ["-m", "droplogic.mcp.server", "--config", "/lab/device.json"]
        with patch.dict("os.environ", {}, clear=True):
            cfg = load_config(raw_config={
                "mcp": {"command": "/lab/venv/bin/python", "args": args},
                "ai": {"external_files_enabled": False},
            })
        self.assertEqual(cfg.mcp.command, "/lab/venv/bin/python")
        self.assertEqual(cfg.mcp.args, args)

    def test_private_toml_migration_preserves_profiles_and_keys(self):
        from scripts.migrate_config_to_toml import migrate
        with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ", {}, clear=True):
            root = Path(temp).resolve()
            source, target = root / "source.json", root / "config.toml"
            source.write_text(json.dumps({"runs_dir": str(root / "runs"), "ai": {
                "external_files_enabled": False, "active_profile": "model", "api_keys": {"test": "private-key"},
                "max_tool_rounds": 37,
                "profiles": [
                    {"id": "model", "label": "Model", "model": "test", "api_key_id": "test", "base_url": "https://test.invalid/v1", "chat_template_kwargs": {"enable_thinking": True}},
                    {"id": "second", "label": "Second", "model": "second-model", "api_key_id": "test", "base_url": "https://second.invalid/v1", "chat_template_kwargs": {"enable_thinking": False}},
                    {"id": "cloud", "label": "Cloud", "model": "cloud-model", "api_key_id": "test", "base_url": "https://cloud.invalid/v1"},
                ]
            }}))
            migrate(str(source), str(target))
            cfg = load_config(str(target))
            self.assertEqual(cfg.ai.api_key, "private-key")
            self.assertEqual(cfg.ai.model, "test")
            self.assertTrue(cfg.ai.chat_template_kwargs["enable_thinking"])
            self.assertEqual(Path(cfg.runs_dir), root / "runs")
            self.assertEqual(cfg.ai.max_tool_rounds, 37)
            text = target.read_text()
            saved = tomllib.loads(text)
            self.assertNotIn("base_url", saved["ai"])
            self.assertNotIn("model", saved["ai"])
            self.assertNotIn("chat_template_kwargs", saved["ai"])
            self.assertNotIn("api_key", saved["ai"])
            self.assertNotIn("auxiliary_servers", saved["mcp"])
            self.assertLess(text.index("[paths.harness]"), text.index("\n[ai]"))
            self.assertIn("chat_template_kwargs = { enable_thinking = true }", text)
            self.assertNotIn('["ai"', text)
            select_ai_profile(cfg.ai, "second")
            self.assertEqual(cfg.ai.chat_template_kwargs, {"enable_thinking": False})
            self.assertEqual(cfg.ai.base_url, "https://second.invalid/v1")
            select_ai_profile(cfg.ai, "cloud")
            self.assertEqual(cfg.ai.chat_template_kwargs, {})
            self.assertEqual(cfg.ai.api_key, "private-key")
            select_ai_profile(cfg.ai, "model")
            self.assertEqual(cfg.ai.chat_template_kwargs, {"enable_thinking": True})
            with self.assertRaises(FileExistsError):
                migrate(str(source), str(target))

    def test_toml_nested_kwargs_belong_to_preceding_profile(self):
        from scripts.migrate_config_to_toml import to_toml
        data = tomllib.loads('''
[[ai.profiles]]
id = "first"
[ai.profiles.chat_template_kwargs]
enable_thinking = true
[[ai.profiles]]
id = "second"
[ai.profiles.chat_template_kwargs]
enable_thinking = false
"special.key" = "line one\\nline two"
''')
        self.assertTrue(data["ai"]["profiles"][0]["chat_template_kwargs"]["enable_thinking"])
        self.assertFalse(data["ai"]["profiles"][1]["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual(tomllib.loads(to_toml(data)), data)

    def test_toml_routes_dashboard_and_hardware_outputs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            path = root / "config.toml"
            path.write_text('''
[paths.dashboard]
root = "data/dashboard"
[paths.droplogic]
root = "data/droplogic"
captures = "images"
[ai]
external_files_enabled = false
''')
            with patch.dict("os.environ", {}, clear=True), patch("backend.config.HARNESS_ROOT", root):
                cfg = load_config()
            self.assertEqual(Path(cfg.runs_dir), root / "data/dashboard/runs")
            self.assertEqual(Path(cfg.logs_dir), root / "data/dashboard/logs")
            self.assertEqual(Path(cfg.captures_dir), root / "images")
            self.assertEqual(Path(cfg.mcp.env["DROPLOGIC_DASHBOARD_SCENE_PATH"]), root / "data/dashboard/runtime/dashboard_scene.json")
            self.assertEqual(Path(cfg.mcp.env["DROPLOGIC_LOG_DIR"]), root / "data/droplogic/logs")
            self.assertEqual(Path(cfg.mcp.env["DROPLOGIC_RUNTIME_DIR"]), root / "data/droplogic/runtime")

    def test_shared_root_places_new_experiments_and_private_runtime_together(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            config_path = root / "config.toml"
            config_path.write_text('[paths]\nroot = "lab-data"\n[ai]\nexternal_files_enabled = false\n')
            with patch.dict("os.environ", {}, clear=True):
                cfg = load_config(str(config_path))
            self.assertTrue(cfg.unified_output)
            self.assertEqual(Path(cfg.data_root), root / "lab-data")
            self.assertEqual(Path(cfg.runs_dir), root / "lab-data/Runs")
            self.assertEqual(Path(cfg.logs_dir), root / "lab-data/Logs/Harness")
            self.assertEqual(Path(cfg.mcp.env["DROPLOGIC_RUNTIME_DIR"]), root / "lab-data/Runtime/DropLogic")
            self.assertEqual(Path(cfg.researcher["runs_dir"]), root / "lab-data/.researcher/runs")
            self.assertEqual(Path(cfg.researcher["private_dir"]), root / "lab-data/.runtime/researcher")

    def test_example_is_self_contained_and_has_no_filesystem_servers(self):
        with patch.dict("os.environ", {}, clear=True):
            cfg = load_config("config.example.toml")
        self.assertFalse(cfg.ai.external_files_enabled)
        self.assertFalse(hasattr(cfg.mcp, "auxiliary_servers"))
        self.assertEqual(cfg.ai.active_profile, "gpt-6-sol")
        self.assertEqual(cfg.mcp.command, sys.executable)
        self.assertEqual(cfg.mcp.args, McpConfig().args)

    def test_legacy_filesystem_settings_cannot_enable_servers(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ", {}, clear=True):
            path = Path(temp) / "old.json"
            path.write_text(json.dumps({
                "mcp": {"auxiliary_servers": [
                    {"id": "report-filesystem", "enabled": True, "command": "npx"}
                ]},
                "ai": {"external_files_enabled": False},
            }))
            cfg = load_config(str(path))
        self.assertFalse(hasattr(cfg.mcp, "auxiliary_servers"))

    def test_static_prefix_is_default(self):
        self.assertEqual(AiConfig().anthropic_cache_mode, "static_prefix")

    def test_example_is_discovery_fallback(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ", {}, clear=True):
            root = Path(temp)
            (root / "config.example.toml").write_text('port = 9124\n[ai]\nexternal_files_enabled = false\n')
            with patch("backend.config.HARNESS_ROOT", root):
                self.assertEqual(load_config().port, 9124)

    def test_config_local_is_preferred_when_no_config_path_is_given(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            local_root = Path(temp_dir)
            local_config = local_root / "config.local.json"
            local_config.write_text(json.dumps({"port": 9123}), encoding="utf-8")
            with patch("backend.config.HARNESS_ROOT", local_root), patch.dict(
                "os.environ",
                {
                    "COCKPIT_CONFIG": "",
                    "DASHBOARD_APIS_FILE": str(local_root / "missing-apis.json"),
                    "DASHBOARD_AI_AUTH": str(local_root / "missing-auth.json"),
                },
                clear=True,
            ):
                config = load_config()
        self.assertEqual(config.port, 9123)

    def test_claude_cache_settings_from_canonical_config_and_environment(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            ai_path = Path(temp_dir) / "ai.json"
            config_path.write_text("{}", encoding="utf-8")
            ai_path.write_text(json.dumps({"anthropic_prompt_cache_enabled": False,
                                           "anthropic_cache_mode": "explicit", "anthropic_cache_ttl": "1h"}),
                               encoding="utf-8")
            config_path.write_text(json.dumps({"ai": json.loads(ai_path.read_text())}))
            env = {"DASHBOARD_AI_CONFIG": str(ai_path),
                   "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-auth.json")}
            with patch.dict("os.environ", env, clear=True):
                config = load_config(str(config_path))
            self.assertFalse(config.ai.anthropic_prompt_cache_enabled)
            self.assertEqual(config.ai.anthropic_cache_ttl, "1h")
            self.assertEqual(config.ai.anthropic_cache_mode, "explicit")
            with patch.dict("os.environ", {**env, "COCKPIT_AI_ANTHROPIC_PROMPT_CACHE_ENABLED": "true",
                                           "COCKPIT_AI_ANTHROPIC_CACHE_MODE": "automatic",
                                           "COCKPIT_AI_ANTHROPIC_CACHE_TTL": "5m"}, clear=True):
                config = load_config(str(config_path))
            self.assertTrue(config.ai.anthropic_prompt_cache_enabled)
            self.assertEqual(config.ai.anthropic_cache_mode, "automatic")
            self.assertEqual(config.ai.anthropic_cache_ttl, "5m")
            with patch.dict('os.environ', {**env, 'COCKPIT_AI_ANTHROPIC_CACHE_MODE': 'static_prefix'}, clear=True):
                self.assertEqual(load_config(str(config_path)).ai.anthropic_cache_mode, 'static_prefix')
            with patch.dict("os.environ", {**env, "COCKPIT_AI_ANTHROPIC_CACHE_TTL": "forever"}, clear=True):
                with self.assertRaisesRegex(ValueError, "anthropic_cache_ttl"):
                    load_config(str(config_path))

    def test_claude_cache_defaults_to_one_hour_with_five_minute_override(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "config.json"
            path.write_text("{}", encoding="utf-8")
            with patch.dict("os.environ", {
                "DASHBOARD_AI_CONFIG": str(Path(temp_dir) / "missing.json"),
                "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-auth.json"),
            }, clear=True):
                self.assertEqual(load_config(str(path)).ai.anthropic_cache_ttl, "1h")
                with patch.dict("os.environ", {"COCKPIT_AI_ANTHROPIC_CACHE_TTL": "5m"}):
                    self.assertEqual(load_config(str(path)).ai.anthropic_cache_ttl, "5m")

    def test_agent_tool_round_limit_is_unlimited_by_default_and_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("{}", encoding="utf-8")
            with patch.dict(
                "os.environ",
                {
                    "DASHBOARD_AI_CONFIG": str(Path(temp_dir) / "missing-ai.json"),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-auth.json"),
                    "COCKPIT_AI_MAX_TOOL_ROUNDS": "12",
                },
                clear=False,
            ):
                config = load_config(str(config_path))

        self.assertEqual(config.ai.max_tool_rounds, 12)

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("{}", encoding="utf-8")
            with patch.dict(
                "os.environ",
                {
                    "DASHBOARD_AI_CONFIG": str(Path(temp_dir) / "missing-ai.json"),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-auth.json"),
                    "COCKPIT_AI_MAX_TOOL_ROUNDS": "unlimited",
                },
                clear=False,
            ):
                config = load_config(str(config_path))

        self.assertIsNone(config.ai.max_tool_rounds)

    def test_agent_tool_round_limit_defaults_to_unlimited(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("{}", encoding="utf-8")
            with patch.dict(
                "os.environ",
                {
                    "DASHBOARD_AI_CONFIG": str(Path(temp_dir) / "missing-ai.json"),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-auth.json"),
                },
                clear=True,
            ):
                config = load_config(str(config_path))

        self.assertIsNone(config.ai.max_tool_rounds)

    def test_dgx_example_uses_one_gateway_model(self) -> None:
        example_path = Path(__file__).resolve().parents[1] / "config.example.toml"
        example = tomllib.loads(example_path.read_text(encoding="utf-8"))["ai"]

        self.assertEqual(example["active_profile"], "gpt-6-sol")
        self.assertGreaterEqual(len(example["profiles"]), 1)
        profile = next(item for item in example["profiles"] if item["id"] == "dgx-gateway")
        self.assertEqual(profile["id"], "dgx-gateway")
        self.assertEqual(profile["base_url"], "http://DGX_HOST:4000/v1")
        self.assertEqual(profile["model"], "dgx-auto")
        self.assertEqual(profile["wire_api"], "chat_completions")
        self.assertEqual(example["max_context_tokens"], 130_000)
        self.assertNotIn("max_context_tokens", profile)
        dgx_profiles = [item for item in example["profiles"] if item["id"].startswith("dgx-")]
        self.assertEqual([item["id"] for item in dgx_profiles], ["dgx-gateway"])
        self.assertEqual([item["model"] for item in dgx_profiles], ["dgx-auto"])
        self.assertEqual(
            {item["id"] for item in example["profiles"]}
            & {"claude-opus-4-8", "gpt-5-6-terra"},
            {"claude-opus-4-8", "gpt-5-6-terra"},
        )

    def test_example_model_catalog_contains_comparable_xhigh_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict(
                "os.environ",
                {
                    "DASHBOARD_AI_CONFIG": str(Path(temp_dir) / "missing-ai.json"),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-auth.json"),
                },
                clear=False,
            ):
                config = load_config("config.example.toml")
        cloud_profiles = [p for p in config.ai.profiles if p.id != "dgx-gateway"]

        self.assertEqual(
            {profile.model for profile in cloud_profiles},
            {
                "claude-opus-5", "claude-opus-4-8", "gpt-5.6-terra", "gpt-5.6-sol",
                "gpt-6-terra", "gpt-6-sol", "anthropic/claude-opus-5", "anthropic/claude-opus-4.8",
                "openai/gpt-5.6-terra", "openai/gpt-5.6-sol", "openai/gpt-6-sol", "openai/gpt-6.1-sol",
            },
        )
        for profile in cloud_profiles:
            with self.subTest(profile=profile.id):
                self.assertEqual(profile.reasoning_effort, "xhigh")
                self.assertEqual(profile.wire_api, "anthropic_messages" if "claude" in profile.model else "responses")

    def test_native_response_compaction_defaults_are_explicitly_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("{}", encoding="utf-8")
            with patch.dict(
                "os.environ",
                {
                    "DASHBOARD_AI_CONFIG": str(Path(temp_dir) / "missing-ai.json"),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-auth.json"),
                },
                clear=False,
            ):
                config = load_config(str(config_path))

        self.assertFalse(config.ai.native_response_compaction_enabled)
        self.assertEqual(config.ai.native_response_compaction_threshold, 200_000)
        self.assertTrue(config.ai.responses_prompt_cache_key_enabled)

    def test_responses_prompt_cache_key_can_be_disabled_from_config_or_environment(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "ai": {
                            "external_files_enabled": False,
                            "responses_prompt_cache_key_enabled": False,
                        }
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict("os.environ", {}, clear=True):
                config = load_config(str(config_path))
            self.assertFalse(config.ai.responses_prompt_cache_key_enabled)
            with patch.dict(
                "os.environ",
                {"COCKPIT_AI_RESPONSES_PROMPT_CACHE_KEY_ENABLED": "true"},
                clear=True,
            ):
                config = load_config(str(config_path))
            self.assertTrue(config.ai.responses_prompt_cache_key_enabled)


    def test_native_response_compaction_can_be_enabled_from_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text(
                json.dumps({
                    "ai": {
                        "native_response_compaction_enabled": True,
                        "native_response_compaction_threshold": 180000,
                    }
                }),
                encoding="utf-8",
            )
            with patch.dict(
                "os.environ",
                {
                    "DASHBOARD_AI_CONFIG": str(Path(temp_dir) / "missing-ai.json"),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-auth.json"),
                },
                clear=False,
            ):
                config = load_config(str(config_path))

        self.assertTrue(config.ai.native_response_compaction_enabled)
        self.assertEqual(config.ai.native_response_compaction_threshold, 180_000)


    def test_profile_reasoning_context_is_selected_with_the_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("{}", encoding="utf-8")
            ai_config_path = Path(temp_dir) / "ai.json"
            ai_config_path.write_text(
                json.dumps(
                    {
                        "active_profile": "codex-5-6-terra",
                        "profiles": [
                            {
                                "id": "codex-5-5",
                                "label": "Codex 5.5",
                                "base_url": "https://example.invalid/v1",
                                "model": "gpt-5.5",
                                "reasoning_context": "current_turn",
                            },
                            {
                                "id": "codex-5-6-terra",
                                "label": "Codex 5.6 Terra",
                                "base_url": "https://example.invalid/v1",
                                "model": "gpt-5.6-terra",
                                "reasoning_context": "all_turns",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(
                "os.environ",
                {
                    "DASHBOARD_AI_CONFIG": str(ai_config_path),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-ai-auth.json"),
                },
                clear=False,
            ):
                config_path.write_text(json.dumps({"ai": json.loads(ai_config_path.read_text())}))
                config = load_config(str(config_path))

        self.assertEqual(config.ai.active_profile, "codex-5-6-terra")
        self.assertEqual(config.ai.reasoning_context, "all_turns")

    def test_profile_chat_template_kwargs_are_selected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("{}", encoding="utf-8")
            ai_config_path = Path(temp_dir) / "ai.json"
            ai_config_path.write_text(
                json.dumps(
                    {
                        "active_profile": "dgx-qwen",
                        "profiles": [
                            {
                                "id": "dgx-qwen",
                                "label": "DGX Qwen",
                                "base_url": "http://dgx.local:8000/v1",
                                "model": "Qwen/Qwen3.6-35B-A3B",
                                "wire_api": "chat_completions",
                                "chat_template_kwargs": {
                                    "enable_thinking": True,
                                    "preserve_thinking": True,
                                },
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(
                "os.environ",
                {
                    "DASHBOARD_AI_CONFIG": str(ai_config_path),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-ai-auth.json"),
                },
                clear=False,
            ):
                config_path.write_text(json.dumps({"ai": json.loads(ai_config_path.read_text())}))
                config = load_config(str(config_path))

        self.assertEqual(config.ai.wire_api, "chat_completions")
        self.assertEqual(
            config.ai.chat_template_kwargs,
            {"enable_thinking": True, "preserve_thinking": True},
        )

    def test_dashboard_context_limit_applies_to_every_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("{}", encoding="utf-8")
            ai_config_path = Path(temp_dir) / "apis.json"
            ai_config_path.write_text(
                json.dumps(
                    {
                        "active_profile": "dgx",
                        "max_context_tokens": 100000,
                        "api_keys": {"dgx": "EMPTY", "cloud": "secret"},
                        "profiles": [
                            {
                                "id": "dgx",
                                "label": "DGX",
                                "base_url": "https://ml.example/v1",
                                "model": "dgx-auto",
                                "wire_api": "chat_completions",
                                "api_key_id": "dgx",
                            },
                            {
                                "id": "cloud",
                                "label": "Cloud",
                                "base_url": "https://api.example/v1",
                                "model": "cloud-model",
                                "wire_api": "responses",
                                "api_key_id": "cloud",
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(
                "os.environ",
                {
                    "DASHBOARD_APIS_FILE": str(ai_config_path),
                    "DASHBOARD_AI_CONFIG": str(Path(temp_dir) / "missing-legacy.json"),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-auth.json"),
                },
                clear=False,
            ):
                config_path.write_text(json.dumps({"ai": json.loads(ai_config_path.read_text())}))
                config = load_config(str(config_path))

        self.assertEqual(config.ai.max_context_tokens, 100_000)
        self.assertEqual(active_ai_profile_public(config.ai)["max_context_tokens"], 100_000)
        select_ai_profile(config.ai, "cloud")
        self.assertEqual(config.ai.max_context_tokens, 100_000)
        self.assertEqual(active_ai_profile_public(config.ai)["max_context_tokens"], 100_000)

    def test_primary_config_is_single_source_for_profiles_and_keys(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("{}", encoding="utf-8")
            apis_path = Path(temp_dir) / "apis.json"
            apis_path.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "active_profile": "dgx",
                        "api_keys": {"dgx": "EMPTY"},
                        "profiles": [
                            {
                                "id": "dgx",
                                "label": "DGX local",
                                "base_url": "http://127.0.0.1:8000/v1",
                                "model": "nvidia/Qwen3.6-35B-A3B-NVFP4",
                                "provider_name": "dgx",
                                "wire_api": "chat_completions",
                                "chat_template_kwargs": {"enable_thinking": True},
                                "api_key_id": "dgx",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(
                "os.environ",
                {
                    "DASHBOARD_APIS_FILE": str(apis_path),
                    "DASHBOARD_AI_CONFIG": str(Path(temp_dir) / "missing-legacy.json"),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-auth.json"),
                },
                clear=False,
            ):
                config_path.write_text(json.dumps({"ai": json.loads(apis_path.read_text())}))
                config = load_config(str(config_path))

        self.assertEqual(config.ai.active_profile, "dgx")
        self.assertEqual(config.ai.model, "nvidia/Qwen3.6-35B-A3B-NVFP4")
        self.assertEqual(config.ai.api_key, "EMPTY")
        self.assertEqual(config.ai.wire_api, "chat_completions")
        self.assertEqual(config.ai.chat_template_kwargs, {"enable_thinking": True})

    def test_scene_interval_config_controls_dashboard_scene_publisher_env(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "live_scene_interval_seconds": 0.2,
                        "mcp": {"env": {"PYTHONPATH": "../DropLogic"}},
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(
                "os.environ",
                {
                    "DASHBOARD_AI_CONFIG": str(Path(temp_dir) / "missing-ai-config.json"),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-ai-auth.json"),
                },
                clear=False,
            ):
                config = load_config(str(config_path))

        self.assertEqual(config.live_scene_interval_seconds, 0.2)
        self.assertEqual(config.mcp.env["DROPLOGIC_DASHBOARD_SCENE_INTERVAL_SECONDS"], "0.2")
        self.assertEqual(config.mcp.env["DROPLOGIC_DASHBOARD_STATE_INTERVAL_SECONDS"], "1.0")

    def test_scene_interval_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text("{}", encoding="utf-8")

            with patch.dict(
                "os.environ",
                {
                    "COCKPIT_LIVE_SCENE_INTERVAL_SECONDS": "0.05",
                    "DASHBOARD_AI_CONFIG": str(Path(temp_dir) / "missing-ai-config.json"),
                    "DASHBOARD_AI_AUTH": str(Path(temp_dir) / "missing-ai-auth.json"),
                },
                clear=False,
            ):
                config = load_config(str(config_path))

        self.assertEqual(config.live_scene_interval_seconds, 0.05)
        self.assertEqual(config.mcp.env["DROPLOGIC_DASHBOARD_SCENE_INTERVAL_SECONDS"], "0.05")
        self.assertEqual(config.mcp.env["DROPLOGIC_DASHBOARD_STATE_INTERVAL_SECONDS"], "1.0")


if __name__ == "__main__":
    unittest.main()
