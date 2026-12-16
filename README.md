# pcb-agent-kit

> [!WARNING]
> **Draft for review.** The [safety review](docs/reviews/kit-convergence-2026-12/SUMMARY.md) did not converge.
> [172 findings](docs/reviews/kit-convergence-2026-12/loop3-non-fixed.md) still need human review.
> Do not use this draft to authorize fabrication, assembly, first power or battery connection.

**Checks and agent skills for the part of PCB work that breaks boards: design review, assembly and first power-up.**

Most AI tools for electronics help an agent *draw* a board. This kit helps an agent (or a person) *catch common board-killing mistakes and check key invariants* before money and parts are spent, and bring a board up without smoke. It has three parts:

1. **`pcbkit`:** a small Python CLI (standard library only) that reads KiCad files, BOMs and placement files and reports rule-coded findings.
2. **Skills** for Claude Code and other agents: design review, assembly, gated bring-up and convergence review. Each one has hard safety rules.
3. **Standards and templates:** a design-review checklist, a ten-phase bring-up standard, a release sheet, a pin-spec format and an assembly-guide template.

It does not edit your design, route boards or order anything. Use it next to tools that do (see [the survey](docs/survey.md)).

## What it catches

These are the errors that pass ERC and DRC and still kill a board:

| Error | Check |
|---|---|
| A footprint drawn from a bottom-view pinout, so every pin is mirrored | `pcbkit footprint` names the mirror or rotation |
| A DNP part in the factory BOM, a wrong value, one supplier code pasted onto two parts | `pcbkit bom` |
| A placement file shifted, on the wrong side or rotated 45° | `pcbkit bom` |
| A regulator with EN floating, a USB-C port with one CC pull-down, I2C with no pull-ups | `pcbkit netlint` |
| A charger mode pin or regulator enable pulled to a rail that the same part powers, so the board starts in the wrong mode or never starts | `pcbkit netlint` NL012 |
| ESP32 strapping pins pulled the wrong way, crystal load capacitors that miss the crystal's CL, a regulator with no output capacitor, paste apertures too small for the stencil, tombstone-prone 0402 pads, too few fiducials | `pcbkit netlint` NL015 to NL019, `pcbkit footprint` FP015 to FP019 |
| A top-level hierarchical schematic that dumps boxes into narrow columns with disconnected pin stubs or backwards power flow | `pcbkit schematic` SCH001 to SCH008 |
| A build guide that powers up before the short check, or connects a battery with no polarity check | `pcbkit guide` |
| A bring-up that skips a gate or never re-checks after rework | `pcbkit bringup` + `pcbkit gate` |

Most rules come from real failed builds; see [docs/lessons.md](docs/lessons.md). NL015 to NL019 and FP015 to FP019 come from vendor guides and assembler pages. [docs/knowledge.md](docs/knowledge.md) lists each rule with its number, source and whether that number is read from a source, a search snippet or a heuristic, and which rules stay manual.

## Quick start

Needs Python 3.11 or newer. KiCad's `kicad-cli` is optional (needed only for `pcbkit kicad` and `pcbkit review --kicad`).

```sh
# clone the repository, then:
cd pcb-agent-kit
pip install -e .            # or run without installing: python3 -m pcbkit ...

pcbkit review examples/demo-board/good     # exit 0: clean
pcbkit review examples/demo-board/buggy    # exit 1: planted bugs found
```

`review` runs every check that has inputs in the folder and writes `review/summary.md`. The [demo board README](examples/demo-board/README.md) lists the planted bugs and what each check reports.

## Workflow

1. **Check.** Run `pcbkit review DIR --kicad` (design files, KiCad ERC/DRC, factory BOM/CPL via `pcbkit bom`, and build guide via `pcbkit guide`). Fix what they find.
2. **Converge.** `pcbkit converge`: at least 3 independent reviewers (models or people) review the design, factory files and guides blind, then against a checklist. Loop until the last `min_loops` (at least 2) consecutive loops are clean on unchanged files, at most `max_loops` (default 3) times before a human expert takes over. See [docs/convergence-review.md](docs/convergence-review.md).
3. **Sign off and build.** A named person reads the ledger, approves the release, and handles the fab upload/order or hand assembly.
4. **Bring up.** `pcbkit bringup` writes the plan and log; `pcbkit gate` checks each phase before the next.

## Commands

| Command | What it does |
|---|---|
| `pcbkit kicad --sch S --pcb P` | Runs kicad-cli ERC, DRC and schematic parity. Lists every exclusion |
| `pcbkit schematic board.kicad_sch [--order ...]` | Checks top-level hierarchical schematic logical order, left-to-right power flow, wired inter-sheet pins (no floating stubs), and reader aids |
| `pcbkit footprint --pcb P --spec pinspec.toml [--stencil-mm 0.12]` | Compares real pads with land patterns transcribed from datasheets. Lints footprints, stencil area ratio, fiducials, tombstone balance and thermal relief |
| `pcbkit bom --pcb P --bom bom.csv --cpl cpl.csv` | Checks BOM, CPL and board agree: DNP, values, sizes, supplier codes, positions, sides, rotations |
| `pcbkit netlint board.net` | Netlist rules: decoupling, EN/RESET pulls, circular enables and power sequence, USB-C CC, ESD, feedback dividers, I2C pull-ups, programming pins, battery connectors, ESP32 straps and EN, crystal load caps, regulator caps, USB series resistors |
| `pcbkit bringup board.net --out bringup/` | Writes a board-specific bring-up plan and a TOML log with expected values |
| `pcbkit gate bringup/bringup-log.toml --phase N --netlist board.net` | Exit 0 if phase N prerequisites are complete (a named person still authorizes power) |
| `pcbkit guide guide.md` | Lints a written assembly or bring-up guide for safety-gate order |
| `pcbkit review DIR [--kicad] [--stencil-mm 0.12]` | Runs everything that has inputs in DIR |
| `pcbkit converge init/packet/run/record/gate DIR` | Multi-model convergence review: blind and checklist rounds in loops until at least 3 reviewers pass `min_loops` (at least 2) consecutive clean loops on unchanged files |

Every command takes `--json` and `-q`. Exit codes: 0 no errors, 1 errors, 2 could not run. Every rule is in [docs/checks.md](docs/checks.md).

## Agent skills

| Skill | Use it when |
|---|---|
| [pcb-design-review](skills/pcb-design-review/SKILL.md) | Reviewing a board before ordering |
| [pcb-assembly](skills/pcb-assembly/SKILL.md) | Preparing factory files or writing a hand-build guide |
| [pcb-bringup](skills/pcb-bringup/SKILL.md) | Powering a new board for the first time |
| [pcb-convergence-review](skills/pcb-convergence-review/SKILL.md) | Before release: at least 3 independent reviewers review blind, then against a checklist, until the last `min_loops` (at least 2) consecutive loops are clean on unchanged files |

**Claude Code:** this repo is a plugin (`.claude-plugin/plugin.json`). Or copy the `skills/` folders into `~/.claude/skills/` or your project's `.claude/skills/`.

**Other agents:** point them at [AGENTS.md](AGENTS.md) and the skill files. They are plain Markdown.

## Safety stance

[AGENTS.md](AGENTS.md) and the skills hold an agent to these rules:

- **Never place an order, upload to a fab or pay.** Prepare files and a preview checklist, then stop for a human.
- **Never change a battery, charger, protection or high-voltage circuit** without explicit human approval of that exact change.
- **Never hide a rule, add a DRC exclusion or lower a severity** to clear a failure.
- **Put each safety check in the same step as the risky action,** before it.
- **Take expected values from the netlist and datasheets (cite the page),** not from memory.
- **Stop at every bring-up gate.** Run `pcbkit gate` before the next phase and proceed only on exit 0 (`CHECKLIST COMPLETE`); both a FAIL (exit 1) and a could-not-run error (exit 2) stop the bring-up, and a named person still authorizes power.
- **No single model signs off a release.** At least 3 independent reviewers converge, blind and then on a checklist, until consecutive clean loops pass. One reviewer's CRITICAL or MAJOR finding, or safety domain FAIL/PARTIAL, blocks; a named person still signs off.
- **First power is current-limited,** from a bench supply (required by the assembly and bring-up skills, screened in written guides by `GL009`, and tracked in bring-up logs by `pcbkit gate`).

## Docs

- [Design review and release checklist](docs/design-review.md)
- [Assembly: factory and hand](docs/assembly.md)
- [Bring-up standard: ten phases and Gates 5A to 5F](docs/bringup-standard.md)
- [Convergence review: blind and checklist loops across models](docs/convergence-review.md)
- [Check reference](docs/checks.md)
- [Knowledge base: rules with sources and provenance](docs/knowledge.md)
- [Lessons from real builds](docs/lessons.md)
- [Survey of open-source AI PCB tools](docs/survey.md)

## How this fits with other tools

From the [survey](docs/survey.md) (December 2026):

- **To drive KiCad from an agent,** use an MCP server such as [KiCAD-MCP-Server](https://github.com/mixelpixx/KiCAD-MCP-Server) or [kicad-mcp-pro](https://github.com/oaslananka/kicad-mcp-pro).
- **For deep schematic, EMC and SPICE analysis,** use [kicad-happy](https://github.com/aklofas/kicad-happy). It works well alongside this kit.
- **For outputs and panels,** use [KiBot](https://github.com/INTI-CMNB/KiBot) and [KiKit](https://github.com/yaqwsx/KiKit). For the bench, [InteractiveHtmlBom](https://github.com/openscopeproject/InteractiveHtmlBom).
- **What was missing,** and what this kit adds: footprint checks against datasheet land patterns, a standalone BOM/CPL validator, a bring-up plan generated from the netlist with a gated log, a guide linter and shared safety rules for agents.

## Limits

- KiCad 6 to 9 board files (plus KiCad 5 module syntax and best-effort KiCad 10 support) and the kicadsexpr netlist. Other EDA tools are not read.
- `netlint` uses net names and reference prefixes. It finds likely problems, not all problems. A clean run is not a review.
- Pin specs are only as good as their transcription. Have a second person check each one.
- The demo board is unrouted and uses placeholder supplier codes.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). The most useful contributions are new rules from real failures, each with a small test case.

## License

MIT. See [LICENSE](LICENSE).
