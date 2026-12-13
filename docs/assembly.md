# Assembly: factory files and hand builds

**This page covers the step between a released design and a powered board.** For the bench sequence, see [bringup-standard.md](bringup-standard.md): Phases 0 to 4 for assembly, Phases 5 to 9 for the cold checks, first power and battery.

## Factory assembly (BOM and CPL)

Assembly houses build exactly what the BOM and placement (CPL, pick-and-place, centroid) files say. Most assembly errors are mismatches between those files and the board.

1. **Export both files, and the Gerbers and drill files, from the exact board revision you order.** Regenerate all of them after the last board edit. Check that every copper layer, the board outline and the drill file are in the ZIP. KiCad: `kicad-cli pcb export pos --format csv --units mm --side both`. JLCPCB-style BOMs come from the [kicad-jlcpcb-tools](https://github.com/Bouni/kicad-jlcpcb-tools) plugin or KiBot.
2. **Run the consistency check.**
   ```bash
   pcbkit bom --pcb board.kicad_pcb --bom bom.csv --cpl cpl.csv
   ```
   | Rule | Catches |
   |---|---|
   | BOM001, CPL001, BOM012 | the same designator twice (BOM, CPL or board) |
   | BOM011, CPL008 | an unannotated designator such as `U?` or `REF**` |
   | BOM002, CPL002 | fitted parts missing from the BOM or CPL, or extra parts |
   | BOM003, CPL003 | a DNP part that would be assembled |
   | BOM004 | a fitted part with no supplier code or MPN |
   | BOM005, BOM006 | value or chip size different from the board |
   | BOM007 | one supplier code or MPN used for different values or sizes (copy-paste error) |
   | BOM008 | quantity not equal to the number of designators |
   | BOM009 | supplier code different from the board's own field |
   | CPL004 | placement point far from the board position |
   | CPL005 | wrong side |
   | CPL006 | rotation not a multiple of 90° away from the board's rotation, or a 90° quarter turn on a symmetric two-pad passive (R, C, L, FB, F) or two-pad diode |
   | CPL007 | list of polarized/asymmetric parts to check in the vendor preview |
   | BOM010, CPL009, CPL010 | a quantity, column or layer that cannot be read: the check was skipped for it |
   | CPL011, CPL012 | a large global offset, and bottom-side rotations to check in the preview |
3. **Open the vendor's placement preview.** Check pin 1, cathode or the polarity mark of every part on the CPL007 list — plus any polarized capacitor (tantalum or electrolytic) drawn with a generic `C` prefix, generic package and numeric pads `1`/`2` that `CPL007` cannot automatically distinguish from MLCCs — against its marking drawing. Text output truncates CPL007 after 30 references, so run `pcbkit bom --json` and inspect the full `data.parts` / `sections.rotation_review` list whenever more than 30 parts are flagged. Library zero angles differ between KiCad and the assembler's library, so a correct CPL can still show a part rotated.
4. **Rotation corrections.** Keep corrections in one place (a rotation table in your export tool) and note them in the release sheet. Do not edit the CPL by hand after export.
5. **Centroid corrections.** Connectors and modules often need a placement point that differs from the footprint origin. `pcbkit bom` accepts the pad-bounding-box centre with a warning to confirm, and reports a placement off both the origin and the pad centre on these parts as an error.
6. **Check DNP handling.** DNP parts must be in neither the BOM nor the CPL. Check that their pads have no paste on the stencil if they must stay bare.
7. **Re-run the check after any change** to the board, the BOM, the CPL (including export settings or rotation tables) or the supplier codes.

## Hand assembly

1. **Stencil.** Order the stencil for the side you paste. Check thickness (0.10 to 0.12 mm for 0.4 to 0.5 mm pitch) and exposed-pad window-pane apertures. `pcbkit footprint` FP014 warns on exposed pads with more than 80% or less than 20% paste coverage (and reports custom, rotated or overlapping-round geometry as an unverified warning to check in the fab preview and disposition on the release sheet).
2. **Kitting.** One bag per BOM line, labeled with designators. Quarantine DNP and erratum parts.
3. **Placement order.** No-lead ICs first, then passives, then tall connectors and modules. Polarity sweep and photo before reflow.
4. **Interactive BOM.** [InteractiveHtmlBom](https://github.com/openscopeproject/InteractiveHtmlBom) shows where each part goes. It is the best bench aid for hand placement.
5. **Reflow and inspect.** Follow the profile and inspection rules in the bring-up standard.

## Writing an assembly guide

An agent or a person that writes a step-by-step guide must:

1. **Put each safety check inside the step, before the action.** "Prepare a fire-safe non-flammable surface and clear exit, verify cell OCV is inside its datasheet safe window, prove VBAT with a current-limited bench PSU while USB/all charger inputs and any real cell are disconnected (a bench PSU cannot sink charge current), then turn off and physically disconnect the PSU, meter the battery plug polarity, and connect the battery through an inline fuse" in one step (and for rechargeable cells with a charger, set up continuous VBAT, charge current and cell temperature monitoring before connecting the charge source through first-charge termination).
2. **Carry every hazard from the design review** into the step where it applies.
3. **Keep the order:** ESD and bare-board check, paste, place, polarity sweep, reflow, inspect (clean and fully dry flux before cold checks if residue could disturb high-impedance dividers), rails to GND, rail to rail, feedback cold check from both ends, straps and buses, mechanical touch-up, re-check, current-limited first power (Phase 6 order, keeping USB hosts unplugged until Phase 7 after VBUS back-feed is proven safe), subsystems one at a time, battery, power down (remove every source, unplug the cell only if cool, healthy and safely reachable, and confirm every rail is under 0.1 V DC of either sign), clean flux, let dry completely, mask connectors/switches/test pads/acoustic ports, conformal coat, let coating cure completely, post-coat check (under current-limited bench power with authorization if energized), log.
4. **Give every powered step a stop rule.** Cut bench power (and disconnect any USB host) at once on constant current (CC) limit, foldback, a rail out of range or past its absolute max/min, an unexpected current jump, repeated brownout, heating, smoke, smell, or a cell above its charge voltage or outside its datasheet charge-temperature limits. **Never reach for or unplug a hot, swelling, hissing, venting or burning lithium cell** — unplug a cell only if it is cool and healthy and the connector can be reached safely without touching a hot, swelling, hissing, venting or burning cell; otherwise cut external power remotely, clear the area and rely on the fire-safe non-flammable work surface and clear exit prepared before connection.
5. **Say what to do when a check fails.** Stop, cut power, and remove every external source. If a cell is hot, swelling, hissing, venting or burning, do not touch or approach it — cut external power remotely, clear the area and stop; otherwise (only if cool, healthy and safely reachable) unplug the cell first, confirm every rail reads under 0.1 V DC of either sign (`|V| < 0.1 V`, discharging retained capacitor charge through a power-rated bleed resistor if needed) before unpowered localization (4-wire milliohm probing first) or rework, then re-run every critical Gate 5A and 5B check, every critical Gate 5C check, and Gate 5D on every circuit you touched before re-applying power.
6. **Stay in scope.** Low-voltage DC boards at 60 V DC or less (every rail to return and rail-to-rail span, e.g. ±30 V for symmetric bipolar rails), 30 Vrms AC and 42.4 V peak (`42.4 Vpk`) or less, with no mains connection, no internal boost above 60 V, and low fault energy (not high-current multi-series packs without pack-level fusing and arc-flash review). An agent never applies power or connects a cell: it gives the human the next step and waits for the reading.
7. **Lint it.**
   ```bash
   pcbkit guide assembly-guide.md
   ```
   See [checks.md](checks.md#guide) for the rules. The linter checks order and presence. It does not check that values are right.

A starting point is in [templates/assembly-guide.md](../templates/assembly-guide.md).
