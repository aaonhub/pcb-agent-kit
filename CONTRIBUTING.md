# Contributing

**The best contribution is a rule that would have caught a real failure.** Describe the failure, the rule and how it could misfire.

## Add a rule

1. Pick the check it belongs to (`footprint`, `bom`, `netlint`, `bringup`, `guide`) and the next free rule ID.
2. Write it in `pcbkit/checks/<check>.py`. Give a message that names the refs and nets, and a hint that says what to do.
3. Add it to `docs/checks.md`.
4. Add a test in `tests/` that shows it firing on a bad case and staying quiet on a good case. Prefer a small inline fixture. Change the demo board only when the rule needs a whole board.
5. Run `pytest -q`.
6. If you changed the guide linter, run `pcbkit guide` on these files.
   - `docs/bringup-standard.md` and `examples/demo-board/good/assembly-guide.md` must pass.
   - `templates/assembly-guide.md` must exit 1 with only GL018. The unfilled template still contains placeholders.

## Change the demo board

Edit `tools/gen_demo.py`, run `python3 tools/gen_demo.py` and commit the regenerated files. CI fails if they drift.

## Add a lesson

Add it to `docs/lessons.md`: what happened, why the usual checks missed it, and the rule or gate that now catches it. Remove names, product details and anything private.

## Ground rules

- Standard library only at runtime.
- False alarms cost trust. A rule that fires on good designs needs a narrower match or a lower severity.
- Safety rules in the skills only get stricter. Open an issue before you relax one.

## Check privacy before pushing

**Keep board records and credentials local.** Use synthetic examples for tests.
Check the full diff, filenames and commit metadata for personal details, local paths and account information.
Keep raw review packets, transcripts and bench logs out of Git.
Use a GitHub noreply address for commits. Run `gitleaks git --redact --log-opts="--all"` before pushing.
If a commit includes private data, remove it from every outgoing commit before you push.
