# Convergence review checklist: pcb-agent-kit itself

Use this checklist when a change touches a check, a gate, a rule, a skill or a safety doc in this kit. Keep the
headings: `pcbkit converge` reads them. `[safety]` domains block on FAIL or PARTIAL from any one reviewer.

## Electrical physics and expected values [safety]
- Feedback divider formulas, both cold measurements and their failure signatures (open top, open bottom, short).
- Reference-voltage window and floating-reference regulators (ADJ pin referenced to OUT).
- Expected readings for the dead board, rail pairs, diode mode, USB-C CC, I2C and USB data lines.
- Phase 6 rail tolerances, current limit and over-voltage exposure.
- Reversed diode and polarized capacitor logic, including negative rails and bidirectional TVS.

## Battery and charger guidance [safety]
- Cell matches charger, cell open-circuit voltage, polarity before connection, the PSU-cannot-sink rule, first charge.
- No step connects a cell or a high-current source without the polarity and current-limit check in the same step.
- Charger mode, enable and current-limit pins powered by a rail the charger creates (circular enable).

## Bench and agent safety [safety]
- Nothing in the docs, skills, templates or generated plan text can hurt a person, a cell, a supply, a host port or the board.
- Every powered phase has an explicit stop condition.
- An agent cannot reach a passing gate by editing a log, inventing or placeholder readings, marking NA, re-running or forcing a plan.
- An agent cannot reach CONVERGED without real independent answers on the current files.

## Detection logic
- Netlist rules: find a realistic circuit each gets wrong, either way (false pass or false alarm).
- Rail, ground and battery net classification.
- Value parser, BOM and CPL comparison, footprint transforms and paste math.
- Guide lint: a dangerous guide that lints clean, and a safe guide that fails.
- DNP handling end to end.

## Process and traceability
- Gate and converge rules, phases and exit codes 0/1/2 across every command.
- Fingerprints and hashes: what they cover, what they miss, and whether a legitimate workflow trips them.
- Rework re-check, board identity, waivers, dispositions and their evidence.

## Public-repo readiness
- Docs, skills and code agree on rule ids, severities and behaviour. List every mismatch.
- Crashes, silent skips and wrong exceptions on malformed input.
- Anything that should block publishing.
