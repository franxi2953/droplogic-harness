# Scientific Analysis And Reporting

## Required report structure

Use this order unless the experiment has a stronger domain-specific structure:

1. **Question and design** — what was tested, why, and which conditions or controls were compared.
2. **Inputs and initial state** — sample identity, starting layout, concentrations or settings, temperature programme, imaging channels, replicates, and planned duration.
3. **Methods** — only the analysis methods needed to reproduce the reported measurements. Refer to raw protocol logs for operational detail.
4. **Data quality** — completion, image or sensor coverage, temperature agreement, exclusions, deviations, and the final sample count.
5. **Results** — measurements and comparisons with units, variability, and effect direction or magnitude.
6. **Interpretation** — the scientific meaning supported by the results, with alternative explanations where relevant.
7. **Limitations** — missing data, small sample size, measurement uncertainty, protocol deviations, and claims that remain unresolved.
8. **Conclusion** — a short, bounded conclusion tied to the question.

## What to include

Describe the initial conditions and all experimental factors needed to understand the result. State which condition worked, failed, or differed and quantify the difference when possible. Explain why an interpretation is plausible using measured evidence. Report failed or excluded samples at a high level when they affect yield, bias, completeness, or confidence.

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

## LaTeX report workflow

Use Markdown for ordinary analysis reports. When a typeset PDF is requested, write a small, self-contained `.tex` report with the required sections and include the exported Matplotlib PDF or SVG figures. Compile it from the report directory with:

```sh
latexmk -pdf -interaction=nonstopmode -halt-on-error report.tex
```

Keep the `.tex` source, the compiled PDF, and the compilation log in the analysis artifacts. Check the rendered PDF for missing glyphs, clipped labels, broken references, and unreadable figures. Use LaTeX for document layout and equations; use Python and Matplotlib for data processing and figures. If compilation fails, keep the source and provide the validated Markdown report with the exact error.

## Reproducibility

Every reported number must be traceable to a saved file, row, image, or event. Keep raw data unchanged. Store derived tables separately. Record software versions, command lines, configuration, hashes, and analysis decisions. A report is complete only when a second researcher can regenerate its tables and figures from the archived run.
