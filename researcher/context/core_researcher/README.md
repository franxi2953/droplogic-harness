# Core Researcher Context

This folder contains the context attached at the start of a Core Researcher conversation. It defines the scientific analysis, reporting, and figure style for requests sent to the Core Researcher. It is separate from the BoxMini operation guides and from the prompts used by a hardware operator agent.

## Entry point

Attach [`core_researcher_context.md`](core_researcher_context.md) first. It defines the role, the required analysis workflow, and the reporting boundary. The linked documents provide the detailed rules:

- [`figure_style.md`](figure_style.md) defines the Matplotlib figure contract.
- [`scientific_reporting.md`](scientific_reporting.md) defines the scientific analysis and report contract.
- [`palette.json`](palette.json) is the editable colour source of truth.

The initial rules were adapted from IVT and melting-probe prompts in the separate paper repository. Experiment-specific prompts define the protocol inputs; this folder in DropLogic Harness defines the shared scientific reporting and figure style.

## Attachment order

1. `core_researcher_context.md`
2. `figure_style.md`
3. `scientific_reporting.md`
4. `palette.json`
5. The relevant experiment prompt, report requirements, run archive, and analysis scripts

The service loads the first four files in manifest order through `researcher/guidelines.py` and prepends their complete content to the native harness instructions, before run-specific paths, permissions, and goals. This applies to direct requests, delegated analysis, and resumed turns. The user experiment request remains unchanged.

Keep these files stable across runs. Edit `palette.json` to change the default palette. The Researcher image includes a reproducible scientific LaTeX toolchain (`pdflatex`, `latexmk`, and common mathematics/science packages). Use Markdown as the default report format; use LaTeX for a requested or manuscript-style PDF. The Docker build includes this directory and the launcher hashes it, so changes take effect after the next idle Researcher rebuild/restart. They do not change BoxMini operator instructions.
