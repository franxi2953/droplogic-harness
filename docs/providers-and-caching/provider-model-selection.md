# Selecting models by API provider

The dashboard groups configured profiles by API service. A model can be available through several services. Each profile needs a distinct ID, provider URL, wire API and a model ID supported by that endpoint. Use the provider's current catalog when entering these values.

Open **Tools → Settings** to add profiles and configure credentials, then select the profile for the next turn. Choose an `api_key_env` environment variable or a named private key from `ai.api_keys`. Keep values and private gateway URLs outside version control. Testing a profile submits a model request and can incur charges.

For offline regression coverage, run `python -m pytest -q tests/test_provider_profiles.py tests/test_settings.py tests/test_responses_session_routing.py`. [Configuration and profile examples](../getting-started/configuration.md) · [Provider conversation contract](provider-conversation-contract.md)
