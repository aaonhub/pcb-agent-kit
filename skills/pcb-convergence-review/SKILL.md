---
name: pcb-convergence-review
description: Run a multi-model convergence review of a PCB design, assembly or bring-up guide, or a change to a power or battery circuit, before release. At least three independent reviewers (different models or people) each do a blind round then a checklist round, in loops, until the last min_loops (at least 2) consecutive loops are clean on unchanged files for every reviewer. Uses pcbkit converge to write packets, record answers and gate. Use before ordering a board, publishing a guide, or releasing a change to any safety check.
---

# PCB convergence review

One model misses what that model misses. You run several independent reviewers over the same files, blind first and then against a checklist, and repeat until they all agree the files are clean. The standard is [docs/convergence-review.md](../../docs/convergence-review.md). Read it first.

## Hard rules

1. **At least 3 distinct reviewers.** Use different model families where you can. You (the agent running the review) are not one of them if you wrote or fixed the files.
2. **Every packet goes out unchanged, one part per call.** Never summarize, trim or add to a packet. Never give a reviewer another reviewer's answer or the earlier findings in a blind round.
3. **Reviewers do not call tools.** If your model tool allows tools, turn them off for the review call.
4. **Blind before checklist, in every loop.** `pcbkit converge packet` refuses the checklist packet until every blind answer is recorded.
5. **Record every answer with `pcbkit converge record`, even a bad one.** If an answer misses a `PACKET-ACK` token (mid-packet or end), says `PACKET-TRUNCATED`, lacks a valid final verdict, contains a malformed `FINDING` line, or omits a domain on any part, `record` keeps it under `loop-N/rejected/` without counting it as a transcript (and preserves any CRITICAL/MAJOR findings from it in `convergence.toml` so they must still be resolved) so you can re-ask the reviewer for the failing part(s). If a model front end genuinely cut a part and you must shrink `--part-bytes` in a new review folder, carry forward every open blocking finding and keep the prior ledger in version control.
6. **You do not change severity.** You set only `disposition`, `evidence`, `approved_by` and `same_as` in `convergence.toml`.
7. **Close a dispute with evidence.** A datasheet page, a calculation or a bench measurement, plus a named person in `approved_by` for CRITICAL or MAJOR. A CRITICAL finding is fixed (or disproved with verifiable evidence and named human `approved_by`), never accepted as a limitation.
8. **No majority vote.** One reviewer's CRITICAL or MAJOR finding, or one safety domain rated FAIL or PARTIAL (or any non-safety domain rated FAIL), blocks release until every blocking finding is resolved (FIXED with commit and test evidence, or DISPUTED / MAJOR-only LIMITATION with evidence and human `approved_by`) and the final `min_loops` consecutive loops are clean on unchanged files.
9. **Stop at `max_loops` (default 3).** If the reviewers have not converged, hand the ledger to a named human expert. Never loop again to wear a reviewer down.
10. **`CONVERGED` is not permission to order or power.** A named person reads the ledger and signs off.

## Steps

1. **Pick the artifacts.** The design files and their review output (`pcbkit review --out review/`), the BOM and placement files, the guides, and **UTF-8 text excerpts** of the datasheet pages for every power, battery, protection and risky part (ICs, polarized components, diodes/TVS, crystals/oscillators, connectors and modules; `converge` refuses binary/non-UTF-8 files such as PDFs so nothing goes unreviewed). Put datasheet excerpts in the packet: reviewers cannot look them up.
2. **Pick the checklist.** Copy `templates/convergence-checklist.md` and add board-specific items under its domains. Keep every applicable `[safety]` domain (at least one `[safety]` domain is required; tailor out domains that genuinely do not apply to the review before running `init`, because a `[safety]` domain rated `NA` by every reviewer blocks CV008).
3. **Start the review.** Use a separate folder (e.g. `converge-review/`, not `review/` used by `pcbkit review`):
   ```sh
   pcbkit converge init converge-review/ --name "<board> rev <X>" --artifact <files or folders> \
       --checklist <checklist.md> --reviewers <a>,<b>,<c>
   ```
4. **Loop N, blind round.** `pcbkit converge packet converge-review/ --loop N --round blind`. If each reviewer has a CLI that reads a prompt on stdin, run `pcbkit converge run converge-review/ --loop N --round blind --cmd <a>='<a cli>' --cmd <b>='<b cli>' --cmd <c>='<c cli>'`; it sends every part, saves the answers and records them. Otherwise send every `converge-review/loop-N/blind-partK.md` to every reviewer as a separate call. Save each answer as a file. Record each reviewer: `pcbkit converge record converge-review/ --loop N --round blind --reviewer <a> <part1 answer> <part2 answer> ...`.
5. **Loop N, checklist round.** The same with `--round checklist`. Keep artifacts unchanged between blind and checklist rounds within a loop.
6. **Triage.** Read every answer in full, not just the parsed lines. For each finding in `convergence.toml`:
   - Fix it, then set `disposition = "FIXED"` and `evidence` to the commit and the test or measurement.
   - Or set `DISPUTED` with the datasheet page or measurement that disproves it, plus `approved_by`.
   - Or set `DUPLICATE` with `same_as` set to the finding it repeats.
   - Or, for a MAJOR finding that cannot be fixed now, set `LIMITATION` with the docs sentence that states it, plus `approved_by`.
7. **Next loop.** If any file changed, any blocking finding appeared, any reviewer gave a non-`SHIP` verdict (`DO NOT SHIP` / `SHIP AFTER FIXES`), any domain rated `FAIL` (or any safety domain rated `PARTIAL`, blind `NA`, or all-`NA`), or any rejected answer contained blocking findings or dissent, run loop N+1 on the current files. Convergence requires at least `min_loops` (default 2) **consecutive clean loops on the exact same unchanged files** (so a dirty loop 1 followed by a clean loop 2 still needs a clean loop 3).
8. **Gate.** `pcbkit converge gate converge-review/`. Exit 0 means converged. Report the verdict, the loop count, every blocking finding and its disposition, and the path of the ledger.

## What to report

- Reviewers, loops run, and the verdict of each reviewer in each round.
- Every CRITICAL and MAJOR finding: who raised it, its disposition and its evidence.
- Any answer that did not count (`CV004`/`CV013`/`CV014`) and what you did about it.
- `CONVERGED` or `NOT CONVERGED`, and who still has to sign off.
