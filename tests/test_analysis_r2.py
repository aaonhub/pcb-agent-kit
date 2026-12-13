"""Round-2 review fixes in the netlist model and the shared analysis (netlist.py, analysis.py)."""
import subprocess
import sys

import pytest

from conftest import ROOT
from pcbkit.analysis import (CTRL_PIN, EN_PIN, _pin_name, active_low, analyze, cathode_evidence, cold_start_effect,
                             power_tree, resistors)
from pcbkit.netlist import Component, Netlist, Node, from_kicad_netlist

P = "passive"


def make(parts: dict, dnp: tuple = ()) -> Netlist:
    """parts: ref -> (value, {pin: (net, function, type)})"""
    comps, nets = {}, {}
    for ref, (value, pins) in parts.items():
        comps[ref] = Component(ref, value, dnp=ref in dnp)
        for pin, (net, fn, typ) in pins.items():
            nets.setdefault(net, []).append(Node(ref, pin, fn, typ))
    return Netlist("inline", comps, nets)


def r(a, b, value="100k"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def c(a, b="GND", value="10uF"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def ohms(nl):
    return lambda ref: nl.components[ref].ohms if ref in nl.components else None


def net_file(tmp_path, comps: str, nets: str = "") -> str:
    p = tmp_path / "x.net"
    p.write_text(f'(export (version "E") (components {comps}) (nets {nets}))')
    return str(p)


# ---------------------------------------------------------------- 1. netlist loading and DNP
def test_fitted_drops_nets_left_empty():
    nl = make({"U1": ("MCU", {"1": ("+3V3", "VDD", P), "2": ("GND", "VSS", P)}),
               "R9": r("OPT_A", "OPT_B")}, dnp=("R9",))
    fit = nl.fitted()
    assert "OPT_A" not in fit.nets and "OPT_B" not in fit.nets
    assert "+3V3" in fit.nets


def test_empty_netlist_is_an_error(tmp_path):
    with pytest.raises(ValueError, match="no components"):
        from_kicad_netlist(net_file(tmp_path, ""))


def test_duplicate_reference_is_an_error(tmp_path):
    path = net_file(tmp_path, '(comp (ref "R1") (value "10k")) (comp (ref "R1") (value "1k"))')
    with pytest.raises(ValueError, match="duplicate reference designators R1"):
        from_kicad_netlist(path)


@pytest.mark.parametrize("text", ["()", "(())"])
def test_empty_or_malformed_root_is_a_value_error(tmp_path, text):
    p = tmp_path / "x.net"
    p.write_text(text)
    with pytest.raises(ValueError):
        from_kicad_netlist(p)


def test_cli_exits_2_on_an_empty_netlist(tmp_path):
    path = net_file(tmp_path, "")
    res = subprocess.run([sys.executable, "-m", "pcbkit", "netlint", path], cwd=ROOT, capture_output=True, text=True)
    assert res.returncode == 2 and "no components" in res.stderr


def test_dnp_forms(tmp_path):
    path = net_file(tmp_path,
                    '(comp (ref "R1") (value "10k") (property (name "dnp") (value "")))'      # blank template field
                    '(comp (ref "R2") (value "10k") (property (name "dnp")))'                  # KiCad native flag
                    '(comp (ref "R3") (value "10k") (dnp yes))'
                    '(comp (ref "R4") (value "10k") (dnp no))'
                    '(comp (ref "R5") (value "DNP"))'
                    '(comp (ref "R6") (value "do not populate"))'
                    '(comp (ref "R7") (value "DNI"))'
                    '(comp (ref "R8") (value "10k") (property (name "DNP") (value "")))')
    nl = from_kicad_netlist(path)
    got = {ref: nl.components[ref].dnp for ref in nl.components}
    assert got == {"R1": False, "R2": True, "R3": True, "R4": False, "R5": True, "R6": True, "R7": True, "R8": False}


# ---------------------------------------------------------------- 2. switch nodes and ground order
def buck(sw_net="SW_NODE", out="+3V3"):
    return make({
        "U1": ("Buck", {"1": ("VIN", "VIN", "power_in"), "2": (sw_net, "SW", "power_out"),
                        "3": ("FB", "FB", "input"), "4": ("GND", "GND", "power_in")}),
        "L1": ("4.7uH", {"1": (sw_net, "1", P), "2": (out, "2", P)}),
        "R1": r(out, "FB", "100k"), "R2": r("FB", "GND", "22k"),
        "C1": c("VIN"), "C2": c(out),
    })


def test_switch_node_is_not_a_rail_but_its_output_is():
    nl = buck(out="VOUT_LOCAL")
    assert "SW_NODE" in nl.switch_nets()
    assert "SW_NODE" not in nl.power_nets()
    a = analyze(nl)
    assert "SW_NODE" not in a.rails
    assert "VOUT_LOCAL" in a.rails


def test_switched_rail_name_stays_a_rail():
    # A load-switch output named +3V3_SW is a switched DC rail; a buck's SW pin named +3V3_SW is a switching node.
    ls = make({"U1": ("LoadSwitch", {"1": ("+3V3", "VIN", "power_in"), "2": ("+3V3_SW", "VOUT", "power_out"),
                                     "3": ("GND", "GND", "power_in")})})
    assert "+3V3_SW" in ls.power_nets()
    sw = buck(sw_net="+3V3_SW", out="+3V3")
    assert "+3V3_SW" in sw.switch_nets() and "+3V3_SW" not in sw.power_nets()


def test_ground_sense_net_goes_last():
    nl = make({
        "U1": ("ADC", {str(i): ("GND_SENSE", "", P) for i in range(1, 6)}),
        "U2": ("X", {"1": ("GND", "", P), "2": ("GND", "", P)}),
        "J1": ("Conn", {"1": ("CHASSIS", "", P)}),
    })
    g = nl.ground_nets()
    assert g[0] == "GND"
    assert "GND_SENSE" not in g[:-1]          # absent (not a ground) or last


# ---------------------------------------------------------------- 3. feedback dividers
def test_fb_on_ground_does_not_sweep_board_pull_downs():
    nl = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("GND", "FB", P), "3": ("SW", "SW", P)}),
        "R5": r("I2C_SCL", "GND"), "R6": r("BOOT0", "GND"),
    })
    a = analyze(nl)
    assert a.dividers == []
    assert [g["ic"] for g in a.fb_grounded] == ["U1"]


def test_adj_on_ground_is_not_reported():
    nl = make({"U1": ("AMS1117-3.3", {"1": ("GND", "ADJ/GND", P), "2": ("+3V3", "VOUT", P), "3": ("+5V", "VIN", P)})})
    assert analyze(nl).fb_grounded == []


def test_series_chain_in_the_top_leg_sums():
    nl = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("FB_NET", "FB", P), "3": ("GND", "GND", P), "4": ("+3V3", "VOUT", P)}),
        "R1": r("+3V3", "MID", "330k"), "R2": r("MID", "FB_NET", "120k"), "R3": r("FB_NET", "GND", "100k"),
    })
    d = analyze(nl).dividers[0]
    assert d.top[0][0] == "R2" and d.top[0][2] == "+3V3"
    assert d.chains == {"R2": ["R2", "R1"]}
    rt, rb = d.top_bottom(ohms(nl))
    assert abs(rt - 450e3) < 1 and abs(rb - 100e3) < 1
    lo, hi = d.fb_to_gnd_range(ohms(nl))
    assert abs(hi - 100e3) < 1 and abs(lo - 450e3 * 100e3 / 550e3) < 1
    assert set(d.refs()) == {"R1", "R2", "R3"}


def test_series_chain_in_the_bottom_leg_sums():
    nl = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("FB_NET", "FB", P), "3": ("GND", "GND", P), "4": ("+3V3", "VOUT", P)}),
        "R1": r("+3V3", "FB_NET", "450k"), "R2": r("FB_NET", "MID", "60k"), "R3": r("MID", "GND", "40k"),
    })
    d = analyze(nl).dividers[0]
    assert d.bottom and d.chains == {"R2": ["R2", "R3"]}
    rt, rb = d.top_bottom(ohms(nl))
    assert abs(rt - 450e3) < 1 and abs(rb - 100e3) < 1


def test_tied_fb_and_multi_net_top():
    tied = make({"U1": ("LDO", {"1": ("VIN", "IN", P), "2": ("+3V3", "OUT", P), "3": ("+3V3", "FB", P)})})
    assert analyze(tied).dividers[0].tied
    multi = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("FB_NET", "FB", P), "3": ("GND", "GND", P), "4": ("+3V3", "VOUT", P)}),
        "U2": ("DAC", {"1": ("DAC_OUT", "OUT", P), "2": ("GND", "GND", P)}),
        "R1": r("+3V3", "FB_NET"), "R2": r("DAC_OUT", "FB_NET"), "R3": r("FB_NET", "GND"),
    })
    assert analyze(multi).dividers[0].fb_to_gnd_range(ohms(multi)) is None


def test_floating_regulator_is_detected():
    nl = make({
        "U1": ("LM317", {"1": ("ADJ_NET", "ADJ", P), "2": ("+5V", "VO", P), "3": ("+12V", "VI", P)}),
        "R1": r("+5V", "ADJ_NET", "240"), "R2": r("ADJ_NET", "GND", "720"),
    })
    d = analyze(nl).dividers[0]
    assert d.floating and not d.tied


# ---------------------------------------------------------------- already-applied analysis fixes
def test_battery_returns_and_signals_are_not_the_plus_terminal():
    nl = make({
        "J1": ("Battery", {"1": ("VBAT", "", P), "2": ("VBAT_RTN", "", P)}),
        "J2": ("Sense", {"1": ("BAT_STAT", "", P), "2": ("BATTERY_PRESENT", "", P), "3": ("VBAT_RET", "", P)}),
    })
    b = analyze(nl).battery
    assert [(x["ref"], x["net"]) for x in b] == [("J1", "VBAT")]
    assert b[0]["plus"] == ["1"] and b[0]["minus"] == ["2"]


def test_cathode_evidence():
    named = make({"D1": ("D", {"1": ("A_NET", "A", P), "2": ("K_NET", "K", P)})})
    assert cathode_evidence(named, "D1") == ("K_NET", True)
    anode_only = make({"D1": ("D", {"1": ("X", "ANODE", P), "2": ("Y", "2", P)})})
    assert cathode_evidence(anode_only, "D1") == ("Y", True)
    bare = make({"D1": ("D", {"1": ("X", "", P), "2": ("Y", "", P)})})
    assert cathode_evidence(bare, "D1") == ("X", False)


def test_zero_ohm_link_makes_an_intermediate_node():
    nl = make({"R1": r("+5V", "LOCAL_SUPPLY", "0R"), "C1": c("LOCAL_SUPPLY"), "J1": ("Conn", {"1": ("+5V", "", P)})})
    a = analyze(nl)
    assert "LOCAL_SUPPLY" in a.rails and "R1" in a.intermediate["LOCAL_SUPPLY"]


# ---------------------------------------------------------------- 5. pin names and polarity
@pytest.mark.parametrize("fn,name,low", [
    ("~{CE}", "CE", True), ("/CE", "CE", True), ("!EN", "EN", True), ("CE_N", "CE", True), ("CE#", "CE", True),
    ("RSTN", "RST", True), ("nSHDN", "SHDN", True), ("EN", "EN", False), ("SHDN", "SHDN", False),
    ("RUN", "RUN", False), ("ON", "ON", False), ("ON/~{OFF}", "ON_OFF", False), ("~{ON}/OFF", "ON_OFF", True),
    ("EN/~{DIS}", "EN", False), ("EN/UVLO", "EN", False),
])
def test_pin_name_and_polarity(fn, name, low):
    assert _pin_name(fn) == name
    assert active_low(fn) is low
    assert CTRL_PIN.match(name) or EN_PIN.match(name)


def test_cold_start_effect_uses_the_first_name():
    assert cold_start_effect("ON/~{OFF}") == "off"      # active-high ON: 0 V = off
    assert cold_start_effect("~{ON}/OFF") == "on"
    assert cold_start_effect("/CE") == "on"
    assert CTRL_PIN.match("ON/OFF")


def test_passive_cmos_ldo_is_a_power_part():
    nl = make({"U1": ("XC6220", {"1": ("+5V", "VDD", P), "2": ("+3V3", "VOUT", P), "3": ("+5V", "CE", P),
                                 "4": ("GND", "VSS", P)})})
    part = power_tree(nl).parts["U1"]
    assert part.inputs == {"+5V"} and part.outputs == {"+3V3"}


def test_sensor_with_vdd_and_vout_is_still_a_load():
    nl = make({"U1": ("HallSensor", {"1": ("+3V3", "VDD", P), "2": ("HALL_OUT", "VOUT", P), "3": ("GND", "GND", P)})})
    assert power_tree(nl).parts == {}


# ---------------------------------------------------------------- 12. resistor arrays
def test_resistor_array_gives_no_pairs():
    nl = make({"RN1": ("4x10k", {"1": ("SDA", "", P), "2": ("SCL", "", P), "3": ("+3V3", "", P), "4": ("+3V3", "", P)})})
    assert resistors(nl, "SDA") == []
    assert nl.other_net("RN1", "SDA") is None
    assert analyze(nl).arrays["SDA"] == ["RN1"]
