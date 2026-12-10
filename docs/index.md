---
hide:
  - toc
---

<div class="dl-home" markdown>

![DropLogic mark](assets/droplets-mark-light.svg){ .dl-home__mark }

<p class="dl-home__eyebrow">A local console for DropLogic experiments</p>

# DropLogic Harness

Watch the state of an experiment, follow tool calls and conversations, and inspect the context available to a model. Keep the timeline, captures, and reports together in a local run.

<div class="dl-home__actions" markdown>

[Get started](installation.md){ .md-button }
[Explore the interface](visual-user-guide.md){ .md-button }
[Understand model context](visual-context.md){ .md-button }

</div>

</div>

## Follow an experiment

The Harness brings the browser interface, a Python backend, and an optional DropLogic MCP connection into one workflow. Begin with [installation and a first local run](installation.md), then use the [visual user guide](visual-user-guide.md) to find the main controls. The [navigation guide](harness-navigation.md) explains the timeline and conversation history.

You can explore the interface with MCP stopped and provider credentials empty. Hardware control requires a separately configured DropLogic installation. Model inference and Docker analysis are optional integrations.

## Know what the model sees

The [visual context guide](visual-context.md) introduces how observations, conversation history, and retained resources fit together. For the exact behavior, read the [context contract](model-context-contract.md), [budget rules](model-context-budget.md), and [import and handoff guide](context-import-and-model-handoff.md).

## Keep useful records

Choose where local files are written with [output configuration](output-paths.md), inspect [run reports](reporting.md), or open a completed run in [Results Analysis](results-analysis.md). Runs may contain credentials in configuration, model requests, and private experiment captures; review the files before sharing them.

## Documentation map

| Find | Start here |
| --- | --- |
| Local setup and settings | [Installation](installation.md) · [Configuration](configuration.md) |
| Interface and run history | [Visual user guide](visual-user-guide.md) · [Navigation](harness-navigation.md) |
| Context and observations | [Visual context](visual-context.md) · [Event observers](event-observers.md) |
| Models and request behavior | [Model selection](provider-model-selection.md) · [Provider contract](provider-conversation-contract.md) |
| Prompt caching | [Cache settings](prompt-cache-settings.md) · [Claude caching](anthropic-prompt-caching.md) |
| Reports and analysis | [Run reports](reporting.md) · [Results Analysis](results-analysis.md) |
| Release preparation | [Publication checklist](publication.md) |

Use the search field to find a setting, tool name, or topic across all guides.

Source code and contribution guidelines are available in the [GitHub repository](https://github.com/franxi2953/droplogic-harness).
