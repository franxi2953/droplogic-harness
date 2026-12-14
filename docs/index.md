---
hide:
  - toc
---

<div class="dl-home-intro" markdown="1">

<p class="dl-home__eyebrow">An agent harness for DropLogic</p>

# DropLogic Harness

DropLogic Harness connects language-model agents to the [DropLogic library](https://github.com/franxi2953/DropLogic) for digital microfluidics. It combines a shared interface for human operators and agents with a backend that manages the agent's execution loop, context and model API connections.

<div class="dl-home__actions" markdown="1">

[Installation](getting-started/installation.md){ .md-button }
[Interface guide](getting-started/visual-user-guide.md){ .md-button }
[Context construction](model-context/visual-context.md){ .md-button }

</div>

</div>

<figure class="dl-home-preview">
  <img src="user-guide-assets/screenshots/harness-lab.webp" alt="DropLogic Harness interface with camera, matrix, machine state and agent conversation panels" width="1920" height="1160">
  <figcaption>DropLogic Harness connected to BoxMini: live microscopy, electrode matrix, temperature, machine state and recorded agent tool calls.</figcaption>
</figure>

<div class="dl-home-components" markdown="1">

<section class="dl-home-component" markdown="1">

<p class="dl-home__eyebrow">Shared workspace</p>

## Frontend

Human operators and agents work through the same browser interface. Camera images, experiment and machine state, and the actions being planned and executed appear together in real time. Operators can follow the work, provide instructions and intervene during an experiment.

[Explore the interface](getting-started/visual-user-guide.md)

</section>

<section class="dl-home-component" markdown="1">

<p class="dl-home__eyebrow">Agent runtime</p>

## Backend

The backend runs the agent loop between model APIs and DropLogic's MCP tools. It builds and curates context, incorporates observations and tool results, and manages compaction and cache reuse to keep the agent focused on its objective. Requests, actions and results are recorded with the experiment.

[How context is managed](model-context/visual-context.md)

</section>

</div>

DropLogic provides the instrument-control library and MCP server; the Harness provides the agent runtime and shared interface. See [installation](getting-started/installation.md) to connect them, and [configuration](getting-started/configuration.md) to set up models and storage.
