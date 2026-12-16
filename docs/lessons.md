# Lessons from real boards

**Each rule in this kit exists because a real board went wrong.** They come from small-team builds of a battery-powered device with a Wi-Fi module and a USB-C charger. Project details are removed.

## 1. The oscillator drawn from the bottom view

**What happened.** A 4-pad 32.768 kHz oscillator footprint was transcribed from the datasheet's bottom-view drawing. The pads were mirrored top to bottom. ERC, DRC and schematic parity all passed: every pad had the right net name. Only the physical pad under each pin was wrong. The error lasted two board revisions.

**Why tools missed it.** Footprint checks compare the board with the library. The library itself was wrong.

**Rule.** Draw every unique package from the top (component-side) view. Keep the drawing as data and compare the real pads with it.

**Check.** `pcbkit footprint --pcb board.kicad_pcb --spec pinspec.toml` reports FP002 and says "matches the drawing mirrored top-bottom ... bottom-view transcription error".

## 2. The reversed battery lead

**What happened.** A pre-crimped JST lead had red and black swapped. The cell was plugged in without a polarity check and a part burned.

**Rule.** Meter the plug in mating orientation before you connect any battery, with the minus pins identified first, and verify the cell's open-circuit voltage (OCV) is within the safe datasheet window for its chemistry. Always use a same-step inline fuse or verified current-limited path sized for board fault current (a cell's internal PCM trips at several amps and does not replace an inline fuse), and put every check in the same step as "connect the battery", not in a notes section. Prove the battery path with a current-limited bench supply, with USB and every charger input unplugged, then disconnect and remove the bench supply completely before connecting the first real cell or reconnecting USB/charger power.

**Check.** `pcbkit guide` reports GL011 when a step connects a battery without a polarity check. `pcbkit netlint` NL010 lists battery connectors recognised by net and reference name (verify nonstandard names by hand) and warns about a battery net with none. The bring-up plan has a Phase 8 polarity check for each connector and each bare battery net.

## 3. The review finding that never reached the bench

**What happened.** A design review found real bench hazards, for example "verify the feedback divider fillets" and "this silkscreen '+' is a GPIO, not 5 V". The interactive build guide was written from the BOM and never included them.

**Rule.** Before you publish a guide, search all review notes, errata and open findings. Put each hazard in the step where it applies.

**Check.** The `pcb-assembly` skill makes this a required step. `pcbkit guide` cannot know your review notes, so this one is a human and agent discipline.

## 4. Mechanical touch-up before the short check

**What happened.** The step right after reflow and inspection told the builder to solder the USB-C shell stakes. The rail-to-ground short check came later. Touch-up with an iron on an unchecked board can hide or create a short, and the guide spent the most useful moment on the wrong job.

**Rule.** After reflow: inspect, then rails to GND, rail to rail and feedback cold checks. Mechanical work comes after, followed by a re-check.

**Check.** `pcbkit guide` GL006 (mechanical before short checks) and GL014 (rework without a re-check).

## 5. The charger output that "oscillates"

**What happened.** On first power with no cell fitted, the charger's VBAT pin read a value that wandered between 0 V and 4.2 V. It looked like a fault. It was the charger's battery-detection cycle, described in the datasheet.

**Rule.** Read the datasheet for no-battery behavior before you judge a reading. On many chargers a wandering VBAT with no cell is normal. Others hold VBAT steady or switch it off, depending on the part and its mode.

**Check.** On boards with a battery, the bring-up plan adds this note to the battery-rail readings in Phase 6.

## 6. Current limit is not over-voltage protection

**What happened (near miss).** A buck-boost converter's feedback divider had a doubtful joint. If the top resistor or its joint were open, the feedback pin would see only the bottom resistor to ground. The converter would read 0 V there and drive its output to the maximum. A floating FB pin (open pin joint) is just as unpredictable. The load would draw little current, so a current-limited supply would not trip. Downstream parts would see over-voltage.

**Rule.** Measure each divider cold before first power, from both ends, and compute what to expect from the rail's own load `R_L`. `R_out` is the rail's Gate 5A reading to GND (measured on the same DMM range and polarity, since semiconductor ESD/body junctions are non-linear across meter test voltages). `GATE10` transitions from infinite `R_L` to finite `R_L` when `R_out < 0.98 × (Rtop + Rbottom)` (2% below nominal; only solve `R_L = 1 / (1/R_out - 1/(Rtop + Rbottom))` below that threshold). On a lightly loaded CMOS rail where `R_out` sits within tolerance of `Rtop + Rbottom`, do not divide by zero or treat normal tolerance as a fault: take `R_L = ∞` (so healthy `FB -> GND ≈ Rbottom` and `FB -> output ≈ Rtop`). Any reading above `Rtop + Rbottom` beyond component and DMM tolerance (typically >5% above nominal) is a STOP: inspect the divider before powering instead of leaving it unresolved.

Failure signatures for a conventional ground-referenced divider:
- Healthy: `FB -> GND = Rbottom ∥ (Rtop + R_L)` and `FB -> output = Rtop ∥ (Rbottom + R_L)`.
- Open top (`Rtop`, over-voltage hazard): `FB -> output = Rbottom + R_L`; on lightly loaded rails (`R_L >> Rtop`), `FB -> GND` alone cannot reliably see it.
- Open bottom (`Rbottom`): `FB -> GND = Rtop + R_L` (falls inside `[Rbottom ∥ Rtop, Rbottom]` whenever `Rtop + R_L <= Rbottom`, so `FB -> GND` alone cannot prove bottom-leg continuity when `Rtop <= Rbottom`).
- Shorted top: `FB -> output ≈ 0 Ω` (output clamps to `Vref`). Shorted bottom (over-voltage hazard): `FB -> GND ≈ 0 Ω`.
- Lifted IC `FB` pin joint: `FB -> GND` and `FB -> output` measured on the resistors look normal while the IC pin itself floats (measure directly on the IC pin where reachable and check its ESD diode drop in diode mode).

Failure signatures for a floating-reference regulator (`LM317` / `AMS1117-ADJ` positive `+1.25 V` reference, `LM337` negative `-1.25 V` reference between `OUT` and `ADJ`):
- Healthy: `ADJ -> GND = R_ADJ-GND ∥ (R_OUT-ADJ + R_L)` and `ADJ -> OUT = R_OUT-ADJ ∥ (R_ADJ-GND + R_L)`.
- Open `R_ADJ-GND` (over-voltage hazard): `ADJ -> GND = R_OUT-ADJ + R_L` (drives `|Vout|` toward `|Vin|` minus dropout, subject to load/protection).
- Shorted `R_OUT-ADJ` (over-voltage hazard): `ADJ -> OUT ≈ 0 Ω` (forces `|V(OUT) - V(ADJ)| = 0 V`, driving `|Vout|` toward `|Vin|` minus dropout).
- Open `R_OUT-ADJ`: `ADJ -> OUT = R_ADJ-GND + R_L` (also removes the divider's minimum-load bias — 3.5–10 mA on LM317/AMS1117-ADJ — so an unloaded rail can rise out of regulation; internal bipolar `OUT`-to-`ADJ` junctions can shunt ohmmeter current in one polarity, so measure in both polarities).
- Shorted `R_ADJ-GND`: `ADJ -> GND ≈ 0 Ω` (output clamps near `Vref`: `+1.25 V` for LM317/AMS1117-ADJ, `-1.25 V` for LM337).

**Cold-check blind spot:** because `R_L` is reconstructed from Gate 5A `R_out` measured on the same board under test, if `Rtop` is open (`R_out = R_L_true < Rtop + Rbottom`), reconstructing `R_L` inflates the estimated `R_L` so the open-top `FB -> output` reading lands between `1 + Rbottom/Rtop` and `1 + 2·Rbottom/Rtop` of the reconstructed `FB -> output` prediction regardless of `R_L`! Thus, for a ±10% band, **any divider with `Rtop >= 10 × Rbottom`** (or `R_ADJ-GND >= 10 × R_OUT-ADJ` on a floating-reference regulator) — and unconditionally whenever `Rtop >= 20 × Rbottom` — can let an open high-value resistor pass both Gate 5C readings within ±10% (for example `Rtop = 210 kΩ`, `Rbottom = 10 kΩ`, `R_L_true = 150 kΩ` passes both Gate 5C checks at +1.5% for `FB -> GND` and +9.4% for `FB -> output` with `Rtop` completely open). Visual fillet inspection and end-cap continuity cannot prove continuity through an internally cracked or open resistor body. Whenever `Rtop >= 10 × Rbottom` (or `Rtop >= 10 × (Rbottom + R_L)`, or `R_ADJ-GND >= 10 × R_OUT-ADJ` on a floating-reference regulator), verify the resistor itself (pre-placement resistance check or comparison against a known-good board in both meter polarities), inspect fillets under magnification, check the FB/ADJ pin in diode mode where reachable, and decide the over-voltage exposure before first power (Phase 6).

**Check.** `pcbkit netlint` NL006 lists each divider. The bring-up plan Gate 5C lists both readings for each, with a `bench_expected` field for the value computed from R_L.

## 7. The isolated node behind a diode

**What happened.** The charger input sat behind an OR-ing diode from USB. A rail-to-GND check on USB and battery did not touch it. A short there would only show up at first power.

**Rule.** Probe every node between rails (behind a diode, ideal diode or load switch) to GND on its own.

**Check.** `pcbkit bringup` finds the nodes behind two-pin diodes, fuses, ferrites, inductors and links and adds them to Gate 5A. It does not see through load-switch ICs, discrete MOSFETs or three-pin dual diodes (`BAT54S`/`BAT54C`/`BAV99`): add those downstream nodes to the log as `[[extra]]` checks.

## 8. Schematics that only a script can read

**What happened.** Generated schematics put net labels on every pin and shelf-packed sub-sheet boxes into narrow columns with disconnected pin stubs. Tools accepted them, but a person could not follow the power path or review the hierarchy.

**Rule.** Follow human-readable schematic layout ("Actually Useful Schematics", Andrew Greenberg): make Page 1 a left-to-right block diagram with power flowing left to right across the top (power input -> charger -> regulators -> rails), wire hierarchical sheet pins point-to-point instead of leaving floating stubs, keep sub-sheet page numbers in logical reading order, and include a reading guide and min/typ/max supply rail table. An agent that writes schematics must make them readable by people, because people do the final review.

**Check.** `pcbkit schematic board.kicad_sch [--order ...]` checks Page 1 box overlap and borders (`SCH001`, `SCH002`), real inter-sheet wire connectivity (`SCH003`, `SCH004`), sequential sheet pagination and explicit order (`SCH005`), left-to-right power flow (`SCH006`), cramped single-column shelf-packing (`SCH007`), and top-level reader aids (`SCH008`). `pcbkit review` runs it automatically whenever a `.kicad_sch` is present.

## 9. Rework without a re-check, coating without cleaning

**Rule.** Remove every source and the cell before rework, cleaning or coating. After any rework, re-run every critical Gate 5A, 5B and 5C check on the board (enforced by `GATE05` at Phase 6 and later) plus the Gate 5D checks on the circuits you touched (procedural). Clean flux before conformal coating. Ionic residue under the film grows dendrites.

**Check.** `pcbkit guide` GL014 and GL012. `pcbkit gate` GATE05 blocks every phase when rework is un-rechecked and enforces critical Gate 5A–5C re-runs (`rechecked_ids` and `rechecked_readings`) at Phase 6 and later.

## 10. CPL offsets that are not errors

**What happened.** A first BOM/CPL checker flagged three connectors and a module whose placement points differed from the footprint origin by 0.2 to 3.6 mm. These were deliberate centroid corrections for the assembler.

**Rule.** Accept the pad-centre as a valid placement point (silent for small passives within 1 mm; warning to confirm in the preview for ICs and connectors). Report offsets outside both origin and pad-centre as errors on passives, ICs and connectors (and beyond 1 mm on any part). Fix overhanging-body pick centroids in the footprint/CPL so automated `CPL004` checks pass; if an assembler specifically requires an off-centre pick override that triggers `CPL004`, handle it only under a written, independent non-safety waiver in the release sheet after confirming the vendor placement preview.

**Check.** `pcbkit bom` CPL004.

## 11. The charger that waited for its own rail

**What happened.** A USB power-path charger has two mode pins that set its input current limit. Both low means a 100 mA USB limit; the design wanted the resistor-set limit, so one pin went high. That pin was tied to the 3.3 V rail. But the 3.3 V rail came from a buck-boost fed by the charger's own system output. At a cold start the 3.3 V rail was 0 V, so the charger started in 100 mA mode instead of the resistor-set limit. If 100 mA cannot carry the buck-boost start-up and the loads, the 3.3 V rail never rises, the pin never goes high and the board stays stuck. ERC and DRC passed it. The review note "mode pin high" was true, but only once the board was already running. A charged battery can hide the loop, because the cell holds the system output up. With USB only or a flat cell, the loop shows. It was caught on the bench.

**Rule.** Every enable and mode pin of a regulator, charger or load switch must take its level from a rail that exists before that part starts. Trace the power tree from the pin back to the source, through every regulator, not just to the net name.

**Check.** `pcbkit netlint` NL012 emits an **error** when a part's enable, mode, or charger programming pin is directly or resistor-fed from a rail downstream of that same part (printing the path), and emits a **warning** for cross-regulator/channel mutual cycles that involve a `MODE` pin (always verify paths through resistor arrays, 3-pin dual diodes, transistor level shifters, unrecognized load-switch ICs, or unmarked active-low pins by hand; see `docs/checks.md` Known limitations). NL013 reports the rail-to-enable dependencies visible from the netlist (firmware timing and state machines are not modelled). Bring-up Phase 6 measures every enable and mode pin once with no battery fitted.
