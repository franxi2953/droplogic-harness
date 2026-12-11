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

[Get started](getting-started/installation.md){ .md-button }
[Explore the interface](getting-started/visual-user-guide.md){ .md-button }
[Understand model context](model-context/visual-context.md){ .md-button }

</div>

</div>

## Follow an experiment

The Harness brings the browser interface, a Python backend, and an optional DropLogic MCP connection into one workflow. Begin with [installation and a first local run](getting-started/installation.md), then use the [visual user guide](getting-started/visual-user-guide.md) to find the main controls. The [navigation guide](getting-started/harness-navigation.md) explains the timeline and conversation history.

You can explore the interface with MCP stopped and provider credentials empty. Hardware control requires a separately configured DropLogic installation. Model inference and Docker analysis are optional integrations.

## Know what the model sees

The [visual context guide](model-context/visual-context.md) introduces how observations, conversation history, and retained resources fit together. For the exact behavior, read the [context contract](model-context/model-context-contract.md), [budget rules](model-context/model-context-budget.md), and [import and handoff guide](model-context/context-import-and-model-handoff.md).

## Keep useful records

Choose where local files are written with [output configuration](getting-started/output-paths.md), inspect [run reports](runs-and-analysis/reporting.md), or open a completed run in [Results Analysis](runs-and-analysis/results-analysis.md). Runs may contain credentials in configuration, model requests, and private experiment captures; review the files before sharing them.

## Documentation map

| Find | Start here |
| --- | --- |
| Local setup and settings | [Installation](getting-started/installation.md) · [Configuration](getting-started/configuration.md) |
| Interface and run history | [Visual user guide](getting-started/visual-user-guide.md) · [Navigation](getting-started/harness-navigation.md) |
| Context and observations | [Visual context](model-context/visual-context.md) · [Event observers](model-context/event-observers.md) |
| Models and request behavior | [Model selection](providers-and-caching/provider-model-selection.md) · [Provider contract](providers-and-caching/provider-conversation-contract.md) |
| Prompt caching | [Cache settings](providers-and-caching/prompt-cache-settings.md) · [Claude caching](providers-and-caching/anthropic-prompt-caching.md) |
| Reports and analysis | [Run reports](runs-and-analysis/reporting.md) · [Results Analysis](runs-and-analysis/results-analysis.md) · [Benchmarks](runs-and-analysis/benchmarks.md) · [Researcher interface](runs-and-analysis/researcher-interface.md) |
| Researcher instructions | [Researcher context](model-context/researcher-context.md) |
| Maintenance | [Contributing](maintenance/contributing.md) · [Security](maintenance/security.md) · [Frontend vendor](maintenance/frontend-vendor.md) · [Documentation](maintenance/documentation.md) · [Publication checklist](maintenance/publication.md) |

Use the search field to find a setting, tool name, or topic across all guides.

Source code and contribution guidelines are available in the [GitHub repository](https://github.com/franxi2953/droplogic-harness).
