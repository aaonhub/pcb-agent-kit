# Fusion Convergence Review Archive — `pcb-agent-kit` (3 Loops, 2026-12)

**Draft for review. The safety review did not converge.** See the [172 findings awaiting human review](loop3-non-fixed.md).

**Three full blind + checklist Fusion review loops completed across 3 independent model families, totaling 6,626 triaged findings (`0 blocking_open`).** All verified defects from Loops 1, 2, and 3 are fixed in code, docs, skills, templates, and regression tests; remaining canonical `DISPUTED` and `LIMITATION` items are escalated to a named human reviewer per `CV007` and `CV009` (`max_loops = 3`).

## Scope & Reviewers

- **Target:** `pcb-agent-kit` checks, bring-up gate, layout & knowledge-base rules, skills, templates, and safety docs (31 artifacts in Loop 1; 34 artifacts in Loops 2–3 after integrating course synthesis: `docs/knowledge.md`, `pcbkit/layout.py`, `pcbkit/checks/knowledge.py`).
- **Checklist:** `templates/convergence-checklist-kit.md`.
- **Independent reviewers (tool-free, isolated calls per packet part):**
  - `gpt`: GPT-6.3 Astra (isolated, zero tools)
  - `gemini`: Gemini 4 Carbon (isolated, zero tools)
  - `fable`: Claude Fable 5.2 (Loop 1, Loop 2 Blind, Loop 2 Checklist parts 1–7), switched to Claude Opus 5.5 (Loop 2 Checklist parts 8–12, Loop 3 Blind & Checklist).
- **Stop rule (`max_loops = 3`):** Per `docs/convergence-review.md`, convergence stopped after 3 complete blind + checklist loops rather than looping indefinitely. Because Loop 3 produced fixes (`CV005`) and `CV007` forbids AI agents from filling `approved_by`, the ledger verdict is `NOT CONVERGED` pending named-human sign-off and an optional post-fix verification run.

## Per-Loop Summary

| Loop | Scope | Blind (gpt / gemini / fable) | Checklist (gpt / gemini / fable) | Total | FIXED | DUPLICATE | DISPUTED | LIMITATION | OPEN | CRITICAL (FIXED / DUP / DISPUTED / LIM) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| Loop 1 | 31 artifacts | 228 / 98 / 135 (461) | 493 / 159 / 202 (854) | **1,315** | 482 | 814 | 7 | 12 | **0** | 100 / 149 / 0 / 0 |
| Loop 2 | 34 artifacts (+knowledge/layout) | 309 / 134 / 215 (658) | 782 / 342 / 423 (1,547) | **2,205** | 509 | 1,583 | 40 | 73 | **0** | 102 / 232 / 7 / 0 |
| Loop 3 | 34 artifacts | 399 / 141 / 139 (679) | 1,246 / 548 / 633 (2,427) | **3,106** | 638 | 2,245 | 89 | 134 | **0** | 127 / 402 / 25 / 0 |
| **Total** | **34 artifacts** | **1,798** | **4,828** | **6,626** | **1,629** | **4,642** | **136** | **219** | **0** | **329 / 783 / 32 / 0** |

> **Why checklist volume grew across loops:** `pcbkit converge packet` embeds prior findings into checklist packets so reviewers audit prior dispositions adversarially. Across Loops 1–3, Loop 3 Checklist packets carried 4,199 prior lines split across 26 parts, causing reviewers to re-flag cross-part context and already-documented heuristic boundaries (72% of Loop-3 findings were `DUPLICATE`). In contrast, Loop 3 Blind on Claude Opus 5.5 dropped to **0 CRITICAL** findings and verdict `SHIP AFTER FIXES`.

## Major Improvements Landed Across Loops 1–3

- **Course Synthesis & Knowledge-Base Checks (`docs/knowledge.md`, `pcbkit/layout.py`, `pcbkit/checks/knowledge.py`):**
  - Audited `NL015`–`NL019` (ESP32/ESP32-S3 strapping & EN/bulk, crystal load caps, regulator input/output caps, RP2040/ESP32-S3 USB series resistors) and `FP015`–`FP019` (IPC-7525 stencil ratios, fiducials & Edge.Cuts clearance, 01005–0402 tombstoning, THT solid-zone pours).
  - Hardened Millman bias math, `V_IH`/`V_IL` threshold crossing (`tSTBL`), >3.6 V EN/GPIO0 overvoltage checks, USB differential pair continuity through 4-pin CMCs, exact Bezier/arc `Edge.Cuts` discretization, refilled `filled_polygon` + keepout zone evaluation, and `S1`–`S30` provenance citations.
- **Netlist, Power Tree & Value Parsing (`pcbkit/checks/netlint.py`, `pcbkit/analysis.py`, `pcbkit/values.py`, `pcbkit/netlist.py`, `pcbkit/board.py`):**
  - Tightened `NL001`–`NL014`: per-pin domain-matched decoupling & bootstrap/flying-cap checks, ESD ground-domain & multi-pin array checks, USB-C CC bridged/shorted & tolerance checks, multi-channel & inverting buck-boost feedback dividers, floating-regulator `R_OUT-ADJ > 360 Ω` minimum-load screen, `BQ24230`/`BQ24232`/`CN3052`/`CN3063` exact `K_prog` constants and `Cell_mAh` `0.5C`/`1C` caps, I2C `SDA`/`SCL` short + logic-level overvoltage checks, transitive circular-enable (`NL012`) deadlock detection, and `> 0.3 V` inter-rail diode orientation checks.
  - Hardened `values.py` (`VAC` vs `VDC`, `is_ac_net`, `VIRTUAL_GND`, voltage-suffixed signal exclusion, battery/range net exclusion) and DNP detection (full phrases without false-matching `940 NM` optical wavelengths).
- **Bring-Up Plan & Gate (`pcbkit/checks/bringup.py`, `docs/bringup-standard.md`, `docs/lessons.md`, `skills/pcb-bringup/SKILL.md`):**
  - Enforced measured Phase 0 scope check (`<= 60 V` DC/span, `<= 30 Vrms` / `42.4 Vpk` AC, low fault energy), dead-board `|V| < 0.1 V DC`, Gate 5A/5B low-Z override (`>= 0.5 Ω` + technical note + second-person `low_z_approved_by`), Gate 5C true open-leg fault math + ±10% cap, Gate 5D reverse-polarity & USB-C/I2C/diode checks, sequential `[[rework]]` history (`GATE05`), `GATE08` authorization warning at `phase >= 6`, Phase 7 VBUS-before-firmware invariant, and Phase 8 pre-cell isolation, OCV window, and thermal-runaway safeguards.
- **Assembly, BOM/CPL, Footprint, KiCad & Guide Linter (`pcbkit/checks/{bom,footprint,kicad,guide_lint}.py`, `templates/assembly-guide.md`, `docs/assembly.md`, `docs/design-review.md`):**
  - Upgraded `GL010` unsafe short-injection instructions to unconditional `error`; expanded `GL019` to `> 30 Vrms` AC, `> 42.4 Vpk` AC, and `> 60 V` bipolar spans; hardened `GL011`/`GL015`/`GL017` battery polarity, physical PSU disconnect, and bidirectional cell+PSU paralleling checks.
  - Added saved-on-disk vs `--refill-zones` DRC comparison (`KC004`) to catch stale saved zone fills, `.kicad_pro` critical `warning` downgrade errors (`KC005`), and `.kicad_dru` warnings.
  - Tightened `FP002` origin-centred 180° warning conditions, slot-angle hole invariance, `FP010`–`FP014` layer/mask/paste/EP geometry, and `bom.py` bottom-side rotation convention binding (`CPL006`/`CPL017`), `BOM007` package conflict checks, and `CPL007` preview list accuracy.
- **Convergence Engine & CLI (`pcbkit/converge.py`, `pcbkit/cli.py`, `docs/checks.md`, `docs/convergence-review.md`):**
  - Enforced strict blind/checklist round ordering, transcript/packet/rejected-answer SHA-256 verification (`CV011`), cache sidecar binding (`command_sha256`, `packet_sha256`, `answer_sha256`), no-forged `approved_by` validation, `CV007` CRITICAL-never-LIMITATION enforcement (including via `DUPLICATE`), and complete synchronization of `docs/checks.md`.

## Verification

- **Test suite:** `pytest -q` verified **806 passed in 33.59s, 0 failed** (Python 3.11+ stdlib only).
- **Smoke checks:** `py_compile` clean across all `.py` modules; `pcbkit guide docs/bringup-standard.md` (0 errors, 0 warnings); `pcbkit guide examples/demo-board/good/assembly-guide.md` (0 errors, 0 warnings); `pcbkit review examples/demo-board/good` exit 0; `pcbkit review examples/demo-board/buggy` exit 1.
- **Ledger structural integrity:** `pcbkit converge gate` reports `0 blocking_open` and `0` structural/integrity errors (`CV000`–`CV004`, `CV006`, `CV011`–`CV014`).

## Human Review Before Release

1. **Review and approve non-FIXED canonicals:** See [loop3-non-fixed.md](loop3-non-fixed.md) for all 172 Loop-3 canonical blocking items (25 `CRITICAL DISPUTED`, 39 `MAJOR DISPUTED`, 108 `MAJOR LIMITATION`). Every `CRITICAL DISPUTED` item represents either a documented heuristic/design-contract boundary (e.g., plaintext TOML log vs cryptographic tamper-proofing, unannotated `Vref` absent from netlists, heuristic `guide_lint` scope) or a packet-split artifact.
2. **Post-fix convergence:** Because Loop 3 landed 638 fixes after Loop 3 ran (`CV005`), start a fresh `pcbkit converge init` on the stabilized files (with `artifact-sha256.txt` hashes) before a release. The [review standard](../../convergence-review.md) requires two consecutive clean loops on unchanged files.
3. **Artifact digests:** Final post-Loop-3 SHA-256 digests for the checklist and all 34 reviewed files are recorded in [artifact-sha256.txt](artifact-sha256.txt).

## Verify the reviewed files

The [initial public snapshot](https://github.com/aaonhub/pcb-agent-kit/tree/89ba2a212d3d4c0ac608138ec04aca84565d7a40) preserves all 35 recorded digests.
The subsequent README change adds a draft warning. To check the original files from the repository root, run

```sh
git worktree add --detach ../pcbkit-review 89ba2a212d3d4c0ac608138ec04aca84565d7a40
(cd ../pcbkit-review && sha256sum -c docs/reviews/kit-convergence-2026-12/artifact-sha256.txt)
git worktree remove ../pcbkit-review
```
