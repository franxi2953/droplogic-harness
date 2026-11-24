# Core Researcher Figure Style

## General rule

Figures must look like scientific article figures: minimal, precise, readable at final publication size, and reproducible. Use Python with Matplotlib. For scientific data figures, do not use screenshots, interactive-only plots, 3-D effects, decorative gradients, or chart junk. A cover illustration follows the separate cover rules in `scientific_reporting.md` and is not a data figure.

## Defaults

- Use a white or very light background.
- Use the palette in `palette.json`; define colours once and reuse them across all panels of an analysis.
- Use Helvetica as the default typeface for figures, including titles, axes, tick labels, annotations and legends. Set Matplotlib's sans-serif preference to Helvetica. If Helvetica is unavailable, use its metrically compatible substitute Nimbus Sans and record the substitution in technical provenance. Keep text live in PDF and SVG (`svg.fonttype='none'`, `pdf.fonttype=42`).
- Use figure dimensions in millimetres and state them in the provenance record. Use the smallest size that keeps labels legible; common starting sizes are 84 x 48 mm for one compact panel and 180 x 90 mm for a multi-panel figure.
- Use thin axes and tick marks, restrained grid lines, and no top or right spine unless it improves a specific scientific comparison.
- Use direct labels or a compact legend. Do not repeat the same information in a title, legend, and axis label.
- Use units in axis labels. Use a quantity and unit rather than unexplained abbreviations.
- Use markers only when they identify observations or replicates. Use lines for ordered measurements and uncertainty bands or error bars for variability.
- Use the same axis limits, scale, and colour meaning across comparable panels. Do not hide inconvenient data with a cropped axis.
- Export PDF and SVG for publication and a 600 dpi PNG for inspection. Close figures after saving.

## Data display

Use the condition labels and colour mapping established in each experiment's opening design table. Use shapes, line styles or short labels for replicate identity, so a reader can follow each condition from the table through the results.

Show individual replicates when the sample count is small. Overlay an aggregate only when it helps interpretation, and state whether it is a mean, median, or another summary. Error bars must state what they represent in the caption or report. Use standard deviation for replicate spread when requested; use standard error or confidence intervals only when explicitly calculated and named.

Do not create placeholder plots or elaborate status graphics for endpoints with no observations; use a concise completeness table and statement instead. Do not connect missing observations as if they were measured. Mark missing, excluded, saturated, or interpolated points clearly. Interpolation for visual guidance must be visually distinct and must not enter primary statistics.

For fluorescence and melting data, preserve raw or background-corrected values, state the normalisation baseline, and label measured temperature separately from target temperature. For protocol maps, preserve spatial scale, use a clear legend, and avoid implying an unrecorded trajectory.

## Palette

Use `palette.json` as the source of truth. The default categorical order is colour-blind friendly:

1. blue — `#0072B2`
2. orange — `#E69F00`
3. green — `#009E73`
4. vermilion — `#D55E00`
5. purple — `#CC79A7`
6. sky — `#56B4E9`
7. yellow — `#F0E442`
8. ink — `#1B1F24`

Do not assign colour by model name in one figure and by condition in another. Define the mapping in the analysis configuration and keep it stable within the paper. Use line style, marker shape, or panel position in addition to colour when the figure may be printed in grayscale.

## Figure provenance

Write a sidecar JSON or include a metadata block with:

- source run identifiers and file hashes;
- analysis script and version;
- figure dimensions and export formats;
- palette name and category mapping;
- filtering, normalisation, smoothing, and uncertainty rules;
- number of included and excluded samples.
