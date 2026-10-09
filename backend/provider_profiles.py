"""Independent OpenRouter routes for models already configured through RKAPI.

No model substitution: only exact counterparts confirmed in OpenRouter's
catalog are added. Callers persist/apply the result through normal Settings.
"""
from copy import deepcopy
from urllib.parse import urlparse


OPENROUTER_MODELS = {
    "claude-opus-5": "anthropic/claude-opus-5",
    "claude-opus-4-8": "anthropic/claude-opus-4.8",
    "gpt-5.6-terra": "openai/gpt-5.6-terra",
    "gpt-5.6-sol": "openai/gpt-5.6-sol",
    "gpt-6-sol": "openai/gpt-6-sol",
    "gpt-6.1-sol": "openai/gpt-6.1-sol",
}


def add_openrouter_profiles(document: dict) -> tuple[dict, list[str], list[str]]:
    """Return a copy, added IDs and unavailable RKAPI model names.

    Preserve existing profiles (including user edits), credentials, selected
    model and common budgets. Each new route uses the shared openrouter key.
    """
    result = deepcopy(document)
    ai = result.setdefault("ai", {})
    profiles = ai.setdefault("profiles", [])
    ids = {p["id"] for p in profiles}
    added, unavailable = [], []
    for source in list(profiles):
        host = (urlparse(source.get("base_url") or "").hostname or "").lower()
        if host != "rkapi.com" and not host.endswith(".rkapi.com"):
            continue
        model = source.get("model")
        route = OPENROUTER_MODELS.get(model)
        if route is None:
            if model and model not in unavailable:
                unavailable.append(model)
            continue
        profile_id = "openrouter-" + source["id"]
        if profile_id in ids:
            continue
        profile = deepcopy(source)
        for key in ("api_key", "api_key_env", "chat_template_kwargs"):
            profile.pop(key, None)
        profile.update(id=profile_id, model=route, provider_name="openrouter",
                       base_url="https://openrouter.ai/api/v1", api_key_id="openrouter",
                       wire_api="anthropic_messages" if route.startswith("anthropic/") else "responses",
                       responses_cache_mode="explicit")
        profiles.append(profile)
        ids.add(profile_id)
        added.append(profile_id)
    if added:
        ai.setdefault("api_keys", {}).setdefault("openrouter", "")
    return result, added, unavailable
