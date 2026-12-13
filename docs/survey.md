# Survey: open-source AI tools for PCB design, review, assembly and bring-up

**Snapshot: 2026-12-12.** This is the prior-art review behind this kit. Most projects help an AI agent *create or edit* a board. Few help it *check* a board against datasheets, the factory files or the bench. Almost none treat bring-up as structured data.

## Where pcb-agent-kit fits

| Need | Best existing open tool | What this kit adds |
|---|---|---|
| Drive KiCad from an agent | [KiCAD-MCP-Server](https://github.com/mixelpixx/KiCAD-MCP-Server), [Konnect](https://github.com/mixelpixx/Konnect), [kicad-mcp-pro](https://github.com/oaslananka/kicad-mcp-pro) | Nothing. Use those. pcbkit only reads files |
| Deep schematic, EMC and SPICE analysis | [kicad-happy](https://github.com/aklofas/kicad-happy) | Nothing. Use it alongside |
| Footprint vs datasheet land pattern | none found | `pcbkit footprint` with pin specs that name mirror and rotation errors |
| BOM / CPL / board consistency | GUI plugins ([kicad-jlcpcb-tools](https://github.com/Bouni/kicad-jlcpcb-tools)) and rotation databases | `pcbkit bom`: standalone, scriptable, reports DNP leaks, value and package drift, supplier-code copy errors, position and side errors |
| Bring-up plan from the netlist | none found (prose checklists only) | `pcbkit bringup`: rails, isolated nodes, divider ranges, CC and bus checks, with a TOML log and `pcbkit gate` |
| Check a written build guide | none found | `pcbkit guide`: safety-gate order linter |
| Agent safety rules for hardware | a few human gates before ordering ([pcb-skill](https://github.com/daishuge/pcb-skill), kicad-mcp-pro) | Skills that put each safety check inside its step and never let an agent order, power or connect a battery on its own |

Method: GitHub search (`gh search repos`, partly rate-limited), web search and `gh repo view` for stars, licence and last push. Commercial products: the sites resolve, the features are vendor claims and not verified. Papers: abstracts read only. "Not found" does not prove absence.

## 1. KiCad MCP servers and AI-in-KiCad plugins

| Name | What it does | Licence | Stars | Last push | Notes |
|---|---|---|---|---|---|
| [aklofas/kicad-happy](https://github.com/aklofas/kicad-happy) | Claude Code / Codex skills: schematic and PCB analysis, EMC pre-compliance, SPICE, datasheets, sourcing (DigiKey, Mouser, LCSC, element14), fab prep for JLCPCB and PCBWay, bring-up notes | MIT | 2012 | 2026-12-12 | The broadest skill pack. Analysis-centred |
| [mixelpixx/KiCAD-MCP-Server](https://github.com/mixelpixx/KiCAD-MCP-Server) | MCP server that lets an LLM drive KiCad | MIT | 3901 | 2026-12-07 | Most popular |
| [mixelpixx/Konnect](https://github.com/mixelpixx/Konnect) | Native KiCad 10 plugin, Rust, 217 tools | AGPL-3.0 | 1467 | 2026-11-02 | Issue #518 documents a CPL rotation-matching gap |
| [lamaalrajih/kicad-mcp](https://github.com/lamaalrajih/kicad-mcp) | MCP: project, BOM and DRC analysis, mostly read-only | MIT | 543 | 2025-10-17 | Stale |
| [oaslananka/kicad-mcp-pro](https://github.com/oaslananka/kicad-mcp-pro) | MCP: ERC/DRC, DFM, BOM, human-gated release, CPL rotation service | AGPL-3.0 | 297 | 2026-12-12 | Closest to a gated release model |
| [Seeed-Studio/kicad-mcp-server](https://github.com/Seeed-Studio/kicad-mcp-server) | MCP: analysis, pin-level tracing, editing | no licence file | 247 | 2026-10-22 | Reuse rights unclear |
| [claynicholson/copper-kicad-mcp](https://github.com/claynicholson/copper-kicad-mcp) | MCP: schematic, LCSC parts, routing, ERC/DRC, JLCPCB files | MIT | 149 | 2026-12-04 | End-to-end attempt |
| [salitronic/eda-agent](https://github.com/salitronic/eda-agent) | EDA agent via MCP | Apache-2.0 | 477 | 2026-12-12 | Scope not examined |
| [blwfish/kicad-mcp](https://github.com/blwfish/kicad-mcp) | MCP, 71 tools | MIT | 34 | 2026-12-12 | Small, active |
| [palginpav/tracewise](https://github.com/palginpav/tracewise) | Datasheet-grounded schematic review, AI place and route | Apache-2.0 | 1 | 2026-06-24 | Early |
| [rjwalters/kicad-tools](https://github.com/rjwalters/kicad-tools) | Python tools to parse and edit KiCad files, CPL rotation logic | MIT | 82 | 2026-12-12 | |
| [drandyhaas/KiCadRoutingTools](https://github.com/drandyhaas/KiCadRoutingTools) | Python/Rust routing and placement | MIT | 958 | 2026-12-12 | Algorithmic, not LLM |
| Others: [kicad-mcp-python](https://github.com/Finerestaurant/kicad-mcp-python), [kicad-llm-plugin](https://github.com/jasiek/kicad-llm-plugin), [Kicad_LLM_Integration](https://github.com/jfalvarez1/Kicad_LLM_Integration), [pcbcraft-gpl](https://github.com/tangency-labs/pcbcraft-gpl) | small or stale | | | | |

## 2. Code-first and AI-native EDA

| Name | What it does | Licence | Stars | Last push | Notes |
|---|---|---|---|---|---|
| [atopile/atopile](https://github.com/atopile/atopile) | Declarative `.ato` language for boards. Ships agent files in the repo | MIT | 4181 | 2026-10-14 | Diff-able source suits agents |
| [mawildoer/atopile-agent-skill](https://github.com/mawildoer/atopile-agent-skill) | SKILL.md + MCP bridge for atopile | MIT | 11 | 2026-06-25 | Good model of a language skill |
| [tscircuit/tscircuit](https://github.com/tscircuit/tscircuit) | Electronics in TypeScript/React, CircuitJSON | MIT | 3167 | 2026-12-12 | |
| [devbisme/skidl](https://github.com/devbisme/skidl) | Python circuits to KiCad netlists | MIT | 1757 | 2026-11-09 | No built-in AI |
| [circuit-synth/circuit-synth](https://github.com/circuit-synth/circuit-synth) | Python circuits with Claude Code | MIT | 301 | 2026-03-08 | Quiet |
| [JITx-Inc/jitx-skills](https://github.com/JITx-Inc/jitx-skills) | Agent skills for JITX (commercial core) | NOASSERTION | 21 | 2026-12-12 | |
| [Diode663/kicad-claude-skills](https://github.com/Diode663/kicad-claude-skills) | Skills that generate KiCad files and verify them with kicad-cli | MIT | 2 | 2026-11-12 | The verify-with-CLI loop is the right pattern |

Commercial (vendor claims, not verified): [Flux](https://www.flux.ai) (browser ECAD with an AI agent), [Quilter](https://www.quilter.ai) and [DeepPCB](https://www.deeppcb.ai) (AI placement and routing), [Celus](https://www.celus.io) and [Circuit Mind](https://www.circuitmind.io) (requirements to schematic and BOM), [Cadstrom](https://www.cadstrom.io) (continuous schematic validation with datasheet citations), [Diode Computers](https://www.diode.computer/) (AI plus engineers, design to manufacture). Anthropic also published a [write-up on Claude and electronics design](https://www.anthropic.com/research/claude-electronics-design).

## 3. KiCad automation that agents can call

| Name | What it does | Licence | Stars | Notes |
|---|---|---|---|---|
| [kicad-cli](https://docs.kicad.org/9.0/en/cli/cli.html) | Official CLI: ERC, DRC, netlist, Gerber, position files | GPL | n/a | The stable headless interface. pcbkit uses it |
| [KiBot](https://github.com/INTI-CMNB/KiBot) | YAML-driven outputs and checks | AGPL-3.0 | 768 | A deterministic release step. Agents can write its config |
| [KiKit](https://github.com/yaqwsx/KiKit) | Panelization and fab automation | MIT | 2087 | |
| [InteractiveHtmlBom](https://github.com/openscopeproject/InteractiveHtmlBom) | Interactive BOM for hand assembly | MIT | 4685 | Best bench aid |
| [kicad-jlcpcb-tools](https://github.com/Bouni/kicad-jlcpcb-tools) | JLCPCB BOM/CPL, LCSC parts, rotation database | MIT | 2187 | GUI plugin |
| [JLC2KiCad_lib](https://github.com/TousstNicolas/JLC2KiCad_lib), [easyeda2kicad.py](https://github.com/uPesy/easyeda2kicad.py) | Import LCSC/EasyEDA parts | MIT / AGPL-3.0 | 497 / 1808 | Imported footprints are not checked against the datasheet. Pin specs close that gap |
| [kicad-python](https://docs.kicad.org/kicad-python/) | Official IPC API bindings (KiCad 9+) | MIT | n/a | Needs a running KiCad. Use kicad-cli for exports |

## 4. Agent skills and plugins for hardware

| Name | What it does | Licence | Stars | Notes |
|---|---|---|---|---|
| [daishuge/pcb-skill](https://github.com/daishuge/pcb-skill) | Idea to orderable PCB in EasyEDA Pro over MCP. Stops at the payment page | MIT | 197 | Good human gate before purchase |
| [jackwang988/kicad-pcb-ai-workflow](https://github.com/jackwang988/kicad-pcb-ai-workflow) | KiCad skill with datasheet checks, review, DFX/NPI gates (Chinese) | MIT | 35 | Gate-based |
| [SPREsxm/claude-pcb-designer](https://github.com/SPREsxm/claude-pcb-designer) | Design, review, calculations, DFM, fab release | MIT | 30 | Broad |
| [cjf00787/hardware-design-skill](https://github.com/cjf00787/hardware-design-skill) | Design docs with datasheet page citations | MIT | 5 | Citation discipline |
| Others: [specs-to-pcb](https://github.com/bluzername/specs-to-pcb), [Claude-pcb-design-skill](https://github.com/Maxpeng59/Claude-pcb-design-skill), [jlceda-pcb-ai-workflow](https://github.com/jackwang988/jlceda-pcb-ai-workflow) | small | | | |

## 5. Research and benchmarks

| Work | Topic | Notes |
|---|---|---|
| [CircuitLM](https://arxiv.org/abs/2601.04505) ([code](https://github.com/Khandakar227/circuitlm)) | Multi-agent prompt to CircuitJSON schematic, grounded in a pinout database | Pinout grounding is the useful idea |
| [Masala-CHAI](https://arxiv.org/abs/2411.14299) | Schematic image to SPICE netlist dataset | Analog IC style |
| [OmniSch](https://arxiv.org/abs/2604.00270) | 1,854 real PCB schematics, image to connectivity benchmark | |
| [PCB-QA](https://arxiv.org/abs/2606.23704) | Q&A dataset on PCB design | Knowledge, not tool use |
| [PCBWorld](https://arxiv.org/abs/2607.05915) | Engine-grounded PCB design benchmark environment | Closest to agent evaluation |
| [PCBRouteAgent](https://arxiv.org/abs/2611.08175) | LLM agents for routing. They struggle on large boards | Routing only |
| [AnalogCoder](https://github.com/laiyao1/AnalogCoder) | LLM code generation for analog circuits | Not board design |

No benchmark found measures whether an agent finds seeded design errors in a real project (wrong pull-up, pin swap, missing decoupling, mirrored footprint) or how many false alarms it raises. The two demo boards in [examples/demo-board](../examples/demo-board) are a small start: one clean, one with planted bugs and an expected-findings test.

## 6. Bring-up and first article

| Resource | Format | Notes |
|---|---|---|
| [Westlake-Systems/hardware-checklists](https://github.com/Westlake-Systems/hardware-checklists) | Printable checklists, CC-BY-4.0 | The only openly licensed bring-up checklist repo found |
| [NVIDIA Jetson bring-up checklists](https://docs.nvidia.com/jetson/archives/r36.5/DeveloperGuide/HR/JetsonModuleAdaptationAndBringUp/Checklists.html) | Vendor web page | Jetson-specific |
| Blog checklists ([lanpdt](https://lanpdt.com/board-bring-up/), [hubble](https://hubble.com/community/guides/hardware-bring-up-checklist-what-to-test-before-writing-firmware/), [chipverify](https://chipverify.com/post-silicon-validation/bring-up-checklist)) | Prose | Same sequence: inspect, unpowered resistance, current-limited power, clocks and reset, one peripheral at a time, log per board |

No tool found derives a bring-up plan (rails, expected values, test points, pass/fail) from a netlist, or records bench readings in a structured log that gates the next phase.

## 7. Gaps

1. **Structured bring-up.** Every resource is prose. Nothing links netlist to measurements. *pcbkit bringup and gate start on this.*
2. **Bench results back into design.** No open tool takes bench readings and localizes a fault against the netlist.
3. **Footprint vs datasheet.** Importers create footprints with no independent check. *pcbkit footprint starts on this.*
4. **Rotation corrections as a shared, tested dataset.** Several diverging copies exist, with reported matching bugs.
5. **Review-quality benchmarks.** Nothing measures how many real errors an agent finds and how many false alarms it raises.
6. **Cross-tool agreement.** About a dozen MCP servers overlap with no shared schema or conformance tests.
7. **Safety and human gates.** Only a few projects gate ordering. None gates powering, battery connection or rework.
8. **Assembly feedback.** AI work on inspection covers bare-board defect images, not the link from design to assembled board.
