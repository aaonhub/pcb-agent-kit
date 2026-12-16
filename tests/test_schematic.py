"""Tests for pcbkit schematic (top-level hierarchical layout, sheet order, inter-sheet wiring, reader aids)."""
from __future__ import annotations

import json
from pathlib import Path

from pcbkit.checks import schematic
from pcbkit.cli import main


def _sheet(name: str, page: int, x: float, y: float, w: float, h: float,
           pins: list[tuple[str, float, float, int]] | None = None) -> str:
    pin_lines = []
    for pname, px, py, ang in (pins or []):
        pin_lines.append(f'    (pin "{pname}" bidirectional (at {px} {py} {ang}))')
    pins_block = ("\n" + "\n".join(pin_lines)) if pin_lines else ""
    return (
        f'  (sheet (at {x} {y}) (size {w} {h})\n'
        f'    (property "Sheetname" "{name}" (at {x} {y - 1} 0))\n'
        f'    (property "Sheetfile" "{name}.kicad_sch" (at {x} {y + h + 1} 0)){pins_block}\n'
        f'    (instances (project "demo" (path "/root" (page "{page}"))))\n'
        f'  )'
    )


def _wire(x1: float, y1: float, x2: float, y2: float) -> str:
    return f'  (wire (pts (xy {x1} {y1}) (xy {x2} {y2})))'


def _build_good_a3() -> str:
    """Clean A3 hierarchical top-level schematic: power left-to-right across top, MCU centered, wired pins, aids."""
    sheets = [
        _sheet("power-in", 2, 20.0, 30.0, 60.0, 25.0, [("USB_DP", 80.0, 40.0, 0)]),
        _sheet("charger", 3, 110.0, 30.0, 60.0, 25.0, [("PGOOD", 170.0, 45.0, 0)]),
        _sheet("reg3v3", 4, 200.0, 30.0, 60.0, 25.0, []),
        _sheet("mcu", 5, 200.0, 80.0, 60.0, 60.0, [
            ("USB_DP", 200.0, 90.0, 180),
            ("PGOOD", 200.0, 100.0, 180),
            ("LCD_SCLK", 260.0, 95.0, 0),
        ]),
        _sheet("display", 6, 310.0, 80.0, 60.0, 30.0, [("LCD_SCLK", 310.0, 95.0, 180)]),
    ]
    wires = [
        # USB_DP: power-in (80,40) -> (80,90) -> mcu (200,90)
        _wire(80.0, 40.0, 80.0, 90.0),
        _wire(80.0, 90.0, 200.0, 90.0),
        # PGOOD: charger (170,45) -> (185,45) -> (185,100) -> mcu (200,100)
        _wire(170.0, 45.0, 185.0, 45.0),
        _wire(185.0, 45.0, 185.0, 100.0),
        _wire(185.0, 100.0, 200.0, 100.0),
        # LCD_SCLK: mcu (260,95) -> display (310,95)
        _wire(260.0, 95.0, 310.0, 95.0),
    ]
    aids = [
        '  (text "Board block diagram: power flows left to right across the top" (at 15 15 0))',
        '  (text "Rails (min / typ / max): +3V3 3.25/3.30/3.35 V" (at 200 220 0))',
        '  (polyline (pts (xy 80 42) (xy 110 42)))',
        '  (polyline (pts (xy 170 42) (xy 200 42)))',
    ]
    return '(kicad_sch (version 20250114) (paper "A3")\n' + "\n".join(sheets + wires + aids) + "\n)\n"


def _rules(rep, severities=("error", "warning")):
    return sorted({f.rule for f in rep.findings if f.severity in severities})


def test_clean_hierarchical_schematic_passes(tmp_path):
    sch = tmp_path / "board.kicad_sch"
    sch.write_text(_build_good_a3(), encoding="utf-8")
    rep = schematic.run(str(sch))
    assert rep.exit_code == 0
    assert rep.count("error") == 0 and rep.count("warning") == 0
    assert rep.summary["sheets"] == 5

    rep_ordered = schematic.run(str(sch), expected_order=["power-in", "charger", "reg3v3", "mcu", "display"])
    assert rep_ordered.exit_code == 0 and rep_ordered.count("error") == 0


def test_single_sheet_schematic_is_clean_unless_order_requested(tmp_path):
    sch = tmp_path / "flat.kicad_sch"
    sch.write_text('(kicad_sch (version 20250114) (paper "A4"))\n', encoding="utf-8")
    rep = schematic.run(str(sch))
    assert rep.exit_code == 0
    assert rep.count("error") == 0 and rep.count("warning") == 0
    assert any(f.rule == "SCH008" and f.severity == "info" for f in rep.findings)

    rep_ord = schematic.run(str(sch), expected_order=["power-in", "mcu"])
    assert rep_ord.exit_code == 1
    assert "SCH005" in _rules(rep_ord, ("error",))


def test_malformed_and_missing_schematics_exit_2(tmp_path):
    r_missing = schematic.run(str(tmp_path / "nope.kicad_sch"))
    assert r_missing.exit_code == 2 and r_missing.could_not_run
    assert "SCH000" in _rules(r_missing, ("error",))

    bad = tmp_path / "bad.kicad_sch"
    bad.write_text("(kicad_pcb (version 20241229))\n", encoding="utf-8")
    r_bad = schematic.run(str(bad))
    assert r_bad.exit_code == 2 and "SCH000" in _rules(r_bad, ("error",))

    broken = tmp_path / "broken.kicad_sch"
    broken.write_text("(kicad_sch (paper A3", encoding="utf-8")
    r_broken = schematic.run(str(broken))
    assert r_broken.exit_code == 2 and "SCH000" in _rules(r_broken, ("error",))


def test_overlapping_and_out_of_bounds_boxes_fail(tmp_path):
    sch = tmp_path / "overlap.kicad_sch"
    content = (
        '(kicad_sch (version 20250114) (paper "A3")\n'
        + _sheet("power-in", 2, 5.0, 20.0, 60.0, 25.0) + "\n"          # x=5 < 10 mm border -> SCH002
        + _sheet("charger", 3, 50.0, 20.0, 60.0, 25.0) + "\n"          # overlaps power-in -> SCH001
        + _sheet("display", 4, 310.0, 240.0, 80.0, 35.0) + "\n"        # overlaps A3 title block -> SCH002
        + '  (text "Block diagram rails" (at 15 15 0))\n'
        + '  (polyline (pts (xy 65 30) (xy 110 30)))\n'
        + ')\n'
    )
    sch.write_text(content, encoding="utf-8")
    rep = schematic.run(str(sch))
    assert rep.exit_code == 1
    assert {"SCH001", "SCH002"} <= set(_rules(rep, ("error",)))


def test_disconnected_floating_stubs_and_wire_short_fail(tmp_path):
    # Remove all connecting wires and replace with tiny floating stubs -> SCH003
    no_wires = "\n".join(ln for ln in _build_good_a3().splitlines() if not ln.lstrip().startswith("(wire "))
    sch = tmp_path / "stubs.kicad_sch"
    sch.write_text(no_wires + "\n", encoding="utf-8")
    rep = schematic.run(str(sch))
    assert rep.exit_code == 1
    assert "SCH003" in _rules(rep, ("error",))

    # Add a wire shorting USB_DP (200,90) directly to PGOOD (200,100) -> SCH004
    base = _build_good_a3()
    assert base.endswith("\n)\n")
    shorted = base[:-3] + "\n" + _wire(200.0, 90.0, 200.0, 100.0) + "\n)\n"
    sch_short = tmp_path / "short.kicad_sch"
    sch_short.write_text(shorted, encoding="utf-8")
    rep_s = schematic.run(str(sch_short))
    assert rep_s.exit_code == 1
    assert "SCH004" in _rules(rep_s, ("error",))


def test_pagination_order_and_backwards_power_flow_fail(tmp_path):
    # Swap power-in to the right of reg3v3 and after mcu in page order -> SCH006 + SCH005 (--order)
    content = (
        '(kicad_sch (version 20250114) (paper "A3")\n'
        + _sheet("reg3v3", 2, 20.0, 30.0, 60.0, 25.0) + "\n"
        + _sheet("mcu", 3, 120.0, 30.0, 60.0, 50.0) + "\n"
        + _sheet("power-in", 4, 240.0, 90.0, 60.0, 25.0) + "\n"
        + '  (text "Block diagram rails" (at 15 15 0))\n'
        + '  (polyline (pts (xy 80 40) (xy 120 40)))\n'
        + ')\n'
    )
    sch = tmp_path / "backwards.kicad_sch"
    sch.write_text(content, encoding="utf-8")
    rep = schematic.run(str(sch), expected_order=["power-in", "reg3v3", "mcu"])
    assert rep.exit_code == 1
    assert {"SCH005", "SCH006"} <= set(_rules(rep, ("error",)))

    # Duplicate page numbers -> SCH005
    dup = _build_good_a3().replace('(page "4")', '(page "3")')
    sch_dup = tmp_path / "dup_page.kicad_sch"
    sch_dup.write_text(dup, encoding="utf-8")
    rep_dup = schematic.run(str(sch_dup))
    assert rep_dup.exit_code == 1
    assert "SCH005" in _rules(rep_dup, ("error",))


def test_cramped_shelf_pack_and_missing_reader_aids_warn(tmp_path):
    # Auto-packed single narrow column on A3 with right-only pin stubs and zero reader aids/arrows
    content = (
        '(kicad_sch (version 20250114) (paper "A3")\n'
        + _sheet("power-in", 2, 20.0, 30.0, 38.0, 18.0, [("USB_DP", 58.0, 35.0, 0)]) + "\n"
        + _sheet("charger", 3, 20.0, 55.0, 38.0, 18.0, [("PGOOD", 58.0, 60.0, 0)]) + "\n"
        + _sheet("mcu", 4, 20.0, 80.0, 38.0, 25.0, [("USB_DP", 58.0, 85.0, 0), ("PGOOD", 58.0, 90.0, 0), ("LCD", 58.0, 95.0, 0)]) + "\n"
        + _sheet("display", 5, 20.0, 115.0, 38.0, 18.0, [("LCD", 58.0, 120.0, 0)]) + "\n"
        + ')\n'
    )
    sch = tmp_path / "autopack.kicad_sch"
    sch.write_text(content, encoding="utf-8")
    rep = schematic.run(str(sch))
    assert rep.exit_code == 1
    assert "SCH003" in _rules(rep, ("error",))
    assert "SCH006" in _rules(rep, ("error",))
    assert {"SCH007", "SCH008"} <= set(_rules(rep, ("warning",)))


def test_cli_schematic_and_review_integration(tmp_path, capsys):
    proj = tmp_path / "proj"
    proj.mkdir()
    sch = proj / "board.kicad_sch"
    sch.write_text(_build_good_a3(), encoding="utf-8")

    rc = main(["schematic", str(sch), "--order", "power-in,charger,reg3v3,mcu,display", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["check"] == "schematic" and data["errors"] == 0 and data["warnings"] == 0

    out = tmp_path / "out"
    rc_rev = main(["review", str(proj), "--out", str(out), "--json"])
    assert rc_rev == 0
    rev_data = json.loads(capsys.readouterr().out)
    assert any(r["check"] == "schematic" and r["errors"] == 0 for r in rev_data["reports"])
    assert (out / "schematic.json").is_file()
