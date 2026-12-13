"""Regression tests for the second-round audit findings (F2-F39), one or more per fix, on small inline netlists."""
import tomllib

from conftest import DEMO
from pcbkit.analysis import USB_NET, analyze
from pcbkit.checks import bom as B
from pcbkit.checks import bringup, guide_lint, netlint
from pcbkit.netlist import Component, Netlist, Node
from pcbkit.values import looks_like_power as is_power_net, rail_voltage
from tests.test_bom import R0402, bom_run
from tests.test_review_fixes import GUIDE

P = "passive"
PI, PO = "power_in", "power_out"


def make(parts: dict, lib: dict | None = None) -> Netlist:
    """parts: ref -> (value, {pin: (net, function, type)}); lib: ref -> library text."""
    comps, nets = {}, {}
    for ref, (value, pins) in parts.items():
        comps[ref] = Component(ref, value, lib=(lib or {}).get(ref, ""))
        for pin, (net, fn, typ) in pins.items():
            nets.setdefault(net, []).append(Node(ref, pin, fn, typ))
    return Netlist("inline", comps, nets)


def r(a, b, value="100k"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def c(a, b="GND", value="10uF"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def found(nl, rule, severity=None):
    return [f for f in netlint.lint(nl).findings if f.rule == rule and (severity is None or f.severity == severity)]


def ldo(en_net="EN", en_fn="EN", extra=None):
    """U1: +5V -> +3V3, enable on en_net."""
    parts = {"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": (en_net, en_fn, "input"),
                            "4": ("GND", "GND", PI)}),
             "C1": c("+5V"), "C2": c("+3V3")}
    parts.update(extra or {})
    return make(parts)


def checks(nl):
    return bringup.plan(analyze(nl))


# ---------------------------------------------------------------- F2 NL006: an empty feedback pin is an error
def test_feedback_pin_with_nothing_on_it_is_an_error():
    nl = make({"U1": ("TPS5430", {"1": ("+12V", "VIN", PI), "2": ("SW", "PH", PO), "3": ("FB_NET", "VSENSE", "input"),
                                  "4": ("GND", "GND", PI)}),
               "C1": c("+12V"), "C9": c("FB_NET", "GND", "10pF")})
    assert [f.ref for f in found(nl, "NL006", "error")] == ["U1"]


# ---------------------------------------------------------------- F3 floating reference: the ADJ-to-GND resistor
def lm317(rt="240", rb="390", rail="+3V3"):
    return make({"U1": ("LM317", {"1": ("+12V", "IN", PI), "2": (rail, "OUT", PO), "3": ("ADJ", "ADJ", "input")}),
                 "R1": r(rail, "ADJ", rt), "R2": r("ADJ", "GND", rb), "C1": c("+12V"), "C2": c(rail)})


def test_floating_regulator_names_the_adj_to_ground_resistor():
    assert found(lm317(), "NL006", "warning") == []
    info = [f for f in found(lm317(), "NL006", "info") if "divider" in f.message]
    assert info and "ADJ-to-GND" in info[0].hint and "open top resistor" not in info[0].hint
    assert found(lm317(rb="1k"), "NL006", "warning")           # 1.25 x (1 + 1000/240) = 6.5 V on a 3.3 V rail
    c5 = [x for x in checks(lm317()) if x["gate"] == "5C"]
    assert "ADJ-to-GND" in c5[0]["expected"] and "runs to its maximum" not in c5[1]["expected"]


# ---------------------------------------------------------------- F4 5B joins are transitive and see switches
def joined_board():
    return make({"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("GND", "GND", PI)}),
                 "FB1": r("+3V3", "+3V3_A", "600R@100MHz"), "FB2": r("+3V3_A", "+3V3_RF", "600R@100MHz"),
                 "SW1": r("+5V", "+5V_SW", "SPDT"),
                 "C1": c("+5V"), "C2": c("+3V3"), "C3": c("+3V3_A"), "C4": c("+3V3_RF"), "C5": c("+5V_SW")})


def test_rails_joined_through_two_ferrites_are_not_a_short_check():
    five_b = [x for x in checks(joined_board()) if x["gate"] == "5B"]
    pair = next(x for x in five_b if {"+3V3", "+3V3_RF"} <= set(x["item"].replace(" (", " ").split()))
    assert "FB1, FB2" in pair["item"] and pair.get("critical") and "min_ohms" not in pair["limit"] and pair["limit"]["max_ohms"] <= 50.0
    sw = next(x for x in five_b if "+5V_SW" in x["item"] and "+5V " in x["item"] + " ")
    assert "SW1 open" in sw["item"] and sw["critical"]
    plain = next(x for x in five_b if "+5V to +3V3 " in x["item"] + " ")
    assert plain["critical"]


def test_diode_join_asks_for_diode_mode():
    nl = make({"D1": ("BAT54", {"1": ("+3V3", "K", P), "2": ("+5V", "A", P)}), "C1": c("+5V"), "C2": c("+3V3")})
    pair = next(x for x in checks(nl) if x["gate"] == "5B")
    assert "diode mode" in pair["expected"] and "junction for a diode" not in pair["expected"]


# ---------------------------------------------------------------- F6/F7/F8 Phase 6 with a battery board
def battery_board(extra=None):
    parts = {"U2": ("Charger", {"1": ("VBUS", "IN", PI), "2": ("VSYS", "OUT", PO), "3": ("VBAT", "BAT", P),
                                "4": ("CHG_EN", "~{CE}", "input"), "5": ("GND", "GND", PI)}),
             "R1": r("CHG_EN", "GND", "10k"), "J1": ("Battery", {"1": ("VBAT", "", P), "2": ("GND", "", P)}),
             "J2": ("USB_C", {"1": ("VBUS", "VBUS", P), "2": ("GND", "GND", P)}),
             "C1": c("VBUS"), "C2": c("VSYS"), "C3": c("VBAT")}
    parts.update(extra or {})
    return make(parts)


def test_battery_is_never_a_phase6_source():
    plan = checks(battery_board())
    assert not [x for x in plan if x["phase"] == 6 and "isolation" in x["item"].lower()]
    iso = [x for x in plan if x["phase"] == 8 and "isolation" in x["item"].lower()]
    assert iso and iso[0]["critical"] and iso[0]["limit"] == {"v_abs_max": 0.2}
    p8 = [x["item"] for x in plan if x["phase"] == 8]
    assert p8.index(next(i for i in p8 if "polarity" in i)) < p8.index(iso[0]["item"])


def test_two_bench_sources_get_phase6_isolation_without_a_cell():
    plan = checks(battery_board({"J3": ("DC_jack", {"1": ("VIN", "", P), "2": ("GND", "", P)}), "C4": c("VIN"),
                                 "D1": ("SS14", {"1": ("VSYS", "K", P), "2": ("VIN", "A", P)})}))
    iso = next(x for x in plan if x["phase"] == 6 and "isolation" in x["item"].lower())
    assert "No cell fitted" in iso["how"]


def test_control_pin_check_says_no_cell_and_psu_check_is_critical():
    plan = checks(battery_board())
    ctl = [x for x in plan if x["phase"] == 6 and "level" in x["item"]]
    assert ctl and all("no cell fitted" in x["how"] for x in ctl)
    psu = next(x for x in plan if x["item"].startswith("PSU voltage"))
    assert psu["critical"]


def test_fire_safe_surface_for_the_first_cell():
    first = next(x for x in checks(battery_board()) if x["item"].startswith("First real cell"))
    assert "fire-safe" in first["how"]


# ---------------------------------------------------------------- F9 battery net with no connector
def bare_battery():
    return battery_board({"J1": c("VSYS", "GND", "1uF"), "TP1": ("TP", {"1": ("VBAT", "", P)})})


def test_battery_on_bare_pads_warns_and_gets_a_polarity_check():
    assert [f.net for f in found(bare_battery(), "NL010", "warning")] == ["VBAT"]
    assert found(battery_board(), "NL010", "warning") == []
    plan = checks(bare_battery())
    pol = [x for x in plan if x["phase"] == 8 and "polarity" in x["item"].lower()]
    assert pol and pol[0]["critical"] and "VBAT" in pol[0]["item"]
    note = [x for x in plan if x["phase"] == 6 and "VBAT" in x["item"]]
    assert all("no cell" in (x["how"] + x["expected"]).lower() for x in note)


def test_battery_signal_nets_are_not_battery_rails():
    nl = battery_board({"R5": r("VBAT_SENSE", "VBAT", "100k"), "R6": r("VBAT_SENSE", "GND", "100k")})
    assert found(nl, "NL010", "warning") == []


# ---------------------------------------------------------------- F11/F12 NL014 false positives
def test_bidirectional_tvs_with_a1_a2_pins_is_not_reversed():
    nl = make({"D1": ("D_TVS", {"1": ("GND", "A1", P), "2": ("+5V", "A2", P)}), "C1": c("+5V")})
    assert found(nl, "NL014") == []


def test_cathode_pin_named_c_is_read():
    bad = make({"D1": ("SS14", {"1": ("GND", "C", P), "2": ("+5V", "A", P)}), "C1": c("+5V")})
    good = make({"D1": ("SS14", {"1": ("+5V", "C", P), "2": ("GND", "A", P)}), "C1": c("+5V")})
    assert found(bad, "NL014", "error") and found(good, "NL014") == []


def test_manufacturer_name_does_not_make_a_cap_polarized():
    parts = {"C1": ("10uF", {"1": ("GND", "", P), "2": ("+5V", "", P)}), "C2": c("+5V")}
    nl = make(parts)
    nl.components["C1"].fields["Manufacturer"] = "Samsung Electro-Mechanics"
    nl.components["C1"].fields["MPN"] = "CL21A106KAYNNNE"
    assert found(nl, "NL014") == []
    elec = make(parts, lib={"C1": "Device:C_Polarized"})
    assert found(elec, "NL014")


# ---------------------------------------------------------------- F14/F15/F16 NL012
def test_gpio_from_an_mcu_on_the_own_rail_does_not_excuse_a_deadlock():
    nl = ldo("EN_NET", "~{SHDN}", {"R1": r("EN_NET", "+3V3"), "R2": r("EN_NET", "GPIO_HOLD", "1k"),
                                   "U2": ("MCU", {"1": ("+3V3", "VDD", PI), "2": ("GPIO_HOLD", "PA0", "bidirectional"),
                                                  "3": ("GND", "VSS", PI)})})
    assert [f.ref for f in found(nl, "NL012", "error")] == ["U1"]


def test_a_second_pull_to_the_input_still_downgrades():
    nl = ldo("EN_NET", "~{SHDN}", {"R1": r("EN_NET", "+3V3"), "R2": r("EN_NET", "+5V")})
    assert [f.severity for f in found(nl, "NL012")] == ["warning"]


def test_rail_like_enable_net_names_follow_the_pull_ups():
    for name in ("PWREN", "PWR_ON", "VCC_ON"):
        nl = ldo(name, "~{SHDN}", {"R1": r(name, "+3V3")})
        assert [f.severity for f in found(nl, "NL012")] == ["error"], name
    assert found(ldo("+5V", "EN"), "NL012") == []


def test_bare_shdn_in_a_loop_is_an_error_with_unknown_polarity():
    hits = found(ldo("EN_NET", "SHDN", {"R1": r("EN_NET", "+3V3")}), "NL012")
    assert [f.severity for f in hits] == ["error"] and "no polarity mark" in hits[0].message


def test_inh_and_ps_sync_are_control_pins():
    assert found(ldo("EN_NET", "INH", {"R1": r("EN_NET", "+3V3")}), "NL012")
    assert found(ldo("EN_NET", "PS/SYNC", {"R1": r("EN_NET", "+3V3")}), "NL012")


# ---------------------------------------------------------------- F19/F21 net names
def test_vio_and_v3p3_are_rails():
    assert is_power_net("VIO") and is_power_net("V3P3") and rail_voltage("V3P3") == 3.3
    assert rail_voltage("MCU_V1P8") == 1.8
    assert not is_power_net("PWR_ENABLE")


def test_button_down_is_not_usb():
    for net in ("BTN_DN", "VOL_DN"):
        assert not USB_NET.search(net), net
    for net in ("USB_DN", "USB_DP", "D+", "DN"):
        assert USB_NET.search(net), net


# ---------------------------------------------------------------- F22 BOM011 on board-only footprints
def test_unannotated_board_only_footprint_is_not_a_bom_error(tmp_path):
    parts = [("R1", "10k", R0402, 0, 0, 0, "F.Cu"),
             ("REF**", "LOGO", "Symbol:OSHW-Logo", 9, 0, 0, "F.Cu", {"_attr": "board_only exclude_from_pos_files "
                                                                               "exclude_from_bom", "_pads": 0})]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC\n10k,R1,0402,C25744",
                "Designator,Mid X,Mid Y,Layer,Rotation\nR1,0,0,Top,0")
    assert "BOM011" not in {f.rule for f in r.findings}


# ---------------------------------------------------------------- F38 BU001/BU002 write nothing
def test_unusable_plan_writes_no_files(tmp_path):
    net = tmp_path / "x.net"
    net.write_text('(export (version "E") (components (comp (ref "R1") (value "1k")))'
                   ' (nets (net (code "1") (name "A") (node (ref "R1") (pin "1")))'
                   ' (net (code "2") (name "B") (node (ref "R1") (pin "2")))))')
    r = bringup.run(str(net), str(tmp_path / "out"), title="x")
    assert "BU001" in {f.rule for f in r.findings}
    assert not (tmp_path / "out" / "bringup-log.toml").exists() and not (tmp_path / "out" / "bringup-plan.md").exists()


# ---------------------------------------------------------------- F39 rework after_phase must be an integer
def test_rework_with_a_string_phase_is_not_skipped(tmp_path):
    from tests.test_gate import make_log, rules
    rework = '\n[[rework]]\nwhat = "U2"\nafter_phase = "5"\nrechecked = true\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=rework), 6))


# ---------------------------------------------------------------- guide lint
def lint(tmp_path, text):
    p = tmp_path / "guide.md"
    p.write_text(text)
    return {f.rule for f in guide_lint.run(str(p)).findings if f.severity in ("error", "warning")}


def test_cut_power_is_not_a_supply_step(tmp_path):
    for tail in ("10. Stop rule: cut power if the bench supply hits its limit or the battery connector warms.\n",
                 "10. If the battery connector or the bench supply gets hot, cut power at once.\n",
                 "10. Remove power before you touch the battery connector.\n"):
        assert "GL015" not in lint(tmp_path, GUIDE + tail), tail
    assert "GL015" in lint(tmp_path, GUIDE + "10. Power the battery connector from the bench supply.\n")


def test_equipment_line_is_not_a_power_on_step(tmp_path):
    text = GUIDE.replace("# Guide\n", "# Guide\nTools: ESD mat, DMM, bench PSU, microscope.\n", 1)
    assert lint(tmp_path, text) == set()


def test_injection_step_is_not_first_power(tmp_path):
    text = GUIDE.replace("8. Set the bench supply current limit to 50 mA and power on. Switch off at once if the current limit trips or a part gets hot.",
                         "8. Find the short: inject from the bench supply with a 100 mA current limit.\n"
                         "9. Plug the board into the laptop. Unplug it if a part gets hot.")
    assert "GL009" in lint(tmp_path, text)


def test_first_power_from_a_cell_is_a_power_step(tmp_path):
    text = GUIDE.replace("8. Set the bench supply current limit to 50 mA and power on. Switch off at once if the current limit trips or a part gets hot.",
                         "8. Check polarity, then connect the battery; the board starts. Unplug it if a part gets hot.")
    assert "GL009" in lint(tmp_path, text)


def test_cannot_negates_a_check(tmp_path):
    assert "GL011" in lint(tmp_path, GUIDE + "10. You cannot check polarity here. Connect the battery.\n")


def test_freeze_spray_is_not_suggested_for_hot_spots():
    import re
    from pcbkit.checks.guide_lint import TOPICS
    assert not re.search(TOPICS["localize"], "use freeze spray, then let the IPA evaporate", re.I)
