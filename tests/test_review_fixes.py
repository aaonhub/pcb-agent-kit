"""Regression tests for faults found in the first multi-model design review of pcbkit."""
from pcbkit.analysis import analyze, power_tree, probe_point
from pcbkit.checks import guide_lint, netlint
from pcbkit.checks.bringup import _toml_str
from pcbkit.netlist import Component, Netlist, Node

P = "passive"


def make(parts: dict, dnp: tuple = ()) -> Netlist:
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


def rules(nl, rule):
    return [f for f in netlint.lint(nl).findings if f.rule == rule]


# ---------------------------------------------------------------- NL012 and the power tree
def test_enable_loop_seen_when_the_rail_also_feeds_the_parts_own_bias_pin():
    # A charger whose VDD bias pin sits on +3V3, which it feeds through VSYS and an LDO. EN tied to +3V3 is
    # still a deadlock: the bias pin must not hide the loop.
    nl = make({
        "U1": ("Charger", {"1": ("VBUS", "IN", P), "2": ("VSYS", "OUT", P), "3": ("+3V3", "VDD", P),
                           "4": ("EN_CHG", "EN", P), "5": ("GND", "GND", P)}),
        "U2": ("LDO", {"1": ("VSYS", "VIN", P), "2": ("+3V3", "VOUT", P), "3": ("VSYS", "EN", P),
                       "4": ("GND", "GND", P)}),
        "R1": r("EN_CHG", "+3V3"),
        "C1": c("VBUS"), "C2": c("VSYS"), "C3": c("+3V3"),
    })
    hits = rules(nl, "NL012")
    assert [(f.ref, f.severity) for f in hits] == [("U1", "error")]


def test_mcu_with_vdd_only_is_a_load():
    nl = make({"U1": ("MCU", {"1": ("+3V3", "VDD", P), "2": ("+3V3_A", "VDDA", P), "3": ("GND", "VSS", P)})})
    assert power_tree(nl).parts == {}


# ---------------------------------------------------------------- DNP
def test_dnp_cap_does_not_satisfy_decoupling():
    nl = make({"U1": ("MCU", {"1": ("+3V3", "VDD", "power_in"), "2": ("GND", "VSS", "power_in")}),
               "C1": c("+3V3")}, dnp=("C1",))
    assert [f.ref for f in rules(nl, "NL002") if f.severity == "error"] == ["U1"]
    assert any("C1" in f.message for f in rules(nl, "NL000"))


def test_dnp_property_value_no_is_fitted(tmp_path):
    from pcbkit.netlist import from_kicad_netlist
    p = tmp_path / "x.net"
    p.write_text('(export (version "E") (components '
                 '(comp (ref "R1") (value "10k") (property (name "DNP") (value "No"))) '
                 '(comp (ref "R2") (value "10k") (property (name "dnp"))) '
                 '(comp (ref "R3") (value "10k") (property (name "DNP") (value "yes")))) (nets))')
    nl = from_kicad_netlist(p)
    assert [nl.components[x].dnp for x in ("R1", "R2", "R3")] == [False, True, True]


# ---------------------------------------------------------------- battery, probes
def test_battery_status_net_is_not_a_battery():
    nl = make({"J2": ("Conn_01x03", {"1": ("BAT_STAT", "", P), "2": ("VBAT_ADC", "", P), "3": ("GND", "", P)}),
               "J1": ("JST", {"1": ("VBAT", "", P), "2": ("GND", "", P)})})
    assert [b["ref"] for b in analyze(nl).battery] == ["J1"]


def test_ground_probe_prefers_a_reachable_pad():
    nl = make({"U1": ("QFN", {"17": ("GND", "EP", P), "1": ("+3V3", "VDD", P)}),
               "C1": c("+3V3")})
    assert probe_point(analyze(nl), "GND").startswith("C1")


# ---------------------------------------------------------------- NL002 / NL005 / NL006 / NL009 / NL014
def test_bootstrap_pin_needs_no_cap_to_ground():
    nl = make({"U1": ("Buck", {"1": ("VIN", "VIN", "power_in"), "2": ("BST_NET", "BST", "power_in"),
                               "3": ("SW", "SW", "power_out"), "4": ("GND", "GND", "power_in")}),
               "C1": c("VIN"), "C2": c("BST_NET", "SW", "100n")})
    assert not [f for f in rules(nl, "NL002") if f.severity == "error"]


def test_cc_pins_shorted_together():
    nl = make({"J1": ("USB_C", {"A5": ("CC", "CC1", P), "B5": ("CC", "CC2", P), "A1": ("GND", "GND", P)}),
               "R1": r("CC", "GND", "5.1k")})
    assert any(f.severity == "error" for f in rules(nl, "NL005"))


def test_esd_array_is_not_a_cc_controller():
    nl = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P), "B5": ("CC2", "CC2", P), "A1": ("GND", "GND", P)}),
               "U5": ("USBLC6-2SC6", {"1": ("CC1", "IO1", P), "2": ("GND", "GND", P)}),
               "R2": r("CC2", "GND", "5.1k")})
    assert any(f.net == "CC1" for f in rules(nl, "NL005"))


def test_swapped_divider_implies_a_bad_reference():
    # 1.0 V rail with top 22k and bottom 100k gives a 0.82 V reference: fine. Swapped, it gives 0.18 V.
    def board(top, bottom):
        return make({"U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("+1V0", "VOUT", P), "3": ("FB", "FB", P),
                                     "4": ("GND", "GND", P)}),
                     "R1": r("+1V0", "FB", top), "R2": r("FB", "GND", bottom)})
    assert not [f for f in rules(board("22k", "100k"), "NL006") if f.severity == "warning"]
    assert [f for f in rules(board("100k", "22k"), "NL006") if f.severity == "warning"]


def test_series_resistor_to_button_is_not_a_pull():
    nl = make({"U1": ("MCU", {"1": ("NRST", "NRST", P), "2": ("+3V3", "VDD", P)}),
               "R1": r("NRST", "BTN"), "SW1": ("SW", {"1": ("BTN", "", P), "2": ("GND", "", P)})})
    assert rules(nl, "NL009")


def test_reversed_diode_and_cap_across_a_rail():
    nl = make({"D1": ("SMAJ5.0A", {"1": ("GND", "K", P), "2": ("+5V", "A", P)}),
               "C1": ("100uF", {"1": ("GND", "+", P), "2": ("+5V", "-", P)}),
               "D2": ("SMAJ5.0A", {"1": ("+5V", "K", P), "2": ("GND", "A", P)})})
    nl.components["C1"].footprint = "Capacitor_Tantalum_SMD:CP_EIA-3528-21_Kemet-B"
    hits = rules(nl, "NL014")
    assert sorted((f.ref, f.severity) for f in hits) == [("C1", "error"), ("D1", "error")]


# ---------------------------------------------------------------- guide lint
GUIDE = """# Guide
1. Wear an ESD strap.
2. Bare board: meter VBUS to GND before paste.
3. Apply paste and place parts. Check polarity of D1.
4. Reflow.
5. Short check: VBUS to GND and +3V3 to GND. Rail-to-rail: VBUS to +3V3.
6. Measure the feedback node to GND and to +3V3 with a meter.
7. If a rail beeps, inject current with a thermal camera to find it.
8. Set the bench supply current limit to 50 mA and power on. Switch off at once if the current limit trips or a part gets hot.
9. Record readings in the log.
"""


def lint(tmp_path, text):
    p = tmp_path / "guide.md"
    p.write_text(text)
    return {f.rule for f in guide_lint.run(str(p)).findings if f.severity in ("error", "warning")}


def test_negation_later_in_the_sentence_does_not_hide_a_battery_connect(tmp_path):
    text = GUIDE + "10. Connect the LiPo battery now, and do not leave the first charge unattended.\n"
    assert "GL011" in lint(tmp_path, text)


def test_red_led_is_not_a_polarity_check(tmp_path):
    text = GUIDE + "10. Connect the battery and verify the red LED turns on.\n"
    assert "GL011" in lint(tmp_path, text)


def test_confirming_no_short_still_counts_as_a_short_check(tmp_path):
    text = GUIDE.replace("5. Short check: VBUS to GND and +3V3 to GND.",
                         "5. Measure each rail to GND, confirming no short.")
    assert "GL005" not in lint(tmp_path, text)


def test_placing_the_divider_is_not_a_feedback_check(tmp_path):
    text = GUIDE.replace("6. Measure the feedback node to GND and to +3V3 with a meter.", "6. Inspect the feedback divider fillets.")
    assert "GL008" in lint(tmp_path, text + "11. Power the buck regulator.\n")


def test_bullet_steps_are_ordered(tmp_path):
    text = "\n".join(("- " + line.split(". ", 1)[1]) if line[:1].isdigit() else line for line in GUIDE.splitlines())
    assert lint(tmp_path, text + "\n") == set()
    bad = text.replace("- Short check", "- Power on now with a current limit.\n- Short check")
    assert "GL005" in lint(tmp_path, bad + "\n")


# ---------------------------------------------------------------- log escaping
def test_toml_string_escapes_control_characters():
    import tomllib
    s = 'two\nlines "quoted" \\ tab\t bell\x07'
    assert tomllib.loads("a = " + _toml_str(s))["a"] == s
