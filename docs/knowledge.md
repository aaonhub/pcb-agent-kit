# Knowledge base: design rules with sources

Each rule below has a short paraphrase, the number it uses, a source ID from [Sources](#sources) and a provenance tag. The last column names the rule ID when `pcbkit` checks it; "manual" means it stays a checklist item for a person or an agent reading the datasheet.

**Provenance tags.**

- **source**: the number or rule was read on the cited page or section.
- **snippet**: only a search-result summary was read. IPC standards are sold, so IPC numbers come from public summaries.
- **heuristic**: no source gives the number (or the kit added a conservative bound/derivation). It is a rule of thumb, and the check message says so.

Compound tags (e.g. `source; limit heuristic`, `snippet; derived`) separate a read/snippet rule from a kit-added threshold or derivation. A rule marked snippet or heuristic is never reported as a standard. Most of those checks are warnings or info.

**Scope.** Vendor rules hold for the named chip only. Read the datasheet of the part you use; it wins over this page. Where a source below is a rolling web edition (such as Espressif S1–S3), cite the exact versioned datasheet or hardware design guidelines PDF revision and page for release sign-off.

## Schematic

**ESP32 and ESP32-S3 strapping pins.**

| Rule | Number | Source | Provenance | Check |
|---|---|---|---|---|
| Classic ESP32 strapping pins are GPIO0, GPIO2, GPIO5, MTDI (GPIO12) and MTDO (GPIO15) | 5 pins | S1 rule 1 | source | NL015 (GPIO0, 2, 12) |
| Normal boot needs GPIO0 high; download boot needs GPIO0 and GPIO2 low. Fit a pull-up on GPIO0 | GPIO0 = 1 | S1 rule 2 | source | NL015 |
| A large capacitor on GPIO0 can force download mode | over 1 µF | S1 rule 3 | source; limit heuristic | NL015 |
| Strap levels must hold for a while after EN rises | at least 3 ms | S1 rule 4 | source | manual |
| MTDI high at reset selects 1.8 V for VDD_SDIO; a 3.3 V flash then fails | MTDI = 0 for 3.3 V | S1 rule 5 | source | NL015 (pull-up only); flash voltage manual |
| ESP32-S3 download boot needs GPIO0 and GPIO46 low; GPIO45 selects VDD_SPI voltage (0 = 3.3 V, 1 = 1.8 V); GPIO3 selects JTAG source when eFuse-enabled | GPIO46, GPIO45 default low | S3 rules 1, 4 | source | NL015 (GPIO46, GPIO45) |
| The flash voltage must match VDD_SPI (3.3 V default, 1.8 V when strapped or fused) | 3.3 V or 1.8 V | S3 rule 4 | source | manual |

**ESP32 power and reset.**

| Rule | Number | Source | Provenance | Check |
|---|---|---|---|---|
| EN (CHIP_PU) gets an RC delay and must never float or be tied to GND; use a supervisor for slow or battery supplies | 10 kΩ, 1 µF (tSTBL >= 50 µs) | S1 rule 6, S3 rule 2 | source | NL016 (100 nF floor and R range heuristic) |
| Bulk capacitance where the 3.3 V supply enters the chip | at least 10 µF per supply net | S1 rule 7 | source | NL016 (classic ESP32) |
| 0.1 µF at each digital VDD3P3 pin; 10 µF plus 1 µF and an LC filter on the analog supply | 0.1 µF, 10 µF | S1 rule 7 | source | NL002 (presence only); values manual |
| Supply capacity | 3.3 V, at least 500 mA | S1 rule 10 | source | manual |
| VDD_SPI decoupling on the S3 | 0.1 µF and 1 µF | S3 rule 4 | source | manual |

**Crystals.**

| Rule | Number | Source | Provenance | Check |
|---|---|---|---|---|
| A Pierce crystal needs a load capacitor from each pin to ground, normally equal values | C1 = C2 | S5 p12-13 | source | NL017 |
| Load capacitance is CL = C1*C2/(C1+C2) + Cstray, so each capacitor is 2*(CL - Cstray) | formula | S5 p12-13 | source | NL017 |
| Stray capacitance used in vendor examples | 3 pF (RP2040), 5 pF (ST) | S4 p11, S5 p13 | source | NL017 assumes 3 pF |
| Computed CL should match the crystal's CL | within min(2 pF, 20% of CL) | S5 | heuristic | NL017 |
| A load capacitor over 100 pF is a wrong part or wrong net | 100 pF | none | heuristic | NL017 |
| Oscillator gain margin: gm / gmcrit | above 5 | S5 p13 | source | manual |
| Drive level stays under the crystal limit; add a series resistor if not | datasheet | S5 p14-16 | source | manual |
| RP2040 crystal: 12 MHz, CL 10 pF, two 15 pF caps, 1 kΩ series at 3.3 V IOVDD | 15 pF, 1 kΩ | S4 p11 | source | NL017 (caps); series R manual |
| ESP32 crystal: 40 MHz within ±10 ppm; reserve a series 0 Ω footprint | ±10 ppm | S1 rule 8 | source | manual |

**Regulators and power.**

| Rule | Number | Source | Provenance | Check |
|---|---|---|---|---|
| Every IC power pin has a capacitor to ground | at least one | S1, S4 p8-9 | source | NL002 |
| RP2040 core regulator: a ceramic at VREG_IN and VREG_OUT | 1 µF each | S4 p9 | source | NL002 (presence); value manual |
| An LDO output always has at least the datasheet minimum capacitance | datasheet (10 µF for 1117 family, 1 µF heuristic for other listed LDOs, 0.1 µF generic floor) | S29 p2-3 | source; floor heuristic | NL018 |
| Older PMOS or PNP LDOs need output ESR inside a window; very low ESR ceramics can ring | example 0.1-20 Ω at 2.2 µF | S29 p2-3 | source | manual |
| A switcher's input ceramic is mandatory and sits next to VIN and PGND | 0.1-0.47 µF on fast parts | S7 p2 | source | NL018 (presence + 0.1 µF floor heuristic); placement manual |
| A buck switcher's output capacitor sits after the inductor; in a boost or inverting switcher it sits after the rectifier diode or high-side switch (never shunt across the high-dV/dt switch node) | datasheet | S6 p2 | source | NL018 (buck inductor, boost/inverting diode, SEPIC) |
| Adjustable regulator feedback divider present and ground-referenced FB not grounded (fixed-output ties FB to VOUT; floating-reference parts such as LM317 regulate VOUT − VADJ = Vref via a VOUT–ADJ–GND divider — never tie ADJ straight to VOUT; grounding ADJ directly sets VOUT ≈ Vref ≈ 1.25 V) | n/a | part datasheet (S29/S30 context) | heuristic | NL006 (existing) |
| Load-step test: step within the regulator and load's rated current/voltage envelope; four rings or fewer suggests enough phase margin; abort immediately if overshoot/undershoot approaches downstream abs-max or UVLO limits | 4 rings (bounded within rated load and voltage limits) | S29 p4 | source; safety bounds heuristic | manual (bring-up) |

**USB and interfaces.**

| Rule | Number | Source | Provenance | Check |
|---|---|---|---|---|
| A USB-C sink has its own Rd from each CC pin to ground; never share one resistor | 5.1 kΩ | S11 rule 1 | snippet | NL005 (existing) |
| A source sets Rp to the current it offers (5 V or 3.3 V rail only; never pull CC to >5.5 V) | 5 V (4.75-5.5 V): 56k ±20%, 22k ±5%, 10k ±5%; 3.3 V ±5% (3.135-3.465 V): 36k ±20%, 12k ±5%, 4.7k ±5% | S11 rule 2 | snippet | NL005 (Rp values, rail voltage and CC1/CC2 consistency) |
| Rd and Rp on one CC pin make a divider; a dual-role port needs a controller | n/a | S11 | snippet; derived | NL005 |
| RP2040 USB data lines get series resistors close to the chip; pull-ups are internal | 27 Ω | S4 p12 | source | NL019 |
| ESP32-S3 USB data lines (GPIO19, GPIO20) when wired to USB: start with series resistors near the chip (confirm 22–33 Ω vs 0 Ω placeholder against your module revision, since the on-chip FS PHY includes internal termination) | 22 or 33 Ω (check revision) | S3 rule 3 | source | NL019 (info on USB-connected pins) |
| ESD capacitance on USB data lines | under 20 pF full speed, under 4 pF high speed | S10 SLVAF82 p3, p5 | source | manual (BOM lookup); NL004 checks that an ESD part exists |
| ESD working voltage (VRWM >= max operating voltage including positive supply tolerance) | >= 3.3 V on data; >= 5.5 V on 5 V VBUS (or >= 1.05–1.10× max negotiated PD voltage on USB-C PD, e.g. 9–48 V) | S10 SLVAF82 p3, p5 | source; PD margin heuristic | manual |
| I2C pull-up range: Rp(min) = (Vcc - VOL)/IOL, Rp(max) = tr/(0.8473*Cb); if Rp(min) > Rp(max), switch to a slower I2C speed grade (relaxing tr), lower Cb, use higher-drive buffers, or split the bus | Sm/Fm: VOL 0.4 V at 3 mA (Vcc > 2 V) or 0.2*Vcc at 2 mA (Vcc <= 2 V); Fm+: 20 mA sink | S8 p3, S9 p44, p50-51 | source | NL008 (presence, shorts <= 10 Ω, polarity, Sm/Fm 3 mA Rp(min) to 25 kΩ); Fm+ 20 mA and exact Cb sizing manual |
| I2C rise time and bus capacitance limits (Sm / Fm / Fm+) | 1000/300/120 ns; 400/400/550 pF (Fm+ requires 20 mA drivers) | S8 p3, S9 p44, p51 | source | manual |
| One set of I2C pull-ups per bus | n/a | S9 | heuristic (derived from Rp(min)) | manual |
| Single-cell charger TS pin must connect to the pack NTC for hot/cold charge cutoff (0–45/60 °C). Replacing the NTC with a fixed 10 kΩ resistor to VSS (BQ2407x) disables all cell-temperature sensing — never treat them as interchangeable and never charge a lithium cell below 0 °C. Use a fixed resistor only when the pack has no NTC AND independent hardware thermal cutoff protects the cell (or, strictly for attended bench tests only, measure cell/ambient temperature directly and stop immediately if temperature exits 0–45 °C; never leave unattended) | 10 kΩ NTC (BQ2407x); fixed 10 kΩ disables temperature protection; 0–45 °C hard charge window | S30 p9, p35 | source; bench-stop limit heuristic | NL007 (existing) |
| Charger OUT, SYS, PMID and BAT bypass | 4.7-47 µF (BQ2407x) | S30 p8 | source | NL018 (presence + 4.7 µF floor on BQ2407x, 0.1 µF generic); exact value manual |

## Layout

| Rule | Number | Source | Provenance | Check |
|---|---|---|---|---|
| On a 4-layer ESP32 board, layer 2 is an unbroken ground plane with no signals | n/a | S2 rule 1 | source | manual |
| ESP32 exposed pad joins ground through many vias | at least 9 | S2 rule 2 | source | manual |
| Crystal away from the clock pin, no vias on clock lines, nothing under the crystal | 2.7 mm (Espressif) | S2 rule 3 | source; ESP32 only | manual |
| Crystal close to the MCU, guard ring, keep fast signals away | "as close as possible" | S5 p45 | source | manual |
| ESP32 power trace widths; two vias when a main supply changes layer | 25, 20, 12-15 mil | S2 rule 5 | source; ESP32 only | manual |
| Generic power trace width | 15 mil per A minimum (S6); 12 mil per A at 1 oz, 7 mil per A at 2 oz (S7) | S6 p2, S7 p11 | source; the two disagree | manual |
| About one via per 200 mA when current changes layer | 200 mA | S6 p2 | source | manual |
| Decoupling capacitor close to its pin | 3 mm | none | heuristic | manual |
| Switcher input cap next to VIN and PGND; feedback trace away from the inductor | "as close as possible" | S6 p2, S7 p13 | source | manual |
| RF trace 50 Ω, constant width, no vias; antenna keep-out | 15 mm clearance | S2 rules 4, 7 | source | manual |
| RP2040 USB pair 90 Ω differential over unbroken ground | 90 Ω | S4 p12 | source | manual |
| TVS near the connector, no stub, no via before it, ground via at its ground pin | qualitative; 5 mm and 2 mm are heuristics | S10 SLVA680A p4-7 | source; numbers heuristic | manual |
| Fast signals never cross a gap or slot in their reference plane; add a ground via at each layer change | n/a | S22, S24 | snippet / source | manual |
| Series terminator placement near the driver; terminate when trace length reaches critical length | resistor <= 200 mil from driver; terminate if length (in) >= rise time (ns) | S24 (Olney) | source; rules of thumb | manual |
| Tombstoning: both pads of a small two-pad part match in size, shape and copper connection | over 10% area or dimension difference flagged | S17 rule 2 | snippet; 10% threshold heuristic | FP018 |
| A pad in a pour next to a pad on a trace gets thermal spokes on the pour side | n/a | S17 rule 3 | snippet | FP018 |
| Trace widths on the two pads stay close | within about 50% (check uses 2:1 summed width) | S17 rule 4 | snippet; 2:1 heuristic | FP018 |
| Equal via counts per pad; no via in one pad only | n/a | S17 rule 5 | snippet | FP018 |
| Through-hole pads that are hand-soldered use thermal relief to copper pours | n/a | S17 rule 3, S18 | snippet | FP019 |
| Conductor spacing by voltage (IPC-2221 Table 6-1, B1 internal / B2 external uncoated) | 0-30 V: 0.05 / 0.1 mm; 31-100 V: 0.1 / 0.6 mm | S14 | snippet (public summaries) | manual |

## DFM and assembly

| Rule | Number | Source | Provenance | Check |
|---|---|---|---|---|
| Stencil area ratio = opening area / wall area | at least 0.66 | S15 rules 1, 5 | snippet | FP015 |
| Stencil aspect ratio = aperture width / foil thickness | at least 1.5 | S15 rule 2 | snippet | FP015 |
| Area ratio 0.56-0.66 needs an electropolished or coated foil | 0.56 | S15 rule 3 | snippet | FP015 (named in the message) |
| Exposed pad paste coverage | 80% or less | existing kit rule | heuristic | FP014 (existing) |
| At least 2 global fiducials, far apart on a diagonal; 3 in an L preferred | 2, 3 preferred | S16 rule 1 | snippet | FP016 |
| PCBWay: 3 fiducials in an L on every populated side, 1-3 mm, clear area 2x radius | 3 | S16 rule 5 | source | FP016 (count) |
| One fiducial size per set | n/a | S16 rule 4 | source | FP016 |
| Fiducial distance from the board edge | JLCPCB 3.35 mm, PCBWay 5 mm | S16 rules 5, 7 | source | FP017 |
| Fine-pitch parts (0.5 mm or less) get two local fiducials | 0.5 mm | S16 rule 3 | snippet | manual |
| Fiducial mask opening | twice the pad (JLCPCB) | S16 rule 7 | source | manual |
| JLCPCB trace and space, drill, annular ring | 5 mil (1-2 layers), 0.2 mm, ring disputed | S18 rules 1-2 | snippet | manual (KiCad DRC) |
| PCBWay trace and space, drill, via ring, legend | 4 mil, 0.15 mm, 0.15 mm, 0.8 mm text | S18 rules 5-7 | source; table flattened | manual (KiCad DRC) |
| Solder mask bridge between pads | JLCPCB about 0.2 mm; Seeed 3 mil | S18 rules 3, 10 | snippet / source | manual |
| Panel rails and tooling holes | rails 3-5 mm or more; holes 2 mm | S16 rules 5-7 | source | manual |
| Every placed part is in both BOM and CPL, DNP handled the same way | 100% | S18 | snippet | BOM002, CPL002, CPL015 (existing) |
| Polarized parts checked in the assembler preview (IPC-A-610 is a paywalled general acceptability reference, not the source of the preview step) | n/a | S18 (assembler practice); S14 (general reference) | snippet | CPL007 (existing) |

## Bring-up

All rules here are consensus from S26 to S28 and were read as snippets. The kit's [bring-up standard](bringup-standard.md) turns them into gated steps.

| Rule | Number | Source | Provenance | Check |
|---|---|---|---|---|
| Inspect polarity, bridges and missing parts under magnification before power | n/a | S26-S28 | snippet | GL003 (guide text); manual |
| Measure each rail to ground with power off after bulk caps finish charging (reading stabilizes); stop below 10 Ω default or the rail's schematic-verified minimum in `bringup-plan.md` | >= 10 Ω default (or schematic-verified low-Z minimum) | S26-S28 | snippet; threshold heuristic | GL005, GL007; `pcbkit bringup` plan |
| First power from a current-limited bench supply: choose the limit from expected startup/inrush demand while staying below the safe fault current of the weakest trace/part (110–120% for well-known steady idle; 1.5–2x only when startup inrush requires it) | 110-120% (low inrush) or 1.5-2x (startup margin), capped at safe fault current | S26-S28 | snippet; criteria heuristic | GL009 |
| With PSU output off, pre-set nominal voltage, verify supply polarity and active current limit before enabling (ramp voltage slowly only on circuits with no RC-POR minimum slew or switcher sub-UVLO latch-up risk); cut power at once if current climbs, a rail voltage exceeds its safe ceiling, or a part heats | n/a | S26-S28 | snippet | GL016 |
| Record expected and measured value per rail | n/a | S26-S28 | snippet | GL013, `pcbkit gate` |
| Staged population on a first prototype | n/a | S26-S28 | snippet | manual |
| Check clock and reset waveforms before firmware | n/a | S26-S28 | snippet | manual |
| Test points on every rail, reset, boot and debug line | at least 1 per rail | S28 | snippet | NL011 (rails) |

## Courses and guides

These are entry points for learning. No rule above comes from them unless the Sources list says so; this page copies none of their content.

- **Phil's Lab** (YouTube channel and paid courses): KiCad mixed-signal board design from part choice to manufacturing files, and an advanced digital hardware course (stack-up, DDR, USB, power). Good for a first 4-layer board walked through end to end. See S20.
- **FEDEVEL Academy (Robert Feranec)**: paid courses on high-speed layout (DDR3, PCIe, Ethernet), EMC and power integrity, some by guest instructors. Good for a step up to dense, fast boards. See S21.
- **Contextual Electronics**: a library of project courses from beginner (reading a schematic, soldering, first board) to complex radio boards. Good for structured practice with a community. See S23.
- **Rick Hartley**: talks on grounding and return paths. Good for understanding why plane gaps and splits cause noise and EMI. Only summaries were read. See S22.
- **Eric Bogatin and Barry Olney**: Bogatin's interviews and books explain return paths and crosstalk; Olney's I-Connect007 column "High-speed Rules of Thumb" (21 Nov 2024) gives quick sizing rules for termination and spacing. Note the author: that column is Olney's, not Bogatin's. See S24.
- **Altium Academy and Altium Resources**: free articles and talks on layout and EMC; useful whatever tool you use. See S25.

## Sources

Status says how much was read: **read** (the page or PDF text), **snippet** (search summary only), **catalog** (course list only).

| ID | Title | Author or vendor | Doc number or revision | URL | Status |
|---|---|---|---|---|---|
| S1 | ESP32 Hardware Design Guidelines: schematic checklist | Espressif | rolling `"latest"` web edition (unversioned HTML snapshot; verify against versioned chip PDF for release sign-off) | https://docs.espressif.com/projects/esp-hardware-design-guidelines/en/latest/esp32/schematic-checklist.html | read |
| S2 | ESP32 Hardware Design Guidelines: PCB layout design | Espressif | rolling `"latest"` web edition (unversioned HTML snapshot; verify against versioned chip PDF for release sign-off) | https://docs.espressif.com/projects/esp-hardware-design-guidelines/en/latest/esp32/pcb-layout-design.html | read |
| S3 | ESP32-S3 Hardware Design Guidelines: schematic checklist | Espressif | rolling `"latest"` web edition (unversioned HTML snapshot; verify against versioned chip PDF for release sign-off) | https://docs.espressif.com/projects/esp-hardware-design-guidelines/en/latest/esp32s3/schematic-checklist.html | read |
| S4 | Hardware design with RP2040 | Raspberry Pi Ltd | RP-008279-DS | https://datasheets.raspberrypi.com/rp2040/hardware-design-with-rp2040.pdf | read (page numbers are PDF pages) |
| S5 | AN2867 Oscillator design guide for STM8AF/AL/S, STM32 MCUs and MPUs | STMicroelectronics | AN2867 Rev 25 | https://www.st.com/resource/en/application_note/an2867-oscillator-design-guide-for-stm8afals-stm32-mcus-and-mpus-stmicroelectronics.pdf | read |
| S6 | AN-1149 Layout Guidelines for Switching Power Supplies | Texas Instruments | SNVA021C (2013) | https://www.ti.com/lit/an/snva021c/snva021c.pdf | read |
| S7 | AN-1229 SIMPLE SWITCHER PCB Layout Guidelines | Texas Instruments | SNVA054C (2013) | https://ti.com/lit/pdf/snva054 | read |
| S8 | I2C Bus Pullup Resistor Calculation | Texas Instruments | SLVA689A | https://www.ti.com/lit/pdf/slva689 | read |
| S9 | I2C-bus specification and user manual | NXP | UM10204 Rev 7.0 (1 Oct 2021); read from a public mirror | https://www.nxp.com/docs/en/user-guide/UM10204.pdf | read (mirror) |
| S10 | ESD and Surge Protection for USB Interfaces; ESD Protection Layout Guide | Texas Instruments | SLVAF82, SLVA680A | https://www.ti.com/lit/pdf/slvaf82, https://ti.com/lit/pdf/slva680 | read |
| S11 | USB Type-C CC termination (TPS25820/21, TPS25854 datasheets; SLYY228); cross-checked with Infineon and Microchip pages | Texas Instruments, Infineon, Microchip | SLVSE24C, SLYY228 | https://www.ti.com/document-viewer/lit/html/SLYY228/GUID-C6316E72-9C60-4A51-BB26-AA2ABD8095B1, https://community.infineon.com/t5/Knowledge-Base-Articles/Termination-Resistors-Required-for-the-USB-Type-C-Connector/ta-p/253544, https://developerhelp.microchip.com/xwiki/bin/view/applications/usb/typec-features/cc-vconn-signals | snippet |
| S12 | USB Type-C Cable and Connector Specification | USB-IF | Release 2.4 | https://www.usb.org/document-library/usb-type-cr-cable-and-connector-specification-release-24 | not read; no rule taken |
| S13 | Grounding and ground-bounce articles; STM32F4 hardware getting started | Analog Devices; STMicroelectronics | AN4488 | https://www.analog.com/en/resources/technical-articles/successful-pcb-grounding-with-mixedsignal-chips--follow-the-path-of-least-impedance.html, https://www.st.com/resource/en/application_note/an4488-getting-started-with-stm32f4xx-mcu-hardware-development-stmicroelectronics.pdf | snippet; no rule taken |
| S14 | IPC-2221 conductor spacing (Table 6-1, via public summaries); IPC-A-610 assembly acceptability (paywalled, general reference only) | IPC (summaries by Sierra Circuits and Altair) | IPC-2221, IPC-A-610 | https://www.protoexpress.com/blog/ipc-2221-circuit-board-design, https://help.altair.com/pollex/topics/pollex/verification/dfe_ipc_material_r.htm | snippet (standards are sold) |
| S15 | Stencil aperture design: area ratio and aspect ratio (IPC-7525) | JLCPCB | IPC-7525 | https://jlcpcb.com/blog/stencil-aperture-design-geometry-area-ratio-tips | snippet |
| S16 | Fiducial guidance; PCBWay panel and fiducial page; JLCPCB edge rails and fiducials | PCBWay, JLCPCB, Cadence, Advanced Circuits, Altium | web pages | https://www.pcbway.com/helpcenter/design_instruction/PCB_Panelization__Breakaway_Rails__Fiducial_Marks__Tooling_Holes.html, https://www.pcbway.com/pcb_prototype/Panel_Requirements_for_Assembly.html, https://jlcpcb.com/help/article/how-to-add-edge-rails-fiducials-for-pcb-assembly-order, https://jlcpcb.com/blog/fiducial-marks | vendor pages read; generic pages snippet |
| S17 | Tombstoning and pad thermal balance | Autodesk, Cadence, GlobalSpec white paper | web pages | https://www.autodesk.com/products/fusion-360/blog/what-is-pcb-tombstoning/, https://resources.pcb.cadence.com/blog/the-designer-s-guide-to-pcb-solder-defects-2, https://www.globalspec.com/Suntron/ref/FinalTombstone0402Whitepaper.pdf | snippet |
| S18 | Fab capabilities and solder mask design | JLCPCB, PCBWay, Seeed Studio | web pages | https://jlcpcb.com/capabilities/pcb-capabilities, https://www.pcbway.com/capabilities.html, https://www.seeedstudio.com/blog/2017/05/23/solder-mask-design/ | PCBWay and Seeed blog read; JLCPCB snippet |
| S19 | KiCad documentation | KiCad project | current | https://docs.kicad.org/ | reference for the file format |
| S20 | Phil's Lab courses | Phil's Lab | course outlines | https://phils-lab.net/courses | catalog |
| S21 | FEDEVEL Academy | FEDEVEL (Robert Feranec) | course catalog | https://academy.fedevel.com | catalog |
| S22 | Grounding talks, via summaries | Rick Hartley (Autodesk blog, IPC deck) | IPC E14&S03-02 | https://www.autodesk.com/products/eagle/blog/8-pcb-grounding-rules/ | snippet |
| S23 | Contextual Electronics courses | Contextual Electronics | course library | https://contextualelectronics.com/courses/ | catalog |
| S24 | EMI tips interview (AltiumLive 2022); "High-speed Rules of Thumb" | Eric Bogatin (interview); Barry Olney (column) | I-Connect007 article 130628; column of 21 Nov 2024 | https://iconnect007.com/ | read (search the site by title) |
| S25 | Common PCB layout mistakes that cause EMC failures (keynote) | Altium | AltiumLive 2022 | https://resources.altium.com/p/keynote-common-pcb-layout-mistakes-cause-emc-compliance-failures-altiumlive-2022 | snippet |
| S26 | Expert tips: safely powering your new PCB the first time | Altium | web article | https://resources.altium.com/p/expert-tips-safely-powering-your-new-pcb-first-time | snippet |
| S27 | The definitive guide to PCB bring-up; bring-up inspection checklist | Cadence | web articles | https://resources.pcb.cadence.com/blog/the-definitive-guide-to-pcb-bring-up | snippet |
| S28 | Board bring-up; safe smoke testing; first power-on troubleshooting | Circuit Cellar, Applied EE notebook, JLCPCB, element14 | web articles | https://circuitcellar.com/resources/quickbits/board-bring-up/, https://applied-ee.github.io/ee-notebook/docs/design-development/prototyping-and-bring-up/safe-smoke-testing, https://jlcpcb.com/help/article/pcba-first-power-on-troubleshooting | snippet |
| S29 | ESR, Stability, and the LDO Regulator | Texas Instruments | SLVA115A (rev Feb 2020) | https://www.ti.com/lit/pdf/slva115 | read |
| S30 | BQ24072/3/4/5/9 single-cell charger datasheet | Texas Instruments | SLUS810N (Oct 2021) | https://www.ti.com/lit/ds/symlink/bq24074.pdf | read |

**Open points.** The JLCPCB annular ring figure (0.075, 0.13 or 0.25 mm) and the IPC-2221 B3 spacing column disagree between pages; check live before you use them. Nordic nRF52 and MacroFab pages could not be read, so no rule comes from them. Sources S1–S3 were read from Espressif's rolling `latest` web pages (no pinned revision number); release reviews must cite the exact versioned datasheet / hardware-design PDF for the chip revision on the board.

**Known limitations of automated knowledge-base checks.**
- **ESP32 families, placement and flash voltage:** NL015 and NL016 cover classic ESP32 and ESP32-S3 only; other Espressif families (S2, C3, C6, H2, P4) emit a coverage `info` notice because their strapping tables differ. Netlist checks cannot verify physical power-entry/per-pin decoupling placement, fitted flash voltage (3.3 V vs 1.8 V), or eFuse overrides — confirm those against the schematic and datasheet. NL016's 10 µF bulk check applies to classic ESP32 (`S1 rule 7`); ESP32-S3 checks `VDD_SPI` decoupling (`S3 rule 4`) when present.
- **Crystal prefix and stray capacitance:** NL017 checks passive crystals with `Y`, `X`, `XTAL` or `XT` designators and assumes 3 pF stray capacitance unless a `Cstray` field is provided.
- **Regulator capacitance floors:** NL018 enforces presence and family-aware nominal floors (`10 µF` on 1117-family LDO outputs, `4.7 µF` on BQ2407x charger outputs, `1 µF` heuristic on other listed LDO outputs, `0.1 µF` floor on inputs/generic regulators); DC-bias derating, ESR stability windows, and physical placement must still be checked against the part datasheet.
- **Unfilled zones and thermal comparisons:** When a `.kicad_pcb` contains refilled `(filled_polygon ...)` contours, FP018/FP019 evaluate actual filled copper (detecting thermal-relief knockouts via filled halo copper); a zone with zero `filled_polygon` contours is treated as unfilled and falls back to zone outlines minus top-level and footprint-embedded copper-pour keepouts and higher-priority foreign-net zones (island removal and DRC clearance moats require refilling zones in KiCad; `KC004` flags zones with no saved fill). FP018 compares exiting track widths when both pads carry tracks (thermal-zone and via-in-pad imbalances are checked by their dedicated sub-checks). Custom-shape paste apertures emit an `info` notice in FP015 for manual fab stencil review.
