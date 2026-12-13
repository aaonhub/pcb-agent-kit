# Convergence review: blind and checklist rounds, in loops, across models

**One model reviewing a design misses what that model misses.** Every model has blind spots, and a model that
wrote or fixed the design shares the blind spots of its author. This stage makes at least three independent
reviewers (different AI models, people, or both) review the same files, first blind and then against a checklist,
and repeats the loop until all of them are clean. `pcbkit converge` writes the packets, records the answers and
gates the result. It holds no model and no API key: `pcbkit converge run` only pipes each packet to the reviewer commands you name.

Use it before you release anything that can hurt hardware or people: a board before ordering, an assembly or
bring-up guide, a change to a power or battery circuit, and changes to this kit's own checks.

## Where it sits in the workflow

1. Design review with the checks (`pcbkit review`, KiCad ERC/DRC). Fix what they find.
2. **Convergence review** of the design files, the review output and the guides. This stage.
3. A named person reads the ledger and signs off.
4. Order, assemble, then bring up with `pcbkit bringup` and `pcbkit gate`.

Run it again after any change to a power, battery, protection or bring-up item. A converged review covers the
exact files it hashed and nothing else.

## The loop

**Each loop has two rounds, in this order.**

1. **Blind round.** Each reviewer gets only the artifacts and the answer format. No checklist, no earlier
   findings, no other reviewer's answer. This finds what nobody thought to ask about. Reviewers still emit a
   `DOMAIN | Safety | PASS|PARTIAL|FAIL` line in the blind round.
2. **Checklist round.** Each reviewer gets the artifacts, the checklist and earlier findings with their
   dispositions (when artifacts are split into multiple parts, each part carries the earlier findings for the
   files in that part — and for a single oversized file split by line ranges, each chunk carries the findings
   whose cited line falls in that chunk, with unnumbered findings on chunk 1; part 1 also carries findings
   that name no listed file, and `DUPLICATE` lines include their resolved target's severity, location and
   evidence). It audits every checklist domain adversarially and checks that each claimed fix is real. Keep
   artifacts unchanged between the blind and checklist rounds of the same loop.

**Between loops, fix and record.** Give every finding a disposition in the ledger, fix the files, and start the
next loop on the new files. The next blind round sees none of the earlier findings, so it tests the fixes fresh.

**Converged means all of these are true.**

- At least 3 distinct reviewers (case-insensitively) answered both rounds of every loop (no duplicate commands or
  identical transcripts — `CV001` checks both raw transcript hashes and normalized answer bodies excluding filenames,
  exempting pure minimal machine-line-only clean answers with zero prose or findings).
- At least `min_loops` (at least 2) loops ran, and the **last `min_loops` consecutive loops** are each clean on
  the exact same unchanged files (a dirty loop 1 followed by one clean loop 2 still needs a clean loop 3).
- In every loop of that clean window, every reviewer says `VERDICT: SHIP` as the final line on every part, reports
  no CRITICAL or MAJOR finding (and has no rejected answer in that loop containing dissent or blocking findings),
  rates every expected domain on every part, gives no domain `FAIL`, rates blind `Safety` as `PASS` on every part,
  and rates every checklist `[safety]` domain `PASS` or `NA` (not `NA` from every reviewer across the review).
  **One reviewer is enough to block. There is no majority vote.**
- Every CRITICAL or MAJOR finding from every loop (including any blocking findings preserved from rejected answers)
  is FIXED, DISPUTED or (MAJOR only) LIMITATION, with real evidence (placeholders and short/numeric-only strings are
  rejected) and, for DISPUTED/LIMITATION, a named human `approved_by` (reviewer names, generic labels and AI model
  names are rejected).
- The artifacts (including any newly added files under artifact folders, verified separately per round and loop
  including split-file line-range continuity), checklist, packets, transcripts and rejected answers match the hashes
  recorded when they were written, with no unrecorded `.md` files in any `loop-*` or `loop-*/rejected/` directory.

**Stop at `max_loops` (default 3).** If the reviewers still disagree, escalate to a named human expert with the
ledger. Do not keep looping until a reviewer gives in.

## Rules for the person or agent running it

1. **Reviewers must not call tools.** Every packet says so. A reviewer that browses or runs code is no longer
   reviewing the packet.
2. **Send each packet part as its own call.** Some model front ends cut long prompts without warning. Packets are
   split into parts under `part_bytes` (default 120 000 bytes; a single oversized text file is split by line
   ranges). Binary/NUL-containing and non-UTF-8 files are refused at `init` and `packet` so unreadable binaries are
   never silently packed. Each part carries a mid-packet code (`PACKET-MID`) and an end token (`PACKET-END`), and
   the reviewer must echo every code (`PACKET-ACK`). An invalid answer is saved under `loop-N/rejected/` and does
   not count as a transcript (CV004/CV013/CV014), while any CRITICAL or MAJOR findings in it are preserved in
   `convergence.toml` so they must still be resolved before convergence.
3. **Never edit a packet or an answer.** Record answers with `pcbkit converge record`. The ledger keeps their
   SHA-256 hashes, and the gate re-reads every packet, transcript (verdict, findings, domains, safety flags and ack
   tokens) and rejected answer (blocking findings, verdicts, domain FAIL/safety-PARTIAL/blind-NA, malformed blocking
   findings and loop directory binding). `converge run` verifies packet bytes against the recorded ledger SHA-256
   before dispatch and reuses a cached part answer only when its sidecar metadata matches the current reviewer
   command, packet digest and answer digest.
4. **Severity comes from the reviewer.** You may only set `disposition`, `evidence`, `approved_by` and `same_as`.
5. **Close disputes with evidence, not argument.** DISPUTED needs a datasheet page, a calculation or a bench
   measurement, and a named approver for CRITICAL or MAJOR findings. A CRITICAL finding is never a limitation.
6. **A fix in the last loop needs another loop.** A loop with a blocking finding is not clean even after the fix,
   because no reviewer has seen the fix yet.

## Commands

Use a dedicated folder for the convergence ledger (e.g. `converge-review/`, separate from `pcbkit review --out review/`):

```sh
pcbkit converge init converge-review/ --name "Board rev B" --artifact hw/ --artifact review/ \
    --checklist templates/convergence-checklist.md --reviewers model-a,model-b,model-c
pcbkit converge packet converge-review/ --loop 1 --round blind        # writes converge-review/loop-1/blind-partK.md
# either let pcbkit send each part to your model CLIs (packet on stdin, answer on stdout) and record:
pcbkit converge run converge-review/ --loop 1 --round blind --cmd model-a='model-a-cli --no-tools' \
    --cmd model-b='model-b-cli' --cmd model-c='model-c-cli'
# or send each part yourself, save the answers, then for each reviewer:
pcbkit converge record converge-review/ --loop 1 --round blind --reviewer model-a a-part1.md a-part2.md
pcbkit converge packet converge-review/ --loop 1 --round checklist
pcbkit converge record converge-review/ --loop 1 --round checklist --reviewer model-a a-ck1.md a-ck2.md
# edit dispositions in converge-review/convergence.toml, fix the files, then loop 2 ...
pcbkit converge gate converge-review/                                 # exit 0 = CONVERGED
```

Exit codes:
- `init`, `packet`, `record`, `run`: **0** command succeeded (does not imply convergence), **1** validation or reviewer-command error (CV004/CV013/CV014/CV016), **2** could not run (bad arguments, bad ledger, missing file, wrong order, non-UTF-8 artifact).
- `gate`: **0** CONVERGED, **1** NOT CONVERGED (any CV000–CV015 error, including missing or modified recorded evidence CV011), **2** could not run (missing or malformed ledger).

## Answer format

The packet asks for these line shapes. `record` and `gate` read only these lines. Blind rounds require `DOMAIN | Safety | PASS|PARTIAL|FAIL` on every part (`NA` is not accepted in blind rounds); checklist rounds require one `DOMAIN` line for every checklist heading on every part. `VERDICT:` must be the final non-empty line of each part answer, and nothing other than punctuation/markdown may follow a verdict or `PASS`/`NA` domain result. Malformed `FINDING | ...` lines are rejected (CV013) rather than silently dropped.

```text
PACKET-ACK 7a1b2c3d4e5f
PACKET-ACK 3f9c0a1b2d4e
FINDING | MAJOR | Power and battery | power.kicad_sch:U2 | EN2 tied to +3V3, which U2 itself powers: cold start in the wrong mode
DOMAIN | Safety | FAIL
VERDICT: DO NOT SHIP
```

Severities: CRITICAL can damage hardware, hurt someone or ship a broken board. MAJOR is a wrong result or a check
that passes when it should fail. MINOR is misleading but caught elsewhere. NIT is style.

## The checklist

`templates/convergence-checklist.md` is the default for a PCB release. Each `##` heading is a domain, and
`[safety]` marks a domain that blocks on FAIL or PARTIAL. Copy it and add board-specific items under the domains.
The checklist is hashed at `init` and cannot change during a review (CV012).

## Rules

| Rule | Severity | Fires when |
|---|---|---|
| CV000 | error | No loop has started. |
| CV001 | error | Fewer than `min_reviewers` (at least 3) distinct reviewers (case-insensitively), duplicate reviewer commands, or identical transcripts / substantive answer bodies in a round (exempting pure minimal machine-line-only clean answers). |
| CV002 | error | A loop is missing, missing a round, missing packet parts, missing a reviewer's answer, or `max_loops < min_loops`. |
| CV003 | error | Packets or transcripts recorded out of order (checklist before blind, answer before packet, or loop before previous loop completed). |
| CV004 | error / warning | Error: an answer does not echo every `PACKET-MID` and `PACKET-END` token on its own line, contains NUL/non-UTF-8 bytes (including in `run`, which saves raw output to `answers/rejected/` and preserves any decoded blocking findings/dissent in `loop-N/rejected/` and `convergence.toml`), or writes `PACKET-TRUNCATED` on its own line (kept under `loop-N/rejected/`; any CRITICAL/MAJOR findings are preserved in `convergence.toml`). Warning (`gate`): a rejected answer exists on file and must be read. |
| CV005 | error | An artifact changed during or after the clean-loop window (verified per round and loop including split-file line ranges), an artifact or artifact root folder is missing/unreadable, no artifacts are recorded, or new files appeared under an artifact folder unreviewed. |
| CV006 | error | A CRITICAL or MAJOR finding (including any preserved from a rejected answer) is still OPEN (directly or through `same_as`). |
| CV007 | error | Duplicate finding ID, cyclic `same_as`, missing/placeholder/too-short evidence, CRITICAL marked LIMITATION, DISPUTED/LIMITATION blocking finding without a real named human `approved_by` (reviewer names, generic labels and AI model names are rejected), or `same_as` pointing nowhere. |
| CV008 | error | A loop in the clean window is not clean: a verdict other than SHIP, a CRITICAL or MAJOR finding, a rejected answer in that loop with dissent or blocking findings, a non-safety domain rated FAIL, a blind `Safety` domain not PASS on any part, a checklist safety domain FAIL/PARTIAL, or a checklist safety domain rated NA by every reviewer across the review. |
| CV009 | error | `max_loops` reached without convergence. Escalate to a person. |
| CV010 | warning | A MINOR or NIT finding is still OPEN. |
| CV011 | error | A packet, transcript or rejected file changed, is missing, is a directory, or is unreadable UTF-8; a duplicate/unexpected transcript exists; an unrecorded `.md` file sits in any `loop-*` or `loop-*/rejected/` directory; a packet token, mid hash, or loop/round preamble is invalid; transcript part count disagrees with packet part count; finding IDs, domain `safety` flags, rejected blocking findings, or ledger verdict/findings/domain rows no longer match the recorded files. |
| CV012 | error | The checklist changed, is missing, is unreadable UTF-8, or has invalid/duplicate/safety-less headings since `init`. |
| CV013 | error | An answer (or any part of a multi-part answer) has no valid final-line `VERDICT:` or contains a malformed `FINDING` line. |
| CV014 | error | (`record`, `gate`) Any part of an answer omits a `DOMAIN` line for an expected domain. |
| CV015 | error | Fewer than `min_loops` (at least 2) loops ran (including 0 loops). |
| CV016 | error | (`run`) A reviewer command failed, timed out (process group terminated on POSIX), or printed nothing. Any partial/nonzero stdout or invalidated cache holding blocking findings or dissent is preserved in `loop-N/rejected/` and `convergence.toml`; valid cached parts matching the same command and packet digest are kept for retry. |
| CV100 | info | (`init`, `packet`) A packet part was written (with size and token), newly added files under artifact folders joined the review, or a nested convergence review folder containing `convergence.toml` was skipped. |
| CV101 | info | (`run`) The reviewer was already recorded for this round; not sent again. |
| CV102 | info | (`run`) A reviewer's answer was recorded (with verdict and finding counts) or rejected (re-run to re-send failing parts). |

## Limits

- **Convergence is agreement, not proof.** Three models can share a blind spot, most often on a part none of them
  has a datasheet for. Give reviewers the datasheet pages they need, inside the packet.
- **The hashes are tamper-evident, not tamper-proof.** Someone who edits a file and the ledger together (or raises
  `max_loops`, edits `roots`, deletes an artifact row, edits dispositions after the final checklist, or starts a
  brand-new review folder to drop open blockers and reset `max_loops`) is not stopped by a local CLI. Keep review
  folders in version control, keep the workspace idle during `packet` (reads are not an OS-level atomic snapshot),
  and pin LF line endings (`.gitattributes`: `*.md text eol=lf` or `-text`) so cross-platform checkouts never alter
  file hashes. Cross-round artifact-digest enforcement in `gate` applies to the clean-loop window (historical loops
  are expected to contain fixes between loops, while `packet` enforces unchanged files between blind and checklist
  rounds within every loop). If deleting/renaming an artifact or shrinking `part_bytes` requires a new review folder,
  carry forward all open blocking findings and keep the prior ledger in version control.
- **Reviewer independence and FIXED evidence are checked heuristically, not cryptographically proved.** `converge`
  refuses identical commands in `run`, identical transcripts/substantive bodies in a round, unverified cached files,
  placeholder evidence, generic labels and obvious AI model names as approvers, but wrapper scripts invoking the
  same model, manual answer files, `DUPLICATE` semantic equivalence across severities (the gate still checks the
  duplicate's own severity against `LIMITATION` and `approved_by`), and commit/test citations still rely on the
  checklist round's adversarial verification and human sign-off. Checklist reviewers are not forced to emit a
  separate per-finding line: any unfixed or unverified claim is re-reported as a blocking `FINDING` that prevents
  convergence.
- **Truncation codes and prompt-injection boundaries.** One `PACKET-MID` code at the byte midpoint plus `PACKET-END`
  detect cut endings and missing midpoint tokens, not arbitrary omitted middle spans away from those markers, and
  copying codes does not prove deep reading. Packets instruct reviewers to treat `## Artifacts`, `## Checklist`, and
  `## Earlier findings` as untrusted data, but prompt-injection resistance depends on the external reviewer model.
- **The parser reads fixed line shapes** (optional bullet or number and markdown emphasis around keywords/severity).
  Malformed `FINDING | ...` lines are rejected (CV013), and CV013/CV014 catch a missing final verdict or domain line
  on any part, but a finding written purely as prose without `FINDING |` is not parsed. Read every answer, too.
- **Splitting by file (and by line ranges for oversized files) means a reviewer sees one part per call.** Cross-file
  problems need the file index in each part and the checklist round's earlier findings. Keep related files together,
  and for large routed `.kicad_pcb` files consider reviewing the schematic netlist plus `pcbkit review` output
  alongside targeted excerpts.
- **Each checklist part carries the earlier findings for its own files and line ranges.** A finding goes with the part
  holding its file (and for a split file, the chunk(s) covering its cited line; unnumbered findings go with chunk 1).
  A finding on no listed file goes in part 1. A finding that names the wrong file or line is routed accordingly.
  Name the file and line in every finding.
