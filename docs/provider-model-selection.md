# Selecting models by API provider

The laboratory model picker and Settings default picker group profiles by API
service: RKAPI, OpenRouter, DGX, or another configured endpoint. Model vendor
and API provider are distinct: a Claude model can be served by either RKAPI
or OpenRouter. The selected option includes the provider name.

Settings groups model profiles under collapsible provider sections. Individual
models start folded. Grouping does not reorder the configuration array, so
editing, removing, and testing a profile still target its original identity.

OpenRouter counterparts have independent `openrouter-…` profile IDs, use
`https://openrouter.ai/api/v1`, and share `ai.api_keys.openrouter` in private
`config.toml`. RKAPI credentials are never copied into OpenRouter profiles.
Changing the shared key through Save & apply affects subsequent turns without
an MCP restart. Existing selected profiles and the common context budget remain
unchanged when installing counterparts.

Exact counterparts confirmed in the OpenRouter catalog on 2026-10-09:

| RKAPI model | OpenRouter model | API format |
|---|---|---|
| claude-opus-5 | anthropic/claude-opus-5 | Anthropic Messages |
| claude-opus-4-8 | anthropic/claude-opus-4.8 | Anthropic Messages |
| gpt-5.6-terra | openai/gpt-5.6-terra | Responses |
| gpt-5.6-sol | openai/gpt-5.6-sol | Responses |
| gpt-6-sol | openai/gpt-6-sol | Responses |
| gpt-6.1-sol | openai/gpt-6.1-sol | Responses |

GPT-6 Terra was absent from the catalog and its exact model endpoint returned
404. It remains available through RKAPI; no different model is substituted.
An API Recorder route is a separate provider, not an additional RKAPI model.

`backend.provider_profiles.add_openrouter_profiles` builds an additive Settings
document from configured RKAPI routes. It preserves existing counterpart edits
and returns unavailable model names instead of inventing aliases.

Validation:

- `python -m pytest -q tests/test_provider_profiles.py tests/test_settings.py tests/test_responses_session_routing.py`
- `node scripts/test_provider_groups.mjs`
- `node scripts/test_live_ui_updates.mjs`

Live API validation covered all six counterparts: an offline echo tool call
followed by another request containing the tool result, using the Harness API
client and configured reasoning options. No hardware tool was dispatched.
