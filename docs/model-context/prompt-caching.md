# Prompt caching

The Harness manages cache reuse by preserving the unchanged beginning of successive model requests. This allows computation from earlier inferences to be reused, reducing input processing costs.

Constant context forms the base of the stack, and new history appends to the HEAP. Editable memory and fresh state follow it. The Harness adapts this structure to each API format and applies the supported cache identifiers or boundary markers. See [Context construction](context-construction.md) for the stack layout.

<iframe class="dl-diagram dl-context-caching" src="../../context-visual/caching.html" title="Successive requests retain the same constant context and earlier HEAP before new entries, memory and state" loading="lazy" height="650"></iframe>

**Implicit caching** lets the endpoint recognize and reuse a matching prefix automatically. **Explicit caching** adds markers to specify cache boundaries. Responses profiles can select either mode in **Settings → Prompt cache mode**; Claude uses its `cache_control` markers. The current example configuration selects explicit mode.

For the mechanisms, supported options and retention rules, see the providers' application notes:

- [OpenAI — Prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching)
- [Anthropic — Prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)

Actual reuse is reported in the provider's cached-token usage, visible in **Tools → Context Analysis**. An unchanged prefix makes reuse possible; it does not guarantee a cache hit.
