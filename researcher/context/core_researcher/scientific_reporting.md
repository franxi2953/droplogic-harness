# Scientific Analysis And Reporting

## Required report structure

Use this order unless the experiment has a stronger domain-specific structure:

0. **Cover page** - a separate, designed first page as specified below.
1. **Question and design** — what was tested, why, and which conditions or controls were compared.
2. **Inputs and initial state** — a compact conditions/composition table at the start of each experiment, then common inputs, relevant settings, planned measurements and duration. One run can contain several experiments; give each its own design table and results, preserving sample identity across linked experiments.
3. **Methods** — only the analysis methods needed to reproduce the reported measurements. Refer to raw protocol logs for operational detail.
4. **Data quality** — completion, image or sensor coverage, temperature agreement, exclusions, deviations, and the final sample count.
5. **Results** — measurements and comparisons with units, variability, and effect direction or magnitude.
6. **Interpretation** — the scientific meaning supported by the results, with alternative explanations where relevant.
7. **Limitations** — missing data, small sample size, measurement uncertainty, protocol deviations, and claims that remain unresolved.
8. **Conclusion** — a short, bounded conclusion tied to the question.

## What to include

Describe the initial conditions and all experimental factors needed to understand the result. Organise results around the question and primary endpoints identified from the experiment design. Keep calibration and operational diagnostics in supporting material unless they are the scientific question or explain a material limitation. If an endpoint was not acquired, state this briefly in the results and completeness table; do not make empty charts or decorative status plots to stand in for measurements. State which condition worked, failed, or differed and quantify the difference when possible. Explain why an interpretation is plausible using measured evidence. Report failed or excluded samples at a high level when they affect yield, bias, completeness, or confidence.

For an incubation or melting experiment, report actual capture times, measured temperatures, image completeness, droplet identity, condition, morphology, fluorescence summary, derivative or peak analysis when valid, and replicate variability. Prefer measured temperature at image time. If only the target temperature is available, label it as target temperature and state the limitation.

For agent or protocol benchmarks, report the scientific task outcome and relevant resource or recovery burden. Keep MCP call traces, prompt text, model deliberation, and low-level tool errors in supplementary audit material unless they explain a result or a reproducibility problem.

## What to avoid

- Do not claim that a target condition was measured when the capture is missing.
- Do not turn an operational mistake into a biological conclusion.
- Do not call a run successful because the agent stopped; require the saved data and acceptance criteria.
- Do not hide excluded samples from the completeness table.
- Do not report a numerical trend without stating the denominator, replicate count, and uncertainty.
- Do not use causal language when the experiment did not isolate the cause.
- Do not overload the reader with a chronological diary of a long run.

## Compact conditions and composition tables

At the start of each experiment, show a table that lets the reader recognise the condition groups and replicates at a glance. Select columns for the factors that differ substantially by design: for example composition/concentration, droplet size, treatment, temperature or mixing regime. Use a short stable condition label, a colour swatch, the varying factors with units, and planned/analysed replicate counts or compact replicate labels. Use one row per condition when replicates share the design. Put shared composition and settings in a short caption or adjacent note rather than repeating them in every cell.

Use the same condition labels and colours from `palette.json` in this table and all linked result plots. Distinguish replicates with marker shapes, line styles or short labels; do not give each replicate a new condition colour. Reuse the mapping across experiments that follow the same samples. Colour must supplement readable labels, never replace them.

Keep the main table compact and readable at the final page size. Move full formulations, stock/source identities, per-sample IDs, source/added volumes, calculated final concentrations, provenance and QC details to `tables/` and `data/`. Split a wide design into small logical tables. Include chemically or physically important shared inputs in the caption or a nearby compact formulation table when they are needed for interpretation; do not hide them in audit files.

Separate planned, operator-reported/prepared, calculated, measured and verified values. Explain the status once in the table heading or caption and mark exceptions. A protocol target remains useful design information even when the actual formulation was not verified. Do not omit the design table because acquisition is incomplete, or label a physically verified sample as wholly unverified just because its chemistry or later acquisition is unknown.

Relate outcome differences to the designed factors and relevant composition. Check controls, replicate identity, confounding and missing data before interpreting associations, interactions or possible mechanisms. Restrict causal statements to comparisons justified by the design and evidence.

## Cover page and PDF workflow

A title heading at the top of the first content page is not a cover. Start every requested scientific PDF with a dedicated cover page, then begin the report body on the next page. Include the experiment title, run identifier, experiment date, analysis date and a concise subtitle or scientific question. Keep it spacious and readable; avoid technical inventories and software branding.

Where it suits the topic, design a restrained illustration behind or beside the title: for example a translucent electrode matrix with droplets, a sample schematic or another motif derived from the experiment. Use low opacity, the report palette and enough empty space to preserve title contrast. A conceptual illustration must not imply measured results or a verified experimental layout. Keep decorative illustrations separate from scientific evidence and label them as conceptual when needed. The restrictions on decorative effects in data figures do not prohibit a tasteful cover illustration.

Use ReportLab for a requested PDF and keep the human-readable Markdown report. Use Helvetica as the default typeface throughout the cover, body, headings, captions and tables, with Helvetica-Bold and Helvetica-Oblique for emphasis. Keep figure typography consistent with `figure_style.md`. Save the report-generation script and environment details under `technical/`; the report should discuss the science, not its rendering technology. Use Python and Matplotlib for data figures. Render and inspect the complete cover and every report page at reading size, including full-width tables and figures. Correct overlap, weak title contrast, clipped labels, poor pagination, unreadable table cells and broken references before finalising. Inspect any cover illustration in the rendered page and revise it if it distracts or conflicts with the topic. If PDF generation fails, retain the Markdown report and record the exact error only in technical diagnostics; report the missing deliverable honestly.

## Output structure

Under the session's `artifacts_path`, use only these folders at the top level:

```text
inputs/      protocol documents and relevant supplied inputs; input_manifest.json
report/      scientific_report.pdf and results_summary.md
figures/     each scientific figure in PDF/SVG with a PNG preview
tables/      reader-useful full composition, condition and QC tables
data/       analysis-ready CSV/Parquet and machine-readable summaries
technical/   code/, environment, provenance, diagnostics and rendered-page checks
```

Keep original source files unchanged. Preserve supplied protocol documents (including input PDFs) in `inputs/` when practical; reference large raw acquisitions in `inputs/input_manifest.json` with source paths, roles and hashes instead of duplicating them. Keep delivered reports distinct from input PDFs. Publish each figure in one place and link to it from the report; do not duplicate figures in the artifact root. Temporary work belongs in the workspace. Make report links relative so the package remains portable.

## Final review

Before marking a requested report complete, check the saved package:

- the input manifest identifies the design/protocol and measurement sources;
- every experiment starts with a readable conditions/composition table and stable condition colours that match its results;
- sample validation statements use the relevant full timeline and distinguish physical evidence, chemical identity and assay acquisition;
- conclusions address the stated scientific endpoints, and supporting diagnostics have not displaced the scientific results;
- the PDF exists, has a dedicated cover and has been rendered, inspected and corrected together with every key figure;
- the folder layout is respected, links resolve, and the machine-readable tables and reproducibility records exist.

Record the checks and any unresolved limitations in `technical/report_checks.json`. Do not claim completion or a successful visual check for an absent deliverable. Routine analysis questions need only the outputs they request; this report checklist applies when producing an experiment report package.

## Reproducibility

Every reported number must be traceable to a saved file, row, image, or event. Keep raw data unchanged. Store derived tables separately. Record software versions, command lines, configuration, hashes, and analysis decisions. A report is complete only when a second researcher can regenerate its tables and figures from the archived run.
