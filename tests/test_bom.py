"""BOM / CPL / board checks built from small synthetic files."""
import itertools

import pytest

from pcbkit.checks import bom as B


def pcb(tmp_path, parts):
    """parts: (ref, value, lib, x, y, angle, layer, extra props)"""
    out = ['(kicad_pcb (version 20240108) (generator "t")']
    for ref, value, lib, x, y, ang, layer, *rest in parts:
        extra = dict(rest[0]) if rest else {}
        attr = extra.pop("_attr", "smd")  # e.g. "smd exclude_from_bom"
        npads = extra.pop("_pads", 2)
        offset = extra.pop("_pad_offset", 0.0)  # shift the pad block away from the footprint origin
        props = "".join(f'(property "{k}" "{v}" (at 0 0 0) (layer "F.Fab"))' for k, v in extra.items())
        pads = "".join(f'(pad "{i + 1}" smd rect (at {offset + i - (npads - 1) / 2 if npads > 2 else offset + (-0.5 if i == 0 else 0.5)} 0 0) '
                       f'(size 0.5 0.5) (layers "F.Cu")) ' for i in range(npads))
        out.append(f'(footprint "{lib}" (layer "{layer}") (at {x} {y} {ang}) (property "Reference" "{ref}" (at 0 0 0) (layer "F.Fab")) '
                   f'(property "Value" "{value}" (at 0 0 0) (layer "F.Fab")) {props} (attr {attr}) {pads})')
    out.append(")")
    p = tmp_path / "t.kicad_pcb"
    p.write_text("\n".join(out))
    return str(p)


def csv(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text.strip() + "\n")
    return str(p)


R0402 = "Resistor_SMD:R_0402_1005Metric"
D = "Diode_SMD:D_SOD-123"


def ids(report, sev=("error", "warning")):
    return sorted(f.rule for f in report.findings if f.severity in sev)


def bom_run(tmp_path, parts, bom_text, cpl_text=None):
    return B.run(pcb(tmp_path, parts), csv(tmp_path, "bom.csv", bom_text),
                 csv(tmp_path, "cpl.csv", cpl_text) if cpl_text else None)


# ---- 8: value comparison by part class
def test_diode_values_compare_as_text(tmp_path):
    parts = [("D1", "1N5819", D, 0, 0, 0, "F.Cu"), ("U1", "78L33", "Package_TO_SOT_SMD:SOT-89-3", 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC\n1N5817,D1,D_SOD-123,C1\n78L05,U1,SOT-89-3,C2")
    assert [f.ref for f in r.findings if f.rule == "BOM005" and f.severity == "error"] == ["D1", "U1"]


def test_text_compare_ignores_case_and_spaces(tmp_path):
    parts = [("D1", "1N5819  WS", D, 0, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC\n1n5819 ws,D1,D_SOD-123,C1")
    assert "BOM005" not in ids(r)


def test_resistor_values_still_numeric(tmp_path):
    parts = [("R1", "4k7", R0402, 0, 0, 0, "F.Cu"), ("R2", "10k", R0402, 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC\n4.7kΩ,R1,R_0402,C1\n100k,R2,R_0402,C2")
    assert [f.ref for f in r.findings if f.rule == "BOM005"] == ["R2"]


# ---- 9: same part code, different value
def test_bom007_equivalent_values_are_not_an_error(tmp_path):
    parts = [("C1", "100n", "Capacitor_SMD:C_0402_1005Metric", 0, 0, 0, "F.Cu"),
             ("C2", "0.1uF", "Capacitor_SMD:C_0402_1005Metric", 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC\n100n,C1,C_0402,C100\n0.1uF,C2,C_0402,C100")
    assert "BOM007" not in ids(r)


def test_bom007_different_values_and_mpn(tmp_path):
    parts = [("D1", "1N5817", D, 0, 0, 0, "F.Cu"), ("D2", "1N5819", D, 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC,MPN\n1N5817,D1,D_SOD-123,C9,~\n1N5819,D2,D_SOD-123,C9,~")
    assert ids(r, ("error",)).count("BOM007") == 1
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC,MPN\n1N5817,D1,D_SOD-123,,SS14\n1N5819,D2,D_SOD-123,,SS14")
    assert "BOM007" in ids(r, ("error",))


@pytest.mark.parametrize("placeholder", ["~", "-", "N/A", "NA", "TBD", ""])
def test_placeholder_part_codes_are_no_code(tmp_path, placeholder):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "2k", R0402, 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, f"Comment,Designator,Footprint,LCSC\n1k,R1,R_0402,{placeholder}\n2k,R2,R_0402,{placeholder}")
    assert "BOM007" not in ids(r)
    assert ids(r).count("BOM004") == 2


# ---- 10: quantity
@pytest.mark.parametrize("qty", ["1.5", "-2", "two", "2.5"])
def test_bad_quantity_warns(tmp_path, qty):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "1k", R0402, 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, f'Comment,Designator,Footprint,LCSC,Quantity\n1k,"R1,R2",R_0402,C1,{qty}')
    assert "BOM010" in ids(r, ("warning",)) and "BOM008" not in ids(r)


def test_quantity_mismatch_is_error_and_match_is_clean(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "1k", R0402, 5, 0, 0, "F.Cu")]
    assert "BOM008" in ids(bom_run(tmp_path, parts, 'Comment,Designator,Footprint,LCSC,Quantity\n1k,"R1,R2",R_0402,C1,3'), ("error",))
    r = bom_run(tmp_path, parts, 'Comment,Designator,Footprint,LCSC,Quantity\n1k,"R1,R2",R_0402,C1,2')
    assert "BOM008" not in ids(r) and "BOM010" not in ids(r)


# ---- 11: duplicates and unannotated designators
def test_duplicate_designators(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R1", "1k", R0402, 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC\n1k,R1,R_0402,C1\n1k,R1,R_0402,C1",
                "Designator,Mid X,Mid Y,Layer,Rotation\nR1,0,0,Top,0\nR1,5,0,Top,0")
    errs = ids(r, ("error",))
    assert "BOM001" in errs and "BOM012" in errs and "CPL001" in errs


def test_unannotated_designators(tmp_path):
    parts = [("U?", "X", "Package_SO:SOIC-8", 0, 0, 0, "F.Cu"), ("REF**", "X", "Package_SO:SOIC-8", 9, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC\nX,U?,SOIC-8,C1\nX,REF**,SOIC-8,C1",
                "Designator,Mid X,Mid Y,Layer,Rotation\nU?,0,0,Top,0")
    errs = ids(r, ("error",))
    assert errs.count("BOM011") == 4 and "CPL008" in errs


# ---- 12: CPL parsing
@pytest.mark.parametrize("text,kind,expected", [
    ("90", "rot", 90), ("90 deg", "rot", 90), ("90°", "rot", 90), ("-90.5", "rot", -90.5),
    ("25,40mm", "len", 25.4), ("105.5000mm", "len", 105.5), ("100mil", "len", 2.54), ("1in", "len", 25.4),
    ("12", "len", 12), ("90e", "rot", None), ("5mm", "rot", None), ("90deg", "len", None), ("", "len", None),
])
def test_cpl_number(text, kind, expected):
    v = B._cpl_number(text, kind)
    assert (v is None) if expected is None else v == pytest.approx(expected)


def test_rotation_with_unit_still_checked(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "1k", R0402, 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC\n1k,R1,R_0402,C1\n1k,R2,R_0402,C1",
                "Designator,Mid X,Mid Y,Layer,Rotation\nR1,0,0,Top,45 deg\nR2,5,0,Top,180°")
    assert [f.ref for f in r.findings if f.rule == "CPL006"] == ["R1"]


def test_cpl_missing_column_and_bad_values_warn(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "1k", R0402, 5, 0, 0, "F.Cu")]
    bom = "Comment,Designator,Footprint,LCSC\n1k,R1,R_0402,C1\n1k,R2,R_0402,C1"
    r = bom_run(tmp_path, parts, bom, "Designator,Mid X,Mid Y,Layer\nR1,0,0,Top\nR2,5,0,Top")
    assert any(f.rule == "CPL009" and "rotation" in f.message for f in r.findings)
    r = bom_run(tmp_path, parts, bom, "Designator,Mid X,Mid Y,Layer,Rotation\nR1,abc,0,Top,0\nR2,5,0,Top,xx")
    msgs = [f.message for f in r.findings if f.rule == "CPL009"]
    assert any("x " in m for m in msgs) and any("rot " in m for m in msgs)


@pytest.mark.parametrize("layer,ok", [("Top", 1), ("T", 1), ("F.Cu", 1), ("TopLayer", 1), ("front", 1),
                                      ("Bottom", 1), ("B", 1), ("B.Cu", 1), ("BottomLayer", 1),
                                      ("Solder", 0), ("Secondary", 0)])
def test_layer_names(tmp_path, layer, ok):
    path = csv(tmp_path, "c.csv", f"Designator,Mid X,Mid Y,Layer,Rotation\nR1,0,0,{layer},0")
    rep = B.Report("bom")
    cpl = B.load_cpl(path, rep)
    if ok:
        assert cpl["R1"]["side"] in ("top", "bottom") and not rep.findings
    else:
        assert cpl["R1"]["side"] == "" and [f.rule for f in rep.findings] == ["CPL010"]


def test_unknown_layer_does_not_map_to_top(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "B.Cu"), ("R2", "1k", R0402, 5, 0, 0, "B.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC\n1k,R1,R_0402,C1\n1k,R2,R_0402,C1",
                "Designator,Mid X,Mid Y,Layer,Rotation\nR1,0,0,Solder,0\nR2,5,0,Secondary,0")
    assert ids(r, ("warning",)).count("CPL010") == 2 and "CPL005" not in ids(r)


# ---- 13: transform per side
def _grid(layer, n=4):
    # irregular spacing: evenly spaced collinear points are point-symmetric, which a transform fit cannot resolve
    xs, ys = [10, 15, 21, 26.5, 31, 40], [20, 23, 29, 31, 38, 41]
    return [(f"R{i + 1 if layer == 'F.Cu' else i + 11}", "1k", R0402, xs[i], ys[i], 0, layer) for i in range(n)]


def test_transform_top_and_bottom_fitted_separately(tmp_path):
    parts = _grid("F.Cu") + _grid("B.Cu")
    bom = "Comment,Designator,Footprint,LCSC\n" + "\n".join(f"1k,{p[0]},R_0402,C1" for p in parts)
    rows = ["Designator,Mid X,Mid Y,Layer,Rotation"]
    for ref, _, _, x, y, _, layer in parts:
        if layer == "F.Cu":
            rows.append(f"{ref},{x},{-y},Top,0")
        else:  # bottom: X negated, Y flipped, different origin
            rows.append(f"{ref},{-x + 200},{-y},Bottom,0")
    r = bom_run(tmp_path, parts, bom, "\n".join(rows))
    assert "CPL004" not in ids(r), r.to_text()
    assert "top:" in r.summary["cpl_transform"] and "bottom: x' = -x" in r.summary["cpl_transform"]


def test_transform_still_finds_one_displaced_part(tmp_path):
    parts = _grid("F.Cu") + _grid("B.Cu")
    bom = "Comment,Designator,Footprint,LCSC\n" + "\n".join(f"1k,{p[0]},R_0402,C1" for p in parts)
    rows = ["Designator,Mid X,Mid Y,Layer,Rotation"]
    for ref, _, _, x, y, _, layer in parts:
        side, cx = ("Top", x) if layer == "F.Cu" else ("Bottom", -x)
        rows.append(f"{ref},{cx + (2 if ref == 'R12' else 0)},{y},{side},0")
    r = bom_run(tmp_path, parts, bom, "\n".join(rows))
    assert [f.ref for f in r.findings if f.rule == "CPL004"] == ["R12"]


def test_large_global_offset_warns(tmp_path):
    parts = _grid("F.Cu")
    bom = "Comment,Designator,Footprint,LCSC\n" + "\n".join(f"1k,{p[0]},R_0402,C1" for p in parts)
    shifted = "Designator,Mid X,Mid Y,Layer,Rotation\n" + "\n".join(f"{p[0]},{p[3] + 25},{p[4]},Top,0" for p in parts)
    assert "CPL011" in ids(bom_run(tmp_path, parts, bom, shifted), ("warning",))
    exact = "Designator,Mid X,Mid Y,Layer,Rotation\n" + "\n".join(f"{p[0]},{p[3]},{p[4]},Top,0" for p in parts)
    assert "CPL011" not in ids(bom_run(tmp_path, parts, bom, exact))


# ---- 14: bottom rotation
def test_bottom_rotation_checked_and_warned(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 30, "B.Cu"), ("R2", "1k", R0402, 5, 0, 0, "B.Cu")]
    bom = "Comment,Designator,Footprint,LCSC\n1k,R1,R_0402,C1\n1k,R2,R_0402,C1"
    r = bom_run(tmp_path, parts, bom, "Designator,Mid X,Mid Y,Layer,Rotation\nR1,0,0,Bottom,100\nR2,5,0,Bottom,180")
    assert [f.ref for f in r.findings if f.rule == "CPL006"] == ["R1"]
    assert "CPL012" in ids(r, ("warning",))


def test_bottom_mirrored_angle_is_accepted(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 30, "B.Cu"), ("R2", "1k", R0402, 5, 0, 0, "B.Cu")]
    bom = "Comment,Designator,Footprint,LCSC\n1k,R1,R_0402,C1\n1k,R2,R_0402,C1"
    r = bom_run(tmp_path, parts, bom, "Designator,Mid X,Mid Y,Layer,Rotation\nR1,0,0,Bottom,330\nR2,5,0,Bottom,0")
    assert "CPL006" not in ids(r)


def test_polarized_part_listed_when_rotation_unreadable(tmp_path):
    parts = [("D1", "x", D, 0, 0, 0, "F.Cu"), ("R1", "1k", R0402, 5, 0, 0, "F.Cu")]
    bom = "Comment,Designator,Footprint,LCSC\nx,D1,D_SOD-123,C1\n1k,R1,R_0402,C1"
    r = bom_run(tmp_path, parts, bom, "Designator,Mid X,Mid Y,Layer,Rotation\nD1,0,0,Top,90e\nR1,5,0,Top,0")
    f7 = next(f for f in r.findings if f.rule == "CPL007")
    assert f7.data["parts"][0]["ref"] == "D1" and f7.data["parts"][0]["cpl_rot"] is None
    assert "D1" in f7.message
    assert any(f.rule == "CPL009" for f in r.findings)


# ---- 15: is_polarized
@pytest.mark.parametrize("ref,fp,value,expected", [
    ("FB1", "L_0603_1608Metric", "600R", False), ("FB1", "SOT-23", "", False),
    ("D1", "D_SOD-123", "", True), ("TVS1", "D_SMA", "", True), ("ESD1", "SOT-23", "", True),
    ("BZ1", "Buzzer_12x9.5", "", True), ("LS1", "Speaker", "", True),
    ("SW1", "SW_Push_1P1T_NO_6x3.5mm", "", False), ("SW2", "SW_SPDT_PCM12", "", True), ("S1", "SW_DIP_x4", "", True),
    ("C1", "C_0603_1608Metric", "10uF", False), ("C2", "CP_EIA-3216-18_Kemet-A", "", True),
    ("C3", "C_1206", "10uF Tantalum", True), ("C4", "CP_Elec_6.3x5.4", "", True), ("C5", "Capacitor_Tantalum_SMD:CASE-B", "", True),
    ("C6", "C_Case-A", "", True), ("C7", "C_EIA-3528", "", True), ("R1", "SOT-23", "", False), ("L1", "SMA", "", False),
])
def test_is_polarized(ref, fp, value, expected):
    assert B.is_polarized(ref, fp, value) is expected


# ---- review round
CAP = "Capacitor_SMD:C_0402_1005Metric"
HDR = "Comment,Designator,Footprint,LCSC,MPN\n"


@pytest.mark.parametrize("order", list(itertools.permutations(range(4))))
def test_bom007_is_independent_of_row_order(tmp_path, order):
    vals = ["", "10uF", "10uF 6.3V", "10uF 50V"]  # empty first, and no rating first, must not mask the conflict
    parts = [(f"C{i + 1}", "10uF", CAP, 5 * i, 0, 0, "F.Cu") for i in range(4)]
    rows = [f"{vals[k]},C{i + 1},C_0402,C77,~" for i, k in enumerate(order)]
    r = bom_run(tmp_path, parts, HDR + "\n".join(rows))
    assert "BOM007" in ids(r, ("error",)), order


def test_bom007_consistent_group_is_clean_in_any_order(tmp_path):
    parts = [(f"C{i + 1}", "10uF", CAP, 5 * i, 0, 0, "F.Cu") for i in range(3)]
    r = bom_run(tmp_path, parts, HDR + "\n".join(f"{v},C{i + 1},C_0402,C77,~" for i, v in enumerate(["", "10uF 6.3V", "10µF"])))
    assert "BOM007" not in ids(r)


def test_bom005_unit_and_precision_rkm(tmp_path):
    parts = [("C1", "10u", CAP, 0, 0, 0, "F.Cu"), ("R1", "4k700", R0402, 5, 0, 0, "F.Cu"), ("R2", "1M000", R0402, 9, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, HDR + "10uH,C1,C_0402,C1,~\n4.7k,R1,R_0402,C2,~\n1m000,R2,R_0402,C3,~")
    assert [f.ref for f in r.findings if f.rule == "BOM005" and f.severity == "error"] == ["C1"]
    assert [f.ref for f in r.findings if f.rule == "BOM005" and f.severity == "warning"] == ["R2"]


# ---- quantity and designators
def test_quantity_exact_grammar_and_blank(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu")]
    q = lambda v: bom_run(tmp_path, parts, f"Comment,Designator,Footprint,LCSC,Quantity\n1k,R1,R_0402,C1,{v}")
    assert "BOM010" in ids(q("1.00000000000000001"), ("warning",))
    assert "BOM010" in ids(q(""), ("warning",))
    assert "BOM010" not in ids(q("1.0")) and "BOM010" not in ids(q("1"))


def test_empty_designator_field_is_an_error(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "1k", R0402, 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, HDR + "1k,R1,R_0402,C1,~\n1k,,R_0402,C1,~\n1k,R2,R_0402,C1,~",
                "Designator,Mid X,Mid Y,Layer,Rotation\nR1,0,0,Top,0\n,3,0,Top,0\nR2,5,0,Top,0")
    errs = ids(r, ("error",))
    assert "BOM011" in errs and "CPL008" in errs


def test_expand_refs_keeps_zero_padding():
    assert B.expand_refs("R001-R003") == ["R001", "R002", "R003"]
    assert B.expand_refs("R09-R11, C1-C2") == ["R09", "R10", "R11", "C1", "C2"]
    assert B.expand_refs("R1-R3") == ["R1", "R2", "R3"]
    assert B.expand_refs("R1-R" + "9" * 5000) == ["R1-R" + "9" * 5000]  # no int() blow-up


# ---- board vs each file, both directions
def test_excluded_parts_in_assembly_files(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("TP1", "x", R0402, 5, 0, 0, "F.Cu", {"_attr": "smd exclude_from_bom"}),
             ("R2", "1k", R0402, 9, 0, 0, "F.Cu", {"_attr": "smd exclude_from_pos_files"}),
             ("R3", "1k", R0402, 12, 0, 0, "F.Cu", {"_attr": "smd board_only"})]
    bom = HDR + "\n".join(f"1k,{r},R_0402,C1,~" for r in ("R1", "TP1", "R3"))
    cpl = "Designator,Mid X,Mid Y,Layer,Rotation\n" + "\n".join(f"{r},{x},0,Top,0" for r, x in (("R1", 0), ("R2", 9), ("R3", 12)))
    r = bom_run(tmp_path, parts, bom, cpl)
    assert sorted(f.ref for f in r.findings if f.rule == "BOM015") == ["R3", "TP1"]
    assert sorted(f.ref for f in r.findings if f.rule == "CPL014") == ["R2", "R3"]


def test_board_and_cpl_only_reports_missing_placement(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "1k", R0402, 5, 0, 0, "F.Cu")]
    r = B.run(pcb(tmp_path, parts), None, csv(tmp_path, "cpl.csv", "Designator,Mid X,Mid Y,Layer,Rotation\nR1,0,0,Top,0"))
    assert [f.ref for f in r.findings if f.rule == "CPL015"] == ["R2"]


def test_missing_value_and_package_columns_warn(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Designator,LCSC\nR1,C1")
    msgs = [f.message for f in r.findings if f.rule == "BOM014"]
    assert len(msgs) == 2 and any("value" in m for m in msgs) and any("package" in m for m in msgs)


# ---- transform fit
def _cpl(rows):
    return "Designator,Mid X,Mid Y,Layer,Rotation\n" + "\n".join(rows)


def test_underdetermined_fit_is_reported_not_trusted(tmp_path):
    one = [("R1", "1k", R0402, 0, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, one, HDR + "1k,R1,R_0402,C1,~", _cpl(["R1,50,50,Top,0"]))
    assert [f.rule for f in r.findings if f.rule in ("CPL004", "CPL011", "CPL016")] == ["CPL016"]
    assert "1 point" in next(f.message for f in r.findings if f.rule == "CPL016")
    two = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "1k", R0402, 5, 0, 0, "B.Cu")]  # one per side
    r = bom_run(tmp_path, two, HDR + "1k,R1,R_0402,C1,~\n1k,R2,R_0402,C1,~", _cpl(["R1,0,0,Top,0", "R2,5,0,Bottom,0"]))
    assert [f.rule for f in r.findings].count("CPL016") == 2


def test_symmetric_points_make_a_swap_unverifiable(tmp_path):
    parts = [(f"R{i + 1}", "1k", R0402, 10 + 5 * i, 20, 0, "F.Cu") for i in range(4)]  # a regular row
    bom = HDR + "\n".join(f"1k,R{i + 1},R_0402,C1,~" for i in range(4))
    swapped = _cpl(["R1,25,20,Top,0", "R2,20,20,Top,0", "R3,15,20,Top,0", "R4,10,20,Top,0"])  # mirrored order
    r = bom_run(tmp_path, [(a, b, c, d, e, f, g) for a, b, c, d, e, f, g in parts], bom, swapped)
    assert "CPL016" in ids(r, ("warning",))


def test_ic_displaced_off_origin_and_pad_centre_is_an_error(tmp_path):
    parts = _grid("F.Cu") + [("U1", "X", "Package_DFN_QFN:QFN-16", 50, 50, 0, "F.Cu")]
    bom = HDR + "\n".join(f"1k,{p[0]},R_0402,C1,~" for p in parts[:-1]) + "\nX,U1,QFN-16,C9,~"
    rows = [f"{p[0]},{p[3]},{p[4]},Top,0" for p in parts[:-1]]
    r = bom_run(tmp_path, parts, bom, _cpl(rows + ["U1,54,50,Top,0"]))
    f4 = [f for f in r.findings if f.rule == "CPL004"]
    assert [(f.ref, f.severity) for f in f4] == [("U1", "error")]
    # 0.6 mm off both the origin and the pad centre: a pin or more at 0.5 mm pitch, an error (triage C, L1B-fable-71)
    r = bom_run(tmp_path, parts, bom, _cpl(rows + ["U1,50.6,50,Top,0"]))
    assert [(f.ref, f.severity) for f in r.findings if f.rule == "CPL004"] == [("U1", "error")]


def test_pad_centre_alternative_is_flagged_on_ics_but_silent_on_small_passives(tmp_path):
    # footprint origin at pin 1 side: pad block centre is 2 mm from the origin
    parts = _grid("F.Cu") + [("U1", "X", "Package_SO:SOIC-8", 50, 50, 0, "F.Cu", {"_pad_offset": 2.0}),
                              ("R9", "1k", R0402, 60, 50, 0, "F.Cu", {"_pad_offset": 0.3})]
    bom = HDR + "\n".join(f"1k,{p[0]},R_0402,C1,~" for p in parts if p[0].startswith("R")) + "\nX,U1,SOIC-8,C9,~"
    rows = [f"{p[0]},{p[3]},{p[4]},Top,0" for p in parts if p[0].startswith("R") and p[0] != "R9"]
    r = bom_run(tmp_path, parts, bom, _cpl(rows + ["U1,52,50,Top,0", "R9,60.3,50,Top,0"]))
    assert [(f.ref, f.severity) for f in r.findings if f.rule == "CPL004"] == [("U1", "warning")]
    assert "pad centre" in next(f.message for f in r.findings if f.rule == "CPL004")


# ---- CPL007 checklist and bottom rotation
def test_rn_and_multi_pad_inductor_are_on_the_checklist():
    assert B.is_polarized("RN1", "R_Array_Convex_4x0603", "10k")
    assert B.is_polarized("L1", "L_Coupled_1210", "x", npads=4) and not B.is_polarized("L1", "L_0603", "x", npads=2)
    assert not B.is_polarized("R1", "R_0402", "1k", npads=2)


def test_cpl007_lists_references_and_truncates(tmp_path):
    parts = [(f"D{i + 1}", "x", D, 5 * i, 3 * i * i % 17, 0, "F.Cu") for i in range(35)]
    bom = HDR + "\n".join(f"x,D{i + 1},D_SOD-123,C{i},~" for i in range(35))
    r = bom_run(tmp_path, parts, bom, _cpl(f"D{i + 1},{5 * i},{3 * i * i % 17},Top,0" for i in range(35)))
    msg = next(f.message for f in r.findings if f.rule == "CPL007")
    assert "D1" in msg and "D30" in msg and "D35" not in msg and "+5 more" in msg


def test_cpl012_counts_bottom_parts_with_unreadable_rotation(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "B.Cu"), ("R2", "1k", R0402, 5, 0, 0, "B.Cu"), ("R3", "1k", R0402, 9, 0, 0, "B.Cu")]
    r = bom_run(tmp_path, parts, HDR + "\n".join(f"1k,R{i},R_0402,C1,~" for i in (1, 2, 3)),
                _cpl(["R1,0,0,Bottom,0", "R2,5,0,Bottom,abc", "R3,9,0,Bottom,0"]))
    assert next(f.message for f in r.findings if f.rule == "CPL012").startswith("3 bottom-side")


def test_bottom_rotation_convention_must_be_consistent(tmp_path):
    # board angles 30: 'direct' file says 30, 'mirrored' says 330
    parts = [(f"R{i + 1}", "1k", R0402, 5 * i, 0, 30, "B.Cu") for i in range(4)]
    bom = HDR + "\n".join(f"1k,R{i + 1},R_0402,C1,~" for i in range(4))
    r = bom_run(tmp_path, parts, bom, _cpl(["R1,0,0,Bottom,30", "R2,5,0,Bottom,30", "R3,10,0,Bottom,30", "R4,15,0,Bottom,330"]))
    assert [(f.ref, f.severity) for f in r.findings if f.rule == "CPL017"] == [("R4", "error")]
    # a tie: one group is certainly wrong, so it is an error too (triage C, L1C-gpt-313)
    r = bom_run(tmp_path, parts, bom, _cpl(["R1,0,0,Bottom,30", "R2,5,0,Bottom,30", "R3,10,0,Bottom,330", "R4,15,0,Bottom,330"]))
    assert [f.severity for f in r.findings if f.rule == "CPL017"] == ["error"]


# ---- robustness
def test_invalid_utf8_is_an_error_finding(tmp_path):
    p = tmp_path / "bom.csv"
    p.write_bytes(b"Comment,Designator\n10k\xb5,R1\n")
    r = B.run(pcb(tmp_path, [("R1", "1k", R0402, 0, 0, 0, "F.Cu")]), str(p), None)
    assert [f.rule for f in r.findings if f.severity == "error"] == ["BOM013"] and r.could_not_run and r.exit_code == 2


def test_csv_error_is_could_not_run(tmp_path):
    p = tmp_path / "bom.csv"
    p.write_text("Comment,Designator\n" + "x" * 200000 + ",R1\n")  # field larger than the csv module's limit
    r = B.run(pcb(tmp_path, [("R1", "1k", R0402, 0, 0, 0, "F.Cu")]), str(p), None)
    assert r.could_not_run and r.exit_code == 2 and "BOM013" in ids(r, ("error",))


@pytest.mark.parametrize("tol", [float("nan"), float("inf"), -1.0])
def test_non_finite_tolerance_could_not_run(tmp_path, tol):
    r = B.run(pcb(tmp_path, [("R1", "1k", R0402, 0, 0, 0, "F.Cu")]), None, None, tol)
    assert r.could_not_run and "BOM016" in ids(r, ("error",))


def test_non_finite_cpl_numbers_are_unreadable():
    assert B._cpl_number("9" * 400, "len") is None and B._cpl_number("9" * 400, "rot") is None


# ---- round 2
@pytest.mark.parametrize("header,kind", [("Mid_X", "x"), ("Pos_X", "x"), ("Mid X (mm)", "x"), ("X (mm)", "x"), ("Center-X(mm)", "x"),
                                         ("Mid_Y", "y"), ("Rotation (deg)", "rot"), ("Rot.", "rot"), ("LCSC_Part", "lcsc"),
                                         ("Qty.", "qty"), ("Rotation (°)", "rot"), ("﻿Designator", "ref")])
def test_header_normalizer(header, kind):  # item 6
    assert B._find_col(["Foo", header], kind) == 1


def test_cpl_with_unit_headers_is_read(tmp_path):  # item 6
    p = csv(tmp_path, "c.csv", "Designator,Mid_X (mm),Mid_Y (mm),Layer,Rotation (deg)\nR1,1,2,Top,90")
    rep = B.Report("bom")
    c = B.load_cpl(p, rep)
    assert c["R1"]["x"] == 1 and c["R1"]["y"] == 2 and c["R1"]["rot"] == 90 and not rep.findings


@pytest.mark.parametrize("text,kind,expected", [("1,250.00mil", "len", 31.75), ("1,250,000mil", "len", 31750), ("25,40mm", "len", 25.4),
                                                ("1,250.5", "len", 1250.5), ("1,5", "len", 1.5)])
def test_cpl_number_thousands(text, kind, expected):  # item 7
    assert B._cpl_number(text, kind) == pytest.approx(expected)


def test_cp_designators_compare_numerically(tmp_path):  # item 5
    parts = [("CP1", "100uF", "Capacitor_SMD:CP_Elec_6.3x5.4", 0, 0, 0, "F.Cu"), ("CP2", "47u", "Capacitor_SMD:CP_Elec_6.3x5.4", 9, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC\n100µF,CP1,CP_Elec,C1\n100uF,CP2,CP_Elec,C2")
    assert [(f.ref, f.severity) for f in r.findings if f.rule == "BOM005"] == [("CP2", "error")]
    assert B.is_polarized("CP1", "C_0603", "")
