"""NL012 circular enable and NL013 power sequence, on small inline netlists.

Real KiCad symbols often mark every pin "passive", so most cases here do too:
the power tree has to come from pin names.
"""
from pcbkit.checks import netlint
from pcbkit.netlist import Component, Netlist, Node


def make(parts: dict) -> Netlist:
    """parts: ref -> (value, {pin: (net, function, type)})"""
    comps, nets = {}, {}
    for ref, (value, pins) in parts.items():
        comps[ref] = Component(ref, value)
        for pin, (net, fn, typ) in pins.items():
            nets.setdefault(net, []).append(Node(ref, pin, fn, typ))
    return Netlist("inline", comps, nets)


P = "passive"


def r(net_a, net_b, value="100k"):
    return (value, {"1": (net_a, "", P), "2": (net_b, "", P)})


def charger_board(en2_net: str, extra: dict | None = None) -> Netlist:
    """USB -> power-path charger (IN, OUT=VSYS, BAT) -> buck-boost (VIN=VSYS, VOUT=+3V3)."""
    parts = {
        "U2": ("PowerPath_Charger", {
            "13": ("CHG_IN", "IN", P), "10": ("VSYS", "OUT", P), "2": ("VBAT", "BAT", P),
            "5": (en2_net, "EN2", P), "6": ("GND", "EN1", P), "4": ("GND", "~{CE}", P),
            "7": ("PGOOD", "~{PGOOD}", P), "8": ("GND", "VSS", P)}),
        "U4": ("BuckBoost", {
            "10": ("VSYS", "VIN", P), "6": ("+3V3", "VOUT", P), "1": ("EN_3V3", "EN", P),
            "9": ("SW1", "L1", P), "7": ("SW2", "L2", P), "8": ("GND", "GND", P)}),
        "L1": ("1uH", {"1": ("SW1", "1", P), "2": ("SW2", "2", P)}),
        "R34": r("EN_3V3", "VSYS", "1M"),
        "R9": r("PGOOD", "+3V3"),
        "C1": ("10uF", {"1": ("CHG_IN", "", P), "2": ("GND", "", P)}),
        "C2": ("22uF", {"1": ("VSYS", "", P), "2": ("GND", "", P)}),
        "C3": ("22uF", {"1": ("+3V3", "", P), "2": ("GND", "", P)}),
        "C4": ("10uF", {"1": ("VBAT", "", P), "2": ("GND", "", P)}),
        "J1": ("Battery", {"1": ("VBAT", "", P), "2": ("GND", "", P)}),
    }
    parts.update(extra or {})
    return make(parts)


def found(nl, rule):
    return [f for f in netlint.lint(nl).findings if f.rule == rule]


def test_charger_mode_pin_on_its_own_downstream_rail():
    # The bench bug: EN2 tied to +3V3, which the charger feeds through VSYS and the buck-boost.
    hits = found(charger_board("+3V3"), "NL012")
    assert [(f.ref, f.severity) for f in hits] == [("U2", "error")]
    assert "U2 -> VSYS -> U4 -> +3V3" in hits[0].message
    assert "EN2" in hits[0].message


def test_mode_pin_through_a_pull_up_is_still_circular():
    nl = charger_board("EN2_NET", {"R20": r("EN2_NET", "+3V3", "10k")})
    hits = found(nl, "NL012")
    assert len(hits) == 1 and "R20" in hits[0].message


def test_mode_pin_from_the_input_side_is_fine():
    assert found(charger_board("EN2_NET", {"R20": r("EN2_NET", "CHG_IN", "10k")}), "NL012") == []
    assert found(charger_board("GND"), "NL012") == []


def test_power_good_pull_up_to_own_rail_is_not_a_control_pin():
    # U2 ~PGOOD is pulled to +3V3 (downstream) in every case above; it is an output, so no finding for it.
    assert all("PGOOD" not in f.message for f in found(charger_board("GND"), "NL012"))


def test_enable_tied_to_own_input_is_fine():
    nl = make({
        "U1": ("LDO", {"1": ("VIN", "IN", "power_in"), "5": ("+3V3", "OUT", "power_out"), "3": ("VIN", "EN", "input"),
                       "2": ("GND", "GND", "power_in")}),
    })
    assert found(nl, "NL012") == []


def test_buck_enable_on_its_own_output_through_the_inductor():
    nl = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("SW", "SW", P), "3": ("EN", "EN", P), "4": ("GND", "GND", P)}),
        "L1": ("4.7uH", {"1": ("SW", "1", P), "2": ("+1V8", "2", P)}),
        "R1": r("EN", "+1V8"),
    })
    hits = found(nl, "NL012")
    assert len(hits) == 1 and "U1 -> SW -> L1 -> +1V8" in hits[0].message


def test_sequenced_enable_is_info_not_error():
    # A load switch whose ON pin follows +3V3 from the buck-boost: a sequence, not a loop.
    nl = charger_board("GND", {
        "U7": ("LoadSwitch", {"1": ("VSYS", "VIN", P), "2": ("+5V_AUX", "VOUT", P), "3": ("+3V3", "ON", P),
                               "4": ("GND", "GND", P)}),
    })
    assert found(nl, "NL012") == []
    info = found(nl, "NL013")
    assert [(f.ref, f.severity) for f in info] == [("U7", "info")]
    assert "waits for U4" in info[0].message


def test_gauge_on_the_battery_is_not_a_power_part():
    nl = charger_board("GND", {
        "U3": ("FuelGauge", {"1": ("VBAT", "VDD", P), "2": ("VBAT", "CELL", P), "3": ("VBAT", "EN", P),
                             "4": ("GND", "GND", P)}),
    })
    assert found(nl, "NL012") == []


def boost_and_ldo(boost_en: tuple) -> Netlist:
    """Battery feeds a boost (VBAT -> L -> SW, VOUT = +5V) and, separately, an LDO (VBAT -> +3V3)."""
    return make({
        "U5": ("Boost", {"1": ("VBAT", "VIN", P), "2": ("SW", "SW", P), "3": ("+5V", "VOUT", P),
                         "4": boost_en, "5": ("GND", "GND", P)}),
        "L1": ("2.2uH", {"1": ("VBAT", "1", P), "2": ("SW", "2", P)}),
        "U6": ("LDO", {"1": ("VBAT", "VIN", P), "2": ("+3V3", "VOUT", P), "3": ("VBAT", "EN", P), "4": ("GND", "GND", P)}),
        "R1": r("BOOST_EN", "+3V3"),
        "J1": ("Battery", {"1": ("VBAT", "", P), "2": ("GND", "", P)}),
    })


def test_boost_inductor_does_not_make_its_own_input_downstream():
    # Reviewer case: SW -> L -> VBAT is the boost's input, so the LDO's +3V3 is not fed by the boost.
    nl = boost_and_ldo(("BOOST_EN", "EN", P))
    assert found(nl, "NL012") == []
    assert [f.ref for f in found(nl, "NL013")] == ["U5"]


def test_active_low_enable_on_own_rail_turns_itself_off():
    # ~CE reads low at a cold start, so U2 starts; when +3V3 rises it pulls ~CE high and turns U2 off. A
    # self-disabling loop (hiccup or oscillation), so an error, not a safe sequence.
    nl = charger_board("GND", {"R21": r("CE_NET", "+3V3")})
    nl.nets["GND"] = [n for n in nl.nets["GND"] if not (n.ref == "U2" and n.pin == "4")]
    nl.nets.setdefault("CE_NET", []).append(Node("U2", "4", "~{CE}", P))
    hits = found(nl, "NL012")
    assert [(f.ref, f.severity) for f in hits] == [("U2", "error")]
    assert "active-low" in hits[0].message and "turns U2 off" in hits[0].message


def test_active_low_shutdown_on_own_rail_is_a_deadlock():
    nl = make({
        "U1": ("LDO", {"1": ("VIN", "IN", P), "2": ("+3V3", "OUT", P), "3": ("SHDN_NET", "~{SHDN}", P),
                       "4": ("GND", "GND", P)}),
        "R1": r("SHDN_NET", "+3V3"),
    })
    hits = found(nl, "NL012")
    assert len(hits) == 1 and "holds U1 off" in hits[0].message


def test_enable_with_a_pull_up_to_the_input_and_hysteresis_to_the_output_is_a_warning():
    nl = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("+3V3", "VOUT", P), "3": ("EN_NET", "EN", P),
                        "4": ("GND", "GND", P)}),
        "R1": r("EN_NET", "VIN", "100k"),
        "R2": r("EN_NET", "+3V3", "1M"),
    })
    # a second source does not prove start-up: the two resistors form a divider, so the pin voltage at a
    # cold start needs a check against the threshold (a warning, not an error)
    hits = found(nl, "NL012")
    assert [(f.ref, f.severity) for f in hits] == [("U1", "warning")]
    assert "also pulled to VIN" in hits[0].message


def test_mcu_with_vdd_and_vbat_is_not_a_power_part():
    nl = charger_board("GND", {
        "U9": ("MCU", {"1": ("+3V3", "VDD", P), "2": ("VBAT", "VBAT", P), "3": ("RST_NET", "EN", P),
                       "4": ("GND", "GND", P)}),
        "R30": r("RST_NET", "VBAT"),
    })
    assert all(f.ref != "U9" for f in found(nl, "NL012") + found(nl, "NL013"))
