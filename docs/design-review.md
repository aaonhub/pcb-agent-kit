# Design review and release checklist

**Use this before you order boards.** Copy [templates/release-sheet.md](../templates/release-sheet.md) into the revision folder. It starts on HOLD. Work through sections A to H. Each line needs evidence: a report file, a screenshot or a measured value.

Automated checks cover part of each section. They do not replace the human read. ERC and DRC pass on a board with a mirrored footprint, a missing pull-down or a backwards battery connector.

| Section | What it proves | pcbkit help |
|---|---|---|
| A | The build you intend is the build you drew, and a human can read Page 1 | `schematic` (top-level logical order, power flow, inter-sheet wiring SCH001-SCH008) |
| B | Power paths are safe in every source combination | `netlint` (decoupling, dividers, programming pins, battery connectors, cold-start enables NL012/NL013, reversed parts NL014) |
| C | MCU or module pins, straps and firmware agree | `netlint` (EN/RESET pulls NL009, ESP32/S3 straps NL015, I2C pull-ups NL008) |
| D | Every pad is where the datasheet says | `footprint` (pin specs, lint) |
| E | Copper, return paths and RF keep-out are right | `kicad` (DRC) |
| F | It fits | - |
| G | KiCad reports are clean and fresh | `kicad` (ERC, DRC, parity) |
| H | The order matches the files | `bom` (BOM, CPL, board) |

## Release rules

- **Confirm low-voltage safety scope first (non-waivable HOLD):** this kit covers low-voltage, low-fault-energy DC boards only (`<= 60 V DC` rail-to-return AND rail-to-rail span, `<= 30 Vrms / 42.4 Vpk AC`, no mains, no internal boost above 60 V, low fault energy / current-limited sources). Any board outside this scope stays on HOLD and must use a dedicated high-voltage / high-energy safety standard.
- **Keep HOLD** for any blank, failure, unresolved safety issue, untested assumption or missing evidence. Explain every N/A.
- **Log each warning and DRC exclusion on its own,** with the reason and the reviewer.
- **Waivers follow one policy,** stated in the release sheet: a named approver other than the operator, a reason and the risk accepted. Critical safety checks cannot be waived.
- **Reopen the affected sections after any change.** Regenerate outputs and repeat G and H after any board, library, BOM, CPL, rotation-table, export-setting or vendor change.
- **READY means sections A to G and the automated BOM/CPL checks pass, so files are ready to upload for a vendor price and placement preview.** Final order approval stays on HOLD until a human uploads the files, inspects the saved vendor placement preview (section H), and explicitly approves purchase.
- **An agent never places an order.** It prepares the files and stops at the preview handover.

## A. Requirements and changes

- [ ] Name the board, enclosure, battery, display and firmware versions. Put the physical faces on one dimensioned drawing.
- [ ] Compare with the last built revision. List every changed net, connector, polarity, value, footprint and removed feature.
- [ ] Compare the schematic export with that change list. Explain every extra difference, duplicate reference, hidden power pin and unused pin.
- [ ] For hierarchical schematics, verify Page 1 reads as a logical left-to-right block diagram (power input -> charger -> regulators across the top, wired inter-sheet pins without floating stubs, sequential page order, and a supply rail min/typ/max table; `pcbkit schematic board.kicad_sch`).
- [ ] Carry forward every open item from earlier reviews and errata. Unresolved design or safety defects keep the release on HOLD until fixed with evidence; only deferred bench or assembly verification items move into the assembly guide step where they apply.
- [ ] Confirm exact part numbers and package suffixes for parts you already own.

## B. Power

- [ ] Trace battery polarity from the real cell leads through protection, charger, converters and returns. Check the mating view of the connector with a meter. `netlint` NL010 lists battery connectors recognised by net and reference name; verify any nonstandard connector or net name by hand.
- [ ] Write a source matrix: no power, battery only, USB only, each other source, every combination, plug and unplug. Give expected voltages, reverse paths and faults for each.
- [ ] Compare worst-case transients at each pin with its absolute maximum. Use the clamp voltage at real current, not the standoff voltage. A 6.5 V standoff TVS does not protect a 6 V-max pin.
- [ ] Recalculate charger settings from the datasheet: regulation (float) voltage against the cell chemistry and maximum charge voltage (for example 3.65 V LiFePO4 vs 4.2 V Li-ion), cell protection (OVP, UVP, OCP and short-circuit), charge current, input limit, timer, temperature sense and enable pins. A grounded TMR pin disables the safety timer on many chargers (NL007).
- [ ] Write a power budget per rail and mode. Include radio bursts, display, motors, inrush and battery sag. Calculate worst-case power dissipation (`P_diss`) and junction temperature (`T_J`) across the full source matrix and maximum enclosure ambient for every linear regulator, linear charger, pass switch and current shunt.
- [ ] Check inductor saturation and RMS current at minimum input. Check effective capacitance under DC bias.
- [ ] Trace the level of every enable, mode and charger programming/input-limit pin (`EN`, `MODE`, `ILIM`, `ISET`, `PROG`) on each regulator, charger and load switch. It must come from a rail that exists before that part starts (or the charger's own internal `REGN`/`VREF` bias where permitted by the datasheet). A mode pin tied to a downstream rail may start low or floating at cold start and lock the board in a low-current mode (NL012). `netlint` NL013 reports rail-to-enable dependencies visible from the netlist (verify firmware timing, state machines and untraced paths by hand).
- [ ] Check every feedback divider: value, tolerance and what happens if either resistor opens or shorts (NL006). On a conventional ground-referenced regulator, an open top resistor or shorted bottom resistor drives the output to its maximum. On a floating-reference regulator (`LM317`, `LM337`, `AMS1117-ADJ`), an open `ADJ`-to-`GND` resistor or shorted `OUT`-to-`ADJ` resistor does that instead. Size the downstream parts or add over-voltage protection if that would destroy them. The bring-up plan checks the divider cold before first power.

## C. MCU, module and firmware

- [ ] Use the module's own pad table, not the bare chip's pin numbers.
- [ ] Check the supply range at the module pins and the local bulk and ceramic capacitors.
- [ ] Check EN or RESET networks against the vendor's reference values (NL009).
- [ ] Tabulate every strapping pin at reset, for every button, jig and peripheral state.
- [ ] Compare every pin with the firmware pin map in the exact build you will flash.
- [ ] Check I2C pull-ups (NL008), bus capacitance and RC rise time (`t_r ≈ 0.8473 × R_p × C_bus` against 1000 ns Standard-mode / 300 ns Fast-mode — e.g. `4.7 kΩ × 100 pF ≈ 398 ns` exceeds Fast-mode), addresses, logic-level compatibility and back-powering when one rail is off.
- [ ] Walk through the recovery plan: boot button, UART fallback, failed-update rollback.

## D. Pins and footprints

**A correctly connected schematic can still put a signal on the wrong physical pad.**

- [ ] Get the exact manufacturer drawing, recommended land pattern and marking guide for each unique package. Record the page, revision, units and view.
- [ ] Draw each part as seen from the component side. Mark pin 1, the next two pins and one asymmetric feature. Convert a bottom view once, write down that you did, and have someone else check it.
- [ ] Put that drawing into `pinspec.toml` and run `pcbkit footprint`. It names mirrored and rotated land patterns.
- [ ] Trace every pin, NC, exposed pad and mounting tab through symbol, footprint and net.
- [ ] Check every instance after rotation and side changes: diodes, FETs, LEDs, polarized capacitors, connectors, microphones, switches.
- [ ] Print the land pattern 1:1 and lay the real parts on it.
- [ ] Never rotate a part to make up for a mirrored footprint. Fix the footprint.

## E. Copper and RF

- [ ] Choose the fab stack-up before you calculate impedance.
- [ ] Follow the module vendor's antenna keep-out on every layer. Prefer an overhanging antenna.
- [ ] Route power by hand first. Keep switching loops small. Keep FB, EN, ADC, antenna and clock nets away from switch nodes.
- [ ] Check width, vias and voltage drop on each power path, including the return.
- [ ] Route USB as a matched differential pair over solid ground (about 90 Ω).
- [ ] Check thermal vias, mask webs and exposed-pad paste windows against the fab's process.

## F. Mechanical fit

- [ ] Overlay the board and enclosure datums. Check outline, holes and corner radii.
- [ ] Check component heights against every lid, display and cell. Allow for cell swelling.
- [ ] Fit real connectors, flex cables, buttons and the antenna clearance on a printed mock-up.

## G. KiCad checks

Run from a fresh copy of the candidate, into an empty report folder:

```bash
pcbkit kicad --sch board.kicad_sch --pcb board.kicad_pcb --out review/
# roughly runs:
kicad-cli sch erc --format json --severity-all --units mm -o review/erc.json board.kicad_sch
kicad-cli pcb drc --format json --severity-all --units mm --all-track-errors --schematic-parity -o review/drc.json board.kicad_pcb
```

`pcbkit kicad` does more than these two commands. It deletes old reports first, runs DRC with `--refill-zones` when your `kicad-cli` supports it, and checks that the schematic matches the board's project. **Important:** `kicad-cli pcb drc --refill-zones` refills zones only in memory and does NOT save `.kicad_pcb`, and `KC004` cannot detect stale non-empty saved fills. Always refill all copper zones (`B`) and save `.kicad_pcb` in KiCad before running DRC and before exporting Gerbers.

- [ ] Set design rules from the fab's published capabilities. Record vendor limit, your rule and the measured minimum.
- [ ] Review ignored rules and severity overrides. `pcbkit kicad` lists every non-parity exclusion as a warning requiring an individual written reason; excluded schematic-parity (`PARITY:*`) violations stay blocking errors.
- [ ] Require zero errors, zero unrouted pads and zero schematic-parity items. Never hide a rule to clear a failure.
- [ ] Refill all copper zones (`B`) and save `.kicad_pcb` in KiCad first, then export Gerbers and drills into an empty folder. Open the exact ZIP in GerbView. Check outline, drills, mask openings, paste and silk.

## H. Order review

- [ ] Compare the vendor's preview with GerbView: layer count and order, thickness, finish, copper weight, colors, via treatment.
- [ ] **Hand assembly:** check the stencil (top or bottom, thickness, aperture edits, fiducials).
- [ ] **Factory assembly:** run `pcbkit bom --pcb board.kicad_pcb --bom bom.csv --cpl cpl.csv`. Fix every error and review every warning (missing columns, unreadable fields, or ambiguous transforms emit warnings such as BOM010, BOM014, CPL009, CPL010, CPL011, CPL016 and skip those specific checks — confirm none fired). When all required columns are present and parsed, it checks:
  - the BOM, CPL and board have the same fitted parts, with no duplicates and no DNP parts,
  - values, ratings (when stated on both sides — dielectric type, ferrite current ratings, and ratings omitted from schematic values are not verified numerically and must be checked against the BOM/datasheets), packages and supplier codes agree with the board,
  - placement positions (fitted per side: a uniform global shift can hide inside a fitted offset warning and must be confirmed in the vendor preview) and sides match the board,
  - each rotation is a multiple of 90° away from the board's rotation for that part, and not a 90° quarter-turn on a two-pad R, C, L, FB or fuse (CPL006).
- [ ] A human uploads the files and saves the vendor's preview screenshots; an agent cannot. Keep final order approval on HOLD until they arrive. In the placement preview, check pin 1 or the cathode of **every** polarized part against its marking drawing — CPL007's text output truncates after 30 references, so read the complete `data.parts` list from `pcbkit bom --json`. Library zero angles differ between tools.
- [ ] Check every substitution as a new part (go back to D), even when the value matches.
- [ ] Archive sources, reports, plots, file hashes and vendor screenshots together.

## Prior work and further reading

- KiCad [CLI reference](https://docs.kicad.org/9.0/en/cli/cli.html).
- [aklofas/kicad-happy](https://github.com/aklofas/kicad-happy) has deeper schematic and EMC analysis skills. It works well alongside this kit.
- [Westlake-Systems/hardware-checklists](https://github.com/Westlake-Systems/hardware-checklists) (CC-BY-4.0) has printable design-review and bring-up checklists.
