# Release sheet: BOARD-NAME rev X

**Status: HOLD**

Change to READY only when every applicable pre-preview row of Sections A–H is `PASS` (or `N/A` where allowed below, or covered by a valid waiver for a non-critical finding — never an unwaived `FAIL`), no blocker is open, and every unfixed finding left open either has a valid waiver (below) or is a vendor-preview closure item explicitly tracked in the post-upload preview rows of Section H (such as `CPL007`, `CPL012`, and applicable `CPL004`/`CPL011`/`CPL016` warnings). READY means "ready to upload for a vendor price and placement preview". Before a human signs **Purchase approval**, the independent human **Reviewer** must have signed `PASS`, every applicable vendor-preview row in Section H must be `PASS` (not merely attempted), any edit made during preview must re-run affected checks and re-clear all blockers, and SHA-256 / archive hashes must confirm that the exact uploaded manufacturing files (Gerbers, drills, BOM, CPL, PCB/netlist) are unchanged since `pcbkit` ran. An agent never uploads or places the order.

| Field | Value |
|---|---|
| Board and revision | |
| Previous built revision | |
| Designer / Operator | |
| Reviewer(s) | |
| Date | |
| Fab and assembly vendor | |
| Source commit or archive hash | |

## Open blockers

| # | Section | Finding | Owner | Evidence needed to close |
|---|---|---|---|---|
| 1 | | | | |

## Evidence

Each line: PASS, FAIL or N/A, plus a link to a report, a screenshot or a measured value. `N/A` is permitted **only** when the underlying hardware feature or workflow condition does not exist for this build (for example: no battery, no USB port, no RF antenna, no conformal coating, first revision with no previous built revision, factory-assembled board with no hand-assembly stencil, no part substitutions, or no matching CPL warnings emitted on the preview row) and must state that concrete technical reason; `N/A` on any safety-critical row must also record a second named approver (different from the Designer/Operator) and `risk_accepted` in the Evidence column. An applicable non-waivable safety check (scope, shorts, polarity, feedback dividers, PSU pre-power setup, VBUS direction, or cell checks) can never be marked `N/A` or waived.

### A. Requirements and changes
| Item | Result | Evidence |
|---|---|---|
| Versions of board, enclosure, battery, display, firmware named | | |
| Change list against the last built revision | | |
| Schematic export compared with the change list | | |
| Open items from earlier reviews closed or moved into the guide | | |
| Exact part numbers and package suffixes confirmed | | |

### B. Power
| Item | Result | Evidence |
|---|---|---|
| Scope verified (non-waivable): every rail and rail-to-rail span <= 60 V DC, <= 30 Vrms / <= 42.4 Vpk AC, no mains, no high-fault-current battery pack or high-energy capacitor bank (record max voltage, span and pack energy) | | `pcbkit bringup` BU006 + schematic |
| Battery polarity traced from the real cell leads | | |
| Source matrix (each source, each combination, plug and unplug) | | |
| Worst-case transients vs absolute maximum (clamp voltage at real current) | | |
| Charger settings recalculated from the datasheet | | |
| Power budget per rail and mode | | |
| Inductor saturation and capacitor DC bias | | |
| Feedback dividers checked, open-resistor case known, implied reference matches the datasheet | | `pcbkit netlint` NL006 |
| Every enable, mode and charger programming pin traced at cold start (startup supply independence proven, no circular enable, intended low modes recorded) | | `pcbkit netlint` NL012, NL013 |
| No diode or polarized capacitor reversed across a rail | | `pcbkit netlint` NL014 |

### C. MCU, module and firmware
| Item | Result | Evidence |
|---|---|---|
| Module pad table used | | |
| Module supply range and local bulk and ceramic capacitors | | |
| EN / RESET network matches the vendor reference | | `pcbkit netlint` |
| Strapping pins tabulated for every reset state | | |
| Firmware pin map compared with the schematic | | |
| I2C pull-ups, addresses, back-powering | | `pcbkit netlint` |
| Recovery plan (boot button, UART, rollback) | | |

### D. Pins and footprints
| Item | Result | Evidence |
|---|---|---|
| Datasheet drawing (page, revision, view) for each unique package | | |
| Pin specs written and checked by a second person | | `pinspec.toml` |
| Footprint check clean | | `pcbkit footprint` |
| Every instance checked after rotation and side changes | | |
| 1:1 print with real parts | | |

### E. Copper and RF
| Item | Result | Evidence |
|---|---|---|
| Stack-up chosen before impedance | | |
| Antenna keep-out on every layer | | |
| Power routing, loops, sensitive nets away from switch nodes | | |
| Width, vias, voltage drop including return | | |
| USB differential pair over solid ground | | |
| Thermal vias, mask webs, exposed-pad paste windows | | |

### F. Mechanical fit
| Item | Result | Evidence |
|---|---|---|
| Board and enclosure datums overlaid | | |
| Heights against lids, displays, cells (with swelling) | | |
| Connectors, flex cables, buttons fitted on a printed mock-up | | |

### G. KiCad checks
| Item | Result | Evidence |
|---|---|---|
| Design rules from the fab's published limits | | |
| Every exclusion and severity override listed with a reason | | `pcbkit kicad` |
| ERC 0 errors, DRC 0 errors, 0 unrouted, 0 parity items (or non-critical ERC/DRC error waived below; unrouted/parity errors cannot be waived) | | `pcbkit kicad` |
| Gerbers and drill files regenerated after the last board edit, every layer present | | |
| Gerbers opened in GerbView from the exact ZIP | | |

### H. Order review and vendor preview
| Item | Result | Evidence |
|---|---|---|
| Stencil checked (hand assembly; DNP pads masked/verified) | | |
| BOM / CPL check clean with `--pcb`, `--bom` and `--cpl` all supplied (0 errors or non-critical error waived below; DNP exclusions reconciled across BOM, CPL and stencil; local manufacturing file SHA-256 hashes recorded; preview warnings tracked below) | | `pcbkit bom` |
| Every substitution re-checked as a new part | | |
| Bring-up plan generated with 0 errors (or non-critical error waived below; BU001/BU002/BU006 cannot be waived) | | `pcbkit bringup` |
| Assembly / bring-up guide lint clean (0 errors and 0 unresolved warnings; non-critical warnings/errors waived below; GL001/GL003/GL005–GL009/GL011/GL015–GL019 cannot be waived; natural-language order screen only — human reviewer verifies technical accuracy against `docs/bringup-standard.md`) | | `pcbkit guide` |
| *(At vendor preview, before Purchase approval)* Vendor preview matches GerbView (layers, thickness, finish, colors) | | |
| *(At vendor preview, before Purchase approval)* Pin 1 / cathode of every CPL007 part checked in placement preview | | closes `CPL007` |
| *(At vendor preview, before Purchase approval)* Bottom-side rotation of every CPL012 part checked in placement preview | | closes `CPL012` |
| *(At vendor preview, before Purchase approval)* Any CPL004 (pad-centre), CPL011 (side offset) or CPL016 (symmetric/sparse placement) warnings confirmed in placement preview (or N/A if none emitted) | | closes `CPL004`/`CPL011`/`CPL016` |
| *(At vendor preview, before Purchase approval)* DNP exclusions confirmed unpopulated in placement preview and uploaded manufacturing file hashes verified unchanged against checked files | | |
| *(After preview PASS, before Purchase approval)* Final sources, reports, plots, hashes and vendor-preview screenshots archived | | |

## Waivers (findings left open)

Every unfixed non-critical pcbkit error or warning that is not closed by verification evidence above needs a waiver line here; a valid waiver below satisfies the "0 errors or waived" criterion on the corresponding non-critical Section G/H row. Review-action reminders such as `CPL007` (polarized parts), `CPL012` (bottom-side rotations) and applicable `CPL004`/`CPL011`/`CPL016` placement-preview warnings are closed by passing the matching Section H preview rows, not waived. This is the one waiver policy for the kit; `docs/bringup-standard.md` uses the same one.

- **A waiver needs a named approver other than the operator** (the person who ran the check), a reason and the risk accepted. A bare "accepted" is not a reason.
- **Non-waivable safety checks cannot be waived:** scope (>60 V DC or rail-to-rail span / >30 Vrms or >42.4 Vpk AC / mains / high-energy pack), shorts, polarity, feedback dividers, PSU pre-power setup, VBUS direction, cell checks, unrouted/parity errors, and `BU001`/`BU002`/`BU006`. Fix them or keep HOLD.
- **Missing evidence is not a waiver.** A check that was not run stays a blocker.

| Check id | Ref / net | Reason | Risk accepted | Operator | Approver |
|---|---|---|---|---|---|
| | | | | | |

## Hazards carried into the assembly guide

| Hazard | Guide step |
|---|---|
| | |

## Sign-off

| Role | Name | Date | Status |
|---|---|---|---|
| Reviewer (independent human, not designer/operator; required `PASS` before Purchase approval) | | | |
| Purchase approval (human only, after Reviewer `PASS`, all applicable Section H preview rows `PASS`, 0 blockers, and uploaded file hashes confirmed unchanged) | | | |
