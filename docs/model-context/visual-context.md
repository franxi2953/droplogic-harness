# Context construction

We have implemented a custom context compilation process with two goals:

1. **Keep the model focused.** Make clear what it has done, what remains to be done, the current goal, and the tools available to achieve it.
2. **Maximize cache reuse.** Reduce token costs and reuse as much computation as possible from previous inference rounds.

Our work draws on the prompt caching guidance from [OpenAI](https://developers.openai.com/api/docs/guides/prompt-caching) and [Anthropic](https://platform.claude.com/docs/en/build-with-claude/prompt-caching). We manage cache reuse through our context construction strategy, adapting stable prefixes to each provider's request format and using implicit caching or explicit cache controls as supported. We inspect provider usage reports to verify actual reuse.

The Harness builds a request before every model inference. Some inputs stay stable, history grows as work proceeds, and the latest memory and instrument state complete the request. The **HEAP context engine** manages this process.

<div class="dl-context-route" markdown>

[**01 · Guide and tool selection**](guide-and-tool-selection.md)<br>
See how the agent selects operating guides and discovers tool schemas when it needs them.

[**02 · Context construction**](context-construction.md)<br>
See the same stack of instructions, resources, history, memory and state that appears in the Harness context viewer.

[**03 · Context compaction**](context-compaction.md)<br>
Follow what happens when that stack fills: protect recent evidence, select resources and summarize older work.

[**04 · Prompt caching**](prompt-caching.md)<br>
Understand prefix reuse, implicit caching by provider and the difference between a reusable prefix and a measured cache hit.

</div>

Start with [Guide and tool selection](guide-and-tool-selection.md), then follow [Context construction](context-construction.md).

## Inspect a real request

In the Harness, open **Tools → Context Analysis** and select a recorded model call. Its context viewer shows the saved request, entry order and available usage measurements. The examples in these pages use synthetic data and run locally in your browser.

The control agent's HEAP is separate from the analysis agent's [Researcher context](researcher-context.md).
