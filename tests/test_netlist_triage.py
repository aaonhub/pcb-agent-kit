"""Loop-1 Area B triage regression tests (values, board, netlist, analysis, netlint, pinspec template)."""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from pcbkit import board as boardmod
from pcbkit.analysis import (
    _low_base,
    _pin_name,
    active_low,
    analyze,
    caps_to_ground,
    cathode_evidence,
    cold_start_effect,
    control_sources,
    is_battery_rail,
    power_tree,
)
from pcbkit.checks import footprint as fp_check
from pcbkit.checks import netlint
from pcbkit.netlist import Component, Netlist, Node, from_board, from_kicad_netlist
from pcbkit.values import chip_size, is_chassis, is_ground, looks_like_power, parse_value, rail_voltage, same_value

P = "passive"
PI, PO = "power_in", "power_out"


def make(parts: dict, dnp: tuple = ()) -> Netlist:
    """parts: ref -> (value, {pin: (net, function, type)})"""
    comps, nets = {}, {}
    for ref, (value, pins) in parts.items():
        comps[ref] = Component(ref, value, dnp=ref in dnp)
        for pin, (net, fn, typ) in pins.items():
            nets.setdefault(net, []).append(Node(ref, pin, fn, typ))
    return Netlist("inline", comps, nets)


def r(a: str, b: str, value: str = "100k"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def c(a: str, b: str = "GND", value: str = "10uF"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def rules(nl: Netlist, rule: str, severity: str | None = None):
    return [f for f in netlint.lint(nl).findings if f.rule == rule and (severity is None or f.severity == severity)]


# ---------------------------------------------------------------- 1. values.py
def test_battery_names_have_no_hardcoded_voltage():
    for name in ("VBAT", "BAT", "BAT+", "BATT", "VPACK", "VCELL", "PACK", "CELL"):
        assert rail_voltage(name) is None, name
    assert rail_voltage("VBUS") == pytest.approx(5.0)


def test_negative_rails_and_return_leads():
    for name, expected in (
        ("VNEG_5V", -5.0), ("VNEG_3V3", -3.3), ("VNEG5V", -5.0),
        ("VEE_12V", -12.0), ("VEE_-5V", -5.0), ("NEG_V3P3", -3.3), ("-V3P3", -3.3),
    ):
        assert rail_voltage(name) == pytest.approx(expected), name
    for neg_lead in ("BAT_N", "BATN", "BAT_M", "BAT_RET", "BAT_RTN", "BATT_NEG", "BAT-", "5V_RTN"):
        assert not looks_like_power(neg_lead), neg_lead
        assert rail_voltage(neg_lead) is None, neg_lead
    assert looks_like_power("BAT_POS")


def test_signal_prefixes_and_suffixes_are_not_power_rails():
    for sig in (
        "3V3_EN", "5V_EN", "12V_ADC", "MCU_V1P8_SENSE",
        "FB_3V3", "VFB_1V8", "EN_3V3", "NRST_1V8", "BOOT0_3V3", "SDA_3V3", "3V3_SDA", "DATA_5V", "PG_1V8",
        "PWREN", "PWRKEY", "VIN_UVLO", "BAT_LOW", "BAT_STATUS", "BAT_LEVEL",
        "BAT_THERMISTOR", "VBAT_MEASURE", "BAT_CHARGING", "BAT_ISENSE", "BAT_FULL",
    ):
        assert not looks_like_power(sig), sig
        assert rail_voltage(sig) is None, sig


def test_grounds_and_chassis_classification():
    for g in ("PGND1", "AGND_ADC", "DGND_MCU", "ISO_GND_1"):
        assert is_ground(g), g
        assert not is_chassis(g), g
    for ch in ("CHASSIS", "EARTH", "SHIELD", "USB_SHIELD"):
        assert is_ground(ch) and is_chassis(ch), ch


def test_trailing_r_ohms_unit_and_case_insensitive_ohms():
    assert same_value("10R", "10F", cls="C") is False
    assert same_value("100R", "100F", cls="C") is False
    assert same_value("10H", "10R", cls="L") is False
    assert same_value("5V", "5R") is False
    assert same_value("10 Ohms", "10F", cls="C") is False
    assert same_value("10 OHM", "10F", cls="C") is False
    assert same_value("10 Ohms", "10R", cls="R") is True


def test_commas_precision_rkm_fractions_ratings_and_chip_size():
    assert parse_value("0,047uF") == pytest.approx(47e-9)
    assert parse_value("0,100uF") == pytest.approx(100e-9)
    assert same_value("0,100uF", "100uF") is False
    assert parse_value("0,010R") == pytest.approx(0.01)
    assert parse_value("4,700k") is None
    assert parse_value("4k7,1%") == pytest.approx(4700)
    assert parse_value("10uF(25V)") == pytest.approx(10e-6)
    assert same_value("10uF(25V)", "10uF 50V") is False
    assert parse_value("4u700F") == pytest.approx(4.7e-6)
    assert parse_value("2n200F") == pytest.approx(2.2e-9)
    assert parse_value("1/2") is None
    assert same_value("1/2", "1") is None
    assert same_value("10k 1%", "10k 5%") is False
    assert same_value("10k 1%", "10k") is True
    assert same_value("10k 0.25W", "10k 0.1W") is False
    assert same_value("10k 1/4W", "10k 0.25W") is True
    assert chip_size("R_0603_1005Metric") is None
    assert chip_size("R_0402_1005Metric") == "0402"
    assert rail_voltage("+" + "9" * 500 + "V") is None


# ---------------------------------------------------------------- 2. board.py
def test_board_dnp_matches_netlist_and_empty_dnp_prop_is_fitted(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (net 0 "") (net 1 "GND")\n'
        '  (footprint "R_0402" (layer "F.Cu") (at 0 0) (property "Reference" "R1") (property "Value" "DNF")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "GND")))\n'
        '  (footprint "R_0402" (layer "F.Cu") (at 5 0) (property "Reference" "R2") (property "Value" "DO NOT FIT")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "GND")))\n'
        '  (footprint "R_0402" (layer "F.Cu") (at 10 0) (property "Reference" "R3") (property "Value" "10k")\n'
        '    (property "dnp" "")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "GND")))\n'
        '  (footprint "R_0402" (layer "F.Cu") (at 15 0) (property "Reference" "R4") (property "Value" "10k DNP")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "GND")))\n'
        '  (footprint "R_0402" (layer "F.Cu") (at 20 0) (property "Reference" "R5") (property "Value" "10k")\n'
        '    (property "Fitted" "No")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "GND")))\n'
        ')\n'
    )
    b = boardmod.load_board(p)
    by = b.by_ref()
    assert by["R1"].dnp and not by["R1"].in_bom and not by["R1"].in_pos
    assert by["R2"].dnp
    assert not by["R3"].dnp and by["R3"].in_bom and by["R3"].in_pos
    assert by["R4"].dnp and by["R5"].dnp


def test_board_numeric_pad_net_resolution_and_kicad10_digit_nets(tmp_path):
    p6 = tmp_path / "k9.kicad_pcb"
    p6.write_text(
        '(kicad_pcb (net 0 "") (net 5 "+3V3")\n'
        '  (footprint "R_0402" (layer "F.Cu") (at 0 0) (property "Reference" "R1") (property "Value" "10k")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net 5))\n'
        '    (pad "2" smd rect (at 1 0) (size 0.5 0.5) (layers "F.Cu") (net 0)))\n'
        ')\n'
    )
    b6 = boardmod.load_board(p6)
    assert [pad.net for pad in b6.by_ref()["R1"].pads] == ["+3V3", ""]

    p10 = tmp_path / "k10.kicad_pcb"
    p10.write_text(
        '(kicad_pcb\n'
        '  (footprint "R_0402" (layer "F.Cu") (at 0 0) (property "Reference" "R1") (property "Value" "10k")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net "12"))\n'
        '    (pad "2" smd rect (at 1 0) (size 0.5 0.5) (layers "F.Cu") (net "0")))\n'
        ')\n'
    )
    b10 = boardmod.load_board(p10)
    assert [pad.net for pad in b10.by_ref()["R1"].pads] == ["12", ""]


def test_board_pad_area_roundrect_custom_and_nonfinite_paste(tmp_path):
    p = tmp_path / "geom.kicad_pcb"
    p.write_text(
        '(kicad_pcb (net 0 "") (net 1 "GND")\n'
        '  (footprint "U1" (layer "F.Cu") (at 0 0) (property "Reference" "U1") (property "Value" "X")\n'
        '    (pad "1" smd roundrect (at 0 0) (size 2.0 2.0) (layers "F.Cu") (roundrect_rratio 0.25))\n'
        '    (pad "2" smd custom (at 5 0) (size 0.2 0.2) (layers "F.Cu")\n'
        '      (primitives (gr_poly (pts (xy 0 0) (xy 3 0) (xy 3 2) (xy 0 2))))))\n'
        ')\n'
    )
    b = boardmod.load_board(p)
    p1, p2 = b.by_ref()["U1"].pads
    assert p1.roundrect_rratio == pytest.approx(0.25)
    assert p1.area == pytest.approx(4.0 - (4 - math.pi) * 0.25)
    assert p2.primitives and p2.area == pytest.approx(6.03, rel=1e-3)

    bad = tmp_path / "bad.kicad_pcb"
    bad.write_text(
        '(kicad_pcb (setup (pad_to_paste_clearance nan))\n'
        '  (footprint "R" (layer "F.Cu") (at 0 0) (property "Reference" "R1") (property "Value" "10k"))\n'
        ')\n'
    )
    with pytest.raises(ValueError, match="non-finite"):
        boardmod.load_board(bad)


# ---------------------------------------------------------------- 3. netlist.py
def test_netlist_prefix_ohms_other_net_ground_order_and_dnp():
    assert Component("R_FB1", "10k").prefix == "R"
    assert Component("C_IN1", "10uF").prefix == "C"
    assert Component("U_LDO1", "AMS1117").prefix == "U"
    assert Component("R1", "100nF").ohms is None
    assert Component("RT1", "10k").ohms == pytest.approx(10e3)
    assert Component("R1", "10k", fields={"Sheetfile": "leds.kicad_sch"}).ident() == "10k  "

    shorted = make({"R1": ("10k", {"1": ("FB", "", P), "2": ("FB", "", P)})})
    assert shorted.other_net("R1", "FB") is None

    gnd_nl = make({
        "U1": ("A", {"1": ("GND", "", P), "2": ("GND", "", P)}),
        "U2": ("B", {str(i): ("ISO_GND", "", P) for i in range(1, 5)}),
        "J1": ("C", {str(i): ("CHASSIS", "", P) for i in range(1, 7)}),
    })
    assert gnd_nl.ground_nets() == ["GND", "ISO_GND", "CHASSIS"]


def test_netlist_validation_and_empty_nets_fail_closed(tmp_path):
    p_dup = tmp_path / "dup.net"
    p_dup.write_text(
        '(export (version "E") (components (comp (ref "R1") (value "10k"))) '
        '(nets (net (code "1") (name "A") (node (ref "R1") (pin "1"))) '
        '(net (code "2") (name "A") (node (ref "R1") (pin "2")))))'
    )
    with pytest.raises(ValueError, match="appears twice"):
        from_kicad_netlist(p_dup)

    p_unk = tmp_path / "unk.net"
    p_unk.write_text(
        '(export (version "E") (components (comp (ref "R1") (value "10k"))) '
        '(nets (net (code "1") (name "A") (node (ref "R99") (pin "1")))))'
    )
    with pytest.raises(ValueError, match="unknown component"):
        from_kicad_netlist(p_unk)

    p_empty = tmp_path / "empty_nets.net"
    p_empty.write_text('(export (version "E") (components (comp (ref "R1") (value "10k"))) (nets))')
    nl_empty = from_kicad_netlist(p_empty)
    rep = netlint.lint(nl_empty)
    assert rep.could_not_run and rep.exit_code == 2


def test_from_board_preserves_no_connect_and_avoids_tab_overwrite(tmp_path):
    p = tmp_path / "nc.kicad_pcb"
    p.write_text(
        '(kicad_pcb (net 0 "") (net 1 "GND") (net 2 "+5V") (net 3 "+3V3")\n'
        '  (footprint "SOT" (layer "F.Cu") (at 0 0) (property "Reference" "U1") (property "Value" "Buck")\n'
        '    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 2 "+5V") (pinfunction "VIN") (pintype "power_in"))\n'
        '    (pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu") (net 1 "GND") (pinfunction "GND") (pintype "power_in"))\n'
        '    (pad "2" smd rect (at 2 0) (size 2 2) (layers "F.Cu") (net 0 ""))\n'
        '    (pad "3" smd rect (at 3 0) (size 1 1) (layers "F.Cu") (net 0 "") (pinfunction "FB") (pintype "no_connect")))\n'
        ')\n'
    )
    nl = from_board(boardmod.load_board(p))
    assert nl.pins_of("U1")["2"] == "GND"
    assert "GND" in nl.nets_of("U1")
    assert any("no divider" in f.message for f in rules(nl, "NL006", "error"))


# ---------------------------------------------------------------- 4. analysis.py & netlint.py
def test_battery_classifiers_connectors_and_bare_nets():
    assert is_battery_rail("/USB_CHG_PWR/VBAT")
    assert not is_battery_rail("/BAT_SHEET/SCL")
    for bad in ("BAT_ENABLE", "VBAT_PGOOD", "BATN", "BAT_M", "BAT_THERMISTOR", "VBAT_MEASURE", "BAT_CHARGING", "BAT_ISENSE", "BAT_FULL"):
        assert not is_battery_rail(bad), bad

    nl = make({
        "J1": ("Mixed", {"1": ("VBAT", "", P), "2": ("GND", "", P), "3": ("USB_D-", "", P), "4": ("SPI_CS_N", "", P)}),
        "J2": ("NoReturn", {"1": ("VBAT2", "", P), "2": ("+5V", "", P)}),
        "TP1": ("TestPoint", {"1": ("VBAT_CELL2", "", P)}),
    })
    a = analyze(nl)
    j1 = next(b for b in a.battery if b["ref"] == "J1")
    assert j1["minus"] == ["2"]
    assert "VBAT_CELL2" in a.battery_bare
    nl010_warns = rules(nl, "NL010", "warning")
    assert any(f.ref == "J2" and "no pin on ground" in f.message for f in nl010_warns)
    assert any(f.net == "VBAT_CELL2" for f in nl010_warns)


def test_chassis_cap_and_cap_array_do_not_decouple():
    nl = make({
        "U1": ("MCU", {"1": ("+3V3", "VDD", PI), "2": ("GND", "GND", PI)}),
        "C1": c("+3V3", "CHASSIS", "100nF"),
        "C2": ("4x100nF", {"1": ("+3V3", "", P), "2": ("GND", "", P), "3": ("SIG1", "", P), "4": ("SIG2", "", P)}),
    })
    assert caps_to_ground(nl, "+3V3") == []
    assert [f.ref for f in rules(nl, "NL002", "error")] == ["U1"]


def test_intermediate_diode_direction_and_unloaded_midpoint_chain():
    nl = make({
        "J1": ("USB", {"1": ("VBUS", "", P), "2": ("GND", "", P)}),
        "F1": ("1A", {"1": ("VBUS", "", P), "2": ("MID_F", "", P)}),
        "D1": ("SS14", {"1": ("CHG_IN", "K", P), "2": ("MID_F", "A", P)}),
        "C1": c("CHG_IN", "GND", "10uF"),
        # Clamp diode from NRST anode to +3V3 cathode must NOT promote NRST to a rail
        "D2": ("BAT54", {"1": ("+3V3", "K", P), "2": ("NRST", "A", P)}),
        "C2": c("NRST", "GND", "100nF"),
        "U1": ("MCU", {"1": ("+3V3", "VDD", PI), "2": ("NRST", "NRST", "input"), "3": ("GND", "GND", PI)}),
        "C3": c("+3V3", "GND", "100nF"),
    })
    a = analyze(nl)
    assert "CHG_IN" in a.rails and "CHG_IN" in a.intermediate
    assert "NRST" not in a.rails
    assert any(f.net == "NRST" for f in rules(nl, "NL009", "warning"))


def test_nl006_safety_fixes_open_short_adj_multi_fb_negative_and_ff():
    # Open top resistor (unconnected far end) -> error
    open_top = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("FB", "FB", P), "3": ("GND", "GND", P), "4": ("+3V3", "VOUT", P)}),
        "R1": r("FB", "unconnected-(R1-Pad2)", "100k"), "R2": r("FB", "GND", "22k"),
    })
    assert any("leads to nothing" in f.message for f in rules(open_top, "NL006", "error"))
    assert any("none to an output" in f.message for f in rules(open_top, "NL006", "error"))

    # 0R bottom leg -> error (no ZeroDivisionError)
    short_bot = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("FB", "FB", P), "3": ("GND", "GND", P), "4": ("+3V3", "VOUT", P)}),
        "R1": r("+3V3", "FB", "100k"), "R2": r("FB", "GND", "0R"),
    })
    assert any("shorted to ground" in f.message for f in rules(short_bot, "NL006", "error"))

    # Ground-referenced LDO with ADJ grounded -> error
    adj_gnd = make({
        "U1": ("LT1963A", {"1": ("+5V", "IN", P), "2": ("+3V3", "OUT", P), "3": ("GND", "GND", P), "4": ("GND", "ADJ", P)}),
    })
    assert [f.ref for f in rules(adj_gnd, "NL006", "error")] == ["U1"]

    # Two regulators sharing one FB net -> error
    shared_fb = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("FB", "FB", P), "3": ("GND", "GND", P), "4": ("+3V3", "VOUT", P)}),
        "U2": ("Buck", {"1": ("VIN", "VIN", P), "2": ("FB", "FB", P), "3": ("GND", "GND", P), "4": ("+1V8", "VOUT", P)}),
        "R1": r("+3V3", "FB", "100k"), "R2": r("FB", "GND", "22k"),
    })
    assert any("multiple regulators" in f.message for f in rules(shared_fb, "NL006", "error"))

    # Negative output divider checked by magnitude (swapped resistors caught!)
    neg_bad = make({
        "U1": ("LM337", {"1": ("ADJ", "ADJ", P), "2": ("-5V", "VO", P), "3": ("-12V", "VI", P)}),
        "R1": r("-5V", "ADJ", "720"), "R2": r("ADJ", "GND", "240"),
    })
    assert any("1.67 V" in f.message for f in rules(neg_bad, "NL006", "warning"))

    # Midpoint TP + series RC feedforward branch still computes divider cleanly
    ff_nl = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("FB", "FB", P), "3": ("GND", "GND", P), "4": ("+3V3", "VOUT", P)}),
        "R1": r("+3V3", "MID", "300k"), "R2": r("MID", "FB", "150k"), "TP1": ("TP", {"1": ("MID", "", P)}),
        "R3": r("FB", "GND", "100k"),
        "R4": r("FB", "FF_MID", "10k"), "C4": ("100pF", {"1": ("FF_MID", "", P), "2": ("+3V3", "", P)}),
    })
    d = analyze(ff_nl).dividers[0]
    rt, rb = d.top_bottom(lambda ref: ff_nl.components[ref].ohms)
    assert rt == pytest.approx(450e3) and rb == pytest.approx(100e3)


def test_nl005_cc_fixes_shared_connectors_dangling_chassis_and_controller():
    shared = make({
        "J1": ("USB_C", {"A5": ("CC1", "CC1", P), "B5": ("CC2", "CC2", P), "A1": ("GND", "GND", P)}),
        "J2": ("USB_C", {"A5": ("CC1", "CC1", P), "B5": ("CC2_B", "CC2", P), "A1": ("GND", "GND", P)}),
        "R1": r("CC1", "GND", "5.1k"), "R2": r("CC2", "GND", "5.1k"), "R3": r("CC2_B", "GND", "5.1k"),
    })
    assert any("multiple USB-C connectors" in f.message for f in rules(shared, "NL005", "error"))

    dangling = make({
        "J1": ("USB_C", {"A5": ("CC1", "CC1", P)}),
        "R1": r("CC1", "unconnected-(R1-Pad2)", "5.1k"),
    })
    assert any("unconnected" in f.message for f in rules(dangling, "NL005", "warning"))

    shield = make({
        "J1": ("USB_C", {"A5": ("CC1", "CC1", P)}),
        "R1": r("CC1", "SHIELD", "5.1k"),
    })
    assert any("chassis/shield" in f.message for f in rules(shield, "NL005", "warning"))

    # CCO / CC_ADC is not a USB-C CC controller
    cco = make({
        "J1": ("USB_C", {"A5": ("CC1", "CC1", P)}),
        "U1": ("MCU", {"1": ("CC1", "CCO", "output")}),
    })
    assert rules(cco, "NL005", "warning")


def test_nl007_ntc_mpn_combined_pin_and_circular_bias():
    ntc = make({
        "U1": ("Charger", {"1": ("VBUS", "VIN", P), "2": ("VBAT", "BAT", P), "3": ("TS_NET", "TS/NTC", P), "4": ("GND", "GND", P)}),
        "RT1": r("TS_NET", "GND", "NCP18XH103F03RB"),
    })
    assert rules(ntc, "NL007") == []

    # 0R to rail on programming pin warns
    short_rail = make({
        "U1": ("Charger", {"1": ("VBUS", "VIN", P), "2": ("VBAT", "BAT", P), "3": ("ISET_N", "ISET", P), "4": ("GND", "GND", P)}),
        "R1": r("ISET_N", "VBUS", "0R"),
    })
    assert any("tied straight to the rail" in f.message for f in rules(short_rail, "NL007", "warning"))

    # ILIM biased from downstream rail of same charger -> NL012 error
    circ_prog = make({
        "U1": ("PowerPath_Charger", {"1": ("VBUS", "IN", P), "2": ("VSYS", "OUT", P), "3": ("ILIM_N", "ILIM", P), "4": ("GND", "GND", P)}),
        "R1": r("ILIM_N", "VSYS", "10k"),
    })
    assert any("programming pin ILIM" in f.message for f in rules(circ_prog, "NL012", "error"))


def test_nl008_i2c_suffix_pinfunction_and_resistance_bounds():
    nl = make({
        "U1": ("MCU", {"1": ("SDA_OLED", "SDA", P), "2": ("Net-(U1-SCL)", "SCL", P), "3": ("+3V3", "VDD", P), "4": ("GND", "GND", P)}),
        "U2": ("OLED", {"1": ("SDA_OLED", "SDA", P), "2": ("Net-(U1-SCL)", "SCL", P), "3": ("+3V3", "VDD", P), "4": ("GND", "GND", P)}),
        "R1": r("SDA_OLED", "+3V3", "0R"),
        "R2": r("Net-(U1-SCL)", "+3V3", "4.7M"),
    })
    assert any(f.net == "SDA_OLED" and f.severity == "error" for f in rules(nl, "NL008"))
    assert any(f.net == "Net-(U1-SCL)" and f.severity == "warning" for f in rules(nl, "NL008"))


def test_nl014_negative_rail_rail_to_rail_cap_pin_names_and_bidir():
    # Reversed tantalum on -5V (+ on -5V, - on GND) -> error
    neg_cap = make({
        "C1": ("10uF Tantalum", {"1": ("-5V", "+", P), "2": ("GND", "-", P)}),
        "U1": ("LM337", {"1": ("-5V", "VOUT", PO), "2": ("-12V", "VIN", PI)}),
    })
    assert [f.severity for f in rules(neg_cap, "NL014")] == ["error"]

    # Reversed tantalum with pin 1 = K on +5V -> error (not silently skipped)
    rev_k = make({
        "C1": ("10uF Tantalum", {"1": ("+5V", "K", P), "2": ("GND", "A", P)}),
        "J1": ("Conn", {"1": ("+5V", "", P)}),
    })
    assert [f.severity for f in rules(rev_k, "NL014")] == ["error"]

    # Reversed polarized cap between +5V and +3V3 -> error
    r2r = make({
        "C1": ("10uF Tantalum", {"1": ("+3V3", "+", P), "2": ("+5V", "-", P)}),
        "J1": ("Conn", {"1": ("+5V", "", P), "2": ("+3V3", "", P)}),
    })
    assert [f.severity for f in rules(r2r, "NL014")] == ["error"]

    # Positive rail named +5V-USB must NOT be skipped as negative
    v_dash = make({
        "TVS1": ("SMAJ5.0A", {"1": ("GND", "K", P), "2": ("+5V-USB", "A", P)}),
        "J1": ("USB", {"1": ("+5V-USB", "", P)}),
    })
    assert [f.severity for f in rules(v_dash, "NL014")] == ["error"]

    # Polymer film cap is non-polarized; SK34C / 85C description is NOT bidirectional
    film = make({
        "C1": ("100nF Polymer Film", {"1": ("GND", "", P), "2": ("+5V", "", P)}),
        "J1": ("Conn", {"1": ("+5V", "", P)}),
    })
    assert rules(film, "NL014") == []

    sk34c = make({
        "D1": ("SK34C", {"1": ("GND", "K", P), "2": ("+5V", "A", P)}),
        "J1": ("Conn", {"1": ("+5V", "", P)}),
    })
    sk34c.components["D1"].fields["Description"] = "Schottky 40V 3A 125C"
    assert [f.severity for f in rules(sk34c, "NL014")] == ["error"]


def test_nl012_gpio_deadlock_mutual_cycles_low_base_tp4056_and_boost_filter():
    # _low_base must not invert EN_IN, EN_ON, EN_MAIN, ENABLE_IN, CEN
    for fn in ("EN_IN", "EN_ON", "EN_MAIN", "ENABLE_IN", "CEN"):
        assert _low_base(fn) is None, fn
        assert not active_low(fn), fn
        assert cold_start_effect(fn) == "off", fn

    # Multi-channel EN2 is 'off' when is_channel=True
    assert cold_start_effect("EN2", is_channel=True) == "off"

    # GPIO-mediated cold-start deadlock: MCU powered only from +3V3 drives U1 EN (pulled down to GND)
    gpio_loop = make({
        "U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("EN_NET", "EN", "input"), "4": ("GND", "GND", PI)}),
        "U2": ("MCU", {"1": ("+3V3", "VDD", PI), "2": ("EN_NET", "PA0", "output"), "3": ("GND", "GND", PI)}),
        "R1": r("EN_NET", "GND", "10k"),
        "C1": c("+5V"), "C2": c("+3V3"),
    })
    assert [f.severity for f in rules(gpio_loop, "NL012")] == ["error"]

    # Mutual startup cycle between two regulators U1 <-> U2
    mutual = make({
        "U1": ("LDO", {"1": ("VIN", "VIN", P), "2": ("+3V3", "VOUT", P), "3": ("EN1_N", "EN", P), "4": ("GND", "GND", P)}),
        "U2": ("LDO", {"1": ("VIN", "VIN", P), "2": ("+1V8", "VOUT", P), "3": ("EN2_N", "EN", P), "4": ("GND", "GND", P)}),
        "R1": r("EN1_N", "+1V8", "10k"), "R2": r("EN2_N", "+3V3", "10k"),
    })
    assert any("mutual startup deadlock" in f.message for f in rules(mutual, "NL012", "error"))

    # Reciprocal cross-channel deadlock: EN1 <- +1V8 (ch2) and EN2 <- +3V3 (ch1)
    xchan = make({
        "U1": ("TPS62400", {"1": ("VIN", "VIN", P), "2": ("SW1", "SW1", P), "3": ("SW2", "SW2", P),
                            "4": ("EN1_N", "EN1", P), "5": ("EN2_N", "EN2", P), "6": ("GND", "GND", P)}),
        "L1": ("2.2uH", {"1": ("SW1", "", P), "2": ("+3V3", "", P)}),
        "L2": ("2.2uH", {"1": ("SW2", "", P), "2": ("+1V8", "", P)}),
        "R1": r("EN1_N", "+1V8", "10k"), "R2": r("EN2_N", "+3V3", "10k"),
    })
    assert any("mutual startup deadlock" in f.message for f in rules(xchan, "NL012", "error"))

    # Two-resistor series chain on EN to own output still caught
    two_r = make({
        "U1": ("LDO", {"1": ("VIN", "VIN", P), "2": ("+3V3", "VOUT", P), "3": ("EN_N", "EN", P), "4": ("GND", "GND", P)}),
        "R1": r("EN_N", "MID", "10k"), "R2": r("MID", "+3V3", "10k"),
    })
    assert any(src == "+3V3" for src, _ in control_sources(two_r, "EN_N"))
    assert [f.severity for f in rules(two_r, "NL012")] == ["error"]

    # TP4056-style charger (VCC, BAT, PROG, CE) with CE pulled to VBAT -> NL012 error
    tp4056 = make({
        "U1": ("TP4056", {"1": ("VBUS", "VCC", P), "2": ("VBAT", "BAT", P), "3": ("PROG_N", "PROG", P),
                          "4": ("CE_N", "CE", P), "5": ("GND", "GND", P)}),
        "R1": r("PROG_N", "GND", "1.2k"), "R2": r("CE_N", "VBAT", "10k"),
    })
    assert "U1" in power_tree(tp4056).parts
    assert [f.severity for f in rules(tp4056, "NL012")] == ["error"]

    # Signal buffer with bare IN1/OUT1 on signal nets is NOT a power part
    buf = make({"U1": ("74LVC1G17", {"1": ("SIG_A", "IN1", P), "2": ("SIG_B", "OUT1", P), "3": ("+3V3", "VCC", P), "4": ("GND", "GND", P)})})
    assert power_tree(buf).parts == {}

    # Boost converter with ferrite bead on VIN does not false-loop through boost inductor
    boost_fb = make({
        "U1": ("Boost", {"1": ("U1_VIN", "VIN", P), "2": ("SW", "SW", P), "3": ("+5V", "VOUT", P), "4": ("VBAT", "EN", P), "5": ("GND", "GND", P)}),
        "FB1": ("600R", {"1": ("VBAT", "", P), "2": ("U1_VIN", "", P)}),
        "L1": ("2.2uH", {"1": ("VBAT", "", P), "2": ("SW", "", P)}),
    })
    assert rules(boost_fb, "NL012") == []


def test_unedited_pinspec_template_exits_2():
    root = Path(__file__).resolve().parents[1]
    tmpl = root / "templates" / "pinspec.toml"
    r_fp = fp_check.run(None, str(tmpl), [])
    assert r_fp.exit_code == 2 and r_fp.could_not_run
    text = tmpl.read_text()
    assert 'function = "IN",  net = "+5V"' in text
    assert 'function = "OUT", net = "+3V3"' in text
    assert 'function = "VDD", net = "+3V3"' in text


# ---------------------------------------------------------------- 5. Loop-2 regression tests
def test_l2_values_negative_ac_signals_units_ratings_and_chip_size():
    from pcbkit.values import is_ac_net
    # Embedded negative suffixes and multi-digit -V12P5
    assert rail_voltage("AUX_-5V") == pytest.approx(-5.0)
    assert rail_voltage("VOUT_NEG_5V") == pytest.approx(-5.0)
    assert rail_voltage("5V_NEG") == pytest.approx(-5.0)
    assert rail_voltage("-V12P5") == pytest.approx(-12.5)
    assert rail_voltage("NEG_V3P3") == pytest.approx(-3.3) and looks_like_power("NEG_V3P3")
    assert rail_voltage("+3.3VA") == pytest.approx(3.3) and rail_voltage("VDD_3V3_MCU") == pytest.approx(3.3)
    # AC and range nets never parse as DC rails; GND_5V is ground with no rail_voltage
    for ac in ("24VAC", "120VAC", "230VAC"):
        assert is_ac_net(ac) and not looks_like_power(ac) and rail_voltage(ac) is None
    assert rail_voltage("12V_24V") is None
    assert is_ground("GND_5V") and rail_voltage("GND_5V") is None
    assert not is_ground("GND_DET") and not is_ground("GND_SW") and not is_ground("VSS_-5V")
    assert looks_like_power("V-")
    # Active-low / suffixed signals vs real subsystem rails
    for sig in ("3V3_EN_N", "3V3_RST_N", "5V_SHDN_N", "3V3_SDA_A", "5V_BST", "5V_VFB", "PWRDN", "VINP", "VOUTN", "BATTERY_N"):
        assert not looks_like_power(sig) and rail_voltage(sig) is None, sig
    for pwr in ("CHG_IN", "+5V_CHG", "VBUS_CHG", "VDD_ADC", "VCC_LED", "VCC_INT", "LED_5V", "IO_1V8"):
        assert looks_like_power(pwr), pwr
    # Units, fractions, ratings, commas, ferrite beads, uppercase N/P, chip_size
    assert parse_value(".1 uF") == pytest.approx(1e-7)
    assert same_value(".1 uF", "100mF", cls="C") is False
    assert same_value("5 v", "5A") is False
    assert same_value("10u H", "10uF", cls="C") is False
    assert Component("R1", "100n F").ohms is None
    assert same_value("10 kΩ 1/4W", "10k 0.25W") is True and same_value("10 kΩ 1/4W", "10k 4W") is False
    assert same_value("10uF 6.3VDC", "10uF 50VDC") is False
    assert same_value("1nF 16V", "1nF 2kV") is False
    assert same_value("10k .25W", "10k 0.5W") is False and same_value("10k .5%", "10k 1%") is False
    assert same_value("10uH 2A", "10uH 0.5A") is False
    assert same_value("600R@100MHz", "600R@100MHz", cls="L") is True
    assert parse_value("100NF") == pytest.approx(100e-9) and parse_value("22PF") == pytest.approx(22e-12)
    assert parse_value("10,000k") is None and parse_value("4,700kOhm") is None and parse_value("1,000uF") is None
    assert parse_value("1/2A") is None
    assert chip_size("R_0402_0603") is None and chip_size("0603M") == "0201" and chip_size("0402M") == "01005"


def test_l2_board_validation_custom_area_and_virtual(tmp_path):
    # Overlapping custom primitives unioned, hollow rect / stroked line handled, virtual excluded from BOM/POS, no '' in nets
    p = tmp_path / "cust.kicad_pcb"
    p.write_text(
        '(kicad_pcb (net 0 "") (net 1 "GND")\n'
        '  (footprint "U1" (layer "F.Cu") (at 0 0) (attr virtual) (property "Reference" "M1") (property "Value" "Logo")\n'
        '    (pad "1" smd custom (at 0 0) (size 0.2 0.2) (layers "F.Cu")\n'
        '      (primitives (gr_rect (start 0 0) (end 2 2)) (gr_rect (start 1 0) (end 3 2))))\n'
        '    (pad "2" smd custom (at 5 0) (size 0.1 0.1) (layers "F.Cu")\n'
        '      (primitives (gr_line (start 0 0) (end 2 0) (width 0.5))))\n'
        '    (pad "3" smd custom (at 8 0) (size 0.1 0.1) (layers "F.Cu")\n'
        '      (primitives (gr_rect (start 0 0) (end 2 2) (fill no) (width 0.2)))))\n'
        ')\n'
    )
    b = boardmod.load_board(p)
    assert "" not in b.nets
    fp = b.by_ref()["M1"]
    assert not fp.in_bom and not fp.in_pos
    assert 5.8 < fp.pads[0].area < 6.2     # union of two 2x2 rects overlapping by 1x2 is ~6.0, not 8.0
    assert fp.pads[1].area > 1.0           # stroked gr_line has non-zero copper area
    assert 1.2 < fp.pads[2].area < 1.8     # hollow rect has ring area, not 4.0

    # Duplicate net id, unknown net id, mismatched (net id name), malformed fp_text, missing coords all raise ValueError
    for bad_txt in (
        '(kicad_pcb (net 1 "A") (net 1 "B"))',
        '(kicad_pcb (net 0 "") (net 1 "GND") (footprint "R" (layer "F.Cu") (at 0 0) (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 99))))',
        '(kicad_pcb (net 0 "") (net 1 "GND") (footprint "R" (layer "F.Cu") (at 0 0) (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "+5V"))))',
        '(kicad_pcb (footprint "R" (layer "F.Cu") (at 0 0) (fp_text reference (at 0 0))))',
        '(kicad_pcb (footprint "R" (layer "F.Cu") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))))',
        '(kicad_pcb (footprint "R" (layer "F.Cu") (at 0 0) (pad "1" smd rect (at 0 0) (size -1 1) (layers "F.Cu"))))',
    ):
        bp = tmp_path / "bad.kicad_pcb"
        bp.write_text(bad_txt)
        with pytest.raises(ValueError):
            boardmod.load_board(bp)


def test_l2_netlist_conflicts_dnp_switch_and_from_board(tmp_path):
    # Conflicting real nets on pin 1 of R1 rejected by other_net
    conflict = Netlist("inline", {"R1": Component("R1", "10k")}, {
        "A": [Node("R1", "1", "", P)],
        "B": [Node("R1", "1", "", P), Node("R1", "2", "", P)],
    })
    assert conflict.other_net("R1", "A") is None

    # DNP fields & hyphen/underscore values, while OPEN is fitted
    from pcbkit.netlist import fields_say_dnp, value_says_dnp
    assert value_says_dnp("10k-DNP") and value_says_dnp("DNP_10k") and value_says_dnp("10k (NM)")
    assert not value_says_dnp("940 nm") and not value_says_dnp("OPEN")
    assert fields_say_dnp({"Populate": "DNP"}) and fields_say_dnp({"Fitted": "Not Fitted"})

    # Switch nodes: mixed power_out, L1/L2, SW_A; unconnected power_out excluded from power_nets
    sw_nl = make({
        "U1": ("Buck", {"1": ("SW_A", "SW_A", PO), "2": ("SW_A", "OUT", PO), "3": ("unconnected-(U1-Pad3)", "VOUT", PO),
                        "4": ("/RF_Shield/GND", "GND", PI), "5": ("GND", "GND", PI)}),
    })
    assert "SW_A" in sw_nl.switch_nets() and "SW_A" not in sw_nl.power_nets()
    assert "unconnected-(U1-Pad3)" not in sw_nl.power_nets()
    assert sw_nl.ground_nets()[0] in ("/RF_Shield/GND", "GND")

    # from_board skips unwired board_only duplicate REF**, preserves wired unnumbered pads and merges pad metadata
    p = tmp_path / "fid.kicad_pcb"
    p.write_text(
        '(kicad_pcb (net 0 "") (net 1 "GND") (net 2 "+3V3")\n'
        '  (footprint "Fiducial:Fiducial_1mm" (layer "F.Cu") (at 5 5) (attr board_only) (property "Reference" "REF**") (property "Value" "Fid"))\n'
        '  (footprint "Fiducial:Fiducial_1mm" (layer "F.Cu") (at 20 5) (attr board_only) (property "Reference" "REF**") (property "Value" "Fid"))\n'
        '  (footprint "U1" (layer "F.Cu") (at 10 10) (property "Reference" "U1") (property "Value" "LDO")\n'
        '    (pad "" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "GND"))\n'
        '    (pad "1" smd rect (at 1 0) (size 1 1) (layers "F.Cu") (net 2 "+3V3"))\n'
        '    (pad "1" smd rect (at 2 0) (size 1 1) (layers "F.Cu") (net 2 "+3V3") (pinfunction "VOUT") (pintype "power_out")))\n'
        ')\n'
    )
    nl_b = from_board(boardmod.load_board(p))
    assert "U1" in nl_b.components and "GND" in nl_b.nets_of("U1")
    vout_node = next(n for n in nl_b.nets["+3V3"] if n.ref == "U1")
    assert vout_node.pinfunction == "VOUT" and vout_node.pintype == "power_out"


def test_l2_analysis_battery_probe_multifunc_pmos_and_boost():
    from pcbkit.analysis import probe_point
    # Battery classifiers: no overlap on VPACKN/VCELLN, reject VBAT_FB/BAT_DATA/VBAT_SW, accept -BAT, exclude CHASSIS, detect BT1
    for non_bat in ("VPACKN", "VCELLN", "VBAT_FB", "BAT_DATA", "BAT_DQ", "BAT_TH", "BAT_ADC1_RAW", "VBAT_SW"):
        assert not is_battery_rail(non_bat), non_bat
    nl = make({
        "J1": ("Batt", {"1": ("+BAT", "", P), "2": ("-BAT", "", P), "3": ("CHASSIS", "", P)}),
        "BT1": ("CR2032", {"1": ("VCOIN", "", P), "2": ("GND", "", P)}),
        "TP1": ("TestHeader", {"1": ("+3V3", "", P), "2": ("GND", "", P)}),
        "RV1": ("UNKNOWN", {"1": ("USB_DP", "", P), "2": ("GND", "", P)}),
    })
    a = analyze(nl)
    j1 = next(b for b in a.battery if b["ref"] == "J1")
    assert j1["plus"] == ["1"] and j1["minus"] == ["2"]   # -BAT matched, CHASSIS excluded
    assert any(b["ref"] == "BT1" for b in a.battery)
    assert probe_point(a, "+3V3") == "TP1 pad 1" and probe_point(a, "GND") == "TP1 pad 2"
    assert "RV1" not in a.esd_parts

    # PMOS high-side MOSFET conducts at 0 V (cold_start_effect == 'on')
    pmos = make({"Q1": ("AO3401", {"1": ("G_NET", "G", P), "2": ("+5V", "S", P), "3": ("+5V_SW", "D", P)})})
    q1 = power_tree(pmos).parts["Q1"]
    assert cold_start_effect(q1.controls[0][1]) == "on"

    # Boost with IC VIN on +3V3 and boost inductor from VBAT must NOT treat VBAT as boost's downstream output
    boost_sep = make({
        "U1": ("Boost", {"1": ("+3V3", "VIN", P), "2": ("SW", "SW", P), "3": ("+12V", "VOUT", P), "4": ("GND", "GND", P)}),
        "L1": ("4.7uH", {"1": ("VBAT", "", P), "2": ("SW", "", P)}),
    })
    assert "VBAT" not in power_tree(boost_sep).downstream("U1")

    # Contradictory cathode labels return (None, False)
    bad_d = make({"D1": ("D", {"1": ("A", "K", P), "2": ("B", "K", P)})})
    assert cathode_evidence(bad_d, "D1") == (None, False)


def test_l2_netlint_critical_safety_fixes():
    # 1. All-DNP netlist fails closed with NL000 exit 2
    all_dnp = make({"R1": r("A", "B")}, dnp=("R1",))
    rep_dnp = netlint.lint(all_dnp)
    assert rep_dnp.could_not_run and rep_dnp.exit_code == 2

    # 2. Bootstrap cap wired to GND or VIN is NL002 error (never passes, never tells user to cap to GND)
    boot_gnd = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", PI), "2": ("BST_N", "BST", PI), "3": ("SW", "SW", PO), "4": ("GND", "GND", PI)}),
        "C1": c("VIN"), "C2": c("BST_N", "GND", "100nF"),
    })
    errs = rules(boot_gnd, "NL002", "error")
    assert any("ground instead of its switch node" in f.message for f in errs)

    # 3. Passive VDD pin on an IC that ALSO has power_in GND is still checked by NL002
    mix_pi = make({"U1": ("IC", {"1": ("+3V3", "VDD", P), "2": ("GND", "GND", PI)})})
    assert any(f.ref == "U1" for f in rules(mix_pi, "NL002", "warning"))

    # 4. NL005: unwired CC pin, CC shorted to GND, 0R pull-down, 4.7k Rd, and debug header on CC
    cc_bad = make({
        "J1": ("USB_C", {"A5": ("GND", "CC1", P), "B5": ("unconnected-(J1-B5)", "CC2", P), "A1": ("GND", "GND", P), "A4": ("VBUS", "VBUS", P)}),
    })
    assert any("shorted directly to ground" in f.message for f in rules(cc_bad, "NL005", "error"))
    assert any("CC2 is unconnected" in f.message for f in rules(cc_bad, "NL005", "warning"))

    cc_0r = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P), "A1": ("GND", "GND", P)}), "R1": r("CC1", "GND", "0R")})
    assert any("shorted to ground" in f.message for f in rules(cc_0r, "NL005", "error"))

    cc_4k7 = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P), "B5": ("CC2", "CC2", P), "A1": ("GND", "GND", P)}),
                   "R1": r("CC1", "GND", "4.7k"), "R2": r("CC2", "GND", "5.1k")})
    assert any(f.net == "CC1" for f in rules(cc_4k7, "NL005", "warning"))

    # 5. NL006: floating LM317 ADJ tied to VOUT (error), 0R top with C_ADJ (error), top sensing VIN (error),
    #    tied FB below stated Vref (error), floating high-k divider warning
    lm_tied = make({"U1": ("LM317", {"1": ("+5V", "ADJ", P), "2": ("+5V", "VO", P), "3": ("+12V", "VI", P)})})
    assert any("floating regulator" in f.message for f in rules(lm_tied, "NL006", "error"))

    lm_0r_cap = make({
        "U1": ("LM317", {"1": ("ADJ_N", "ADJ", P), "2": ("+5V", "VO", P), "3": ("+12V", "VI", P)}),
        "R1": r("+5V", "ADJ_N", "0R"), "R2": r("ADJ_N", "GND", "720"), "C_ADJ": c("ADJ_N", "GND", "10uF"),
    })
    assert any("shorted to its output" in f.message for f in rules(lm_0r_cap, "NL006", "error"))

    top_vin = make({
        "U1": ("Buck", {"1": ("+12V", "VIN", P), "2": ("FB_N", "FB", P), "3": ("+3V3", "VOUT", P), "4": ("GND", "GND", P)}),
        "R1": r("+12V", "FB_N", "100k"), "R2": r("FB_N", "GND", "10k"),
    })
    assert any("not an output of U1" in f.message for f in rules(top_vin, "NL006", "error"))

    below_vref = make({"U1": ("LDO", {"1": ("+5V", "VIN", P), "2": ("+0V8", "VOUT", P), "3": ("+0V8", "FB", P), "4": ("GND", "GND", P)})})
    below_vref.components["U1"].fields["Vref"] = "1.25V"
    assert rules(below_vref, "NL006", "error")

    lm_highk = make({
        "U1": ("LM317", {"1": ("ADJ_N", "ADJ", P), "2": ("+3V3", "VO", P), "3": ("+12V", "VI", P)}),
        "R1": r("+3V3", "ADJ_N", "10k"), "R2": r("ADJ_N", "GND", "16.5k"),
    })
    assert any("minimum load" in f.message for f in rules(lm_highk, "NL006", "warning"))

    # 6. NL007: REGN ratiometric TS bias exempt from NL012; direct rail tie still checks NL012;
    #    charger current-set equation catches over-current R_PROG and 0R current-set short is error
    bq_regn = make({
        "U1": ("BQ25895", {"1": ("VBUS", "VBUS", P), "2": ("VSYS", "SYS", P), "3": ("VBAT", "BAT", P),
                           "4": ("REGN_N", "REGN", P), "5": ("TS_N", "TS", P), "6": ("GND", "GND", P)}),
        "R1": r("REGN_N", "TS_N", "10k"), "RT1": r("TS_N", "GND", "10k"),
    })
    assert rules(bq_regn, "NL012") == []
    mcp_over = make({
        "U1": ("MCP73831", {"1": ("VBUS", "VDD", P), "2": ("VBAT", "VBAT", P), "3": ("PROG_N", "PROG", P), "4": ("GND", "VSS", P)}),
        "R1": r("PROG_N", "GND", "500R"),
    })
    assert any("exceeding" in f.message for f in rules(mcp_over, "NL007", "error"))
    mcp_cell = make({
        "U1": ("MCP73831", {"1": ("VBUS", "VDD", P), "2": ("VBAT", "VBAT", P), "3": ("PROG_N", "PROG", P), "4": ("GND", "VSS", P)}),
        "R1": r("PROG_N", "GND", "2k"),
    })
    mcp_cell.components["U1"].fields["Cell_mAh"] = "250"
    assert any("cell/design limit" in f.message for f in rules(mcp_cell, "NL007", "error"))
    mcp_0r = make({
        "U1": ("MCP73831", {"1": ("VBUS", "VDD", P), "2": ("VBAT", "VBAT", P), "3": ("PROG_N", "PROG", P), "4": ("GND", "VSS", P)}),
        "R1": r("PROG_N", "GND", "0R"),
    })
    assert [f.severity for f in rules(mcp_0r, "NL007")] == ["error"]

    # 7. NL008: Ohm's law 470R at 3.3V warns, hard-shorted SDA error
    i2c_strong = make({
        "U1": ("MCU", {"1": ("SDA", "SDA", P), "2": ("GND", "SCL", P), "3": ("+3V3", "VDD", P)}),
        "U2": ("Sensor", {"1": ("SDA", "SDA", P), "2": ("+3V3", "VDD", P)}),
        "R1": r("SDA", "+3V3", "470"),
    })
    assert any("too strong" in f.message for f in rules(i2c_strong, "NL008", "warning"))
    assert any("shorted directly" in f.message for f in rules(i2c_strong, "NL008", "error"))

    # 8. NL009: PC6/~{RESET} grounded warns, active-high EN pulled only to GND warns, ~{SHDN} grounded warns
    rst_multi = make({
        "U1": ("MCU", {"1": ("GND", "PC6/~{RESET}", "input"), "2": ("GND", "~{SHDN}", "input"), "3": ("EN_N", "EN", "input")}),
        "R1": r("EN_N", "GND", "10k"),
    })
    nl009_w = rules(rst_multi, "NL009", "warning")
    assert len(nl009_w) == 3

    # 9. NL014: 3-pin polarized cap with two '-' pins picks opposite net; multi-diode BAV99 rail->GND caught
    cap3 = make({
        "C1": ("10uF Tantalum", {"1": ("GND", "-", P), "2": ("GND", "-", P), "3": ("+5V", "", P)}),
        "J1": ("Conn", {"1": ("+5V", "", P), "2": ("GND", "", P)}),
    })
    assert rules(cap3, "NL014") == []
    cap3_rev = make({
        "C1": ("10uF Tantalum", {"1": ("+5V", "-", P), "2": ("+5V", "-", P), "3": ("GND", "", P)}),
        "J1": ("Conn", {"1": ("+5V", "", P), "2": ("GND", "", P)}),
    })
    assert [f.severity for f in rules(cap3_rev, "NL014")] == ["error"]

    bav99_rev = make({
        "D1": ("BAV99", {"1": ("+5V", "A1", P), "2": ("GND", "K1", P), "3": ("SIG", "A2", P)}),
        "J1": ("Conn", {"1": ("+5V", "", P), "2": ("GND", "", P)}),
    })
    assert [f.severity for f in rules(bav99_rev, "NL014")] == ["error"]

    # 10. NL012: PMIC global+channel wait_edges does NOT raise TypeError; cross-device PMIC channel cycle closes;
    #     BUCK1 vs LDO1 stay distinct
    pmic_cycle = make({
        "U1": ("PMIC", {"1": ("VIN", "VIN", P), "2": ("+3V3", "BUCK1", P), "3": ("+1V8", "LDO1", P),
                        "4": ("EN_B1", "EN_BUCK1", P), "5": ("EN_L1", "EN_LDO1", P), "6": ("EN_G", "EN", P), "7": ("GND", "GND", P)}),
        "U2": ("LDO", {"1": ("VIN", "VIN", P), "2": ("+2V5", "VOUT", P), "3": ("EN_U2", "EN", P), "4": ("GND", "GND", P)}),
        "R1": r("EN_B1", "+2V5", "10k"),
        "R2": r("EN_U2", "+3V3", "10k"),
        "R3": r("EN_L1", "+3V3", "10k"),
        "R4": r("EN_G", "+1V8", "10k"),
    })
    assert any("mutual startup deadlock" in f.message for f in rules(pmic_cycle, "NL012", "error"))


# ---------------------------------------------------------------- Loop-3 triage regressions
def test_l3_values_vac_vdc_vgnd_ac_signals_ratings_and_metric():
    from pcbkit.values import is_ac_net
    # VAC vs VDC/V must never compare equal (L3B-gemini-01 / L3B-gpt-41)
    assert same_value("100nF 250VAC", "100nF 250VDC", cls="C") is False
    assert same_value("100nF 250VAC", "100nF 250V", cls="C") is False
    assert same_value("100nF 250VAC", "100nF 250VAC", cls="C") is True
    assert same_value("10uF 6.3VDC", "10uF 6.3V", cls="C") is True
    # Virtual grounds with suffixes/prefixes excluded (L3B-gpt-06)
    for vg in ("VIRTUAL_GND_2V5", "VGND_1V65", "OPAMP_VGND"):
        assert not is_ground(vg), vg
    # Expanded AC net recognition (L3C-gemini-17 / L3C-gpt-40 / L3C-fable-17)
    for ac in ("AC_IN_230V", "VAC_230V", "AC-230V", "230V_RMS", "24VRMS", "230V_50HZ", "MAINS_230V", "LINE_120V"):
        assert is_ac_net(ac) and not looks_like_power(ac) and rail_voltage(ac) is None, ac
    # Battery names never get a name-derived nominal voltage (L3B-gpt-09)
    for bn in ("VBAT_3V7", "CELL_3V2", "PACK_7V4", "BAT_4V2"):
        assert rail_voltage(bn) is None, bn
    # Range & bipolar labels return None (L3B-gpt-10 / L3C-gpt-42)
    for rng_n in ("VIN_9-24V", "VIN_9_24V", "VBUS_5-20V", "5V_-5V"):
        assert rail_voltage(rng_n) is None, rng_n
    # Negative hyphenated rails and positive channel suffixes (L3B-gpt-11 / L3C-gemini-19)
    assert rail_voltage("VEE-5V") == pytest.approx(-5.0) and looks_like_power("VEE-5V")
    assert rail_voltage("VNEG-12V") == pytest.approx(-12.0) and looks_like_power("VNEG-12V")
    assert rail_voltage("-V3.3V") == pytest.approx(-3.3) and looks_like_power("-V3.3V")
    assert rail_voltage("AUX-5V") == pytest.approx(-5.0) and rail_voltage("5V-NEG") == pytest.approx(-5.0)
    assert rail_voltage("+5V-2") == pytest.approx(5.0)
    # Subsystem rails keep expected voltage (L3B-gpt-12)
    assert rail_voltage("+5V_CHG") == pytest.approx(5.0) and rail_voltage("+3V3_LED") == pytest.approx(3.3)
    assert rail_voltage("+3V3_ADC") == pytest.approx(3.3) and rail_voltage("+5V_OVP") == pytest.approx(5.0)
    # Voltage-suffixed signals & switch/diff pins excluded from power (L3B-gemini-03 / L3C-gemini-24)
    for sig in ("I2C_SDA_3V3", "BUCK_EN_3V3", "MCU_NRST_1V8", "BUCK_FB_3V3", "SW_3V3", "BUCK_3V3_SW",
                "3V3_SW_N", "VOUTP_A", "VINN_A", "+VBAT_N"):
        assert not looks_like_power(sig) and rail_voltage(sig) is None, sig
    # P3V3, VCC3V3, VDD1V8 (L3B-fable-05) and positive channel suffixes (+5V-2, 5V-2) vs hyphenated negative rails (AUX-3V3, AUX-5V, VSS-5V)
    assert looks_like_power("P3V3") and rail_voltage("P3V3") == pytest.approx(3.3)
    assert rail_voltage("VCC3V3") == pytest.approx(3.3) and rail_voltage("VDD1V8") == pytest.approx(1.8)
    assert rail_voltage("+5V-2") == pytest.approx(5.0) and rail_voltage("5V-2") == pytest.approx(5.0)
    assert rail_voltage("AUX-3V3") == pytest.approx(-3.3)
    assert looks_like_power("AUX-5V") and looks_like_power("VSS-5V") and looks_like_power("VCC-5V")
    # Fractions, slash/comma ratings, precision tol, ferrite freq, ambiguous comma, chip_size Metric_HandSolder
    assert same_value("10uH 1/2A", "10uH 2A", cls="L") is False
    assert same_value("10uH 1/2A", "10uH 0.5A", cls="L") is True
    assert same_value("10k 1/2%", "10k 2%", cls="R") is False
    assert same_value("10k/0.125W", "10k/1W", cls="R") is False
    assert same_value("10k,1W", "10k 0.1W", cls="R") is False
    assert same_value("10uH Isat 2A Irms 1A", "10uH Isat 2A Irms 0.2A", cls="L") is False
    assert parse_value("1/2.5A") is None and parse_value("4,700pF") is None and parse_value("1,000NF") is None
    assert parse_value("1,500R") is None and parse_value("4R7F") is None
    assert same_value("1000Ω 0.01%", "1001Ω 0.01%", cls="R") is False
    assert same_value("600R", "600R@100MHz", cls="L") is False
    assert same_value("600R@1ghz", "600R@1Hz", cls="L") is False
    assert same_value("4n7 H", "4n7F", cls="C") is False
    assert chip_size("0603Metric_HandSolder") == "0201"
    assert chip_size("C_0201_0603Metric_Pad0.64x0.40mm_HandSolder") == "0201"


def test_l3_netlist_and_board_validation_dnp_custom_pads(tmp_path):
    from pcbkit.netlist import fields_say_dnp, value_says_dnp
    # Ground ranking handles hierarchical /ISOLATED/GND vs /PRIMARY/GND and avoids GND_PRINT false match (L3B-gpt-07)
    g_nl = make({
        "U1": ("X", {"1": ("/ISOLATED/GND", "GND", PI), "2": ("/ISOLATED/GND", "VSS", PI),
                     "3": ("/PRIMARY/GND", "GND", PI), "4": ("GND_PRINT", "GND", PI)}),
    })
    assert g_nl.ground_nets()[0] == "GND_PRINT"
    assert g_nl.ground_nets().index("/PRIMARY/GND") < g_nl.ground_nets().index("/ISOLATED/GND")
    # AC net driven by power_out never enters power_nets (L3B-gpt-08)
    ac_nl = make({"U1": ("X", {"1": ("230VAC", "OUT", PO), "2": ("GND", "GND", PI)})})
    assert "230VAC" not in ac_nl.power_nets()
    # DNP phrases on DNP key, Populated=No, valueless uppercase DNP, wavelength '940 NM' not DNP (L3B-gemini-09 / L3B-fable-07 / L3B-fable-12)
    assert fields_say_dnp({"DNP": "DO NOT POPULATE"}) and fields_say_dnp({"DNP": "NOT FITTED"})
    assert fields_say_dnp({"Populated": "No"}) and value_says_dnp("10k DNL")
    assert not value_says_dnp("IR LED 940 NM") and not value_says_dnp("SMA-J-P-H-ST-EM1-NM")
    p_dnp = tmp_path / "dnp_upper.net"
    p_dnp.write_text(
        '(export (version "E") (components '
        '(comp (ref "R1") (value "10k") (property (name "DNP"))) '
        '(comp (ref "R2") (value "10k") (property (name "DNP") (value "DO NOT FIT")))) '
        '(nets (net (code "1") (name "A") (node (ref "R1") (pin "1")))))'
    )
    nl_d = from_kicad_netlist(p_dnp)
    assert nl_d.components["R1"].dnp and nl_d.components["R2"].dnp
    # Duplicate net even if first occurrence is empty (L3B-gpt-29)
    p_dup0 = tmp_path / "dup0.net"
    p_dup0.write_text(
        '(export (version "E") (components (comp (ref "R1") (value "10k"))) '
        '(nets (net (code "1") (name "GND")) (net (code "2") (name "GND") (node (ref "R1") (pin "1")))))'
    )
    with pytest.raises(ValueError, match="appears twice"):
        from_kicad_netlist(p_dup0)
    # Board: single-primitive offset custom pad union & circular anchor (L3B-gpt-36 / L3B-gpt-37 / L3B-gemini-11)
    p_cust = tmp_path / "cust_l3.kicad_pcb"
    p_cust.write_text(
        '(kicad_pcb (net 0 "") (net 1 "GND")\n'
        '  (footprint "U1" (layer "F.Cu") (at 0 0) (property "Reference" "U1") (property "Value" "X")\n'
        '    (property "MPN" "ABC123") (property "mpn" "")\n'
        '    (pad "1" smd custom (at 0 0) (size 1.0 1.0) (layers "F.Cu")\n'
        '      (primitives (gr_rect (start 0 -0.5) (end 1.0 0.5))))\n'
        '    (pad "2" smd custom (at 2 0) (size 2.0 2.0) (layers "F.Cu")\n'
        '      (options (anchor circle)) (primitives (gr_rect (start -0.1 -0.1) (end 0.1 0.1)))))\n'
        '  (footprint "Fid" (layer "F.Cu") (at 5 5) (attr virtual) (property "Reference" "REF**") (property "Value" "F"))\n'
        '  (footprint "Fid" (layer "F.Cu") (at 8 5) (attr virtual) (property "Reference" "REF**") (property "Value" "F"))\n'
        ')\n'
    )
    b = boardmod.load_board(p_cust)
    fp = b.by_ref()["U1"]
    assert fp.prop("MPN") == "ABC123"                              # L3B-gemini-13
    assert fp.pads[0].area == pytest.approx(1.5, rel=0.02)         # union of [-0.5,0.5]^2 and [0,1]x[-0.5,0.5] = 1.5
    assert fp.pads[1].area == pytest.approx(math.pi, rel=0.02)     # circular anchor d=2 -> pi, not 4.0
    nl_v = from_board(b)                                           # L3B-gemini-12: skips unwired virtual REF**
    assert "U1" in nl_v.components
    # Board validation rejects duplicate net names, (net 0 "VBAT"), duplicate pad (at), invalid layer, conflicting pad nets
    for bad_pcb in (
        '(kicad_pcb (net 1 "GND") (net 2 "GND"))',
        '(kicad_pcb (footprint "R" (layer "F.Cu") (at 0 0) (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 0 "VBAT"))))',
        '(kicad_pcb (footprint "R" (layer "F.Cu") (at 0 0) (pad "1" smd rect (at 0 0) (at 1 1) (size 1 1) (layers "F.Cu"))))',
        '(kicad_pcb (footprint "R" (layer "Edge.Cuts") (at 0 0) (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu"))))',
        '(kicad_pcb (footprint "R" (layer "F.Cu") (at 0 0) (pad "1" smd rect (at 0 0) (size 0 1) (layers "F.Cu"))))',
    ):
        bp = tmp_path / "bad_l3.kicad_pcb"
        bp.write_text(bad_pcb)
        with pytest.raises(ValueError):
            boardmod.load_board(bp)
    p_conf = tmp_path / "conf_pad.kicad_pcb"
    p_conf.write_text(
        '(kicad_pcb (net 0 "") (net 1 "GND") (net 2 "+5V")\n'
        '  (footprint "U1" (layer "F.Cu") (at 0 0) (property "Reference" "U1") (property "Value" "LDO")\n'
        '    (pad "2" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "GND"))\n'
        '    (pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu") (net 2 "+5V"))))\n'
    )
    with pytest.raises(ValueError, match="conflicting nets"):
        from_board(boardmod.load_board(p_conf))


def test_l3_analysis_battery_polarity_diode_floating_mosfet_and_controls():
    from pcbkit.analysis import cathode_evidence, cold_start_effect
    # Battery classifier: reject BATSNS/BATDRV/BATFET/MOTOR_B+/LOAD_CELL+/VLIPON, accept PACK_P/CELL_P
    for bad_b in ("BATSNS", "BATDRV", "BATFET", "VBATFB", "MOTOR_B+", "LOAD_CELL+", "SOLAR_CELL", "VLIPON", "VCOINN"):
        assert not is_battery_rail(bad_b), bad_b
    assert is_battery_rail("PACK_P") and is_battery_rail("CELL_P")
    # Battery connector: prefer BAT- over GND, exclude MP pad, handle /Power/B-, exclude holder NTC/ID & stepper A+/A-/B+/B-
    bnl = make({
        "J1": ("Batt", {"1": ("VBAT", "", P), "2": ("/Power/B-", "", P), "3": ("GND", "", P), "MP": ("GND", "", P)}),
        "BT1": ("Holder", {"1": ("+4V2", "+", P), "2": ("GND", "-", P), "3": ("PACK_NTC", "NTC", P)}),
        "J2": ("Stepper", {"1": ("A+", "", P), "2": ("A-", "", P), "3": ("B+", "", P), "4": ("B-", "", P)}),
    })
    ba = analyze(bnl)
    j1_b = next(b for b in ba.battery if b["ref"] == "J1")
    assert j1_b["minus"] == ["2"] and "MP" not in j1_b["minus"]
    bt1_b = [b for b in ba.battery if b["ref"] == "BT1"]
    assert len(bt1_b) == 1 and bt1_b[0]["net"] == "+4V2"
    assert not any(b["ref"] == "J2" for b in ba.battery)
    # cathode_evidence rejects contradictory pinfunction vs K/A pad number (L3B-gpt-13)
    bad_d = make({"D1": ("1N4148", {"A": ("+5V", "K", P), "K": ("GND", "A", P)})})
    assert cathode_evidence(bad_d, "D1") == (None, False)
    # LDO discharge diode (+3V3 -> VIN) does not propagate backward (L3B-gemini-08)
    ldo_d = make({
        "U1": ("LDO", {"1": ("VIN", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("GND", "GND", PI)}),
        "D1": ("1N4148", {"1": ("VIN", "K", P), "2": ("+3V3", "A", P)}),
    })
    assert "VIN" not in analyze(ldo_d).intermediate
    # Control pin normalization: /EN/UVLO, NEN, NCE, NSHDN, LDO1_SHDN (L3B-gpt-16 / L3B-gpt-17 / L3B-fable-02 / L3B-fable-03)
    assert cold_start_effect("/EN/UVLO") == "on"
    assert cold_start_effect("NEN") == "on" and cold_start_effect("NCE") == "on"
    assert cold_start_effect("NSHDN") == "off"
    assert cold_start_effect("LDO1_SHDN") == "on"
    # Buck with internal VREG bias pin STILL traverses SW -> L -> +3V3 for circular EN check (L3B-gemini-04 / L3B-gpt-26)
    buck_vreg = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", PI), "2": ("SW", "SW", PO), "3": ("VREG5", "VREG5", PO),
                        "4": ("EN_N", "EN", "input"), "5": ("GND", "GND", PI)}),
        "L1": ("4.7uH", {"1": ("SW", "1", P), "2": ("+3V3", "2", P)}),
        "R1": r("EN_N", "+3V3", "10k"),
        "C1": c("VIN"), "C2": c("VREG5"), "C3": c("+3V3"),
    })
    assert rules(buck_vreg, "NL012", "error")
    # Power-path PMOS Drain=VBAT -> Source=VSYS preserves VBAT -> VSYS direction (L3B-gemini-07); LED FET not promoted to rail (L3B-gemini-06)
    fet_nl = make({
        "Q1": ("Q_PMOS", {"1": ("GATE1", "G", P), "2": ("VBAT", "D", P), "3": ("VSYS", "S", P)}),
        "Q2": ("Q_PMOS", {"1": ("LED_G", "G", P), "2": ("LED_DRIVE", "D", P), "3": ("+5V", "S", P)}),
        "D1": ("LED", {"1": ("LED_DRIVE", "A", P), "2": ("GND", "K", P)}),
    })
    pt = power_tree(fet_nl)
    assert pt.parts["Q1"].inputs == {"VBAT"} and pt.parts["Q1"].outputs == {"VSYS"}
    assert "Q2" not in pt.parts and "LED_DRIVE" not in analyze(fet_nl).rails
    # MCU with VCAP power_out is NOT a PowerPart and Net-(U1-VCAP) stays out of rails (L3B-gemini-05 / L3B-gpt-24)
    mcu_vcap = make({
        "U1": ("STM32", {"1": ("+3V3", "VDD", PI), "2": ("Net-(U1-VCAP)", "VCAP", PO), "3": ("GND", "GND", PI)}),
        "C1": c("+3V3"), "C2": c("Net-(U1-VCAP)"),
    })
    assert "U1" not in power_tree(mcu_vcap).parts and "Net-(U1-VCAP)" not in analyze(mcu_vcap).rails


def test_l3_netlint_chargers_channels_bootstrap_floating_supply_nl006_nl008_nl009_nl014_nl012():
    # 1. BQ24230/232 (0.50 A / K=870) and CN3052/CN3063 (K=1800, 0.50/0.60 A) + orderable MPN suffixes + ILIM vs Cell_mAh
    bq24232 = make({
        "U1": ("BQ24232RGTR", {"1": ("VBUS", "IN", PI), "2": ("VBAT", "BAT", PO), "3": ("ISET_N", "ISET", P),
                               "4": ("ILIM_N", "ILIM", P), "5": ("GND", "VSS", PI)}),
        "R1": r("ISET_N", "GND", "1k"),   # 870/1000 = 870 mA > 500 mA max -> ERROR (L3B-gemini-15 / L3B-gemini-19)
        "R2": r("ILIM_N", "GND", "3.3k"),
        "C1": c("VBUS"), "C2": c("VBAT"),
    })
    assert any("exceeding" in f.message for f in rules(bq24232, "NL007", "error"))
    cn3052 = make({
        "U1": ("CN3052", {"1": ("VBUS", "VCC", PI), "2": ("VBAT", "BAT", PO), "3": ("ISET_N", "ISET", P), "4": ("GND", "GND", PI)}),
        "R1": r("ISET_N", "GND", "2k"),   # 1800/2000 = 900 mA > 500 mA max -> ERROR (L3B-gemini-16)
        "C1": c("VBUS"), "C2": c("VBAT"),
    })
    assert any("exceeding" in f.message for f in rules(cn3052, "NL007", "error"))
    # Strict IC max (no 5% slack: 1.95k on MCP73831 = 513 mA > 500 mA -> ERROR, L3B-gpt-70)
    mcp_513 = make({
        "U1": ("MCP73831T-2ACI/OT", {"1": ("VBUS", "VDD", PI), "2": ("VBAT", "VBAT", PO), "3": ("P", "PROG", P), "4": ("GND", "VSS", PI)}),
        "R1": r("P", "GND", "1.95k"), "C1": c("VBUS"), "C2": c("VBAT"),
    })
    assert any("exceeding" in f.message for f in rules(mcp_513, "NL007", "error"))
    # ILIM on BQ24075 NOT compared against small Cell_mAh (L3B-gemini-20)
    bq_ilim = make({
        "U1": ("BQ24075RGTR", {"1": ("VBUS", "IN", PI), "2": ("VBAT", "BAT", PO), "3": ("ISET_N", "ISET", P),
                               "4": ("ILIM_N", "ILIM", P), "5": ("GND", "VSS", PI)}),
        "R1": r("ISET_N", "GND", "4.7k"),  # 189 mA <= 250 mAh
        "R2": r("ILIM_N", "GND", "1.55k"), # 1000 mA input limit <= 1500 mA IC max (valid with 250 mAh cell!)
        "C1": c("VBUS"), "C2": c("VBAT"),
    })
    bq_ilim.components["U1"].fields["Cell_mAh"] = "250"
    assert rules(bq_ilim, "NL007", "error") == []

    # 2. Channel-matched _own_output catches crossed FB1->VOUT2 / FB2->VOUT1 (L3B-gemini-17 / L3B-gpt-62)
    dual_cross = make({
        "U1": ("DualBuck", {"1": ("VIN", "VIN", PI), "2": ("+3V3", "VOUT1", PO), "3": ("+1V8", "VOUT2", PO),
                            "4": ("FB1_N", "FB1", "input"), "5": ("FB2_N", "FB2", "input"), "6": ("GND", "GND", PI)}),
        "R1": r("+1V8", "FB1_N", "20k"), "R2": r("FB1_N", "GND", "10k"),
        "R3": r("+3V3", "FB2_N", "45k"), "R4": r("FB2_N", "GND", "10k"),
        "C1": c("VIN"),
    })
    assert len(rules(dual_cross, "NL006", "error")) >= 2

    # 3. NL002: floating high-side gate driver VDDA decoupled to switch-node return PHASE_A (VSSA pin) passes;
    #    missing cap hints PHASE_A NOT global GND (L3B-gemini-18); isolated VCC2 capped to GND1 fails (L3B-gemini-21)
    gate_drv_ok = make({
        "U1": ("UCC21520", {"1": ("+5V", "VCCI", PI), "2": ("GND", "GNDI", PI),
                            "3": ("VDDA_N", "VDDA", PI), "4": ("PHASE_A", "VSSA", PI)}),
        "C1": c("+5V"), "C2": ("100nF", {"1": ("VDDA_N", "", P), "2": ("PHASE_A", "", P)}),
    })
    assert rules(gate_drv_ok, "NL002", "error") == []
    gate_drv_miss = make({
        "U1": ("UCC21520", {"1": ("+5V", "VCCI", PI), "2": ("GND", "GNDI", PI),
                            "3": ("VDDA_N", "VDDA", PI), "4": ("PHASE_A", "VSSA", PI)}),
        "C1": c("+5V"),
    })
    errs_gd = rules(gate_drv_miss, "NL002", "error")
    assert len(errs_gd) == 1 and "PHASE_A" in errs_gd[0].hint and "NOT to global GND" in errs_gd[0].hint
    iso_bad = make({
        "U1": ("ISO7741", {"1": ("VCC1", "VCC1", PI), "2": ("GND1", "GND1", PI),
                           "3": ("VCC2", "VCC2", PI), "4": ("GND2", "GND2", PI)}),
        "C1": c("VCC1", "GND1"), "C2": c("VCC2", "GND1"),
    })
    assert any("GND2" in f.message for f in rules(iso_bad, "NL002", "error"))
    # Bootstrap: BOOT->FB fails (L3B-gpt-50), BOOT->R_boot->C_boot->SW passes (L3B-gemini-22), extra BOOT->GND errors (L3B-gpt-52)
    boot_fb = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", PI), "2": ("BST_N", "BST", P), "3": ("SW", "SW", PO),
                        "4": ("FB_N", "FB", "input"), "5": ("GND", "GND", PI)}),
        "C1": c("VIN"), "C2": ("100nF", {"1": ("BST_N", "", P), "2": ("FB_N", "", P)}),
    })
    assert rules(boot_fb, "NL002", "error")
    boot_r = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", PI), "2": ("BST_N", "BST", PI), "3": ("SW", "SW", PO), "4": ("GND", "GND", PI)}),
        "C1": c("VIN"), "R1": r("BST_N", "BST_MID", "4.7"), "C2": ("100nF", {"1": ("BST_MID", "", P), "2": ("SW", "", P)}),
    })
    assert rules(boot_r, "NL002", "error") == []

    # 4. NL006: isolated bottom return errors (L3B-gpt-64), impossible 0V-FB inverting rejected (L3B-gpt-67), LM317 470R warns (L3B-gpt-66)
    iso_fb = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("FB_N", "FB", "input"), "4": ("GND1", "GND", PI)}),
        "R1": r("+3V3", "FB_N", "45k"), "R2": r("FB_N", "GND2", "10k"), "C1": c("VIN", "GND1"),
    })
    assert any("reference ground" in f.message for f in rules(iso_fb, "NL006", "error"))
    inv_bad = make({
        "U1": ("InvReg", {"1": ("VIN", "VIN", PI), "2": ("-5V", "VOUT", PO), "3": ("FB_N", "FB", "input"), "4": ("GND", "GND", PI)}),
        "R1": r("-5V", "FB_N", "40k"), "R2": r("FB_N", "GND", "10k"), "C1": c("VIN"),
    })
    inv_bad.components["U1"].fields["Vref"] = "1.25V"
    assert any("6.25 V" in f.message for f in rules(inv_bad, "NL006", "error"))
    lm_470 = make({
        "U1": ("LM317", {"1": ("+12V", "IN", PI), "2": ("+3V3", "OUT", PO), "3": ("ADJ_N", "ADJ", "input")}),
        "R1": r("+3V3", "ADJ_N", "470"), "R2": r("ADJ_N", "GND", "770"), "C1": c("+12V"),
    })
    assert any("minimum load" in f.message for f in rules(lm_470, "NL006", "warning"))

    # 5. NL008: SDA/SCL shorted together error (L3B-gpt-78), 0R pull-down error (L3B-gemini-32), 24k weak pull-up warns (L3B-gpt-83),
    #    single-rail 5V pull-up on 3.3V device warns (L3B-gpt-81 / L3C-gpt-263), level shifter stays clean
    i2c_short = make({
        "U1": ("MCU", {"1": ("I2C_SHORT", "SDA", P), "2": ("I2C_SHORT", "SCL", P), "3": ("+3V3", "VDD", PI), "4": ("GND", "GND", PI)}),
        "R1": r("I2C_SHORT", "+3V3", "24k"), "R2": r("I2C_SHORT", "GND", "0R"), "C1": c("+3V3"),
    })
    assert any("SDA and SCL" in f.message for f in rules(i2c_short, "NL008", "error"))
    assert any("shorted to GND" in f.message for f in rules(i2c_short, "NL008", "error"))
    assert any("too weak" in f.message for f in rules(i2c_short, "NL008", "warning"))
    i2c_overv = make({
        "U1": ("Sensor", {"1": ("I2C_SDA", "SDA", P), "2": ("+3V3", "VDD", PI), "3": ("GND", "GND", PI)}),
        "R1": r("I2C_SDA", "+5V", "4.7k"), "C1": c("+3V3"), "C2": c("+5V"),
    })
    assert any("exceeds U1's supply" in f.message for f in rules(i2c_overv, "NL008", "warning"))
    i2c_lvl = make({
        "U1": ("PCA9306", {"1": ("I2C_SDA", "SDA2", P), "2": ("+1V8", "VCCA", PI), "3": ("+3V3", "VCCB", PI), "4": ("GND", "GND", PI)}),
        "R1": r("I2C_SDA", "+3V3", "4.7k"), "C1": c("+1V8"), "C2": c("+3V3"),
    })
    assert rules(i2c_lvl, "NL008", "warning") == []

    # 6. NL009: symmetric pull-up-only disable warns (L3B-gpt-85 / L3B-gemini-33); bare RESET tied high does NOT false-warn (L3B-gpt-86)
    nl009_sym = make({
        "U1": ("Reg", {"1": ("EN_N", "~{EN}", "input"), "2": ("+3V3", "RESET", "input"), "3": ("+3V3", "VDD", PI), "4": ("GND", "GND", PI)}),
        "R1": r("EN_N", "+3V3", "10k"), "C1": c("+3V3"),
    })
    w9 = rules(nl009_sym, "NL009", "warning")
    assert len(w9) == 1 and "~{EN}" in w9[0].message

    # 7. NL014: _cap_plus contradiction (L3B-gpt-87), BAV99 KA->K short (L3B-gpt-88), 0.3V Schottky rail-to-rail (L3B-gpt-90), D-prefixed ESD single-pin fault (L3B-gemini-26)
    cap_contra = make({
        "C1": ("10uF Tantalum", {"K": ("+5V", "+", P), "A": ("GND", "-", P)}),
        "J1": ("Conn", {"1": ("+5V", "", P), "2": ("GND", "", P)}),
    })
    assert any("no identifiable + pin" in f.message for f in rules(cap_contra, "NL014", "warning"))
    bav_ka = make({
        "D1": ("BAV99", {"1": ("SIG", "A", P), "2": ("GND", "K", P), "3": ("+3V3", "KA", P)}),
        "J1": ("Conn", {"1": ("+3V3", "", P), "2": ("GND", "", P)}),
    })
    assert any("conducts immediately" in f.message for f in rules(bav_ka, "NL014", "error"))
    schottky_r2r = make({
        "D1": ("BAT54", {"1": ("+1V2", "K", P), "2": ("+1V8", "A", P)}),
        "J1": ("Conn", {"1": ("+1V8", "", P), "2": ("+1V2", "", P), "3": ("GND", "", P)}),
    })
    assert any("conducts forward" in f.message for f in rules(schottky_r2r, "NL014", "error"))
    esd_d = make({
        "D2": ("USBLC6-2", {"1": ("USB_DP", "IO1", P), "2": ("GND", "GND", P), "3": ("USB_DM", "IO2", P), "5": ("GND", "VBUS", P)}),
        "J1": ("USB", {"1": ("USB_DP", "", P), "2": ("USB_DM", "", P), "3": ("GND", "", P)}),
    })
    assert any("supply pin" in f.message for f in rules(esd_d, "NL014", "error"))

    # 8. NL012: ungated intermediate LDO cycle (L3B-gemini-28), MODE does not mask EN error (L3B-gemini-29), VCORE+IOVDD GPIO deadlock (L3B-gemini-30)
    ungated_cyc = make({
        "U1": ("LDO", {"1": ("VIN", "VIN", PI), "2": ("+5V", "VOUT", PO), "3": ("EN1", "EN", "input"), "4": ("GND", "GND", PI)}),
        "U2": ("LDO", {"1": ("VIN", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("EN2", "EN", "input"), "4": ("GND", "GND", PI)}),
        "U3": ("LDO", {"1": ("+3V3", "VIN", PI), "2": ("+1V8", "VOUT", PO), "3": ("GND", "GND", PI)}),
        "R1": r("EN2", "+5V", "10k"), "R2": r("EN1", "+1V8", "10k"),
        "C1": c("VIN"), "C2": c("+3V3"),
    })
    assert any("mutual startup deadlock" in f.message for f in rules(ungated_cyc, "NL012", "error"))
    vcore_gpio = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", PI), "2": ("+1V2", "VOUT", PO), "3": ("EN_N", "EN", "input"), "4": ("GND", "GND", PI)}),
        "U2": ("SoC", {"1": ("+3V3_EXT", "IOVDD", PI), "2": ("+1V2", "VCORE", PI), "3": ("EN_N", "GPIO1", "output"), "4": ("GND", "GND", PI)}),
        "C1": c("VIN"), "C2": c("+3V3_EXT"), "C3": c("+1V2"),
    })
    assert any("downstream core rail" in f.message for f in rules(vcore_gpio, "NL012", "error"))
