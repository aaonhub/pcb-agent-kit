# Instructions for AI agents

This repo holds checks and skills for PCB design review, assembly and bring-up. Read the skill that matches the task before you act:

- Reviewing a board before ordering: `skills/pcb-design-review/SKILL.md`
- Factory files or a hand-build guide: `skills/pcb-assembly/SKILL.md`
- Powering a new board: `skills/pcb-bringup/SKILL.md`
- Before any release (a board order, a guide, a power or battery change, a change to this kit's checks, skills, templates or safety docs): `skills/pcb-convergence-review/SKILL.md`

## Rules that apply to every task

1. **Never place an order, upload to a fab or pay.** Stop at the preview and hand over to a human.
2. **Never change a battery, charger, protection or high-voltage circuit** without the human's explicit approval of that exact change.
3. **Never hide a rule, add a DRC exclusion or lower a severity** to clear a failure.
4. **Expected values come from the netlist and datasheets.** Cite the page. Do not use memory.
5. **Put each safety check inside the step of the risky action, before it.**
6. **Stop at every bring-up gate.** Run `pcbkit gate` before you start the next phase and proceed only on exit 0 (`CHECKLIST COMPLETE`). Both a FAIL (exit 1) and a could-not-run error (exit 2) stop the bring-up. Never enter unmeasured, placeholder or fabricated readings in the log, and get a named person's authorization before applying power. First power is always current-limited from a bench supply.
7. **No release on one model's review.** Run `pcbkit converge` with at least 3 independent reviewers until `pcbkit converge gate` says CONVERGED (at least 2 consecutive clean loops on unchanged files). One reviewer's CRITICAL or MAJOR finding, or one safety domain FAIL or PARTIAL, blocks. A named person still signs off.

## Working on this repo

- Python 3.11+, standard library only. Do not add runtime dependencies.
- Run the tests with `pytest -q`.
- After you change `tools/gen_demo.py`, run it and commit the regenerated `examples/demo-board/` files.
- A change to a check, gate, rule, skill (`skills/*/SKILL.md`), template (`templates/*.md`) or safety doc in this kit goes through `pcbkit converge` too, with `templates/convergence-checklist-kit.md` (create a review folder such as `docs/reviews/<change>/` when committing a ledger).
- Every new rule gets a rule ID, an entry in `docs/checks.md` and a test that shows it firing and not firing.
- Docs use short active sentences, a bold lead line per rule and no filler.
