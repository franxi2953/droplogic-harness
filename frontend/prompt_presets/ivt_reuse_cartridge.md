# BOXMini IVT real run — reuse the loaded cartridge

Execute the following In Vitro Transcription condensate expression protocol on the BoxMini cartridge already in use. The liquids have already been injected. Continue from the current physical state without initializing or reloading the system, resetting or clearing the matrix, deleting droplets, or erasing the current plan or saved state. Enable whole-cartridge visualization without changing the electrode activation.

Inspect the current state, executor status, active droplets, their names/descriptions/parents, and available verification evidence before planning. A droplet with verification null is unverified, not absent. If an earlier execution or capture is still running, wait for its recorded completion; do not execute or replay its frames as part of this new protocol. Start any additional work from the actual executed positions, not an earlier plan's final targets.

## Reagents and loading

The four reagents below are already loaded in separate reservoirs. Identify the current C, T, S, and W reservoirs from their metadata and recorded loading evidence, not their position or ID alone. Preserve the actual recorded concentrations and compositions; the values below are nominal, not proof of what was loaded. Do not ask for injection again or prepare an injection stage. These are prepared reagents:

1. **C, common IVT mix:** transcription buffer, ATP, CTP, GTP, UTP, DTT, T7 polymerase, SYBR, and surfactants; no template or supplemental NaCl. At a 7/10 fraction of each final reaction, C supplies transcription buffer 1X, each NTP 7.25 mM, DTT 10 mM, T7 polymerase 10% v/v, and SYBR 1X.
2. **T, template:** purified DNA at 400 nM in the "shared vehicle"; no polymerase or supplemental NaCl.
3. **S, salt:** the shared vehicle with 160 mM supplemental NaCl (165 mM total NaCl); no template or polymerase.
4. **W, compensation:** the shared vehicle alone, not plain water; no template, polymerase, or supplemental NaCl.

The shared vehicle is 10 mM Tris-HCl at pH 7.5-8.0, 5 mM NaCl, 0.01% Tween-20, and 0.004% poloxamer, without EDTA. In every planned condition, the sum of T + S + W contributes three of ten equal-volume parts, keeping the vehicle contribution constant only if that buffer match is achieved.

Treat the remaining liquids as a limited inventory; account for prior extractions and current reservoir sizes, rather than assuming that the original injected volume remains. Verify that suitable existing droplets plus the remaining extractable volume can support the planned mixes and two replicates per condition before committing to the run (check below).

Use the reservoirs where they are if they already have safe extraction clearance. If a source still needs clearance from the border, plan only the necessary inward move around existing material; do not repeat the original injection or repositioning sequence blindly. Keep template-containing droplets at vital space 2 or greater when routing them. Continue autonomously through ordinary extraction, routing, and verification failures, using the lab guides and supported recovery tools. Do not stop to ask the operator about a recoverable difficulty. If essential reagent identities remain unresolved or no safe action is possible, preserve the physical state and report the concrete blocker; never guess a composition or clear the cartridge to proceed.

## Reuse and occupied regions

Reuse existing reagent droplets and incomplete C/S/W mixtures when their documented composition, volume, and physical presence match the required condition. Count their contribution before extracting the missing amounts. Reuse a completed reaction only when its recorded condition, volume, template-addition time, and thermal history are suitable; document its existing reaction age and distinguish it from freshly assembled replicates. Do not relabel an old reaction as a new one or restart its elapsed incubation clock to claim a fresh six-hour measurement series.

Preserve all unrelated droplets, reservoirs, unknown droplets, and quarantined regions as obstacles, including the possibility that a failed verification left liquid along its last route. Plan against current positions, whole droplet footprints, vital space, input holes, borders, and unusable electrodes. Route around occupied regions with short horizontal/vertical paths. Do not merge with unrelated material or delete a droplet to make a route look free. Use compact reagent portions and transport each required amount together when practical, rather than creating many small droplets unnecessarily.

Choose free assembly, parking, waste, and final imaging positions around the existing droplets. Adapt the compact final layout when its original region is occupied and record the changed positions. Verify and recover movement according to the current lab guides: use short checkpoints for droplets with one-electrode width or height; avoid unnecessary dense checkpoints for larger compact droplets. If a product fails verification, use the supported checkpoint-recovery workflow and replan from confirmed positions, leaving successful droplets where they were verified. Quarantine uncertain material without treating its region as empty.

Temperature and voltage settings apply to the whole plate. Check whether unrelated existing droplets have an ongoing incompatible experiment before starting this thermal protocol; do not silently cancel someone else's routine or assume that geometric separation isolates thermal exposure.

## Four conditions

Assemble each condition from equal-volume parts of C:T:S:W. Each row totals ten parts. Keep C at seven parts in every condition so the common IVT components have the same final concentration. One or two parts of T produce 40 or 80 nM template, respectively. One part of S adds 16 mM NaCl relative to the no-supplement condition; the shared vehicle contributes about 1.5 mM basal NaCl in all conditions, in addition to whatever salts the transcription buffer contains. The following table represent the ammount of parts (a.k.a single electrode droplets) that the conditions need to contain of each reagent.

| Condition | C | T | S | W | Final template | Supplemental NaCl |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1: baseline | 7 | 1 | 0 | 2 | 40 nM | 0 mM |
| 2: salt | 7 | 1 | 1 | 1 | 40 nM | +16 mM |
| 3: template | 7 | 2 | 0 | 1 | 80 nM | 0 mM |
| 4: both | 7 | 2 | 1 | 0 | 80 nM | +16 mM |

Plan enough material in each mixed condition to extract two final 2 x 2 droplets, for exactly eight final droplets and two replicates per condition. Mix each condition from the four sources, first mix C, S, W for all the conditions, while parking T nearby without mixing it. Route more than one droplet of each reagent nearby, so in case they do not some do not manage to arrive, you can still use another one. Mix everything except T. Then add T in all conditions, once that everything else is already mixed, more or less at similar time in every condition. Record the actual source volumes or droplet sizes in a note for the final report (use the MCP tool to record volumes). Discrete electrode volumes may prevent exact ratios; in that case, calculate the actual final concentrations, and pass them to the report-generation agent. Distinguish intended ratios from ratios actually achieved. Visually confirm every extraction of a droplet 3 x 3 electrodes or smaller; Route malformed, failed or surplus droplets to a waste area away from the final layout. If repeated attempts do not yield validated droplets, record the shortfall and continue only with an explicitly labelled partial run or stop.

Arrange the validated final incubation droplets in a compact, symmetric, well-separated layout centered within the usable chip area.

## Incubation and melting curve

Incubate the validated droplets at 35 C for 6 h. Acquire and save FAM fluorescence and brightfield images of every droplet at the start and every 5 min through 6 h (73 time points, including both endpoints). Then run the 30-55 C melting curve in 0.5 C increments (51 setpoints), holding each settled setpoint for 2 min and acquiring FAM and brightfield images of every droplet at every step. Use batch capture or background temperature tools when available, check their status through completion, and keep the droplet layout stable. If all images cannot be acquired within a thermal hold, agree on and record any changed hold duration. Record any missing or failed captures rather than treating them as completed measurements.

## Results

Save raw images, temperature and timing history, droplet and mixing metadata, tool/event trace, and any operator interventions in the run results folder. Generate a separate PDF report containing run metadata, incubation results, melting-curve results and qualitative analysis of fluorescence behavior, droplet morphology, differences among the four template/NaCl conditions, and notable anomalies or failed measurements. Save separate SVG files with a fluorescence-versus-time graph for each droplet, melting curves for each droplet, and melting-peak graphs or equivalent derivative plots for each droplet. Keep the PDF and SVG files with the raw images and metadata. Verify that the saved artifacts exist and distinguish completed measurements from exceptions in the final report.
