#!/usr/bin/env python3
"""Generate the demo boards in examples/demo-board/{good,buggy}.

The demo is a small USB-C board: USB-C input, ESD array, adjustable LDO to 3.3 V,
a 24 MHz oscillator, an I2C header, a status LED and test points. It is unrouted.
It exists to show every pcbkit check on files that look like real KiCad output.

The "buggy" variant plants the mistakes that the checks exist to catch:

  * Y1 oscillator footprint drawn from the bottom-view drawing (mirrored top-bottom)
  * C1 (VBUS input capacitor) missing, so U1 and U2 have no decoupling on VBUS
  * R2 (CC2 5.1k pull-down) missing, so a C-to-C charger gives no power on one plug orientation
  * BOM lists R9, which is DNP on the board
  * BOM gives R3 as 10k, the board says 100k (output would be 3.3 V -> 0.6 V)
  * BOM reuses one LCSC code for two different values
  * CPL moves C4 by 2 mm and gives U1 a 45 degree rotation
  * R6 pulls the LDO's EN up to +3V3, the rail the LDO itself makes, so it can never start

Run:  python3 tools/gen_demo.py   (writes into examples/demo-board/)
"""
from __future__ import annotations

import csv
import uuid
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "examples" / "demo-board"
NS = uuid.UUID("6f1d2a3c-0000-4000-8000-00000000d3e0")


def uid(*parts) -> str:
    return str(uuid.uuid5(NS, "/".join(map(str, parts))))


# ---------------------------------------------------------------- land patterns
# Each pad: (number, x, y, w, h, kind, layers)
SMD_F = ("F.Cu", "F.Paste", "F.Mask")


def two_pad(pitch: float, w: float, h: float):
    return [("1", -pitch / 2, 0, w, h, "smd", SMD_F), ("2", pitch / 2, 0, w, h, "smd", SMD_F)]


R0402 = two_pad(0.96, 0.56, 0.62)
C0603 = two_pad(1.55, 0.90, 0.95)
SOT23_5 = [(n, x, y, 1.325, 0.6, "smd", SMD_F) for n, x, y in
           [("1", -1.1375, -0.95), ("2", -1.1375, 0), ("3", -1.1375, 0.95), ("4", 1.1375, 0.95), ("5", 1.1375, -0.95)]]
SOT23_6 = [(n, x, y, 1.325, 0.6, "smd", SMD_F) for n, x, y in
           [("1", -1.1375, -0.95), ("2", -1.1375, 0), ("3", -1.1375, 0.95),
            ("4", 1.1375, 0.95), ("5", 1.1375, 0), ("6", 1.1375, -0.95)]]
# 2.5 x 2.0 mm oscillator, datasheet TOP VIEW: pin 1 lower-left, counter-clockwise (KiCad +Y is down).
OSC_TOP = [("1", -0.85, 0.65), ("2", 0.85, 0.65), ("3", 0.85, -0.65), ("4", -0.85, -0.65)]
OSC2520 = [(n, x, y, 1.0, 0.9, "smd", SMD_F) for n, x, y in OSC_TOP]
OSC2520_BOTTOM_VIEW = [(n, x, -y, 1.0, 0.9, "smd", SMD_F) for n, x, y in OSC_TOP]  # the classic mistake
USBC = [(n, x, -3.0, w, 1.1, "smd", SMD_F) for n, x, w in
        [("A1", -3.25, 0.6), ("A4", -2.45, 0.6), ("A5", -1.25, 0.3), ("A6", -0.25, 0.3),
         ("A7", 0.25, 0.3), ("B5", 1.75, 0.3), ("B4", 2.45, 0.6), ("B1", 3.25, 0.6)]]
USBC += [("S1", -4.3, 0, 1.0, 2.0, "smd", SMD_F), ("S1", 4.3, 0, 1.0, 2.0, "smd", SMD_F)]
HDR4 = [(str(i + 1), 0, i * 2.54, 1.7, 1.7, "thru_hole", ("*.Cu", "*.Mask")) for i in range(4)]
TP = [("1", 0, 0, 1.0, 1.0, "smd", ("F.Cu", "F.Mask"))]

# ---------------------------------------------------------------- parts
# ref: value, footprint lib id, pads, (x, y, rot), LCSC, MPN, symbol, {pin: (net, pinfunction, pintype)}, dnp
P = "passive"
PARTS = {
    "J1": ("USB_C_Receptacle", "demo:USB_C_Receptacle_Simplified", USBC, (105.5, 112.5, 90), "CDEMO101", "USB4105-GF-A",
           "Connector:USB_C_Receptacle_USB2.0",
           {"A1": ("GND", "GND", P), "B1": ("GND", "GND", P), "S1": ("GND", "SHIELD", P),
            "A4": ("VBUS", "VBUS", P), "B4": ("VBUS", "VBUS", P),
            "A5": ("CC1", "CC1", "bidirectional"), "B5": ("CC2", "CC2", "bidirectional"),
            "A6": ("USB_DP", "D+", "bidirectional"), "A7": ("USB_DN", "D-", "bidirectional")}),
    "R1": ("5.1k", "Resistor_SMD:R_0402_1005Metric", R0402, (110.0, 106.0, 0), "CDEMO201", "RC0402FR-075K1L",
           "Device:R", {"1": ("CC1", "", P), "2": ("GND", "", P)}),
    "R2": ("5.1k", "Resistor_SMD:R_0402_1005Metric", R0402, (110.0, 108.0, 0), "CDEMO201", "RC0402FR-075K1L",
           "Device:R", {"1": ("CC2", "", P), "2": ("GND", "", P)}),
    "U2": ("USBLC6-2SC6", "Package_TO_SOT_SMD:SOT-23-6", SOT23_6, (111.0, 116.0, 0), "CDEMO301", "USBLC6-2SC6",
           "Power_Protection:USBLC6-2SC6",
           {"1": ("USB_DP", "I/O1", P), "2": ("GND", "GND", "power_in"), "3": ("USB_DN", "I/O2", P),
            "4": ("USB_DN", "I/O2", P), "5": ("VBUS", "VBUS", "power_in"), "6": ("USB_DP", "I/O1", P)}),
    "C1": ("10uF", "Capacitor_SMD:C_0603_1608Metric", C0603, (116.0, 106.0, 0), "CDEMO401", "CL10A106KP8NNNC",
           "Device:C", {"1": ("VBUS", "", P), "2": ("GND", "", P)}),
    "U1": ("TLV75801PDBV", "Package_TO_SOT_SMD:SOT-23-5", SOT23_5, (120.0, 110.0, 0), "CDEMO501", "TLV75801PDBVR",
           "Regulator_Linear:TLV75801PDBV",
           {"1": ("VBUS", "IN", "power_in"), "2": ("GND", "GND", "power_in"), "3": ("LDO_EN", "EN", "input"),
            "4": ("LDO_FB", "FB", "input"), "5": ("+3V3", "OUT", "power_out")}),
    "R6": ("100k", "Resistor_SMD:R_0402_1005Metric", R0402, (117.0, 113.0, 0), "CDEMO202", "RC0402FR-07100KL",
           "Device:R", {"1": ("VBUS", "", P), "2": ("LDO_EN", "", P)}),
    "R9": ("0R", "Resistor_SMD:R_0402_1005Metric", R0402, (117.0, 115.0, 0), "CDEMO205", "RC0402JR-070RL",
           "Device:R", {"1": ("LDO_EN", "", P), "2": ("GND", "", P)}, True),
    "R3": ("100k", "Resistor_SMD:R_0402_1005Metric", R0402, (124.0, 108.0, 0), "CDEMO202", "RC0402FR-07100KL",
           "Device:R", {"1": ("+3V3", "", P), "2": ("LDO_FB", "", P)}),
    "R4": ("20k", "Resistor_SMD:R_0402_1005Metric", R0402, (124.0, 110.0, 0), "CDEMO203", "RC0402FR-0720KL",
           "Device:R", {"1": ("LDO_FB", "", P), "2": ("GND", "", P)}),
    "C2": ("10uF", "Capacitor_SMD:C_0603_1608Metric", C0603, (124.0, 113.0, 0), "CDEMO401", "CL10A106KP8NNNC",
           "Device:C", {"1": ("+3V3", "", P), "2": ("GND", "", P)}),
    "Y1": ("24MHz", "demo:Oscillator_SMD_2520-4Pin_2.5x2.0mm", OSC2520, (130.0, 108.0, 0), "CDEMO601",
           "SIT8008BI-12-33E-24.000000", "Oscillator:SiT8008-XX",
           {"1": ("+3V3", "OE", "input"), "2": ("GND", "GND", "power_in"), "3": ("CLK_24M", "OUT", "output"),
            "4": ("+3V3", "VDD", "power_in")}),
    "C4": ("100nF", "Capacitor_SMD:C_0603_1608Metric", C0603, (130.0, 111.0, 0), "CDEMO402", "CL10B104KB8NNNC",
           "Device:C", {"1": ("+3V3", "", P), "2": ("GND", "", P)}),
    "J2": ("I2C_CLK", "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical", HDR4, (136.0, 105.0, 0),
           "", "PH-1x04-2.54", "Connector_Generic:Conn_01x04",
           {"1": ("+3V3", "Pin_1", P), "2": ("I2C_SDA", "Pin_2", P), "3": ("I2C_SCL", "Pin_3", P),
            "4": ("CLK_24M", "Pin_4", P)}),
    "R7": ("4.7k", "Resistor_SMD:R_0402_1005Metric", R0402, (132.0, 114.0, 0), "CDEMO204", "RC0402FR-074K7L",
           "Device:R", {"1": ("+3V3", "", P), "2": ("I2C_SDA", "", P)}),
    "R8": ("4.7k", "Resistor_SMD:R_0402_1005Metric", R0402, (132.0, 116.0, 0), "CDEMO204", "RC0402FR-074K7L",
           "Device:R", {"1": ("+3V3", "", P), "2": ("I2C_SCL", "", P)}),
    "R5": ("1k", "Resistor_SMD:R_0402_1005Metric", R0402, (120.0, 118.0, 0), "CDEMO206", "RC0402FR-071KL",
           "Device:R", {"1": ("+3V3", "", P), "2": ("LED_A", "", P)}),
    "D1": ("GREEN", "LED_SMD:LED_0603_1608Metric", C0603, (124.0, 118.0, 0), "CDEMO701", "LTST-C191KGKT",
           "Device:LED", {"1": ("GND", "K", P), "2": ("LED_A", "A", P)}),
    "TP1": ("VBUS", "TestPoint:TestPoint_Pad_D1.0mm", TP, (114.0, 120.0, 0), "", "", "Connector:TestPoint",
            {"1": ("VBUS", "1", P)}),
    "TP2": ("+3V3", "TestPoint:TestPoint_Pad_D1.0mm", TP, (128.0, 120.0, 0), "", "", "Connector:TestPoint",
            {"1": ("+3V3", "1", P)}),
    "TP3": ("GND", "TestPoint:TestPoint_Pad_D1.0mm", TP, (134.0, 120.0, 0), "", "", "Connector:TestPoint",
            {"1": ("GND", "1", P)}),
}
# J2 pin 4 doubles as GND on the real header in many designs; here it brings the clock out for a scope probe.
NO_BOM = {"TP1", "TP2", "TP3"}


def variant(buggy: bool) -> dict:
    parts = {k: list(v) + ([False] if len(v) == 8 else []) for k, v in PARTS.items()}
    if buggy:
        parts["Y1"][2] = OSC2520_BOTTOM_VIEW
        del parts["C1"], parts["R2"]
        parts["R6"][7] = {**parts["R6"][7], "1": ("+3V3", "", "passive")}
    return parts


# ---------------------------------------------------------------- writers
FONT = '(effects (font (size 1 1) (thickness 0.15)))'


def pcb_text(parts: dict, title: str) -> str:
    nets = sorted({pin[0] for p in parts.values() for pin in p[7].values()})
    net_id = {n: i + 1 for i, n in enumerate(nets)}
    out = ['(kicad_pcb (version 20240108) (generator "pcbkit_gen_demo") (generator_version "8.0")',
           '  (general (thickness 1.6) (legacy_teardrops no))', '  (paper "A4")',
           f'  (title_block (title "{title}") (rev "A") (comment 1 "Generated by tools/gen_demo.py. Unrouted demo."))',
           '  (layers', '    (0 "F.Cu" signal) (31 "B.Cu" signal)',
           '    (32 "B.Adhes" user "B.Adhesive") (33 "F.Adhes" user "F.Adhesive")',
           '    (34 "B.Paste" user) (35 "F.Paste" user)',
           '    (36 "B.SilkS" user "B.Silkscreen") (37 "F.SilkS" user "F.Silkscreen")',
           '    (38 "B.Mask" user) (39 "F.Mask" user)',
           '    (40 "Dwgs.User" user "User.Drawings") (41 "Cmts.User" user "User.Comments")',
           '    (42 "Eco1.User" user "User.Eco1") (43 "Eco2.User" user "User.Eco2")',
           '    (44 "Edge.Cuts" user) (45 "Margin" user)',
           '    (46 "B.CrtYd" user "B.Courtyard") (47 "F.CrtYd" user "F.Courtyard")',
           '    (48 "B.Fab" user) (49 "F.Fab" user)', '  )',
           '  (setup (pad_to_mask_clearance 0) (allow_soldermask_bridges_in_footprints no))',
           '  (net 0 "")']
    out += [f'  (net {net_id[n]} "{n}")' for n in nets]
    for ref, (value, lib, pads, (x, y, rot), lcsc, mpn, sym, pins, dnp) in parts.items():
        attrs = "smd" if any(p[5] == "smd" for p in pads) and not any(p[5] == "thru_hole" for p in pads) else "through_hole"
        extra = (" exclude_from_bom" if ref in NO_BOM else "") + (" dnp" if dnp else "")
        out.append(f'  (footprint "{lib}" (layer "F.Cu") (uuid "{uid(title, ref)}") (at {x} {y} {rot})')
        out.append(f'    (property "Reference" "{ref}" (at 0 -2 {rot}) (layer "F.Fab") (uuid "{uid(title, ref, "r")}") {FONT})')
        out.append(f'    (property "Value" "{value}" (at 0 2 {rot}) (layer "F.Fab") (uuid "{uid(title, ref, "v")}") {FONT})')
        for k, v in (("LCSC", lcsc), ("MPN", mpn)):
            if v:
                out.append(f'    (property "{k}" "{v}" (at 0 0 {rot}) (layer "F.Fab") hide (uuid "{uid(title, ref, k)}") {FONT})')
        out.append(f'    (attr {attrs}{extra})')
        xs = [p[1] for p in pads]
        ys = [p[2] for p in pads]
        cx0, cx1 = min(xs) - 1, max(xs) + 1
        cy0, cy1 = min(ys) - 1, max(ys) + 1
        out.append(f'    (fp_rect (start {cx0:.3f} {cy0:.3f}) (end {cx1:.3f} {cy1:.3f}) (stroke (width 0.05) (type default)) '
                   f'(fill none) (layer "F.CrtYd") (uuid "{uid(title, ref, "crt")}"))')
        for i, (num, px, py, w, h, kind, layers) in enumerate(pads):
            net, func, ptype = pins.get(num, ("", "", P))
            shape = "circle" if lib.startswith("TestPoint") else ("rect" if kind == "thru_hole" and num == "1" else "roundrect")
            if kind == "thru_hole" and num != "1":
                shape = "circle"
            drill = " (drill 1.0)" if kind == "thru_hole" else ""
            rr = " (roundrect_rratio 0.25)" if shape == "roundrect" else ""
            netp = f' (net {net_id[net]} "{net}")' if net else ""
            fn = f' (pinfunction "{func}")' if func else ""
            lay = " ".join(f'"{l}"' for l in layers)
            out.append(f'    (pad "{num}" {kind} {shape} (at {px:g} {py:g} {rot}) (size {w:g} {h:g}){drill} (layers {lay}){rr}'
                       f'{netp}{fn} (pintype "{ptype}") (uuid "{uid(title, ref, "pad", i)}"))')
        out.append('  )')
    out.append(f'  (gr_rect (start 100 100) (end 140 124) (stroke (width 0.1) (type default)) (fill none) '
               f'(layer "Edge.Cuts") (uuid "{uid(title, "edge")}"))')
    out.append(')')
    return "\n".join(out) + "\n"


def net_text(parts: dict, title: str) -> str:
    out = ['(export (version "E")', f'  (design (source "{title}.kicad_sch") (tool "pcbkit gen_demo"))', '  (components']
    for ref, (value, lib, pads, at, lcsc, mpn, sym, pins, dnp) in parts.items():
        lib_name, part = sym.split(":")
        fields = "".join(f' (field (name "{k}") "{v}")' for k, v in (("LCSC", lcsc), ("MPN", mpn)) if v)
        props = ' (property (name "dnp"))' if dnp else ""
        out.append(f'    (comp (ref "{ref}") (value "{value}") (footprint "{lib}") (fields{fields}) '
                   f'(libsource (lib "{lib_name}") (part "{part}") (description "")){props} '
                   f'(sheetpath (names "/") (tstamps "/")) (tstamps "{uid(title, ref)}"))')
    out.append('  )')
    out.append('  (nets')
    nets: dict[str, list] = {}
    for ref, p in parts.items():
        for pin, (net, func, ptype) in p[7].items():
            nets.setdefault(net, []).append((ref, pin, func, ptype))
    for i, (net, nodes) in enumerate(sorted(nets.items()), 1):
        out.append(f'    (net (code "{i}") (name "{net}") (class "Default")')
        for ref, pin, func, ptype in nodes:
            fn = f' (pinfunction "{func}")' if func else ""
            out.append(f'      (node (ref "{ref}") (pin "{pin}"){fn} (pintype "{ptype}"))')
        out.append('    )')
    out.append('  )')
    out.append(')')
    return "\n".join(out) + "\n"


def write_bom(parts: dict, path: Path, buggy: bool) -> None:
    groups: dict[tuple, list] = {}
    for ref, (value, lib, pads, at, lcsc, mpn, sym, pins, dnp) in parts.items():
        if ref in NO_BOM or (dnp and not buggy):
            continue
        if buggy and ref == "R3":
            value = "10k"
        if buggy and ref in ("R7", "R8"):
            lcsc = "CDEMO201"  # same code as the 5.1k parts
        groups.setdefault((value, lib.split(":")[1], lcsc, mpn), []).append(ref)
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Comment", "Designator", "Footprint", "LCSC Part #", "MPN"])
        for (value, fp, lcsc, mpn), refs in groups.items():
            w.writerow([value, ",".join(refs), fp, lcsc, mpn])


def write_cpl(parts: dict, path: Path, buggy: bool) -> None:
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
        for ref, (value, lib, pads, (x, y, rot), *_rest) in parts.items():
            dnp = _rest[-1]
            if ref in NO_BOM or dnp:
                continue
            if buggy and ref == "C4":
                x += 2.0
            if buggy and ref == "U1":
                rot = 45
            # KiCad's position export puts +Y up, so board Y is negated.
            w.writerow([ref, f"{x:.4f}mm", f"{-y:.4f}mm", "Top", f"{rot:g}"])


PINSPEC = '''# Land patterns transcribed from datasheets, in the component's TOP view.
# pcbkit footprint compares these to the real pads and names the error if they are mirrored or rotated.

[[part]]
name = "2.5 x 2.0 mm 4-pad oscillator (SiT8008 class)"
refs = ["Y1"]
source = "Oscillator datasheet, recommended land pattern, TOP VIEW (pin 1 lower-left, counter-clockwise)"
view = "top"
tolerance_mm = 0.05
pads = [
  { number = "1", x = -0.85, y = 0.65, w = 1.0, h = 0.9, function = "OE", net = "+3V3" },
  { number = "2", x = 0.85, y = 0.65, w = 1.0, h = 0.9, function = "GND", net = "GND" },
  { number = "3", x = 0.85, y = -0.65, w = 1.0, h = 0.9, function = "OUT", net = "CLK_24M" },
  { number = "4", x = -0.85, y = -0.65, w = 1.0, h = 0.9, function = "VDD", net = "+3V3" },
]

[[part]]
name = "SOT-23-5 adjustable LDO"
refs = ["U1"]
source = "LDO datasheet, DBV package pin configuration, TOP VIEW"
view = "top"
pads = [
  { number = "1", x = -1.1375, y = -0.95, w = 1.325, h = 0.6, function = "IN" },
  { number = "2", x = -1.1375, y = 0.0, w = 1.325, h = 0.6, function = "GND" },
  { number = "3", x = -1.1375, y = 0.95, w = 1.325, h = 0.6, function = "EN" },
  { number = "4", x = 1.1375, y = 0.95, w = 1.325, h = 0.6, function = "FB" },
  { number = "5", x = 1.1375, y = -0.95, w = 1.325, h = 0.6, function = "OUT" },
]
'''


def main() -> None:
    for name, buggy in (("good", False), ("buggy", True)):
        d = OUT / name
        d.mkdir(parents=True, exist_ok=True)
        parts = variant(buggy)
        title = f"pcbkit-demo-{name}"
        (d / "demo.kicad_pcb").write_text(pcb_text(parts, title))
        (d / "demo.net").write_text(net_text(parts, title))
        write_bom(parts, d / "bom.csv", buggy)
        write_cpl(parts, d / "cpl.csv", buggy)
        (d / "pinspec.toml").write_text(PINSPEC)
        print(f"wrote {d}")


if __name__ == "__main__":
    main()
