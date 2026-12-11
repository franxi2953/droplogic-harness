# Researcher Context

The `researcher/context/core_researcher/` folder contains the context attached at the start of a Core Researcher conversation. It defines the scientific analysis, reporting, reproducibility, and figure style for requests sent to the Core Researcher. It is separate from the BoxMini operation guides and from the prompts used by a hardware operator agent.

These are runtime instructions consumed by the Researcher, maintained at their operational paths. This page explains their organization; the linked files remain authoritative for the scientific rules.

## Entry point

Attach [`core_researcher_context.md`](https://github.com/franxi2953/droplogic-harness/blob/main/researcher/context/core_researcher/core_researcher_context.md) first. It defines the role, the required analysis workflow, and the reporting boundary. The linked documents provide the detailed rules:

- [`figure_style.md`](https://github.com/franxi2953/droplogic-harness/blob/main/researcher/context/core_researcher/figure_style.md) defines the Matplotlib figure contract.
- [`scientific_reporting.md`](https://github.com/franxi2953/droplogic-harness/blob/main/researcher/context/core_researcher/scientific_reporting.md) defines the scientific analysis and report contract.
- [`palette.json`](https://github.com/franxi2953/droplogic-harness/blob/main/researcher/context/core_researcher/palette.json) is the editable colour source of truth.

The initial rules were adapted from IVT and melting-probe prompts in the separate paper repository. Experiment-specific prompts define the protocol inputs; this folder in DropLogic Harness defines the shared scientific reporting and figure style.

## Attachment order

1. `core_researcher_context.md`
2. `figure_style.md`
3. `scientific_reporting.md`
4. `palette.json`
5. The relevant experiment prompt, report requirements, run archive, and analysis scripts

The [`manifest.json`](https://github.com/franxi2953/droplogic-harness/blob/main/researcher/context/core_researcher/manifest.json) fixes the four runtime attachments. The service passes exactly the contents of the four manifest attachments, in order, as the native harness instructions on both new and resumed turns. `service.py` adds no instruction prose. Run-specific paths, permissions, current goal and history references are data in `researcher_request.json` in the working directory; the user message remains unchanged. This applies to direct requests and delegated analysis.

Keep these files stable across runs. Edit `palette.json` to change the default palette. The existing scientific scope remains the basis: each experiment opens with a compact conditions/composition table, colours follow conditions through results, and a requested PDF has a dedicated cover. The output layout and review checklist live in `scientific_reporting.md`. PDFs use the installed ReportLab renderer; Matplotlib produces the data figures.

The Docker build includes this directory and the launcher hashes it, so changes take effect after the next idle Researcher rebuild/restart. They do not change BoxMini operator instructions or rewrite existing reports. The paper repository holds experiment inputs and results, not these shared guidelines.
