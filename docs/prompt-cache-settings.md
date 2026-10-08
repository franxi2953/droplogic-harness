# Prompt cache settings

Each Responses model profile has a **Prompt cache mode** selector in Settings.
`responses_cache_mode = "implicit"` lets the endpoint place its own cache
boundaries. The Harness sends no `prompt_cache_options` or explicit breakpoint
markers in this mode and preserves native string tool results. The stable
per-run `prompt_cache_key` still applies when enabled.

`responses_cache_mode = "explicit"` marks the stable System prefix and the
previous/current HEAP boundaries, with a requested TTL of 30 minutes. Content
after those boundaries remains outside those explicit cache writes. Exact
prefix matching is still required; choosing a mode does not guarantee a hit.

GPT-5.6 profiles default to implicit. Other existing profiles retain their
legacy explicit policy unless a profile mode is chosen. Claude retains its
separate `cache_control` policy and configured TTL, currently one hour.

**Test explicit support** tests the selected endpoint and model using the
unsaved profile settings. It makes up to two small, billable streaming
requests with a fresh shared prefix and different final questions. It has no
tools, executes no hardware actions, does not save settings, and bypasses the
inference client's fallback to implicit mode.

The result distinguishes:

- **Supported:** returned applied explicit options or measured behavior at
  the fixed breakpoint confirms the controls. A native write alone is
  insufficient: implicit caching also reports writes. Cache reuse is
  reported separately.
- **Unsupported:** the endpoint rejects the explicit cache fields.
- **Unverified:** the endpoint accepts the request but supplies no evidence
  that explicit controls were applied. A cache hit alone may be implicit.
- **Inconclusive:** authentication/network failure, incomplete generation, or
  an invalid/non-streaming response prevents a conclusion.

Read and write token counts are displayed for each completed request. Testing
support never changes the selected mode. Save & apply persists the choice;
future calls use it, and any call already running finishes with its original
provider settings.

On 2026-10-08 the live lab probe confirmed implicit caching: the second
streaming control request reused 6,232 of 6,235 input tokens. Explicit controls
were rejected in an earlier probe; the later endpoint accepted them but wrote
additional tokens in the changing suffix. Acceptance alone does not establish
that the requested explicit boundaries were applied. Growing HEAP prefix
estimates and provider measured cache reads remain different measurements.

API references:

- [OpenAI prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching)
- [Claude prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)
