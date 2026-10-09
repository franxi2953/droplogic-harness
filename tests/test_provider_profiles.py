"""Provider routes must remain independent when models share a name."""
from copy import deepcopy

from backend.config import load_config, select_ai_profile
from backend.provider_profiles import OPENROUTER_MODELS, add_openrouter_profiles


def test_add_routes_preserves_originals_and_never_copies_rkapi_credentials(tmp_path):
    original = {
        "ai": {"active_profile": "source-0", "max_context_tokens": 130000,
               "api_keys": {"rkapi": "rk-secret", "openrouter": "or-secret"},
               "profiles": [
                   {"id": f"source-{i}", "label": model, "model": model,
                    "base_url": "https://rkapi.com/v1", "provider_name": "rkapi",
                    "wire_api": "anthropic_messages" if model.startswith("claude") else "responses",
                    "api_key": "rk-profile-secret", "api_key_id": "rkapi",
                    "api_key_env": "RK_SECRET", "reasoning_effort": "xhigh",
                    "chat_template_kwargs": {"enable_thinking": True}}
                   for i, model in enumerate(OPENROUTER_MODELS)
               ]},
    }
    before = deepcopy(original)
    result, added, unavailable = add_openrouter_profiles(original)
    assert original == before
    assert len(added) == 6 and unavailable == []
    assert result["ai"]["profiles"][:6] == before["ai"]["profiles"]
    assert result["ai"]["active_profile"] == "source-0"
    assert result["ai"]["max_context_tokens"] == 130000
    cfg = load_config(str(tmp_path / "config.toml"), raw_config=result, apply_environment=False)
    for i, route in enumerate(OPENROUTER_MODELS.values()):
        select_ai_profile(cfg.ai, added[i])
        assert cfg.ai.model == route
        assert cfg.ai.provider_name == "openrouter"
        assert cfg.ai.api_key == "or-secret"
        assert cfg.ai.max_context_tokens == 130000
        assert cfg.ai.chat_template_kwargs == {}
        select_ai_profile(cfg.ai, f"source-{i}")
        assert cfg.ai.api_key == "rk-profile-secret"


def test_idempotent_keeps_custom_routes_and_reports_missing_exact_model():
    document = {"ai": {"profiles": [
        {"id": "sol", "model": "gpt-6-sol", "base_url": "https://rkapi.com/v1"},
        {"id": "openrouter-sol", "model": "custom-route", "api_key_id": "custom"},
        {"id": "terra", "model": "gpt-6-terra", "base_url": "https://rkapi.com/v1"},
        {"id": "recorder", "model": "claude-opus-5", "base_url": "http://127.0.0.1:8799/v1"},
    ]}}
    result, added, unavailable = add_openrouter_profiles(document)
    assert result == document
    assert added == []
    assert unavailable == ["gpt-6-terra"]
