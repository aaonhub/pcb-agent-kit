"""Knowledge-base rules (docs/knowledge.md): NL015-NL019, the NL005 Rp extension and FP015-FP019.

Each rule has a case that fires and a case that does not.
"""
from pcbkit import board as boardmod
from pcbkit.checks import footprint, netlint
from pcbkit.checks.knowledge import crystal_nets, gpio_number
from pcbkit.netlist import Component, Netlist, Node

P = "passive"
PI, PO = "power_in", "power_out"


def make(parts: dict) -> Netlist:
    """parts: ref -> (value, {pin: (net, function, type)}) or (value, pins, fields)"""
    comps, nets = {}, {}
    for ref, spec in parts.items():
        value, pins = spec[0], spec[1]
        fields = spec[2] if len(spec) > 2 else {}
        comps[ref] = Component(ref, value, fields=fields)
        for pin, (net, fn, typ) in pins.items():
            nets.setdefault(net, []).append(Node(ref, pin, fn, typ))
    return Netlist("inline", comps, nets)


def r(a, b, value="10k"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def c(a, b="GND", value="100nF"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def rules(nl, rule, severity=None):
    return [f for f in netlint.lint(nl).findings if f.rule == rule and (severity is None or f.severity == severity)]


# ---------------------------------------------------------------- NL015 / NL016 ESP32

def esp32(value="ESP32-WROOM-32E", io0="BOOT", io2="IO2", io12="IO12", en="EN", extra=None):
    pins = {"1": ("GND", "GND", PI), "2": ("+3V3", "3V3", PI), "3": (en, "EN", "input"),
            "25": (io0, "IO0", "bidirectional"), "24": (io2, "IO2", "bidirectional"),
            "14": (io12, "IO12", "bidirectional")}
    pins.update(extra or {})
    return (value, pins)


def good_esp32(**kw):
    parts = {"U1": esp32(**kw), "R1": r("BOOT", "+3V3"), "R2": r("EN", "+3V3"), "C1": c("EN", value="1uF"),
             "C2": c("+3V3", value="10uF"), "C3": c("+3V3", value="100nF")}
    return parts


def test_gpio_number_reads_espressif_pin_names():
    assert gpio_number("IO0") == 0 and gpio_number("GPIO12") == 12 and gpio_number("MTDI/GPIO12") == 12
    assert gpio_number("MTDO") == 15 and gpio_number("VDD_SDIO") is None and gpio_number("EN") is None


def test_nl015_clean_esp32_has_no_strap_findings():
    assert rules(make(good_esp32()), "NL015") == []
    assert rules(make(good_esp32()), "NL016") == []


def test_nl015_gpio0_grounded_is_an_error_and_pull_down_warns():
    grounded = good_esp32(io0="GND")
    del grounded["R1"]
    assert [f.severity for f in rules(make(grounded), "NL015")] == ["error"]
    down = good_esp32()
    down["R1"] = r("BOOT", "GND")
    hits = rules(make(down), "NL015", "warning")
    assert len(hits) == 1 and "download mode" in hits[0].message and "S1" in hits[0].hint


def test_nl015_large_cap_on_gpio0_is_a_labelled_heuristic():
    parts = good_esp32()
    parts["C9"] = c("BOOT", value="4.7uF")
    hits = rules(make(parts), "NL015")
    assert len(hits) == 1 and "heuristic" in hits[0].hint and hits[0].data["provenance"] == "heuristic"
    parts["C9"] = c("BOOT", value="100nF")
    assert rules(make(parts), "NL015") == []


def test_nl015_mtdi_and_gpio2_pulled_up_warn_on_classic_only():
    parts = good_esp32()
    parts["R5"] = r("IO12", "+3V3")
    parts["R6"] = r("IO2", "+3V3")
    hits = rules(make(parts), "NL015", "warning")
    assert {f.net for f in hits} == {"IO12", "IO2"}
    assert any("1.8 V" in f.message for f in hits)
    c3 = good_esp32(value="ESP32-C3-MINI-1")
    c3["R5"] = r("IO12", "+3V3")
    assert rules(make(c3), "NL015") == []          # other Espressif chips have other straps


def test_nl015_s3_gpio46_and_gpio45():
    extra = {"40": ("IO46", "IO46", "bidirectional"), "41": ("IO45", "IO45", "bidirectional")}
    parts = good_esp32(value="ESP32-S3-WROOM-1", extra=extra)
    assert rules(make(parts), "NL015") == []
    parts["R7"] = r("IO46", "+3V3")
    parts["R8"] = r("IO45", "+3V3")
    hits = rules(make(parts), "NL015", "warning")
    assert {f.net for f in hits} == {"IO46", "IO45"} and all("S3" in f.hint for f in hits)
    parts["R9"] = r("IO12", "+3V3")              # GPIO12 is not an S3 strap
    assert "IO12" not in {f.net for f in rules(make(parts), "NL015")}


def test_nl016_en_without_cap_or_tied_to_rail_warns():
    parts = good_esp32()
    del parts["C1"]
    hits = rules(make(parts), "NL016")
    assert len(hits) == 1 and "no capacitor" in hits[0].message and "10 kΩ" in hits[0].hint
    tied = good_esp32(en="+3V3")
    del tied["R2"], tied["C1"]
    hits = rules(make(tied), "NL016")
    assert len(hits) == 1 and "tied straight" in hits[0].message


def test_nl016_small_cap_and_missing_pull_up():
    parts = good_esp32()
    parts["C1"] = c("EN", value="10nF")
    del parts["R2"]
    msgs = [f.message for f in rules(make(parts), "NL016")]
    assert any("only 10 nF" in m for m in msgs) and any("no pull-up" in m for m in msgs)


def test_nl016_supervisor_on_en_is_accepted():
    parts = good_esp32()
    del parts["C1"], parts["R2"]
    parts["U2"] = ("TPS3839", {"1": ("EN", "RESET", "output"), "2": ("+3V3", "VDD", PI), "3": ("GND", "GND", PI)})
    assert rules(make(parts), "NL016") == []


def test_nl016_bulk_below_10uF_warns():
    parts = good_esp32()
    parts["C2"] = c("+3V3", value="1uF")
    hits = rules(make(parts), "NL016")
    assert len(hits) == 1 and "10 µF" in hits[0].message


# ---------------------------------------------------------------- NL017 crystal load caps

def xtal(value="12MHz", fields=None, nets=("XIN", "XOUT")):
    return (value, {"1": (nets[0], "1", P), "2": ("GND", "2", P), "3": (nets[1], "3", P), "4": ("GND", "4", P)},
            fields or {})


def mcu():
    return ("MCU", {"1": ("XIN", "XIN", "input"), "2": ("XOUT", "XOUT", "output"), "3": ("GND", "GND", PI),
                    "4": ("+3V3", "VDD", PI)})


def test_nl017_matching_caps_pass_and_wrong_caps_warn():
    base = {"U1": mcu(), "C9": c("+3V3"), "Y1": xtal(fields={"CL": "10pF"}),
            "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")}
    assert rules(make(base), "NL017") == []        # 7.5 pF + 3 pF stray = 10.5 pF
    base["C1"] = c("XIN", value="22pF")
    base["C2"] = c("XOUT", value="22pF")
    hits = rules(make(base), "NL017", "warning")
    assert len(hits) == 1 and "14.0 pF" in hits[0].message and "about 14 pF" in hits[0].hint


def test_nl017_missing_one_side_and_unequal_caps():
    one = {"U1": mcu(), "Y1": xtal(), "C1": c("XIN", value="15pF")}
    hits = rules(make(one), "NL017", "warning")
    assert len(hits) == 1 and hits[0].net == "XOUT"
    none = {"U1": mcu(), "Y1": xtal()}
    assert "no load capacitor" in rules(make(none), "NL017", "warning")[0].message
    uneven = {"U1": mcu(), "Y1": xtal(), "C1": c("XIN", value="12pF"), "C2": c("XOUT", value="22pF")}
    assert any("differ" in f.message for f in rules(make(uneven), "NL017", "warning"))


def test_nl017_unknown_cl_is_info_and_value_pf_is_read():
    nl = make({"U1": mcu(), "Y1": xtal(), "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")})
    assert [f.severity for f in rules(nl, "NL017")] == ["info"]
    nl = make({"U1": mcu(), "Y1": xtal(value="12MHz 18pF"), "C1": c("XIN", value="15pF"),
               "C2": c("XOUT", value="15pF")})
    assert [f.severity for f in rules(nl, "NL017")] == ["warning"]


def test_nl017_oscillator_is_not_a_crystal():
    nl = make({"Y1": ("SiT8008 24MHz", {"1": ("OE", "OE", "input"), "2": ("GND", "GND", PI),
                                        "3": ("CLK", "OUT", PO), "4": ("+3V3", "VDD", PI)}),
               "C1": c("+3V3")})
    assert crystal_nets(nl, "Y1") is None and rules(nl, "NL017") == []


# ---------------------------------------------------------------- NL018 regulator caps

def ldo(out="+3V3", vin_type="input"):
    return ("AMS1117-3.3", {"1": ("GND", "GND", PI), "2": (out, "VOUT", PO), "3": ("VIN", "VIN", vin_type)})


def test_nl018_ldo_output_without_cap_warns():
    hits = rules(make({"U1": ldo(), "C1": c("VIN", value="10uF")}), "NL018")
    assert len(hits) == 1 and hits[0].net == "+3V3" and "S29" in hits[0].hint
    nl = make({"U1": ldo(), "C1": c("VIN", value="10uF"), "C2": c("+3V3", value="10uF")})
    assert rules(nl, "NL018") == []


def test_nl018_input_without_cap_warns_unless_nl002_covers_it():
    hits = rules(make({"U1": ldo(), "C2": c("+3V3", value="10uF")}), "NL018")
    assert [f.net for f in hits] == ["VIN"]
    covered = make({"U1": ldo(vin_type=PI), "C2": c("+3V3", value="10uF")})
    assert rules(covered, "NL018") == [] and rules(covered, "NL002", "error")


def test_nl018_buck_output_after_inductor():
    buck = ("TPS62162 buck", {"1": ("VIN", "VIN", PI), "2": ("SW", "SW", PO), "3": ("GND", "GND", PI),
                              "4": ("+3V3", "FB", "input")})
    parts = {"U1": buck, "C1": c("VIN", value="10uF"), "L1": ("2.2uH", {"1": ("SW", "", P), "2": ("+3V3", "", P)})}
    hits = rules(make(parts), "NL018")
    assert len(hits) == 1 and hits[0].net == "+3V3" and "L1" in hits[0].message
    parts["C2"] = c("+3V3", value="22uF")
    assert rules(make(parts), "NL018") == []


# ---------------------------------------------------------------- NL019 USB series resistors

def rp2040(dp="USB_DP", dm="USB_DM"):
    return ("RP2040", {"46": (dm, "USB_DM", "bidirectional"), "47": (dp, "USB_DP", "bidirectional"),
                       "1": ("GND", "GND", PI)})


def usb_conn(dp="D+", dm="D-"):
    return ("USB_C_Receptacle", {"A6": (dp, "D+", P), "A7": (dm, "D-", P), "A1": ("GND", "GND", P)})


def test_nl019_rp2040_direct_to_connector_warns():
    nl = make({"U1": rp2040("D+", "D-"), "J1": usb_conn()})
    hits = rules(nl, "NL019", "warning")
    assert len(hits) == 2 and "27 Ω" in hits[0].hint and "S4" in hits[0].hint


def test_nl019_rp2040_with_27_ohm_passes_and_other_value_is_info():
    parts = {"U1": rp2040(), "J1": usb_conn(), "R1": r("USB_DP", "D+", "27"), "R2": r("USB_DM", "D-", "27")}
    assert rules(make(parts), "NL019") == []
    parts["R1"] = r("USB_DP", "D+", "100")
    assert [f.severity for f in rules(make(parts), "NL019")] == ["info"]


def test_nl019_esp32_s3_direct_usb_is_info():
    s3 = ("ESP32-S3-WROOM-1", {"13": ("D-", "IO19", "bidirectional"), "14": ("D+", "IO20", "bidirectional"),
                               "1": ("GND", "GND", PI)})
    hits = rules(make({"U1": s3, "J1": usb_conn()}), "NL019")
    assert [f.severity for f in hits] == ["info", "info"]
    s3 = ("ESP32-S3-WROOM-1", {"13": ("DM", "IO19", "bidirectional"), "14": ("DP", "IO20", "bidirectional")})
    parts = {"U1": s3, "J1": usb_conn(), "R1": r("DP", "D+", "22"), "R2": r("DM", "D-", "22")}
    assert rules(make(parts), "NL019") == []


# ---------------------------------------------------------------- NL005 source Rp and mixed Rd/Rp

def test_nl005_rp_values_against_the_tables():
    ok5 = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+5V", "22k")})
    ok33 = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+3V3", "12k")})
    assert rules(ok5, "NL005") == [] and rules(ok33, "NL005") == []
    bad = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+5V", "33k")})
    hits = rules(bad, "NL005", "warning")
    assert len(hits) == 1 and "56k" in hits[0].hint and hits[0].data["provenance"] == "snippet"


def test_nl005_rd_and_rp_on_one_pin_warns():
    nl = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+5V", "56k"), "R2": r("CC1", "GND", "5.1k")})
    assert any("both a pull-down" in f.message for f in rules(nl, "NL005", "warning"))


# ---------------------------------------------------------------- board helpers

STD = '"F.Cu" "F.Mask" "F.Paste"'
NETS = {"": 0, "GND": 1, "+3V3": 2, "SIG": 3}


def pad(num, x, y, w=0.6, h=0.6, layers=STD, net="", kind="smd", shape="rect", extra=""):
    n = f'(net {NETS[net]} "{net}")' if net else ""
    drill = "(drill 1.0)" if kind == "thru_hole" else ""
    return f'(pad "{num}" {kind} {shape} (at {x} {y}) (size {w} {h}) {drill} (layers {layers}) {n} {extra})'


def fp(ref, name, pads, at=(10, 10), layer="F.Cu", extra=""):
    return (f'(footprint "lib:{name}" (layer "{layer}") (at {at[0]} {at[1]} 0) {extra}\n'
            f'  (property "Reference" "{ref}") (property "Value" "v")\n  ' + "\n  ".join(pads) + ")")


def zone(net, connect="", layer="F.Cu", box=(0, 0, 50, 50)):
    x0, y0, x1, y1 = box
    cp = f"(connect_pads {connect} (clearance 0.2))" if connect else "(connect_pads (clearance 0.2))"
    return (f'(zone (net {NETS[net]}) (net_name "{net}") (layer "{layer}") {cp} '
            f'(polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))')


def seg(x0, y0, x1, y1, w, net):
    return f'(segment (start {x0} {y0}) (end {x1} {y1}) (width {w}) (layer "F.Cu") (net {NETS[net]}))'


def via(x, y, net):
    return f'(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net {NETS[net]}))'


OUTLINE = '(gr_rect (start 0 0) (end 50 50) (stroke (width 0.1) (type default)) (fill none) (layer "Edge.Cuts"))'


def board(tmp_path, *items, name="t.kicad_pcb"):
    p = tmp_path / name
    table = "\n".join(f'(net {i} "{n}")' for n, i in NETS.items())
    p.write_text("(kicad_pcb (version 20240108)\n" + table + "\n" + "\n".join(items) + ")\n")
    return str(p)


def fids(*at, size=1.0):
    return [fp(f"FID{i + 1}", "Fiducial_1mm_Mask2mm", [pad("", 0, 0, size, size, '"F.Cu" "F.Mask"', shape="circle")],
               at=a) for i, a in enumerate(at)]


def frules(path, rule, severity=None, stencil=0.12):
    rep = footprint.run(path, None, [], stencil)
    return [f for f in rep.findings if f.rule == rule and (severity is None or f.severity == severity)]


def r0402(ref="R1", at=(25, 25), n1="SIG", n2="GND", p1=None, p2=None):
    return fp(ref, "R_0402_1005Metric", [p1 or pad("1", -0.48, 0, 0.56, 0.62, net=n1),
                                         p2 or pad("2", 0.48, 0, 0.56, 0.62, net=n2)], at=at)


# ---------------------------------------------------------------- FP015 paste area ratio

def test_fp015_small_aperture_warns_and_thinner_foil_clears_it(tmp_path):
    small = fp("U1", "Tiny", [pad("1", 0, 0, 0.2, 0.25), pad("2", 0.5, 0, 0.2, 0.25)], at=(25, 25))
    path = board(tmp_path, small, OUTLINE, *fids((5, 5), (45, 5), (5, 45)))
    hits = frules(path, "FP015")
    assert len(hits) == 1 and "0.46" in hits[0].message and "U1 pad 1" in hits[0].message
    assert "--stencil-mm" in hits[0].hint and hits[0].data["provenance"] == "snippet"
    assert frules(path, "FP015", stencil=0.08) == []


def test_fp015_normal_pads_pass(tmp_path):
    path = board(tmp_path, r0402(), OUTLINE, *fids((5, 5), (45, 5), (5, 45)))
    assert frules(path, "FP015") == []


# ---------------------------------------------------------------- FP016 fiducial count and size

def test_fp016_one_fiducial_warns_none_is_info(tmp_path):
    one = board(tmp_path, r0402(), OUTLINE, *fids((5, 5)), name="one.kicad_pcb")
    assert [f.severity for f in frules(one, "FP016")] == ["warning"]
    none = board(tmp_path, r0402(), OUTLINE, name="none.kicad_pcb")
    assert [f.severity for f in frules(none, "FP016")] == ["info"]


def test_fp016_three_matching_fiducials_pass_and_mixed_sizes_warn(tmp_path):
    ok = board(tmp_path, r0402(), OUTLINE, *fids((5, 5), (45, 5), (5, 45)), name="ok.kicad_pcb")
    assert frules(ok, "FP016") == []
    mixed = fids((5, 5), (45, 5)) + fids((5, 45), size=2.0)[:1]
    mixed[2] = mixed[2].replace('"FID1"', '"FID3"')
    bad = board(tmp_path, r0402(), OUTLINE, *mixed, name="mixed.kicad_pcb")
    assert any("different sizes" in f.message for f in frules(bad, "FP016", "warning"))


def test_fp016_pad_fiducial_property_counts(tmp_path):
    marks = [fp(f"M{i}", "Mark", [pad("", 0, 0, 1, 1, '"F.Cu" "F.Mask"', shape="circle",
                                      extra="(property pad_prop_fiducial_glob)")], at=a)
             for i, a in enumerate([(5, 5), (45, 5), (5, 45)])]
    path = board(tmp_path, r0402(), OUTLINE, *marks)
    assert frules(path, "FP016") == []


# ---------------------------------------------------------------- FP017 fiducial edge distance

def test_fp017_edge_distance(tmp_path):
    near = board(tmp_path, r0402(), OUTLINE, *fids((1.5, 10), (40, 10), (10, 40)), name="near.kicad_pcb")
    hits = frules(near, "FP017")
    assert [(f.ref, f.severity) for f in hits] == [("FID1", "warning")] and "3.35" in hits[0].hint
    mid = board(tmp_path, r0402(), OUTLINE, *fids((4.5, 10), (40, 10), (10, 40)), name="mid.kicad_pcb")
    assert [(f.ref, f.severity) for f in frules(mid, "FP017")] == [("FID1", "info")]
    far = board(tmp_path, r0402(), OUTLINE, *fids((10, 10), (40, 10), (10, 40)), name="far.kicad_pcb")
    assert frules(far, "FP017") == []


def test_fp017_skipped_without_outline(tmp_path):
    path = board(tmp_path, r0402(), *fids((1, 1), (45, 1), (1, 45)))
    hits = frules(path, "FP017")
    assert [f.severity for f in hits] == ["info"] and "no Edge.Cuts outline" in hits[0].message


# ---------------------------------------------------------------- FP018 tombstone balance

def test_fp018_balanced_0402_passes(tmp_path):
    path = board(tmp_path, r0402(), zone("GND"), OUTLINE, seg(24.52, 25, 20, 25, 0.25, "SIG"))
    assert frules(path, "FP018") == []


def test_fp018_mismatched_pads(tmp_path):
    part = r0402(p2=pad("2", 0.48, 0, 0.8, 0.62, net="GND"))
    assert any("pads differ" in f.message for f in frules(board(tmp_path, part, OUTLINE), "FP018"))


def test_fp018_one_pad_solid_in_a_zone(tmp_path):
    path = board(tmp_path, r0402(), r0402("R2", at=(30, 25)), zone("GND", "yes"), OUTLINE)
    hits = frules(path, "FP018")
    assert len(hits) == 1 and "R1.2" in hits[0].message and "R2.2" in hits[0].message and hits[0].net == "GND"
    relieved = board(tmp_path, r0402(p2=pad("2", 0.48, 0, 0.56, 0.62, net="GND", extra="(zone_connect 1)")),
                     zone("GND", "yes"), OUTLINE, name="relief.kicad_pcb")
    assert frules(relieved, "FP018") == []


def test_fp018_track_width_ratio_is_a_labelled_heuristic(tmp_path):
    part = r0402(n2="+3V3")
    path = board(tmp_path, part, OUTLINE, seg(24.52, 25, 20, 25, 0.1, "SIG"), seg(25.48, 25, 30, 25, 0.5, "+3V3"))
    hits = frules(path, "FP018")
    assert len(hits) == 1 and "track widths" in hits[0].message and hits[0].data["provenance"] == "heuristic"


def test_fp018_via_in_one_pad(tmp_path):
    path = board(tmp_path, r0402(), OUTLINE, via(25.48, 25, "GND"))
    assert any("via in pad 2" in f.message for f in frules(path, "FP018"))
    both = board(tmp_path, r0402(n2="SIG"), OUTLINE, via(25.48, 25, "SIG"), via(24.52, 25, "SIG"), name="b.kicad_pcb")
    assert frules(both, "FP018") == []


# ---------------------------------------------------------------- FP019 thermal relief on THT ground pads

THT = '"*.Cu" "*.Mask"'


def header(extra=""):
    return fp("J1", "PinHeader_1x02", [pad("1", 0, 0, 1.7, 1.7, THT, "SIG", "thru_hole"),
                                       pad("2", 0, 2.54, 1.7, 1.7, THT, "GND", "thru_hole", extra=extra)], at=(20, 20))


def test_fp019_solid_tht_ground_pad_warns(tmp_path):
    hits = frules(board(tmp_path, header(), zone("GND", "yes"), OUTLINE), "FP019")
    assert len(hits) == 1 and hits[0].ref == "J1" and "pad(s) 2" in hits[0].message


def test_fp019_thermal_default_and_pad_override_pass(tmp_path):
    assert frules(board(tmp_path, header(), zone("GND"), OUTLINE, name="a.kicad_pcb"), "FP019") == []
    assert frules(board(tmp_path, header(), zone("GND", "thru_hole_only"), OUTLINE, name="b.kicad_pcb"), "FP019") == []
    over = board(tmp_path, header("(zone_connect 1)"), zone("GND", "yes"), OUTLINE, name="c.kicad_pcb")
    assert frules(over, "FP019") == []


def test_fp019_zone_on_another_net_or_outside_does_not_count(tmp_path):
    away = board(tmp_path, header(), zone("GND", "yes", box=(30, 30, 50, 50)), OUTLINE, name="a.kicad_pcb")
    assert frules(away, "FP019") == []
    other = board(tmp_path, header(), zone("+3V3", "yes"), OUTLINE, name="b.kicad_pcb")
    assert frules(other, "FP019") == []


# ---------------------------------------------------------------- wiring

def test_cli_footprint_takes_stencil_option(tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    root = Path(footprint.__file__).resolve().parents[2]
    small = fp("U1", "Tiny", [pad("1", 0, 0, 0.2, 0.25)], at=(25, 25))
    path = board(tmp_path, small, OUTLINE)

    def run(*extra):
        return subprocess.run([sys.executable, "-m", "pcbkit", "footprint", "--pcb", path, *extra], cwd=root,
                              capture_output=True, text=True)
    assert "FP015" in run().stdout
    assert "FP015" not in run("--stencil-mm", "0.05").stdout


def test_layout_loader_reads_zones_tracks_vias_and_outline(tmp_path):
    from pcbkit.layout import load_layout
    path = board(tmp_path, zone("GND", "yes"), seg(0, 0, 1, 0, 0.2, "SIG"), via(3, 3, "GND"), OUTLINE)
    lay = load_layout(path)
    assert [z.net for z in lay.zones] == ["GND"] and lay.zones[0].connect == "solid"
    assert lay.tracks[0].net == "SIG" and lay.vias[0].net == "GND" and len(lay.edges) == 4
    assert abs(lay.edge_distance(10, 3) - 3) < 1e-9
    boardmod.load_board(path)       # the base loader still reads the same file


# ---------------------------------------------------------------- Loop-2 triage regression tests

def test_esp32_family_variants_and_rtc_gpio_and_s3_mtdi():
    from pcbkit.checks.knowledge import esp32_family
    nl = make({
        "U1": ("ESP32_S3", {"1": ("GND", "GND", PI)}),
        "U2": ("ESP32_C3", {"1": ("GND", "GND", PI)}),
        "U3": ("ESP32-X9", {"1": ("GND", "GND", PI)}),
        "U4": ("CP2102N", {"1": ("GND", "GND", PI)}, {"Description": "USB bridge for ESP32"}),
    })
    assert esp32_family(nl, "U1") == "s3"
    assert esp32_family(nl, "U2") is None
    assert esp32_family(nl, "U3") is None
    assert esp32_family(nl, "U4") is None
    # Unsupported Espressif variants emit an NL016 coverage info notice; helper bridges do not
    info = rules(nl, "NL016", "info")
    assert {f.ref for f in info} == {"U2", "U3"}
    assert gpio_number("SENSOR_VP/RTC_GPIO0") is None
    assert gpio_number("RTC_GPIO11/GPIO0") == 0
    assert gpio_number("MTDI", "s3") == 41 and gpio_number("MTDO", "s3") == 40


def test_nl015_gpio0_tied_high_divider_and_rc_race():
    tied = good_esp32(io0="+3V3")
    del tied["R1"]
    assert [f.severity for f in rules(make(tied), "NL015")] == ["warning"]
    tied["SW1"] = ("BOOT_BTN", {"1": ("+3V3", "", P), "2": ("GND", "", P)})
    assert [f.severity for f in rules(make(tied), "NL015")] == ["error"]
    # Divider holding GPIO0 low (10k up, 1k down -> 9% of rail)
    div = good_esp32()
    div["R9"] = r("BOOT", "GND", "1k")
    assert any("divider" in f.message for f in rules(make(div), "NL015", "warning"))
    # RC race: 1uF on GPIO0 with 10k pull-up (10ms) vs 100nF on EN with 10k (1ms)
    race = good_esp32()
    race["C1"] = c("EN", value="100nF")
    race["C9"] = c("BOOT", value="1uF")
    hits = rules(make(race), "NL015", "warning")
    assert len(hits) == 1 and "rises too slowly" in hits[0].message and hits[0].data["provenance"] == "heuristic"
    # S3 GPIO0 cap cites S3 (not hardcoded S1)
    s3 = good_esp32(value="ESP32-S3-WROOM-1")
    s3["C9"] = c("BOOT", value="4.7uF")
    s3_hits = rules(make(s3), "NL015", "warning")
    assert len(s3_hits) == 1 and s3_hits[0].data["source"] == "S3" and "(heuristic)" in s3_hits[0].hint
    # Pull-up to +5V is an error (exceeds 3.6 V abs max of 3.3 V ESP32 domain)
    ov = good_esp32()
    ov["R1"] = r("BOOT", "+5V", "10k")
    assert any("exceeds the 3.3 V" in f.message for f in rules(make(ov), "NL015", "error"))


def test_nl016_grounded_unconnected_supervisor_divider_and_bulk():
    gnd_en = good_esp32(en="GND")
    del gnd_en["R2"], gnd_en["C1"]
    assert [f.severity for f in rules(make(gnd_en), "NL016", "error")] == ["error"]
    unc_en = good_esp32(en="unconnected-(U1-EN)")
    del unc_en["R2"], unc_en["C1"]
    assert [f.severity for f in rules(make(unc_en), "NL016", "error")] == ["error"]
    # Another IC's input pin on EN does not suppress RC/pull-up checks
    shared_in = good_esp32()
    del shared_in["R2"], shared_in["C1"]
    shared_in["U2"] = ("Sensor", {"1": ("EN", "RST_IN", "input"), "2": ("+3V3", "VDD", PI), "3": ("GND", "GND", PI)})
    assert len(rules(make(shared_in), "NL016", "warning")) == 2
    # Open-collector supervisor on EN still requires pull-up
    od_sup = good_esp32()
    del od_sup["R2"], od_sup["C1"]
    od_sup["U2"] = ("TPS3839", {"1": ("EN", "RESET", "open_collector"), "2": ("+3V3", "VDD", PI), "3": ("GND", "GND", PI)})
    assert any("open-drain" in f.message for f in rules(make(od_sup), "NL016", "warning"))
    # EN pull-up out of range (1M), 0-ohm link, and competing pull-down
    weak = good_esp32()
    weak["R2"] = r("EN", "+3V3", "1M")
    assert any("1 MΩ" in f.message for f in rules(make(weak), "NL016", "warning"))
    zero = good_esp32()
    zero["R2"] = r("EN", "+3V3", "0")
    assert any("0 Ω" in f.message for f in rules(make(zero), "NL016", "warning"))
    en_div = good_esp32()
    en_div["R9"] = r("EN", "GND", "1k")
    assert any("divider holds EN" in f.message for f in rules(make(en_div), "NL016", "warning"))
    # Supply bulk checked per distinct supply net (not pooled) and exact 10uF minimum
    split = good_esp32(extra={"5": ("VDDA", "VDDA", PI)})
    split["C9"] = c("VDDA", value="1uF")
    assert any(f.net == "VDDA" for f in rules(make(split), "NL016", "warning"))
    just_low = good_esp32()
    just_low["C2"] = c("+3V3", value="9.5uF")
    del just_low["C3"]
    assert any("9.5 µF" in f.message for f in rules(make(just_low), "NL016", "warning"))


def test_unparseable_caps_do_not_silently_suppress_checks():
    # Known 4.7uF + unreadable '?' on GPIO0 still flags >1uF
    parts = good_esp32()
    parts["C9"] = c("BOOT", value="4.7uF")
    parts["C10"] = c("BOOT", value="TBD")
    assert any("4.7 µF" in f.message for f in rules(make(parts), "NL015", "warning"))
    # Small known + unreadable '?' on GPIO0 warns unreadable
    parts["C9"] = c("BOOT", value="10nF")
    assert any("not readable" in f.message for f in rules(make(parts), "NL015", "warning"))
    # Unreadable EN cap warns
    bad_en = good_esp32()
    bad_en["C1"] = c("EN", value="?")
    assert any("not readable" in f.message for f in rules(make(bad_en), "NL016", "warning"))


def test_nl017_shorted_one_pin_extra_net_and_crystal_oscillator_text():
    shorted = {"U1": mcu(), "Y1": xtal(nets=("XIN", "XIN"))}
    assert [f.severity for f in rules(make(shorted), "NL017")] == ["error"]
    one_pin = {"U1": mcu(), "Y1": ("12MHz", {"1": ("XIN", "1", P), "2": ("unconnected-2", "2", P)})}
    assert any("only one connected" in f.message for f in rules(make(one_pin), "NL017", "warning"))
    # Passive crystal described as "Crystal Oscillator" (no power/output pins) is still checked
    desc = {"U1": mcu(), "Y1": ("24MHz Crystal Oscillator", {"1": ("XIN", "1", P), "2": ("XOUT", "2", P)})}
    assert any("no load capacitor" in f.message for f in rules(make(desc), "NL017", "warning"))


def test_nl017_cl_shorthand_zero_cl_cstray_and_low_cl_tolerance():
    # "10p" and "3p" parse cleanly (not "10pp")
    short = {"U1": mcu(), "C9": c("+3V3"), "Y1": xtal(fields={"CL": "10p", "Cstray": "3p"}),
             "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")}
    assert rules(make(short), "NL017") == []
    # Empty CL field does not prevent reading Load Capacitance field
    empty_cl = {"U1": mcu(), "C9": c("+3V3"), "Y1": xtal(fields={"CL": "", "Load Capacitance": "10p"}),
                "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")}
    assert rules(make(empty_cl), "NL017") == []
    # CL=0pF warns invalid
    zero_cl = {"U1": mcu(), "C9": c("+3V3"), "Y1": xtal(fields={"CL": "0pF"}),
               "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")}
    assert any("invalid CL" in f.message for f in rules(make(zero_cl), "NL017", "warning"))
    # CL <= Cstray warns impossible without "Use about 0 pF"
    imp = {"U1": mcu(), "C9": c("+3V3"), "Y1": xtal(fields={"CL": "2pF", "Cstray": "3pF"}),
           "C1": c("XIN", value="10pF"), "C2": c("XOUT", value="10pF")}
    hits = rules(make(imp), "NL017", "warning")
    assert len(hits) == 1 and "not above stray" in hits[0].message and "Use about 0 pF" not in hits[0].hint
    # Low-CL 5pF crystal with 1.5pF error warns under 20% adaptive tolerance with heuristic provenance
    low_cl = {"U1": mcu(), "C9": c("+3V3"), "Y1": xtal(fields={"CL": "5pF", "Cstray": "2pF"}),
              "C1": c("XIN", value="9pF"), "C2": c("XOUT", value="9pF")}  # eff = 4.5+2 = 6.5pF (diff 1.5 > 1.0)
    hits = rules(make(low_cl), "NL017", "warning")
    assert len(hits) == 1 and hits[0].data["provenance"] == "heuristic" and "(heuristic)" in hits[0].hint
    # Unknown CL with explicit Cstray field does not claim "assumed 3 pF"
    cs_field = {"U1": mcu(), "C9": c("+3V3"), "Y1": xtal(fields={"Cstray": "5pF"}),
                "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")}
    info = rules(make(cs_field), "NL017", "info")
    assert len(info) == 1 and "from part field" in info[0].message


def test_nl018_boost_inverting_sepic_buckboost_and_charger_outputs():
    # Asynchronous boost: SW -> L -> VIN, SW -> D -> +12V
    boost = ("TPS61040 boost", {"1": ("VIN", "VIN", PI), "2": ("SW", "SW", PO), "3": ("GND", "GND", PI)})
    parts = {"U1": boost, "C1": c("VIN", value="10uF"), "L1": ("10uH", {"1": ("VIN", "", P), "2": ("SW", "", P)}),
             "D1": ("SS14", {"1": ("+12V", "K", P), "2": ("SW", "A", P)})}
    assert any(f.net == "+12V" for f in rules(make(parts), "NL018", "warning"))
    parts["C2"] = c("+12V", value="10uF")
    assert rules(make(parts), "NL018") == []
    # Inverting buck-boost: SW -> L -> GND, SW -> D(K=SW, A=-5V) -> -5V
    inv = ("MC34063 buck-boost", {"1": ("VIN", "VIN", PI), "2": ("SW", "SW", PO), "3": ("GND", "GND", PI)})
    ip = {"U1": inv, "C1": c("VIN", value="10uF"), "L1": ("22uH", {"1": ("SW", "", P), "2": ("GND", "", P)}),
          "D1": ("SS14", {"1": ("SW", "K", P), "2": ("-5V", "A", P)})}
    assert any(f.net == "-5V" for f in rules(make(ip), "NL018", "warning"))
    # 4-switch buck-boost: SW1 - L1 - SW2 must NOT advise putting a cap on SW2
    bb = ("TPS63070 buck-boost", {"1": ("VIN", "VIN", PI), "2": ("SW1", "L1", PO), "3": ("SW2", "L2", PO),
                                  "4": ("+3V3", "VOUT", PO), "5": ("GND", "GND", PI)})
    bbp = {"U1": bb, "C1": c("VIN", value="10uF"), "C2": c("+3V3", value="22uF"),
           "L1": ("2.2uH", {"1": ("SW1", "", P), "2": ("SW2", "", P)})}
    assert rules(make(bbp), "NL018") == []
    # Separate PVIN + VCC bias inputs are both checked
    dual = ("TPS54302 buck", {"1": ("PVIN", "PVIN", "input"), "2": ("VCC_BIAS", "VCC", "input"),
                              "3": ("+3V3", "VOUT", PO), "4": ("GND", "GND", PI)})
    dp = {"U1": dual, "C1": c("PVIN", value="10uF"), "C2": c("+3V3", value="10uF")}
    assert any(f.net == "VCC_BIAS" for f in rules(make(dp), "NL018", "warning"))
    # Charger BAT/SYS outputs are checked; bootstrap pin BS is skipped
    chg = ("BQ24074 charger", {"1": ("VBUS", "IN", PI), "2": ("VSYS", "OUT", PO), "3": ("VBAT", "BAT", PO),
                               "4": ("BS_NET", "BS", PO), "5": ("GND", "GND", PI)})
    cp = {"U1": chg, "C1": c("VBUS", value="10uF")}
    nets = {f.net for f in rules(make(cp), "NL018", "warning")}
    assert {"VSYS", "VBAT"} <= nets and "BS_NET" not in nets
    # Tiny 100pF cap on LDO output fails heuristic 0.1uF floor
    tiny = make({"U1": ldo(), "C1": c("VIN", value="10uF"), "C2": c("+3V3", value="100pF")})
    hits = rules(tiny, "NL018", "warning")
    assert len(hits) == 1 and hits[0].data["provenance"] == "heuristic"
    # BGA ball L1 or ADC named "Converter" is NOT misclassified as a regulator
    adc = ("ADS1115 A/D Converter", {"L1": ("SIG", "", P), "A1": ("+3V3", "VDD", PI), "A2": ("GND", "GND", PI)})
    assert rules(make({"U1": adc, "C1": c("+3V3", value="10uF")}), "NL018") == []


def test_nl019_s3_gpio_header_rp2040_choke_zero_ohm_and_dangling():
    # ESP32-S3 GPIO19/20 wired to an ordinary non-USB header must NOT fire NL019
    s3 = ("ESP32-S3-WROOM-1", {"13": ("LED_A", "IO19", "bidirectional"), "14": ("LED_B", "IO20", "bidirectional")})
    hdr = ("Conn_01x02", {"1": ("LED_A", "Pin_1", P), "2": ("LED_B", "Pin_2", P)})
    assert rules(make({"U1": s3, "J1": hdr}), "NL019") == []
    # RP2040 through common-mode choke to CON1 without series resistor warns
    parts = {"U1": rp2040("DP_C", "DM_C"), "CON1": usb_conn("D+", "D-"),
             "L1": ("CMC", {"1": ("DP_C", "", P), "2": ("D+", "", P), "3": ("DM_C", "", P), "4": ("D-", "", P)})}
    assert len(rules(make(parts), "NL019", "warning")) == 2
    # RP2040 with 0-ohm jumper warns (not info!)
    z = {"U1": rp2040(), "J1": usb_conn(), "R1": r("USB_DP", "D+", "0"), "R2": r("USB_DM", "D-", "27")}
    assert [f.severity for f in rules(make(z), "NL019")] == ["warning"]
    # S3 with 10k series resistor on USB warns
    s3u = ("ESP32-S3-WROOM-1", {"13": ("DM", "IO19", "bidirectional"), "14": ("DP", "IO20", "bidirectional")})
    hi = {"U1": s3u, "J1": usb_conn(), "R1": r("DP", "D+", "10k"), "R2": r("DM", "D-", "22")}
    assert [f.severity for f in rules(make(hi), "NL019")] == ["warning"]


def test_nl005_rp_overvoltage_zero_ohm_parallel_signal_resistor_and_controllers():
    # Out-of-range rail voltages (+12V, +1V8) are errors!
    hv = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+12V", "10k")})
    assert [f.severity for f in rules(hv, "NL005", "error")] == ["error"]
    lv = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+1V8", "4.7k")})
    assert [f.severity for f in rules(lv, "NL005", "error")] == ["error"]
    # 0-ohm jumper to +5V is an error!
    z = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+5V", "0")})
    assert any(f.severity == "error" for f in rules(z, "NL005"))
    # 5.1k to +3V3 fails 5% tolerance on 4.7k
    rd_up = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+3V3", "5.1k")})
    assert rules(rd_up, "NL005", "warning")
    # Two parallel 22k to +5V (11k effective) fails 5% tolerance on 10k
    par = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+5V", "22k"), "R2": r("CC1", "+5V", "22k")})
    assert any("11 kΩ" in f.message for f in rules(par, "NL005", "warning"))
    # Sink Rd + series resistor to ADC signal is NOT misclassified as mixed Rd+Rp
    adc = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "GND", "5.1k"),
                "R2": r("CC1", "CC_ADC", "10k"), "U1": ("MCU", {"1": ("CC_ADC", "PA0", "input")})})
    assert rules(adc, "NL005") == []
    # Unrelated CCLK/CC_SENSE IC pin does NOT suppress Rp check; UCPD1_CC1 DOES act as controller
    fake = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+12V", "10k"),
                 "U1": ("ADC", {"1": ("CC1", "CC_SENSE", "input")})})
    assert rules(fake, "NL005", "error")
    real_ctl = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+5V", "33k"),
                     "U1": ("STM32G0", {"1": ("CC1", "UCPD1_CC1", "bidirectional")})})
    assert rules(real_ctl, "NL005") == []


def test_layout_layers_arcs_keepouts_filled_priority_via_span_and_nets(tmp_path):
    from pcbkit.layout import _arc_points, copper_layers, _layers_meet, in_pad, load_layout, via_touches_pad, zone_connection
    # F&B.Cu does NOT match In1.Cu
    p_fb = boardmod.Pad("1", "smd", "rect", 0, 0, 0, 1, 1, ["F&B.Cu"], net="GND")
    assert copper_layers(p_fb) == {"F.Cu", "B.Cu"}
    assert not _layers_meet(copper_layers(p_fb), ["In1.Cu"])
    assert _layers_meet(copper_layers(p_fb), ["F.Cu"])
    # in_pad rejects empty corners of oval and roundrect pads
    fp0 = boardmod.Footprint("R1", "10k", "lib:R", "F.Cu", 10.0, 10.0, 0.0, pads=[])
    p_oval = boardmod.Pad("1", "smd", "oval", 0, 0, 0, 2.0, 1.0, ["F.Cu"])
    assert in_pad(fp0, p_oval, 10.0, 10.0) and not in_pad(fp0, p_oval, 10.95, 10.45)
    p_rr = boardmod.Pad("1", "smd", "roundrect", 0, 0, 0, 2.0, 2.0, ["F.Cu"], roundrect_rratio=0.25)
    assert in_pad(fp0, p_rr, 10.0, 10.0) and not in_pad(fp0, p_rr, 10.95, 10.95)
    # Adaptive arc discretization: 100 mm radius semicircle error <= 0.01 mm
    pts = _arc_points((-100.0, 0.0), (0.0, 100.0), (100.0, 0.0))
    assert len(pts) > 32
    mid_err = max(abs(100.0 - ((a[0] + b[0]) / 2.0) ** 2 ** 0.5) if False else abs(100.0 - (((a[0] + b[0]) / 2) ** 2 + ((a[1] + b[1]) / 2) ** 2) ** 0.5)
                  for a, b in zip(pts, pts[1:]))
    assert mid_err <= 0.011
    # Zone priority (higher-priority thermal overrides lower-priority solid) + keepout + footprint Edge.Cuts + KiCad 10 net "12"
    z_solid = ('(zone (net 1) (net_name "GND") (layer "F.Cu") (priority 0) (connect_pads yes (clearance 0.2)) '
               '(polygon (pts (xy 0 0) (xy 50 0) (xy 50 50) (xy 0 50))))')
    z_therm = ('(zone (net 1) (net_name "GND") (layer "F.Cu") (priority 2) (connect_pads (clearance 0.2)) '
               '(polygon (pts (xy 20 20) (xy 30 20) (xy 30 30) (xy 20 30))))')
    fp_edge = ('(footprint "lib:Outline" (layer "F.Cu") (at 0 0 0) (property "Reference" "G1") (property "Value" "v") '
               '(fp_rect (start 0 0) (end 50 50) (layer "Edge.Cuts")))')
    path = board(tmp_path, r0402(), z_solid, z_therm, fp_edge,
                 '(via (at 25.48 25) (size 0.6) (drill 0.3) (layers "In1.Cu" "In2.Cu") (net 1))')
    lay = load_layout(path)
    b = boardmod.load_board(path)
    assert lay.has_outline and lay.outline_closed and lay.contains_point(25, 25) is True and lay.contains_point(60, 25) is False
    assert zone_connection(lay, b, 0, 1) == "thermal"   # priority 2 thermal beats priority 0 solid
    assert not via_touches_pad(lay.vias[0], b.footprints[0], b.footprints[0].pads[1])   # buried In1-In2 via misses F.Cu
    # KiCad 10 name-only numeric net "(net "12")" preserved
    k10 = tmp_path / "k10.kicad_pcb"
    k10.write_text('(kicad_pcb (version 20260101)\n(segment (start 0 0) (end 1 0) (width 0.2) (layer "F.Cu") (net "12")))\n')
    assert load_layout(k10).tracks[0].net == "12"
    # Malformed zone_connect "--1" and nested net list raise ValueError
    bad_zc = tmp_path / "bad_zc.kicad_pcb"
    bad_zc.write_text('(kicad_pcb (version 20240108)\n(footprint "a:b" (layer "F.Cu") (at 0 0 0) (zone_connect --1)))\n')
    try:
        load_layout(bad_zc)
        assert False, "expected ValueError on malformed zone_connect"
    except ValueError:
        pass


def test_fp015_shapes_rounding_nan_custom_and_empty_ref(tmp_path):
    from pcbkit.checks.knowledge import lint_layout
    from pcbkit.report import Report
    # Custom paste aperture -> info; empty ref & pad number -> no IndexError; 0.659 AR prints 0.659 < 0.66
    # For rect w=0.31632, h=0.31632, t=0.12 -> ar = 0.31632/(4*0.12) = 0.659
    custom = fp("", "CustomFP", [pad("", 0, 0, 0.31632, 0.31632), pad("2", 1, 0, 0.5, 0.5, shape="custom")], at=(25, 25))
    path = board(tmp_path, custom, OUTLINE)
    hits = frules(path, "FP015")
    assert any("0.659 < 0.66" in f.message for f in hits if f.severity == "warning")
    assert any("custom-shape" in f.message for f in hits if f.severity == "info")
    # NaN stencil thickness raises ValueError
    b = boardmod.load_board(path)
    try:
        lint_layout(b, Report("footprint"), float("nan"))
        assert False, "expected ValueError on NaN stencil_mm"
    except ValueError:
        pass


def test_fp016_fp017_fiducial_quality_collinear_fd1_outside_and_missing_path(tmp_path):
    from pcbkit.checks.knowledge import lint_layout
    from pcbkit.report import Report
    # FD1 (2-pin photodiode with paste) is NOT counted as a fiducial
    fd1 = fp("FD1", "Photodiode", [pad("1", -0.5, 0, 0.6, 0.6, net="SIG"), pad("2", 0.5, 0, 0.6, 0.6, net="GND")], at=(25, 25))
    p_fd = board(tmp_path, fd1, OUTLINE, name="fd.kicad_pcb")
    assert [f.severity for f in frules(p_fd, "FP016")] == ["info"]  # 0 global fiducials, not 1!
    # Collinear fiducials + fiducial with paste + outside board outline
    col = [fp(f"FID{i + 1}", "Fiducial_1mm", [pad("", 0, 0, 1.0, 1.0, '"F.Cu" "F.Mask"', shape="circle")], at=a)
           for i, a in enumerate([(10, 10), (25, 10), (40, 10)])]
    p_col = board(tmp_path, r0402(), OUTLINE, *col, name="col.kicad_pcb")
    assert any("collinear" in f.message for f in frules(p_col, "FP016", "warning"))
    out_fid = fids((60, 25), (10, 10), (10, 40))
    p_out = board(tmp_path, r0402(), OUTLINE, *out_fid, name="out.kicad_pcb")
    assert any("outside the board outline" in f.message for f in frules(p_out, "FP017", "warning"))
    # board.path=None emits FP000 warning instead of silently passing
    b_nopath = boardmod.Board(path=None, footprints=[], nets=[])
    rep = Report("footprint")
    lint_layout(b_nopath, rep)
    assert any(f.rule == "FP000" and f.severity == "warning" for f in rep.findings)


def test_fp018_fp019_passthrough_track_dims_via_count_zero_width_and_power_tht(tmp_path):
    # Continuous wide track passing straight through pad 2 (no endpoint inside pad 2!)
    part = r0402(n2="+3V3")
    p_thru = board(tmp_path, part, OUTLINE,
                   seg(24.52, 25, 20, 25, 0.15, "SIG"),
                   seg(25.48, 20, 25.48, 30, 0.25, "+3V3"),  # passes straight through pad 2 -> 0.50 mm vs 0.15 mm
                   name="thru.kicad_pcb")
    assert any("track widths" in f.message for f in frules(p_thru, "FP018", "warning"))
    # Equal-area mismatched-dimension pads (0.3 x 1.0 vs 0.6 x 0.5)
    dim = r0402(p1=pad("1", -0.48, 0, 0.3, 1.0, net="SIG"), p2=pad("2", 0.48, 0, 0.6, 0.5, net="GND"))
    assert any("pads differ" in f.message for f in frules(board(tmp_path, dim, OUTLINE, name="dim.kicad_pcb"), "FP018"))
    # Unequal nonzero via counts (1 vs 2)
    v_uneq = board(tmp_path, r0402(n2="SIG"), OUTLINE,
                   via(24.52, 25, "SIG"), via(25.48, 24.8, "SIG"), via(25.48, 25.2, "SIG"), name="vu.kicad_pcb")
    assert any("unequal via counts" in f.message for f in frules(v_uneq, "FP018", "warning"))
    # Zero-width track does not raise ZeroDivisionError
    zw = board(tmp_path, part, OUTLINE, seg(24.52, 25, 20, 25, 0.0, "SIG"), seg(25.48, 25, 30, 25, 0.5, "+3V3"),
               name="zw.kicad_pcb")
    assert frules(zw, "FP018") == []
    # Through-hole power pad (+3V3) solid-connected to +3V3 zone triggers FP019
    pwr_hdr = fp("J2", "PinHeader_1x02", [pad("1", 0, 0, 1.7, 1.7, THT, "SIG", "thru_hole"),
                                          pad("2", 0, 2.54, 1.7, 1.7, THT, "+3V3", "thru_hole")], at=(20, 20))
    hits = frules(board(tmp_path, pwr_hdr, zone("+3V3", "yes"), OUTLINE, name="pwr.kicad_pcb"), "FP019")
    assert len(hits) == 1 and hits[0].net == "+3V3"


# ---------------------------------------------------------------- Loop-3 triage regression tests

def test_l3_esp32_direct_zero_ohm_overvoltage_inter_rail_and_supervisors():
    # EN tied straight or via 0 ohm to +5V emits error (overvoltage) AND names far rail +5V
    en5 = good_esp32(en="+5V")
    del en5["R2"], en5["C1"]
    assert any("exceeds the 3.3 V" in f.message for f in rules(make(en5), "NL016", "error"))
    en0_5 = good_esp32()
    en0_5["R2"] = r("EN", "+5V", "0")
    del en0_5["C1"]
    assert any("exceeds the 3.3 V" in f.message for f in rules(make(en0_5), "NL016", "error"))
    assert any("+5V" in f.message for f in rules(make(en0_5), "NL016", "warning"))
    # GPIO0 tied via 0 ohm to +3V3 with BOOT button to GND emits NL015 error
    g0_0 = good_esp32()
    g0_0["R1"] = r("BOOT", "+3V3", "0")
    g0_0["SW1"] = ("BOOT_BTN", {"1": ("BOOT", "", P), "2": ("GND", "", P)})
    assert any(f.severity == "error" and "tied straight" in f.message for f in rules(make(g0_0), "NL015"))
    # Power switch between +3V3 and VIN (not GND) does NOT falsely escalate direct GPIO0 tie to error
    g0_pwr_sw = good_esp32(io0="+3V3")
    del g0_pwr_sw["R1"]
    g0_pwr_sw["SW2"] = ("PWR_SW", {"1": ("+3V3", "", P), "2": ("VIN", "", P)})
    assert [f.severity for f in rules(make(g0_pwr_sw), "NL015")] == ["warning"]
    # GPIO0 tied straight to +5V emits error
    g0_5 = good_esp32(io0="+5V")
    del g0_5["R1"]
    assert any("exceeds the 3.3 V" in f.message for f in rules(make(g0_5), "NL015", "error"))
    # Two 0 ohm links to separate rails -> inter-rail short error; 0 ohm up + 0 ohm down -> supply-gnd short error
    ir = good_esp32()
    ir["R2"] = r("EN", "+3V3", "0")
    ir["R9"] = r("EN", "+1V8", "0")
    assert any("shorts multiple supply rails" in f.message for f in rules(make(ir), "NL016", "error"))
    sg = good_esp32()
    sg["R1"] = r("BOOT", "+3V3", "0")
    sg["R9"] = r("BOOT", "GND", "0")
    assert any("supply-to-ground short" in f.message for f in rules(make(sg), "NL015", "error"))
    # EN pulled down through 0 ohm -> error
    en_g0 = good_esp32()
    en_g0["R9"] = r("EN", "GND", "0")
    assert any("permanently in reset" in f.message for f in rules(make(en_g0), "NL016", "error"))
    # Arbitrary IC power_out on EN does NOT suppress overvoltage or RC checks; supervisor with unspecified pintype IS accepted
    bad_drv = good_esp32()
    bad_drv["R2"] = r("EN", "+5V", "10k")
    bad_drv["U2"] = ("LDO_REG", {"1": ("EN", "VOUT", PO), "2": ("+5V", "VIN", PI), "3": ("GND", "GND", PI)})
    assert any("exceeds the 3.3 V" in f.message for f in rules(make(bad_drv), "NL016", "error"))
    unspec_sup = good_esp32()
    del unspec_sup["C1"]
    unspec_sup["U2"] = ("TPS3839", {"1": ("EN", "RESET", "unspecified"), "2": ("+3V3", "VDD", PI), "3": ("GND", "GND", PI)})
    assert rules(make(unspec_sup), "NL016", "warning") == []
    # Supervisor powered solely from +5V emits error
    hv_sup = good_esp32()
    del hv_sup["C1"], hv_sup["R2"]
    hv_sup["U2"] = ("TPS3839", {"1": ("EN", "RESET", "output"), "2": ("+5V", "VDD", PI), "3": ("GND", "GND", PI)})
    assert any("> 3.6 V" in f.message for f in rules(make(hv_sup), "NL016", "error"))


def test_l3_esp32_voltage_math_rc_race_families_and_bulk():
    from pcbkit.checks.knowledge import esp32_family
    # 2.8V pull-up with 10k up / 40k down -> 2.24V < 2.475V V_IH -> warns!
    en_low = good_esp32()
    en_low["R2"] = r("EN", "+2V8", "10k")
    en_low["R9"] = r("EN", "GND", "40k")
    assert any("2.24 V" in f.message for f in rules(make(en_low), "NL016", "warning"))
    # GPIO0 pulled up to 1.8V -> warns below V_IH
    g0_18 = good_esp32()
    g0_18["R1"] = r("BOOT", "+1V8", "10k")
    assert any("below the ESP32 0.75" in f.message for f in rules(make(g0_18), "NL015", "warning"))
    # Lone 1M pull-down on GPIO0 (~3.16V with 45k internal pull-up) does NOT falsely warn
    g0_1m = good_esp32()
    g0_1m["R1"] = r("BOOT", "GND", "1M")
    assert rules(make(g0_1m), "NL015") == []
    # EN tied straight (en_tau=0) + 100nF on GPIO0 triggers RC race warning
    race0 = good_esp32(en="+3V3")
    del race0["R2"], race0["C1"]
    race0["C9"] = c("BOOT", value="100nF")
    assert any("rises too slowly" in f.message for f in rules(make(race0), "NL015", "warning"))
    # 95nF on EN warns (< 100 nF) and 1.05uF on GPIO0 warns (> 1 uF)
    c95 = good_esp32()
    c95["C1"] = c("EN", value="95nF")
    assert any("95 nF" in f.message for f in rules(make(c95), "NL016", "warning"))
    c105 = good_esp32()
    c105["C9"] = c("BOOT", value="1.05uF")
    assert any("1.05 µF" in f.message for f in rules(make(c105), "NL015", "warning"))
    # Family detection: D2WD & WROOM-DA = classic; S3XYZ & ESP32 FUTURE = None; BOOT_GPIO0 -> 0
    nl_f = make({
        "U1": ("ESP32-D2WD", {"1": ("GND", "GND", PI)}),
        "U2": ("ESP32-WROOM-DA", {"1": ("GND", "GND", PI)}),
        "U3": ("ESP32-S3XYZ", {"1": ("GND", "GND", PI)}),
        "U4": ("ESP32 FUTURE", {"1": ("GND", "GND", PI)}),
    })
    assert esp32_family(nl_f, "U1") == "classic" and esp32_family(nl_f, "U2") == "classic"
    assert esp32_family(nl_f, "U3") is None and esp32_family(nl_f, "U4") is None
    assert gpio_number("BOOT_GPIO0") == 0
    # Unsupported ESP32 notice includes source provenance
    info_u3 = [f for f in rules(nl_f, "NL016", "info") if f.ref == "U3"]
    assert info_u3 and info_u3[0].data.get("source") == "S1"
    # Classic ESP32 CLC pi-filter: 0.1uF on VDD3P3_PA behind L1 to +3V3 (10uF) passes NL016
    pi_filt = good_esp32(extra={"5": ("VDD3P3_PA", "VDD3P3", PI)})
    pi_filt["L1"] = ("2nH", {"1": ("+3V3", "", P), "2": ("VDD3P3_PA", "", P)})
    pi_filt["C9"] = c("VDD3P3_PA", value="100nF")
    assert rules(make(pi_filt), "NL016") == []
    # Active-low LED+R pull-up on IO12 warns
    led_st = good_esp32()
    led_st["R9"] = r("IO12", "LED_K", "1k")
    led_st["D1"] = ("LED_Red", {"1": ("LED_K", "K", P), "2": ("+3V3", "A", P)})
    assert any("LED pull-up" in f.message for f in rules(make(led_st), "NL015", "warning"))
    # Missing pinfunction metadata on ESP32 warns instead of passing silently
    nofn = make({"U1": ("ESP32-WROOM-32E", {"1": ("GND", "", P), "2": ("+3V3", "", P), "3": ("EN", "", P)})})
    assert any("no pin-function names" in f.message for f in rules(nofn, "NL016", "warning"))


def test_l3_crystals_50hz_in_out_grounded_shield_isolated_and_cl_parsing():
    # 50Hz AC terminal X1 is NOT misclassified as a crystal
    ac = make({"X1": ("50Hz Mains", {"1": ("AC_L", "1", P), "2": ("AC_N", "2", P)})})
    assert crystal_nets(ac, "X1") is None and rules(ac, "NL017") == []
    # Passive crystal with IN/OUT pin names IS checked
    inout = {"U1": mcu(), "Y1": ("12MHz Crystal", {"1": ("XIN", "IN", P), "2": ("XOUT", "OUT", P)}),
             "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")}
    assert crystal_nets(make(inout), "Y1") == ("XIN", "XOUT")
    # Both signal pins grounded -> error; named SHIELD pin on +3V3 -> warning; isolated crystal -> warning
    gnd_x = make({"Y1": ("12MHz", {"1": ("GND", "1", P), "2": ("GND", "2", P)})})
    assert [f.severity for f in rules(gnd_x, "NL017")] == ["error"]
    sh_x = make({"U1": mcu(), "Y1": ("12MHz", {"1": ("XIN", "1", P), "2": ("+3V3", "SHIELD", P), "3": ("XOUT", "3", P),
                                               "4": ("GND", "GND", P)}, {"CL": "10pF"}),
                 "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")})
    assert any("case/shield" in f.message for f in rules(sh_x, "NL017", "warning"))
    iso_x = make({"Y1": xtal(fields={"CL": "10pF"}), "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")})
    assert any("do not connect to an oscillator IC" in f.message for f in rules(iso_x, "NL017", "warning"))
    # -10pF in value warns invalid CL; 24MHz-4P is NOT parsed as 4pF; negative Cstray warns invalid
    neg_cl = make({"U1": mcu(), "Y1": xtal(value="12MHz -10pF"),
                   "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")})
    assert any("invalid CL" in f.message for f in rules(neg_cl, "NL017", "warning"))
    pkg4p = make({"U1": mcu(), "Y1": xtal(value="24MHz-4P"),
                  "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")})
    assert [f.severity for f in rules(pkg4p, "NL017")] == ["info"]  # not 4 pF warning!
    neg_cs = make({"U1": mcu(), "Y1": xtal(fields={"CL": "10pF", "Cstray": "-2pF"}),
                   "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")})
    assert any("invalid Cstray" in f.message for f in rules(neg_cs, "NL017", "warning"))
    bad_cl = make({"U1": mcu(), "Y1": xtal(fields={"CL": "TBD"}),
                   "C1": c("XIN", value="15pF"), "C2": c("XOUT", value="15pF")})
    hits_bad = rules(bad_cl, "NL017")
    assert any("invalid CL" in f.message for f in hits_bad) and not any("not in its value" in f.message for f in hits_bad)


def test_l3_regulators_ldo_1117_charger_shunt_and_rectifiers():
    # AMS1117 with only 100nF output warns (< 10 uF)
    ams_lo = make({"U1": ldo(), "C1": c("VIN", value="10uF"), "C2": c("+3V3", value="100nF")})
    assert any("10 µF" in f.message for f in rules(ams_lo, "NL018", "warning"))
    # BQ24074 with only 1uF on VSYS warns (< 4.7 uF)
    chg = ("BQ24074 charger", {"1": ("VBUS", "IN", PI), "2": ("VSYS", "OUT", PO), "3": ("GND", "GND", PI)})
    assert any("4.7 µF" in f.message for f in rules(make({"U1": chg, "C1": c("VBUS", value="10uF"),
                                                          "C2": c("VSYS", value="1uF")}), "NL018", "warning"))
    # Switching charger current-sense shunt SW -> L1 -> MID -> R_SNS (0.05) -> VBAT (cap on VBAT) passes
    sw_chg = ("BQ25895 charger", {"1": ("VBUS", "VBUS", PI), "2": ("SW", "SW", PO), "3": ("GND", "GND", PI)})
    shunt_nl = make({"U1": sw_chg, "C1": c("VBUS", value="10uF"),
                     "L1": ("1uH", {"1": ("SW", "", P), "2": ("MID", "", P)}),
                     "R1": r("MID", "VBAT", "0.05"), "C2": c("VBAT", value="22uF")})
    assert rules(shunt_nl, "NL018") == []
    # Reversed boost rectifier warns; unresolved switch node warns
    boost = ("TPS61040 boost", {"1": ("VIN", "VIN", PI), "2": ("SW", "SW", PO), "3": ("GND", "GND", PI)})
    rev_b = {"U1": boost, "C1": c("VIN", value="10uF"), "L1": ("10uH", {"1": ("VIN", "", P), "2": ("SW", "", P)}),
             "D1": ("SS14", {"1": ("SW", "K", P), "2": ("+12V", "A", P)}), "C2": c("+12V", value="10uF")}
    assert any("reversed" in f.message for f in rules(make(rev_b), "NL018", "warning"))
    unres = {"U1": boost, "C1": c("VIN", value="10uF")}
    assert any("no recognized output" in f.message for f in rules(make(unres), "NL018", "warning"))


def test_l3_usb_choke_winding_bypass_parallel_polarity_and_s3_mux():
    # 4-pin choke must NOT jump across windings when D+ winding is broken
    broken_cmc = {"U1": rp2040("DP_C", "DM_C"), "J1": usb_conn("D+", "D-"),
                  "L1": ("CMC", {"1": ("DP_C", "", P), "2": ("OPEN_DP", "", P),
                                 "3": ("DM_C", "", P), "4": ("D-", "", P)})}
    hits = rules(make(broken_cmc), "NL019", "warning")
    assert len(hits) == 1 and hits[0].net == "DM_C"
    # Direct path to connector + branch resistor STILL warns missing series resistor
    bypass = {"U1": rp2040("D+", "D-"), "J1": usb_conn(), "R9": r("D+", "GPIO_PU", "1.5k"),
              "U2": ("MCU", {"1": ("GPIO_PU", "PA0", "output")})}
    assert len(rules(make(bypass), "NL019", "warning")) == 2
    # RP2040 wired to FE1.1s hub IC (USB_DP/USB_DM pins) without series R warns
    hub = ("FE1.1s", {"1": ("D+", "USB_DP", "bidirectional"), "2": ("D-", "USB_DM", "bidirectional")})
    assert len(rules(make({"U1": rp2040("D+", "D-"), "U2": hub}), "NL019", "warning")) == 2
    # RP2040 27k typo warns (not info); two parallel 27R (13.5R) emits info; shorted D+/D- emits error; swapped polarity warns
    hi_rp = {"U1": rp2040(), "J1": usb_conn(), "R1": r("USB_DP", "D+", "27k"), "R2": r("USB_DM", "D-", "27")}
    assert [f.severity for f in rules(make(hi_rp), "NL019")] == ["warning"]
    par_rp = {"U1": rp2040(), "J1": usb_conn(), "R1": r("USB_DP", "D+", "27"), "R3": r("USB_DP", "D+", "27"),
              "R2": r("USB_DM", "D-", "27")}
    assert any("13.5 Ω" in f.message for f in rules(make(par_rp), "NL019", "info"))
    short_u = {"U1": rp2040(), "J1": usb_conn("D+", "D+"), "R1": r("USB_DP", "D+", "27"), "R2": r("USB_DM", "D+", "27")}
    assert any(f.severity == "error" and "shorted together" in f.message for f in rules(make(short_u), "NL019"))
    swap_u = {"U1": rp2040(), "J1": usb_conn("D+", "D-"), "R1": r("USB_DP", "D-", "27"), "R2": r("USB_DM", "D+", "27")}
    assert any("possible D+/D- swap" in f.message for f in rules(make(swap_u), "NL019", "warning"))
    # ESP32-S3 muxed pin IO19/USB_D- driving an LED through 330R does NOT false-alarm NL019
    s3_led = {"U1": ("ESP32-S3-WROOM-1", {"13": ("LED_DRV", "IO19/USB_D-", "bidirectional"), "1": ("GND", "GND", PI)}),
              "R1": r("LED_DRV", "LED_A", "330"), "D1": ("LED", {"1": ("GND", "K", P), "2": ("LED_A", "A", P)})}
    assert rules(make(s3_led), "NL019") == []


def test_l3_usbc_rp_controller_mixed_jumper_3v3_window_unknown_and_mismatch():
    # CC controller does NOT suppress 0 ohm short or +12V overvoltage error!
    ctl_0 = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+5V", "0"),
                  "U1": ("STM32G0", {"1": ("CC1", "UCPD1_CC1", "bidirectional")})})
    assert rules(ctl_0, "NL005", "error")
    ctl_12 = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+12V", "10k"),
                   "U1": ("STM32G0", {"1": ("CC1", "UCPD1_CC1", "bidirectional")})})
    assert rules(ctl_12, "NL005", "error")
    # Mixed Rd + Rp does NOT suppress 0 ohm short or +12V error!
    mix_0 = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+5V", "0"), "R2": r("CC1", "GND", "5.1k")})
    assert rules(mix_0, "NL005", "error")
    # Parallel 20 ohm || 20 ohm = 10 ohm effective -> error!
    par10 = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+5V", "20"), "R2": r("CC1", "+5V", "20")})
    assert rules(par10, "NL005", "error")
    # Bad Rp behind 0 ohm jumper -> error!
    jmp = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R0": r("CC1", "CC1_J", "0"), "R1": r("CC1_J", "+12V", "10k")})
    assert rules(jmp, "NL005", "error")
    # 3.6V outside 3.3V ±5% (3.135-3.465V) -> error!
    v36 = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "+3V6", "12k")})
    assert rules(v36, "NL005", "error")
    # Unknown Rp rail voltage (VSYS) -> warning (fails closed)
    unk = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P)}), "R1": r("CC1", "VSYS", "4.7k")})
    assert any("voltage is unknown" in f.message for f in rules(unk, "NL005", "warning"))
    # Conflicting CC1 (10k = 3 A) vs CC2 (56k = default USB) advertisements -> warning!
    mis = make({"J1": ("USB_C", {"A5": ("CC1", "CC1", P), "B5": ("CC2", "CC2", P)}),
                "R1": r("CC1", "+5V", "10k"), "R2": r("CC2", "+5V", "56k")})
    assert any("conflicting source currents" in f.message for f in rules(mis, "NL005", "warning"))


def test_l3_layout_outline_trapezoid_custom_tracks_vias_and_zones(tmp_path):
    from pcbkit.layout import (Track, Via, in_pad, load_layout, track_touches_pad, via_drill_in_pad,
                               via_touches_pad, zone_connection)
    # Small r=0.25mm 90-degree corner notch closes cleanly (no premature self-closure)
    notch = (
        '(gr_line (start 0.25 0) (end 50 0) (layer "Edge.Cuts"))\n'
        '(gr_line (start 50 0) (end 50 50) (layer "Edge.Cuts"))\n'
        '(gr_line (start 50 50) (end 0 50) (layer "Edge.Cuts"))\n'
        '(gr_line (start 0 50) (end 0 0.25) (layer "Edge.Cuts"))\n'
        '(gr_arc (start 0 0.25) (mid 0.073223 0.073223) (end 0.25 0) (layer "Edge.Cuts"))'
    )
    p_n = board(tmp_path, notch, name="notch.kicad_pcb")
    lay_n = load_layout(p_n)
    assert lay_n.outline_closed and lay_n.contains_point(25, 25) is True
    # Open outer boundary + closed interior mounting hole -> contains_point is None (never inverted)
    open_hole = (
        '(gr_line (start 0 0) (end 50 0) (layer "Edge.Cuts"))\n'
        '(gr_line (start 50 0) (end 50 50) (layer "Edge.Cuts"))\n'
        '(gr_circle (center 25 25) (end 27 25) (layer "Edge.Cuts"))'
    )
    lay_oh = load_layout(board(tmp_path, open_hole, name="open_hole.kicad_pcb"))
    assert not lay_oh.outline_closed and lay_oh.contains_point(10, 10) is None
    # Closed outer boundary + interior cutout circle: outer_only edge_distance ignores the interior hole
    with_hole = OUTLINE + '\n(gr_circle (center 25 25) (end 27 25) (layer "Edge.Cuts"))'
    lay_h = load_layout(board(tmp_path, with_hole, name="hole.kicad_pcb"))
    assert lay_h.edge_distance(28, 25, outer_only=False) < 2.0
    assert lay_h.edge_distance(28, 25, outer_only=True) > 20.0
    # KiCad trapezoid rect_delta=(dx, dy): dx tapers height along X (at x=-w/2 height=h+dx, x=+w/2 height=h-dx)
    fp0 = boardmod.Footprint("U1", "v", "lib:U", "F.Cu", 0.0, 0.0, 0.0, pads=[])
    p_trap = boardmod.Pad("1", "smd", "trapezoid", 0, 0, 0, 2.0, 1.0, ["F.Cu"], rect_delta=(0.6, 0.0))
    # At x=-0.95 (left): half-height ~0.785 -> y=0.7 inside; at x=+0.95 (right): half-height ~0.215 -> y=0.7 outside!
    assert in_pad(fp0, p_trap, -0.95, 0.70) and not in_pad(fp0, p_trap, 0.95, 0.70)
    # Euclidean corner distance: 0.6mm via displaced 0.25mm beyond both edges of 1x1 rect pad (corner dist 0.354 > 0.29)
    p_sq = boardmod.Pad("1", "smd", "rect", 0, 0, 0, 1.0, 1.0, ["F.Cu"], net="GND")
    v_corner = Via("GND", 0.75, 0.75, 0.6, ("F.Cu", "B.Cu"), drill=0.3)
    assert not via_touches_pad(v_corner, fp0, p_sq)
    v_edge = Via("GND", 0.75, 0.0, 0.6, ("F.Cu", "B.Cu"), drill=0.3)
    assert via_touches_pad(v_edge, fp0, p_sq) and not via_drill_in_pad(v_edge, fp0, p_sq)
    # Track: wholly internal -> (False, False); diagonal across 4x2 roundrect corner -> detected; opposite layer -> False
    p_rr = boardmod.Pad("1", "smd", "roundrect", 0, 0, 0, 4.0, 2.0, ["F.Cu"], roundrect_rratio=0.25, net="SIG")
    assert track_touches_pad(fp0, p_rr, Track("SIG", "F.Cu", 0.2, (-0.5, 0.0), (0.5, 0.0))) == (False, False)
    assert track_touches_pad(fp0, p_rr, Track("SIG", "B.Cu", 0.2, (-5.0, 0.0), (5.0, 0.0))) == (False, False)
    assert track_touches_pad(fp0, p_rr, Track("SIG", "F.Cu", 0.1, (1.0, 1.76), (2.76, 0.0)))[0]
    # Footprint-embedded keepout zone blocks unfilled zone copper
    fp_ko = (
        '(footprint "lib:ESP32" (layer "F.Cu") (at 25 25 0) (property "Reference" "U9") (property "Value" "v")\n'
        '  (zone (net 0) (net_name "") (layer "F.Cu") (keepout (tracks allowed) (vias allowed) (pads allowed) '
        '(copperpour not_allowed) (footprints allowed))\n'
        '    (polygon (pts (xy -5 -5) (xy 5 -5) (xy 5 5) (xy -5 5)))))'
    )
    p_ko = board(tmp_path, r0402(), fp_ko, zone("GND", "yes"), OUTLINE, name="fp_ko.kicad_pcb")
    assert zone_connection(load_layout(p_ko), boardmod.load_board(p_ko), 0, 1) is None
    # Higher-priority foreign-net zone displaces unfilled lower-priority same-net zone
    z_gnd0 = '(zone (net 1) (net_name "GND") (layer "F.Cu") (priority 0) (connect_pads yes (clearance 0.2)) (polygon (pts (xy 0 0) (xy 50 0) (xy 50 50) (xy 0 50))))'
    z_3v3 = '(zone (net 2) (net_name "+3V3") (layer "F.Cu") (priority 2) (connect_pads yes (clearance 0.2)) (polygon (pts (xy 20 20) (xy 30 20) (xy 30 30) (xy 20 30))))'
    p_for = board(tmp_path, r0402(), z_gnd0, z_3v3, OUTLINE, name="foreign.kicad_pcb")
    assert zone_connection(load_layout(p_for), boardmod.load_board(p_for), 0, 1) is None
    # Refilled thermal-relief zone with cutout around pad returns "thermal" (not None)
    z_fill_th = (
        '(zone (net 1) (net_name "GND") (layer "F.Cu") (connect_pads (clearance 0.2))\n'
        '  (polygon (pts (xy 0 0) (xy 50 0) (xy 50 50) (xy 0 50)))\n'
        '  (filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 50 0) (xy 50 50) (xy 0 50) '
        '(xy 0 50) (xy 24.9 25.5) (xy 24.9 24.5) (xy 26.0 24.5) (xy 26.0 25.5) (xy 24.9 25.5))))'
    )
    # Build explicit ring filled polygon excluding [24.9..26.0]x[24.5..25.5] around pad 2 at (25.48, 25)
    z_fill_ring = (
        '(zone (net 1) (net_name "GND") (layer "F.Cu") (connect_pads (clearance 0.2))\n'
        '  (polygon (pts (xy 0 0) (xy 50 0) (xy 50 50) (xy 0 50)))\n'
        '  (filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 50 0) (xy 50 50) (xy 0 50)))\n'
        '  (filled_polygon (layer "F.Cu") (pts (xy 25.0 24.6) (xy 25.95 24.6) (xy 25.95 25.4) (xy 25.0 25.4))))'
    )
    p_th = board(tmp_path, r0402(), z_fill_ring, OUTLINE, name="fill_th.kicad_pcb")
    assert zone_connection(load_layout(p_th), boardmod.load_board(p_th), 0, 1) == "thermal"
    # Unrecognized zone_connect 99 and malformed priority emit warnings (FP000 with provenance)
    bad_meta = board(tmp_path, r0402(p2=pad("2", 0.48, 0, 0.56, 0.62, net="GND", extra="(zone_connect 99)")),
                     '(zone (net 1) (net_name "GND") (layer "F.Cu") (priority abc) (connect_pads (clearance 0.2)) (polygon (pts (xy 0 0) (xy 50 0) (xy 50 50) (xy 0 50))))',
                     OUTLINE, name="bad_meta.kicad_pcb")
    fp0 = frules(bad_meta, "FP000", "warning")
    assert len(fp0) >= 2 and all(f.data.get("source") == "S19" for f in fp0)


def test_l3_fp015_fp016_fp018_fp019_precision_fiducials_and_tht(tmp_path):
    from pcbkit.checks.knowledge import lint_layout
    from pcbkit.report import Report
    # FP015: 0.6599 never prints as 0.660; 0.556 never prints as 0.56; unnamed fp ref is "" (not "pad"); huge int raises ValueError
    p_prec = fp("", "PrecFP", [pad("1", 0, 0, 0.316752, 0.316752), pad("2", 1, 0, 0.26688, 0.26688)], at=(25, 25))
    path_p = board(tmp_path, p_prec, OUTLINE, name="prec.kicad_pcb")
    hits = frules(path_p, "FP015", "warning")
    assert any("0.6599 < 0.66" in f.message and f.ref == "" for f in hits)
    assert any("0.556 < 0.66" in f.message for f in hits)
    try:
        lint_layout(boardmod.load_board(path_p), Report("footprint"), 10 ** 400)
        assert False, "expected ValueError on huge int stencil_mm"
    except ValueError:
        pass
    # FP016: 0.6mm global fiducial warns (< 1.0mm); BGA with embedded local fiducial still triggers FP016 on side;
    # explicit collapsed solder_mask_margin warns!
    small_fid = fids((10, 10), (40, 10), (10, 40), size=0.6)
    assert any("0.6 mm" in f.message for f in frules(board(tmp_path, r0402(), OUTLINE, *small_fid, name="sf.kicad_pcb"), "FP016", "warning"))
    bga = fp("U1", "BGA", [pad("A1", -1, 0, 0.5, 0.5, net="SIG"),
                           pad("", 2, 2, 1.0, 1.0, '"F.Cu" "F.Mask"', shape="circle", extra="(property pad_prop_fiducial_loc)")],
             at=(25, 25))
    assert any("no global fiducials" in f.message for f in frules(board(tmp_path, bga, OUTLINE, name="bga.kicad_pcb"), "FP016", "info"))
    bad_mask = [fp(f"FID{i + 1}", "Fiducial_1mm",
                   [pad("", 0, 0, 1.0, 1.0, '"F.Cu" "F.Mask"', shape="circle", extra="(solder_mask_margin 0.0)")], at=a)
                for i, a in enumerate([(10, 10), (40, 10), (10, 40)])]
    assert any("solder_mask_margin" in f.message for f in frules(board(tmp_path, r0402(), OUTLINE, *bad_mask, name="bm.kicad_pcb"), "FP016", "warning"))
    # FP018: 90-degree rotated mismatched pads (0.5x0.8 vs 0.8x0.5) warn
    rot_p = r0402(p1=pad("1", -0.48, 0, 0.5, 0.8, net="SIG"), p2=pad("2", 0.48, 0, 0.8, 0.5, net="GND"))
    assert any("pads differ" in f.message for f in frules(board(tmp_path, rot_p, OUTLINE, name="rotp.kicad_pcb"), "FP018", "warning"))
    # FP019: solid THT pad on arbitrary net (SIG) AND THT TestPoint warn
    sig_hdr = fp("J3", "PinHeader_1x02", [pad("1", 0, 0, 1.7, 1.7, THT, "SIG", "thru_hole")], at=(20, 20))
    assert any(f.ref == "J3" for f in frules(board(tmp_path, sig_hdr, zone("SIG", "yes"), OUTLINE, name="sigh.kicad_pcb"), "FP019", "warning"))
    tp_tht = fp("TP1", "TestPoint_Loop", [pad("1", 0, 0, 1.7, 1.7, THT, "GND", "thru_hole")], at=(20, 20))
    assert any(f.ref == "TP1" for f in frules(board(tmp_path, tp_tht, zone("GND", "yes"), OUTLINE, name="tptht.kicad_pcb"), "FP019", "warning"))
