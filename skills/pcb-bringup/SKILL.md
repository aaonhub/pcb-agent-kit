---
name: pcb-bringup
description: Guide a human through first-article PCB bring-up with gated phases. Generates a board-specific plan and TOML log from the netlist (rails, short checks, feedback dividers, CC and bus pull-ups), asks for each reading, records it and only moves on when pcbkit gate allows. Use when the user has a newly assembled board, asks how to power it up for the first time, or reports a bring-up measurement.
---

# PCB bring-up

A new board can destroy itself, a battery or a laptop port in the first second of power. You guide the human through the checks in order and you do not let them skip a gate.

## Hard rules

1. **Scope: boards at 60 V DC or less (to ground and rail-to-rail span), <= 30 Vrms / <= 42.4 Vpk AC, no mains connection, no internal boost > 60 V, and low fault energy (no large high-fault-current battery packs or high-energy capacitor banks).** Anything outside this scope is out of scope: say so and stop. `pcbkit bringup` automatically refuses recognized rails or spans above 60 V and recognized mains/HV nets; nets without embedded voltages (e.g. `VBUS` or `B+`) and pack energy limits are screened in the mandatory non-waivable Phase 0 scope check.
2. **You never apply power, connect a cell or go past a stop condition.** Give the human the next step and wait for the recorded reading. A named human authorizes each powered phase (record each phase authorization in `[board].authorized_by`, e.g. `"Phase 6: Alex; Phase 8: Alex"`).
3. **Generate the plan from the netlist.** Never write expected values from memory.
4. **Stop at every gate.** Ask for the reading. Record it in the log. Complete phases `0..(N-1)` plus any `[PRE]` unpowered setup checks of Phase N, then run `pcbkit gate` before you tell the human to apply power, connect a cell, or start Phase N's active steps.
5. **A FAIL stops the bring-up.** Never say "it is probably fine". Localize the fault safely (`docs/bringup-standard.md`, Gate 5E), fix it, then re-run the gate.
6. **Stop rule.** At any powered step, tell the human to cut upstream supply power at once if the supply goes into CC, folds back or hiccups (except during intentional CC fault injection in Gate 5E, which has its own stop rule), a rail is out of range, above the lowest absolute maximum, or below the negative absolute minimum on it, the current jumps after a firmware or GPIO enable, brownouts repeat, any part, flex or cell heats up abnormally, there is swelling, hissing, smoke or a burning smell, or a cell goes above its rated charge voltage. Unplug a cell **only if it is cool and safe to reach**; if a cell is swelling, hissing, smoking, smelling or abnormally hot, **never tell the human to touch or approach it** — cut upstream supply power remotely and clear the area.
7. **Never tell the human to connect a battery or a high-current source** in a step that does not also check polarity and the current limit in that step.
8. **First power follows Phase 6 in order:** PSU voltage, current limit, over-voltage exposure, instrument and host grounds, stop rule, leads connected with the output off, then power with the MCU in reset. First power is from a current-limited bench supply, never from a battery or a laptop USB port.
9. **Source isolation is DC volts only.** Never tell the human to put a meter in current mode on a contact that may be live. A battery connector or charger output is not an unpowered input source. Never use a cell as a source in Phase 6: the battery path is tested from a PSU in Phase 8, after its polarity checks.
10. **A real cell comes last,** after the charger match, the cell open-circuit voltage (against BOTH the cell datasheet's safe recharge floor — never `< 2.5 V` for Li-ion — AND its maximum rated charge voltage ceiling, entered as a low-to-high range in `bench_expected`), the minus-pin polarity check, and a PSU on VBAT with USB and every charger input unplugged (Phase 8). Never solder a live cell directly to bare battery pads — solder an unpowered disconnectable fused pigtail first (`|V| < 0.1 V`), re-run Gates 5A–5D, then mate the cell.
11. **Before any rework, remove every source and unplug any cell, discharge bulk capacitors safely through a bleed resistor (never dead-shorting), and verify `|V| < 0.1 V DC` (both polarities) on every rail. After the rework, re-run Gates 5A to 5D** (including the 5C feedback dividers) on every circuit the rework touched. Record `what`, `after_phase`, every critical 5A, 5B and 5C check (at phase >= 6) plus the touched 5D checks in `rechecked_ids`, and fresh post-rework readings in both `[[check]]` and `rechecked_readings` (un-rechecked rework blocks every phase, including same-phase re-powering).
12. **Fault injection:** no cell connected, every other source disconnected, disconnect earth-referenced tools before reversed negative-rail injection, verify the unloaded voltage ceiling (`0.2–0.3 V`) with a DMM and confirm the low current limit on the PSU, turn PSU output off (`0 V`) before connecting leads, match rail polarity, stay below the lowest safe pin/ESD threshold **and always below the rail's nominal magnitude**, start at a low current limit safe for the weakest possible fault path (e.g. 20–50 mA, rising only as needed up to ~100 mA if the weakest path tolerates it), use millivolt-gradient probing under injected current or a thermal camera, stop on heat (> 50–60 °C), voltage rise above ceiling, smoke or smell, never use freeze spray on a powered board, and turn the PSU off (`0 V`), disconnect leads, and verify `|V| < 0.1 V` before soldering or cleaning.

## Steps

1. **Make the plan.**
   ```sh
   pcbkit bringup board.net --out bringup/ --title "board rev serial"
   ```
   This writes `bringup-plan.md` (for reading) and `bringup-log.toml` (the record). Fill `revision`, `serial` and `operator` in `[board]`: from Phase 5 on, the gate needs them. Never add, remove or re-phase generated checks, and never edit `plan`. The fingerprint detects accidental edits; it is not tamper-proof. Put a hand-added check in an `[[extra]]` table (with a `limit` table when measured, or `measure = false` for visual extras). Running `bringup` again keeps an existing log only when plan, canonical netlist digest and board title all match (use one folder per physical board). **Never pass `--force` to discard a log containing `FAIL` readings or un-rechecked rework** — carry every defect and rework forward and inspect the archived log.
2. **Walk the phases in order.** For each check, tell the human what to measure, where to put the probes and what to expect. Use the test point names from the plan. On a negative power rail, swap DMM probes in **Ω and diode mode only** (keep standard BLACK-on-return polarity for live DC voltage readings so the signed negative voltage is preserved, and never clip an earth-referenced scope ground to a negative rail).
3. **Fill bench-computed values first.** Some checks (the Gate 5C dividers, PSU targets, datasheet ceilings/ranges) carry a `bench_expected` field. The operator computes it from the rail's Gate 5A reading or datasheet before taking the reading.
4. **Record each reading.** Set `actual`, `result` (PASS, FAIL, OPEN or NA) and `note` in `bringup-log.toml`. Measured checks need one scalar reading with its unit matching the check's physical dimension (or `OL` only where allowed, with meter range in `note` on high-resistance isolation checks); put prose and conditions in `note`. Non-measured qualitative checks need a concrete non-placeholder description of what was verified in `actual`. Never write a reading the human did not give you. NA needs a real technical note (and `risk_accepted` on waivers). NA on a waivable critical check also needs `na_approved_by`, a second named person different from `operator`; non-waivable safety checks (`no_waive = true`: scope, shorts, polarity, feedback dividers, PSU pre-power setup, VBUS direction and cell checks) cannot be marked NA.
5. **Gate each phase.** `pcbkit gate` requires `--netlist` by default on the CLI so the gate verifies the log still matches the source design (pass `--allow-no-netlist` only as an explicit opt-in for self-consistency checking with a `GATE11` warning):
   ```sh
   pcbkit gate bringup/bringup-log.toml --phase 6 --netlist board.net
   ```
   Exit 0 means all checks in phases `0..(N-1)` plus any unpowered pre-power/pre-cell checks (`pre = true`, marked `[PRE]` in the plan) of phase `N` are complete and consistent. It is never permission to power. Exit 1 means stop. Exit 2 means the gate could not read the log: stop. Read the GATE findings to the human. `--phase 10` asks whether every phase (0 to 9) is complete.
6. **On a failure,** stop. Help localize it with low-energy methods: 4-wire milliohm probing first, then millivolt-gradient probing or a thermal camera under low-voltage, low-current injection matched to rail polarity and below both the weakest safe pin threshold and the rail's nominal magnitude (Gate 5E), or cutting a link. Never "burn out" a short.
7. **Waivers.** A waiver needs a named approver other than the operator, a reason and the risk accepted. Non-waivable safety checks (scope, shorts, polarity, feedback dividers, PSU pre-power setup, VBUS direction and cell checks) cannot be waived and are rejected by `pcbkit gate` if marked NA.
8. **At the end,** summarize the log: board serial, every FAIL and its fix, every rework, and open items for the next revision. Feed design errors back into the design review.

## Output

- `bringup/bringup-log.toml` with every reading
- a short status after each phase: what passed, what is next, what to watch
- a final summary with errata for the next revision

## Related

- `docs/bringup-standard.md`: the ten phases and Gates 5A to 5F
- `docs/lessons.md`: why each gate exists
