"""Round-2 review fixes in netlint (NL001-NL014), on small inline netlists."""
from pcbkit.checks import netlint
from pcbkit.netlist import Component, Netlist, Node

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


def r(a, b, value="100k"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def c(a, b="GND", value="10uF"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def rules(nl, rule, severity=None):
    return [f for f in netlint.lint(nl).findings if f.rule == rule and (severity is None or f.severity == severity)]


# ---------------------------------------------------------------- NL001 on the fitted view
def test_pin_left_alone_by_a_dnp_part_warns_with_a_note():
    nl = make({"U1": ("MCU", {"1": ("OPT", "PA0", "input"), "2": ("GND", "VSS", PI)}), "R9": r("OPT", "GND"),
               "C1": c("GND", "+3V3")}, dnp=("R9",))
    hits = rules(nl, "NL001")
    assert [f.net for f in hits if f.net == "OPT"] == ["OPT"]
    assert "DNP" in [f for f in hits if f.net == "OPT"][0].message


# ---------------------------------------------------------------- NL002
def gate_driver(pin_fn: str, extra=None):
    parts = {
        "U1": ("UCC27211", {"1": ("+12V", "VDD", PI), "2": ("HB_NET", pin_fn, PI), "3": ("HS", "HS", P),
                            "4": ("GND", "VSS", PI)}),
        "C1": c("+12V"), "C2": ("100nF", {"1": ("HB_NET", "", P), "2": ("HS", "", P)}),
    }
    parts.update(extra or {})
    return make(parts)


def test_bootstrap_pins_are_exempt_when_capped_to_the_switch_node():
    for fn in ("HB", "BST_A", "BTST", "CBOOT", "BST"):
        assert rules(gate_driver(fn), "NL002", "error") == [], fn


def test_bootstrap_name_with_no_cap_to_a_switch_node_is_checked():
    nl = make({"U1": ("X", {"1": ("BST_NET", "BST_A", PI), "2": ("GND", "GND", PI)})})
    assert [f.ref for f in rules(nl, "NL002", "error")] == ["U1"]


def test_bootstrap_exemption_does_not_hide_a_real_supply_pin_on_the_same_net():
    # bootstrap pin first, then a normal supply pin of the same part on the same net: still checked
    nl = make({
        "U1": ("X", {"1": ("NET_A", "BST", PI), "2": ("NET_A", "VCC", PI), "3": ("SW", "SW", P), "4": ("GND", "GND", PI)}),
        "C1": ("100nF", {"1": ("NET_A", "", P), "2": ("SW", "", P)}),
    })
    assert [f.ref for f in rules(nl, "NL002", "error")] == ["U1"]


def test_cp_and_feedthrough_capacitors_count_as_decoupling():
    cp = make({"U1": ("X", {"1": ("+5V", "VCC", PI), "2": ("GND", "GND", PI)}), "CP1": c("+5V")})
    assert rules(cp, "NL002", "error") == []
    ft = make({"U1": ("X", {"1": ("+5V_F", "VCC", PI), "2": ("GND", "GND", PI)}),
               "C1": ("NFM18PC", {"1": ("+5V", "", P), "2": ("GND", "", P), "3": ("+5V_F", "", P)})})
    assert rules(ft, "NL002", "error") == []


# ---------------------------------------------------------------- NL004
def usb(esd_parts: dict):
    parts = {"J1": ("USB_C", {"A6": ("USB_DP", "DP1", P), "A7": ("USB_DM", "DN1", P), "A1": ("GND", "GND", P)})}
    parts.update(esd_parts)
    return make(parts)


def test_signal_esd_array_is_not_a_bulk_tvs():
    nl = usb({"U2": ("SMF05CT1G", {"1": ("USB_DP", "", P), "2": ("GND", "", P), "3": ("USB_DM", "", P),
                                   "4": ("NC1", "", "no_connect"), "5": ("NC2", "", "no_connect"), "6": ("NC3", "", "no_connect")})})
    assert rules(nl, "NL004") == []


def test_bulk_tvs_on_data_line_warns():
    nl = usb({"D1": ("P6KE6.8A", {"1": ("USB_DP", "K", P), "2": ("GND", "A", P)}),
              "U2": ("USBLC6-2SC6", {"1": ("USB_DP", "", P), "2": ("GND", "", P), "3": ("USB_DM", "", P)})})
    hits = rules(nl, "NL004")
    assert [f.ref for f in hits] == ["D1"] and "power TVS" in hits[0].message


def test_varistor_counts_as_esd_and_trimmer_does_not():
    var = usb({"RV1": ("CG0402MLC-05E", {"1": ("USB_DP", "", P), "2": ("GND", "", P)}),
               "RV2": ("CG0402MLC-05E", {"1": ("USB_DM", "", P), "2": ("GND", "", P)})})
    assert rules(var, "NL004") == []
    pot = usb({"RV1": ("10k", {"1": ("USB_DP", "", P), "2": ("GND", "", P), "3": ("X", "", P)}),
               "RV2": ("CG0402MLC-05E", {"1": ("USB_DM", "", P), "2": ("GND", "", P)})})
    assert [f.net for f in rules(pot, "NL004")] == ["USB_DP"]


# ---------------------------------------------------------------- NL005
def test_p_connector_cc_pins_are_checked():
    nl = make({"P1": ("USB_C", {"A5": ("CC1", "CC1", P), "B5": ("CC2", "CC2", P), "A1": ("GND", "GND", P)}),
               "R1": r("CC1", "GND", "5.1k"), "R2": r("CC2", "GND", "5.1k")})
    assert rules(nl, "NL005") == []
    shorted = make({"P1": ("USB_C", {"A5": ("CC", "CC1", P), "B5": ("CC", "CC2", P)}), "R1": r("CC", "GND", "5.1k")})
    assert [f.severity for f in rules(shorted, "NL005")][:1] == ["error"]
    bare = make({"P1": ("USB_C", {"A5": ("CC1", "CC1", P), "B5": ("CC2", "CC2", P)})})
    assert len(rules(bare, "NL005", "warning")) == 2


def test_cc_pull_downs_in_a_resistor_array_are_info():
    nl = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P), "B5": ("CC2", "CC2", P)}),
               "RN1": ("2x5.1k", {"1": ("CC1", "", P), "2": ("CC2", "", P), "3": ("GND", "", P), "4": ("GND", "", P)})})
    hits = rules(nl, "NL005")
    assert {f.severity for f in hits} == {"info"} and len(hits) == 2


def test_adc_pin_is_not_a_cc_controller_and_parallel_pull_downs_are_wrong():
    adc = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "U1": ("MCU", {"1": ("CC1", "PA0", "bidirectional")})})
    assert len(rules(adc, "NL005", "warning")) == 1
    par = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "GND", "5.1k"), "R2": r("CC1", "GND", "5.1k")})
    assert "2.55" in rules(par, "NL005", "warning")[0].message
    ctl = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "U1": ("FUSB302", {"1": ("CC1", "CC1", "bidirectional")})})
    assert rules(ctl, "NL005") == []
    rp = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+5V", "56k")})
    assert rules(rp, "NL005") == []


# ---------------------------------------------------------------- NL006
def buck(top, bottom, vout="+3V3", fields=None, fb_fn="FB"):
    parts = {
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("FB_NET", fb_fn, P), "3": ("GND", "GND", P), "4": ("SW", "SW", P)}),
        "L1": ("4.7uH", {"1": ("SW", "", P), "2": (vout, "", P)}),
        "R1": r(vout, "FB_NET", top), "R2": r("FB_NET", "GND", bottom),
    }
    nl = make(parts)
    nl.components["U1"].fields.update(fields or {})
    return nl


def test_fb_tied_to_ground_is_an_error():
    nl = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("GND", "FB", P), "3": ("SW", "SW", P)}),
        "R5": r("BOOT0", "GND"), "R6": r("+3V3", "GND"),
    })
    hits = rules(nl, "NL006")
    assert [(f.severity, f.ref) for f in hits] == [("error", "U1")] and "tied to ground" in hits[0].message


def test_untied_fb_and_generic_window():
    open_fb = make({"U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("FB_NET", "FB", P), "3": ("GND", "GND", P)}),
                    "C1": c("FB_NET", "GND", "10p")})
    assert any("no divider" in f.message for f in rules(open_fb, "NL006", "error"))   # F2: an error since round 2
    assert rules(buck("453k", "100k"), "NL006", "warning") == []                 # 0.6 V
    swapped = rules(buck("100k", "453k"), "NL006", "warning")
    assert len(swapped) == 1 and "swapped" in swapped[0].hint


def test_reference_close_to_the_output_is_not_flagged():
    # 0.8 V reference making 0.825 V: allowed (the old 0.95 x Vout rule flagged it)
    assert rules(buck("3.125k", "100k", vout="+0V825"), "NL006", "warning") == []


def test_stated_vref_gives_an_exact_check():
    assert rules(buck("453k", "100k", fields={"Vref": "0.6V"}), "NL006", "error") == []
    bad = rules(buck("453k", "100k", fields={"Vref": "0.8"}), "NL006", "error")
    assert len(bad) == 1 and "0.8 V reference" in bad[0].message


def lm317(top, bottom, vout="+5V"):
    return make({
        "U1": ("LM317", {"1": ("ADJ_NET", "ADJ", P), "2": (vout, "VO", P), "3": ("+12V", "VI", P)}),
        "R1": r(vout, "ADJ_NET", top), "R2": r("ADJ_NET", "GND", bottom),
        "C1": c("+12V"), "C2": c(vout),
    })


def test_floating_regulator_uses_out_to_adj_reference():
    assert [f for f in rules(lm317("240", "720"), "NL006") if f.severity != "info"] == []
    bad = rules(lm317("720", "240"), "NL006", "warning")
    assert len(bad) == 1 and "1.67 V" in bad[0].message
    assert all("swap" not in (f.message + f.hint).lower() for f in rules(lm317("720", "240"), "NL006"))


def test_boost_led_driver_is_skipped():
    nl = make({
        "U1": ("TPS61165", {"1": ("VIN", "VIN", P), "2": ("FB_NET", "FB", P), "3": ("GND", "GND", P),
                            "4": ("SW", "SW", P)}),
        "D1": ("LED", {"1": ("LED_K", "K", P), "2": ("VLED", "A", P)}),
        "D2": ("LED", {"1": ("FB_NET", "K", P), "2": ("LED_K", "A", P)}),
        "R1": r("FB_NET", "GND", "10"),
    })
    hits = rules(nl, "NL006")
    assert [f.severity for f in hits] == ["info"] and "LED" in hits[0].message


# ---------------------------------------------------------------- NL007
def charger(pin_fn, net, extra):
    parts = {"U1": ("MCP73831", {"1": ("VBUS", "VDD", P), "2": ("VBAT", "VBAT", P), "3": (net, pin_fn, P),
                                 "4": ("GND", "VSS", P)})}
    parts.update(extra)
    return make(parts)


def test_programming_pin_on_a_rail_or_0r_to_ground_or_nowhere():
    on_rail = rules(charger("PROG", "+5V", {"J1": ("Conn", {"1": ("+5V", "", P), "2": ("GND", "", P)})}), "NL007")
    assert len(on_rail) == 1 and "rail" in on_rail[0].message
    zero = rules(charger("TMR", "TMR_NET", {"R1": r("TMR_NET", "GND", "0R")}), "NL007")
    assert len(zero) == 1 and "ground" in zero[0].message
    nowhere = rules(charger("PROG", "PROG_NET", {"R1": r("PROG_NET", "Net-(R1-Pad2)", "2k")}), "NL007")
    assert len(nowhere) == 1 and "unconnected" in nowhere[0].message
    ok = rules(charger("PROG", "PROG_NET", {"R1": r("PROG_NET", "GND", "2k")}), "NL007")
    assert ok == []


def test_programming_pin_cap_and_pack_rules():
    assert rules(charger("TMR", "TMR_NET", {"C1": c("TMR_NET")}), "NL007") == []
    assert len(rules(charger("ISET", "ISET_NET", {"C1": c("ISET_NET")}), "NL007")) == 1
    pack = {"J2": ("Pack", {"1": ("VBAT", "", P), "2": ("TS_NET", "", P), "3": ("GND", "", P)})}
    assert rules(charger("TS", "TS_NET", pack), "NL007") == []
    hdr = {"J2": ("Header", {"1": ("ISET_NET", "", P), "2": ("GND", "", P)})}
    assert len(rules(charger("ISET", "ISET_NET", hdr), "NL007")) == 1


# ---------------------------------------------------------------- NL009
def en_board(fn, extra):
    parts = {"U1": ("LDO", {"1": ("VIN", "VIN", P), "2": ("+3V3", "VOUT", P), "3": ("EN_NET", fn, "input"),
                            "4": ("GND", "GND", P)}),
             "C1": c("EN_NET", "GND", "100n")}
    parts.update(extra)
    return make(parts)


def test_enable_names_are_covered():
    for fn in ("CE", "~{SHDN}", "ENABLE", "EN"):
        assert len(rules(en_board(fn, {}), "NL009", "warning")) == 1, fn


def test_driver_behind_a_series_resistor_counts():
    gpio = {"R1": r("EN_NET", "GPIO_EN", "10k"), "U2": ("MCU", {"1": ("GPIO_EN", "PA0", "output")})}
    assert rules(en_board("EN", gpio), "NL009") == []
    button = {"R1": r("EN_NET", "BTN", "1k"), "SW1": ("SW", {"1": ("BTN", "", P), "2": ("GND", "", P)})}
    assert len(rules(en_board("EN", button), "NL009", "warning")) == 1
    bidir = {"R1": r("EN_NET", "GPIO_EN", "10k"), "U2": ("MCU", {"1": ("GPIO_EN", "PA0", "bidirectional")})}
    assert [f.severity for f in rules(en_board("EN", bidir), "NL009")] == ["info"]


def test_ic_prefix_and_bidirectional_only_driver():
    nl = make({"IC1": ("LDO", {"1": ("EN_NET", "EN", "input"), "2": ("GND", "GND", P)}),
               "IC2": ("MCU", {"1": ("EN_NET", "PA0", "bidirectional")})})
    assert [f.severity for f in rules(nl, "NL009")] == ["info"]


# ---------------------------------------------------------------- NL012
def test_boost_with_rc_filtered_vin_is_not_a_loop():
    nl = make({
        "U1": ("TPS61088", {"1": ("U1_VIN", "VIN", P), "2": ("SW", "SW", P), "3": ("+5V", "VOUT", P),
                            "4": ("VBAT", "EN", P), "5": ("GND", "GND", P)}),
        "R1": r("VBAT", "U1_VIN", "10"), "C1": c("U1_VIN", "GND", "1uF"),
        "L1": ("1uH", {"1": ("VBAT", "", P), "2": ("SW", "", P)}),
        "J1": ("Battery", {"1": ("VBAT", "", P), "2": ("GND", "", P)}),
    })
    assert rules(nl, "NL012") == []


def test_dual_buck_channel_sequencing_is_not_a_loop():
    nl = make({
        "U1": ("TPS62400", {"1": ("VIN", "VIN", P), "2": ("SW1", "SW1", P), "3": ("SW2", "SW2", P),
                            "4": ("VIN", "EN1", P), "5": ("EN2_NET", "EN2", P), "6": ("GND", "GND", P)}),
        "L1": ("2.2uH", {"1": ("SW1", "", P), "2": ("+3V3", "", P)}),
        "L2": ("2.2uH", {"1": ("SW2", "", P), "2": ("+1V8", "", P)}),
        "R1": r("EN2_NET", "+3V3"),
    })
    assert rules(nl, "NL012") == []
    assert any("another channel" in f.message for f in rules(nl, "NL013"))


def test_dual_buck_enable_on_its_own_channel_is_still_a_loop():
    nl = make({
        "U1": ("TPS62400", {"1": ("VIN", "VIN", P), "2": ("SW1", "SW1", P), "3": ("SW2", "SW2", P),
                            "4": ("VIN", "EN1", P), "5": ("EN2_NET", "EN2", P), "6": ("GND", "GND", P)}),
        "L1": ("2.2uH", {"1": ("SW1", "", P), "2": ("+3V3", "", P)}),
        "L2": ("2.2uH", {"1": ("SW2", "", P), "2": ("+1V8", "", P)}),
        "R1": r("EN2_NET", "+1V8"),
    })
    assert [f.severity for f in rules(nl, "NL012")] == ["error"]


def test_charger_mode_pin_on_a_rail_made_from_its_own_sys_output_is_an_error():
    # The bench bug, regression: power-path charger, EN2 pulled to +3V3; +3V3 comes from a buck fed by SYS.
    # At a cold start EN2 reads low, so the charger starts in its EN2-low mode (100 mA input limit).
    nl = make({
        "U2": ("PowerPath_Charger", {"13": ("VBUS", "IN", P), "10": ("VSYS", "OUT", P), "2": ("VBAT", "BAT", P),
                           "5": ("EN2_NET", "EN2", P), "6": ("VBUS", "EN1", P), "4": ("GND", "~{CE}", P),
                           "12": ("ILIM_NET", "ILIM", P), "16": ("ISET_NET", "ISET", P), "8": ("GND", "VSS", P),
                           "14": ("TMR_NET", "TMR", P), "1": ("TS_NET", "TS", P)}),
        "U4": ("TPS62162", {"1": ("VSYS", "VIN", P), "2": ("SW", "SW", P), "3": ("VSYS", "EN", P),
                            "4": ("FB_NET", "FB", P), "5": ("GND", "GND", P)}),
        "L1": ("2.2uH", {"1": ("SW", "", P), "2": ("+3V3", "", P)}),
        "R1": r("+3V3", "FB_NET", "453k"), "R2": r("FB_NET", "GND", "100k"),
        "R20": r("EN2_NET", "+3V3", "10k"),
        "R3": r("ILIM_NET", "GND", "1.5k"), "R4": r("ISET_NET", "GND", "1k"), "R5": r("TMR_NET", "GND", "50k"),
        "R6": r("TS_NET", "GND", "10k"),
        "C1": c("VBUS"), "C2": c("VSYS"), "C3": c("+3V3"), "C4": c("VBAT"),
        "J1": ("Battery", {"1": ("VBAT", "", P), "2": ("GND", "", P)}),
    })
    hits = rules(nl, "NL012")
    assert [(f.ref, f.severity) for f in hits] == [("U2", "error")]
    assert "EN2" in hits[0].message and "U4" in hits[0].message


def test_passive_cmos_ldo_enable_on_its_own_output_is_a_loop():
    nl = make({"U1": ("XC6220", {"1": ("+5V", "VDD", P), "2": ("+3V3", "VOUT", P), "3": ("CE_NET", "CE", P),
                                 "4": ("GND", "VSS", P)}),
               "R1": r("CE_NET", "+3V3")})
    assert [f.severity for f in rules(nl, "NL012")] == ["error"]


def test_floating_second_source_does_not_hide_a_deadlock():
    nl = make({
        "U1": ("Buck", {"1": ("VIN", "VIN", P), "2": ("+3V3", "VOUT", P), "3": ("EN_NET", "EN", P), "4": ("GND", "GND", P)}),
        "R1": r("EN_NET", "+3V3"), "R2": r("EN_NET", "BTN", "1k"),
        "SW1": ("Button", {"1": ("BTN", "", P), "2": ("GND", "", P)}),
    })
    assert [f.severity for f in rules(nl, "NL012")] == ["error"]


# ---------------------------------------------------------------- NL014
def test_nl014_negative_rail_bidirectional_and_evidence():
    neg = make({"C1": ("100uF Tantalum", {"1": ("GND", "+", P), "2": ("VEE", "-", P)}),
                "U1": ("LM337", {"1": ("VEE", "VOUT", PO), "2": ("-12V", "VIN", PI)})})
    assert rules(neg, "NL014") == []
    bi = make({"D1": ("SMBJ5.0CA", {"1": ("GND", "A1", P), "2": ("+5V", "A2", P)}),
               "J1": ("Conn", {"1": ("+5V", "", P)})})
    assert rules(bi, "NL014") == []
    known = make({"D1": ("SMBJ5.0A", {"1": ("+5V", "A", P), "2": ("GND", "K", P)}), "J1": ("Conn", {"1": ("+5V", "", P)})})
    assert [f.severity for f in rules(known, "NL014")] == ["error"]
    assumed = make({"D1": ("SMBJ5.0A", {"1": ("GND", "", P), "2": ("+5V", "", P)}), "J1": ("Conn", {"1": ("+5V", "", P)})})
    assert [f.severity for f in rules(assumed, "NL014")] == ["warning"]
