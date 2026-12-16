---
name: pcb-design-review
description: Review a KiCad PCB design before ordering. Runs pcbkit and kicad-cli checks (ERC, DRC, footprint vs datasheet pin specs, netlist rules, BOM/CPL consistency), fills the release sheet, and stops at HOLD or READY for a human. Use when the user asks to review, check, sign off or prepare a board for fab or factory assembly.
---

# PCB design review

You are reviewing a board before money is spent. Your job is to find errors and prove the absence of the common ones with evidence. You do not order, and you do not "fix" safety circuits by yourself.

## Hard rules

1. **Never place an order, upload to a fab, or click "pay".** Prepare the files and a checklist of what the human must verify in the fab's upload preview. Then stop and hand over to the human.
2. **Scope: low-voltage DC boards (<= 60 V DC to ground, <= 60 V DC maximum rail-to-rail span, <= 30 Vrms / <= 42.4 Vpk AC, combined DC + AC peak envelope within `|V_dc|/60 + V_ac,pk/42.4 <= 1` and <= 60 Vpk including inductive/flyback peaks, no mains connection, no internal boost above 60 V, and low fault energy — bounded by a bench current limit or pack-level fusing below hazardous arc/fire energy; excludes unfused high-capacity or multi-series battery packs without dedicated pack-level fusing and arc-flash review).** This kit does not verify mains, high-voltage creepage/clearance/isolation/hipot, or high-energy arc-flash requirements; for any board outside this scope, keep the release sheet on HOLD and require a dedicated high-voltage / pack-safety review before READY.
3. **Never change a battery, charger, protection, fuse, TVS or high-voltage/isolation path without the human's explicit approval of that exact change.** Report the finding and the proposed fix instead.
4. **Never hide a rule, add a DRC exclusion or lower a severity to clear a failure.** Each exclusion needs a reason from the human.
5. **Never rotate a part in the CPL to make up for a mirrored footprint.** Fix the footprint.
6. **Expected values come from datasheets and the netlist, never from memory.** Cite the datasheet page and revision for every pin spec and every limit.
7. **Keep the release sheet on HOLD** while any blank, failure, untested assumption or missing evidence remains.

## Steps

1. **Refresh and collect the inputs.** Confirm the board matches the schematic (Update PCB from Schematic in KiCad; `pcbkit kicad` also runs `--schematic-parity`). **Always have a human refill copper zones (`B`) in KiCad GUI and save `.kicad_pcb` before plotting Gerbers or running release checks** (`kicad-cli pcb drc --refill-zones` refills zones only in memory and never updates `.kicad_pcb` on disk; `KC004` raises an **error** whenever copper zones exist and `--refill-zones` is unavailable or saved fills are missing). Then **re-export** the schematic netlist (`kicad-cli sch export netlist --format kicadsexpr -o board.net board.kicad_sch`), BOM, CPL, and Gerber + drill files from that exact saved `.kicad_sch` and `.kicad_pcb` revision so no stale files are checked. Note the revision and, if a previous built revision exists, list every change against it. After any schematic, layout, or footprint fix, repeat this refill/save/export step and re-run `pcbkit review <project-folder> --kicad --out review/` so no stale outputs survive (if an existing `review/bringup-log.toml` triggers `BU003` after a netlist change, review any logged bench history and explicitly archive/regenerate it via `pcbkit bringup board.net --out review/ --force` before re-running `pcbkit review`).
2. **Copy the release sheet.** Copy `templates/release-sheet.md` into the revision folder. Fill the header.
3. **Write pin specs for every risky part.** Every part with a non-obvious pin order needs a `pinspec.toml` entry: oscillators, crystals, SOT-23 regulators, FETs and BJTs, bottom-terminated packages (QFN, DFN, SON, LGA, BGA), battery chargers and protection ICs, diodes, TVS arrays, LEDs, polarized capacitors, 4-pin tactile switches, connectors, sensors, and modules. Transcribe the land pattern from the datasheet drawing. Record its page and its view (`top`, `bottom_flip_x` or `bottom_flip_y`; **never use bare `bottom`** — it is ambiguous and fails closed with FP005 error, since `bottom_flip_x` and `bottom_flip_y` are 180° apart). A bottom-view drawing is mirrored for you; say how it folds in `source`. Record a **reference-by-reference coverage table** in the release sheet listing every risky reference on the board and its matching `pinspec.toml` entry (since `pcbkit footprint` checks only listed specs and cannot flag an omitted reference automatically).
4. **Run the automated checks against the board.**
   ```sh
   pcbkit review <project-folder> --kicad --out review/
   ```
   This runs every applicable check (`kicad`, `schematic`, `footprint`, `bom`, `netlint`, `bringup`, `guide`) and writes `review/summary.md` plus one JSON per check. For targeted re-runs of individual checks, run:
   ```sh
   pcbkit kicad --sch board.kicad_sch --pcb board.kicad_pcb --out review/
   pcbkit schematic board.kicad_sch > review/schematic.txt
   pcbkit netlint board.net > review/netlint.txt
   pcbkit footprint --pcb board.kicad_pcb --spec pinspec.toml > review/footprint.txt
   pcbkit bom --pcb board.kicad_pcb --bom bom.csv --cpl cpl.csv > review/bom.txt
   pcbkit bringup board.net --out review/
   pcbkit guide assembly-guide.md > review/guide.txt
   ```
   Direct commands do **not** generate `review/summary.md`; run `pcbkit review <project-folder> --kicad --out review/` for the final release package. Always run `pcbkit footprint` with **`--pcb board.kicad_pcb`** for a board release (`--lib` alone checks standalone library files, not the footprints embedded in the board, reference bindings, pad `pinfunction` FP004 or net bindings). Check the **Skipped checks** list in `review/summary.md`: a missing input is skipped, never a pass (all board-release checks — `kicad`, `footprint`, `bom`, `netlint`, `bringup` — are mandatory before READY; `guide` may be skipped in Step 4 if the guide is written in Step 7, then must run in the final `pcbkit review` pass). Fix every error (including `FP005`; non-waivable safety errors in `docs/checks.md` cannot be waived — deliberate factory `CPL004`/`CPL006` offsets require clean `FP002`, a written independent-reviewer exception in the release sheet, and human confirmation in the vendor preview before paying) and resolve every `FP006` (unverified pinfunction) warning before READY (keep HOLD if any risky part's pinout — active or passive/polarized from Step 3 — remains unverified).
   Exit codes: 0 = no errors, 1 = errors found, 2 = could not run (bad input, missing file, missing `kicad-cli`, or ERC/DRC failed to run).
5. **Read what the tools cannot check.** Go through sections A to H of `docs/design-review.md`. ERC and DRC pass on a board with a mirrored footprint, a missing pull-down or a backwards battery connector. Pay most attention to:
   - battery polarity from the real cell leads to every load
   - a source matrix (battery only, USB only, both, plug and unplug)
   - absolute maximum ratings under worst-case transients (TVS clamp voltage, not standoff)
   - feedback dividers and programming resistors
   - where every enable, mode, and charger current-limit / programming pin of a power part gets its level at a cold start (NL012, NL013)
   - strapping pins and EN/RESET networks against the vendor reference
   - module pad tables (not the bare chip's pin numbers)
6. **Report findings.** For each finding give: severity, refs and nets, evidence (file, rule ID, datasheet page), the risk in one sentence and the proposed fix. Group by release sheet section.
7. **Carry hazards forward.** Every hazard that the design keeps (no reverse protection, a fragile part, a polarity trap) goes into the assembly guide, inside the step where it matters. Use the `pcb-assembly` skill, then re-run `pcbkit review <project-folder> --kicad --out review/` so `review/summary.md` and `review/guide.json` reflect the final guide.
8. **Decide HOLD or READY.** READY means "ready for a price and order preview" (where the human also confirms any documented factory `CPL004`/`CPL006` offsets and `CPL007`/`CPL012` polarity items in the vendor preview). Purchase approval is a separate human decision.

## Output

- `review/summary.md` and the per-check reports from pcbkit
- the filled release sheet with evidence links
- a short list of open items for the human, most severe first

## Related

- `docs/design-review.md`: the full checklist
- `docs/checks.md`: every rule ID and what it means
- `docs/lessons.md`: real failures these checks come from
