"""BOM / CPL fixes from the loop-1 triage (area C). Each test failed before its fix."""
from pcbkit.checks import bom as B
from tests.test_bom import HDR, R0402, _cpl, _grid, bom_run, csv, ids, pcb  # noqa: F401

CAP = "Capacitor_SMD:C_0402_1005Metric"
SOT = "Package_TO_SOT_SMD:SOT-23-5"


def refs(report, rule, sev=("error", "warning")):
    return sorted(f.ref for f in report.findings if f.rule == rule and f.severity in sev)


def _bom_for(parts):
    return HDR + "\n".join(f"{p[1]},{p[0]},R_0402,C1,~" for p in parts)


# ---- input integrity: units, separators, headers, malformed CSV (L1B-gpt-150, -151, L1C-gpt-314, -327, L1C-gemini-101)
def test_unitless_cells_take_the_header_unit(tmp_path):
    parts = _grid("F.Cu")
    mil = "Designator,Mid X (mil),Mid Y (mil),Layer,Rotation\n" + "\n".join(
        f"{p[0]},{p[3] / 0.0254:.1f},{p[4] / 0.0254:.1f},Top,0" for p in parts)
    r = bom_run(tmp_path, parts, _bom_for(parts), mil)
    assert "CPL004" not in ids(r) and "CPL011" not in ids(r), r.to_text()


def test_thousands_comma_follows_the_file(tmp_path):
    p = csv(tmp_path, "c.csv", 'Designator,Mid X,Mid Y,Layer,Rotation\nR1,"1,250",0.5,Top,0\nR2,"1,250.5",3.0,Top,0')
    cpl = B.load_cpl(p, B.Report("bom"))
    assert cpl["R1"]["x"] == 1250 and cpl["R2"]["x"] == 1250.5
    p = csv(tmp_path, "d.csv", 'Designator,Mid X,Mid Y,Layer,Rotation\nR1,"1,250","2,500",Top,0')
    rep = B.Report("bom")
    cpl = B.load_cpl(p, rep)  # nothing in the file says which separator it is: not read, warned
    assert cpl["R1"]["x"] is None and any(f.rule == "CPL009" and "thousands" in f.message for f in rep.findings)
    p = csv(tmp_path, "e.csv", 'Designator,Mid X,Mid Y,Layer,Rotation\nR1,"1,250","2,5",Top,0')
    assert B.load_cpl(p, B.Report("bom"))["R1"]["x"] == 1.25  # '2,5' shows a decimal comma


def test_duplicate_header_and_wide_row_cannot_run(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Designator,LCSC\n1k,R1,R2,C1")
    assert r.could_not_run and "BOM013" in ids(r, ("error",))
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC\n1k,1%,R1,R_0402,C1")  # unquoted comma
    assert r.could_not_run and "BOM013" in ids(r, ("error",))


def test_apostrophes_are_not_quotes(tmp_path):
    p = csv(tmp_path, "b.csv", "Comment,Designator,Footprint,LCSC\n'5 ohm',R1,R_0402,C1\n'x,R2,R_0402,C2\n10k,R3,R_0402,C3")
    assert sorted(B.load_bom(p, B.Report("bom"))) == ["R1", "R2", "R3"]


# ---- unreadable inputs fail closed (L1B-gpt-158, L1C-gpt-328, -329)
def test_unreadable_inputs_are_could_not_run(tmp_path):
    board = pcb(tmp_path, [("R1", "1k", R0402, 0, 0, 0, "F.Cu")])
    r = B.run(board, str(tmp_path / "missing.csv"), None)
    assert r.could_not_run and "BOM013" in ids(r, ("error",))
    r = B.run(board, csv(tmp_path, "b.csv", "Comment,Value\n1k,1k"), None)  # no designator column
    assert r.could_not_run and "BOM013" in ids(r, ("error",))
    bad = tmp_path / "bad.kicad_pcb"
    bad.write_text("(kicad_pcb (footprint")
    r = B.run(str(bad), csv(tmp_path, "c.csv", "Comment,Designator\n1k,R1"), None)
    assert r.could_not_run and "BOM013" in ids(r, ("error",))
    r = B.run(board, None, None)
    assert r.could_not_run and "BOM016" in ids(r, ("error",))


def test_huge_numbers_do_not_raise(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,LCSC,Quantity\n1k,R1,R_0402,C1," + "9" * 5000)
    assert "BOM010" in ids(r, ("warning",))
    r = bom_run(tmp_path, parts, HDR + "1k,R1,R_0402,C1,~", _cpl(["R1,0,0,Top,0", "R" + "7" * 5000 + ",1,0,Top,0"]))
    assert "CPL003" in ids(r, ("error",))


def test_malformed_ranges_are_unannotated():
    assert B.expand_refs("R1–R3") == ["R1", "R2", "R3"]
    assert all(B._unannotated(t) for t in B.expand_refs("R10-R2, R1-C5"))


# ---- BOM comparisons (L1B-gpt-145, -146, -147, -148, L1B-gemini-58, L1C-gemini-96)
def test_blank_value_or_package_cell_warns(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "1k", R0402, 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, HDR + ",R1,R_0402,C1,~\n1k,R2,,C1,~")
    assert refs(r, "BOM005", ("warning",)) == ["R1"] and refs(r, "BOM006", ("warning",)) == ["R2"]


def test_non_chip_package_text_is_compared(tmp_path):
    parts = [("U1", "AP2112K", SOT, 0, 0, 0, "F.Cu"), ("U2", "AP2112K", SOT, 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, HDR + "AP2112K,U1,SOT-23,C1,~\nAP2112K,U2,SOT-23-5,C1,~")
    assert refs(r, "BOM006", ("warning",)) == ["U1"]


def test_mpn_compared_with_the_board_field(tmp_path):
    parts = [("U1", "LDO", SOT, 0, 0, 0, "F.Cu", {"MPN": "AP2112K-3.3TRG1"})]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,MPN\nLDO,U1,SOT-23-5,AP2112K-1.8TRG1")
    assert refs(r, "BOM009", ("error",)) == ["U1"]
    r = bom_run(tmp_path, parts, "Comment,Designator,Footprint,MPN\nLDO,U1,SOT-23-5,ap2112k-3.3trg1")
    assert "BOM009" not in ids(r)


def test_one_code_on_two_part_classes(tmp_path):
    parts = [("C1", "10u", CAP, 0, 0, 0, "F.Cu"), ("L1", "10u", "Inductor_SMD:L_0402_1005Metric", 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, HDR + "10u,C1,C_0402,C77,~\n10u,L1,L_0402,C77,~")
    assert "BOM007" in ids(r, ("error",))


def test_resistor_pack_values_are_numeric(tmp_path):
    parts = [("RP1", "10M", "Resistor_SMD:R_Array_Convex_4x0603", 0, 0, 0, "F.Cu", {"_pads": 8})]
    r = bom_run(tmp_path, parts, HDR + "10m,RP1,R_Array_Convex_4x0603,C1,~")
    assert refs(r, "BOM005", ("error",)) == ["RP1"]


# ---- board completeness (L1B-gpt-152, L1C-gpt-311)
def test_fitted_footprint_with_empty_reference(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("", "1k", R0402, 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, HDR + "1k,R1,R_0402,C1,~")
    assert "BOM011" in ids(r, ("error",))


def test_bom_excluded_part_in_position_files_is_not_cpl002(tmp_path):
    parts = _grid("F.Cu") + [("FID1", "x", "Fiducial:Fiducial_1mm", 30, 30, 0, "F.Cu", {"_attr": "smd exclude_from_bom", "_pads": 1})]
    rows = [f"{p[0]},{p[3]},{p[4]},Top,0" for p in parts]
    r = bom_run(tmp_path, parts, _bom_for(parts[:-1]), _cpl(rows))
    assert "CPL002" not in ids(r), r.to_text()


# ---- placement position (L1B-gpt-153, -154, L1C-gpt-304, -312, L1B-fable-71, L1C-gemini-94)
def test_small_global_shift_warns(tmp_path):
    parts = _grid("F.Cu")
    shifted = _cpl(f"{p[0]},{p[3] + 0.9},{p[4]},Top,0" for p in parts)
    assert "CPL011" in ids(bom_run(tmp_path, parts, _bom_for(parts), shifted), ("warning",))


def test_symmetric_layout_still_catches_a_gross_outlier(tmp_path):
    parts = [(f"R{i + 1}", "1k", R0402, 20, 10 + 5 * i, 0, "F.Cu") for i in range(4)]
    rows = ["R1,20,10,Top,0", "R2,20,15,Top,0", "R3,20,20,Top,0", "R4,27,45,Top,0"]
    r = bom_run(tmp_path, parts, _bom_for(parts), _cpl(rows))
    assert "CPL016" in ids(r, ("warning",)) and refs(r, "CPL004", ("error",)) == ["R4"], r.to_text()
    swapped = _cpl(["R1,20,25,Top,0", "R2,20,20,Top,0", "R3,20,15,Top,0", "R4,20,10,Top,0"])
    r = bom_run(tmp_path, parts, _bom_for(parts), swapped)  # the Y mirror explains it: CPL016 only
    assert "CPL004" not in ids(r) and "CPL016" in ids(r, ("warning",))


def test_two_placements_with_wrong_spacing(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "1k", R0402, 5, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, _bom_for(parts), _cpl(["R1,0,0,Top,0", "R2,9,0,Top,0"]))
    assert "CPL004" in ids(r, ("error",))
    r = bom_run(tmp_path, parts, _bom_for(parts), _cpl(["R1,100,0,Top,0", "R2,100,-5,Top,0"]))  # rigid motion: fine
    assert "CPL004" not in ids(r)


def test_one_outlier_does_not_flip_the_mirror_sign(tmp_path):
    pts = [(1, 9), (22, 27), (19, 18), (18, 12)]
    parts = [(f"R{i + 1}", "1k", R0402, x, y, 0, "F.Cu") for i, (x, y) in enumerate(pts)]
    rows = [f"R{i + 1},{x},{-y + (100 if i == 1 else 0)},Top,0" for i, (x, y) in enumerate(pts)]
    r = bom_run(tmp_path, parts, _bom_for(parts), _cpl(rows))
    assert refs(r, "CPL004") == ["R2"], r.to_text()


def test_wrong_side_and_dnp_rows_stay_out_of_the_fit(tmp_path):
    parts = _grid("F.Cu") + [("R9", "1k", R0402, 33, 44, 0, "F.Cu", {"_attr": "smd dnp"})]
    rows = [f"{p[0]},{p[3]},{p[4]},Top,0" for p in parts[:-1]] + ["R9,500,500,Top,0"]
    r = bom_run(tmp_path, parts, _bom_for(parts[:-1]), _cpl(rows))
    assert refs(r, "CPL004") == ["R9"] and "CPL003" in ids(r, ("error",)) and "CPL011" not in ids(r)


def test_diode_off_both_references_by_2mm_is_an_error(tmp_path):
    parts = _grid("F.Cu") + [("D1", "x", "Diode_SMD:D_SOD-123", 50, 50, 0, "F.Cu")]
    rows = [f"{p[0]},{p[3]},{p[4]},Top,0" for p in parts[:-1]] + ["D1,52,50,Top,0"]
    r = bom_run(tmp_path, parts, _bom_for(parts), _cpl(rows))
    assert refs(r, "CPL004", ("error",)) == ["D1"]


# ---- rotation (L1B-gpt-156, -157, L1B-gemini-39, L1C-gemini-97)
def test_quarter_turn_on_a_two_pad_passive(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "1k", R0402, 5, 0, 0, "F.Cu"), ("R3", "1k", R0402, 9, 0, 90, "B.Cu")]
    r = bom_run(tmp_path, parts, _bom_for(parts), _cpl(["R1,0,0,Top,90", "R2,5,0,Top,180", "R3,9,0,Bottom,270"]))
    assert refs(r, "CPL006", ("error",)) == ["R1"]


def test_checklist_fails_closed():
    assert B.is_polarized("SW1", "SW_SPST_TL3342", "", npads=4)
    assert B.is_polarized("JP1", "SolderJumper_3_Open", "", npads=3)
    assert B.is_polarized("BAT1", "BatteryHolder_CR2032", "", npads=2)
    assert B.is_polarized("ANT1", "Antenna_Chip", "", npads=2)
    assert B.is_polarized("C1", "C_1206", "100uF Polymer", npads=2)
    assert not B.is_polarized("R1", "R_0402", "1k", npads=2) and not B.is_polarized("SW1", "SW_Push_1P1T_NO", "", npads=2)


def test_cpl_without_board_still_lists_parts(tmp_path):
    cpl = csv(tmp_path, "c.csv", "Designator,Val,Package,Mid X,Mid Y,Rotation,Layer\nD1,x,D_SOD-123,0,0,0,Bottom\nR1,1k,R_0402,5,0,0,Top")
    r = B.run(None, csv(tmp_path, "b.csv", HDR + "x,D1,D_SOD-123,C1,~\n1k,R1,R_0402,C2,~"), cpl)
    assert {"CPL007", "CPL012", "CPL016"} <= set(ids(r, ("warning",)))


# ---- stale CPL metadata (L1B-gpt-149)
def test_cpl_value_differs_from_board(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu"), ("R2", "1k", R0402, 5, 0, 0, "F.Cu")]
    cpl = "Designator,Val,Package,Mid X,Mid Y,Rotation,Layer\nR1,2k2,R_0402_1005Metric,0,0,0,top\nR2,1k,R_0402_1005Metric,5,0,0,top"
    r = bom_run(tmp_path, parts, _bom_for(parts), cpl)
    assert refs(r, "CPL018", ("warning",)) == ["R1"]


# ---- Loop-2 triage regressions ------------------------------------------------------------------

def test_l2_conflicting_alias_headers_and_incompatible_units(tmp_path):
    parts = [("R1", "1k", R0402, 0, 0, 0, "F.Cu")]
    r = bom_run(tmp_path, parts, "Designator,Reference,Comment,LCSC\nR1,R2,1k,C1")
    assert r.could_not_run and "BOM013" in ids(r, ("error",))
    r2 = bom_run(tmp_path, parts, _bom_for(parts), "Designator,Mid X (deg),Mid Y,Layer,Rotation\nR1,0,0,Top,0")
    assert r2.could_not_run and "CPL013" in ids(r2, ("error",))
    r3 = bom_run(tmp_path, parts, _bom_for(parts), "Designator,Mid X,Mid Y,Layer,Rotation (mm)\nR1,0,0,Top,0")
    assert r3.could_not_run and "CPL013" in ids(r3, ("error",))


def test_l2_malformed_numbers_and_independent_rot_decimal(tmp_path):
    # '1,234,56' and '10,' must be rejected; '0,125' is unambiguous decimal comma; dot in Rotation must not poison Mid X.
    assert B._cpl_number("1,234,56", "len", decimal=".") is None
    assert B._cpl_number("10,", "len", decimal=",") is None
    p = csv(tmp_path, "c.csv", 'Designator,Mid X,Mid Y,Layer,Rotation\nR1,"0,125","1,250",Top,90.0')
    cpl = B.load_cpl(p, B.Report("bom"))
    assert abs(cpl["R1"]["x"] - 0.125) < 1e-9 and abs(cpl["R1"]["y"] - 1.25) < 1e-9


def test_l2_empty_bom_and_boardless_warnings(tmp_path):
    r = B.run(None, csv(tmp_path, "empty.csv", "Comment,Designator,Footprint,LCSC\n"), None)
    assert "BOM002" in ids(r, ("error",)) and "BOM014" in ids(r, ("warning",))
    # Boardless BOM + CPL compares CPL value/package against BOM.
    b = csv(tmp_path, "b.csv", HDR + "10k,R1,R_0402,C1,~")
    c = csv(tmp_path, "c.csv", "Designator,Val,Package,Mid X,Mid Y,Rotation,Layer\nR1,22k,R_0402,0,0,0,Top")
    r2 = B.run(None, b, c)
    assert "CPL018" in ids(r2, ("warning",)) and "BOM014" in ids(r2, ("warning",))


def test_l2_bom007_classes_mpn_mapping_and_bom009_omitted(tmp_path):
    parts = [
        ("L1", "10u", "Inductor_SMD:L_0402_1005Metric", 0, 0, 0, "F.Cu"),
        ("FB1", "10u", "Inductor_SMD:L_0402_1005Metric", 5, 0, 0, "F.Cu"),
        ("U1", "REG", SOT, 10, 0, 0, "F.Cu", {"MPN": "AP2112K-3.3TRG1"}),
        ("U2", "REG", SOT, 15, 0, 0, "F.Cu"),
    ]
    # L vs FB sharing supplier code triggers BOM007; U1 omitting board MPN triggers BOM009; same LCSC with conflicting MPNs triggers BOM007.
    bom_txt = (HDR
               + "10u,L1,0402,C77,MPN1\n"
               + "10u,FB1,0402,C77,MPN1\n"
               + "REG,U1,SOT-23-5,C88,~\n"
               + "REG,U2,SOT-23-5,C88,MPN2\n")
    r = bom_run(tmp_path, parts, bom_txt)
    assert "BOM007" in ids(r, ("error",)) and refs(r, "BOM009", ("error",)) == ["U1"]


def test_l2_symmetric_partial_swap_and_45deg_bottom_and_4pad_switch(tmp_path):
    # Partial swap on symmetric layout (-3,-1,1,3 vs -3,1,-1,3) must fail CPL004.
    pts = [("R1", "1k", R0402, 10, -3, 0, "F.Cu"), ("R2", "1k", R0402, 10, -1, 0, "F.Cu"),
           ("R3", "1k", R0402, 10, 1, 0, "F.Cu"), ("R4", "1k", R0402, 10, 3, 0, "F.Cu")]
    r = bom_run(tmp_path, pts, _bom_for(pts), _cpl(["R1,10,-3,Top,0", "R2,10,1,Top,0", "R3,10,-1,Top,0", "R4,10,3,Top,0"]))
    assert "CPL004" in ids(r, ("error",))
    # 45-degree bottom resistor exported at -45 when other bottom parts establish direct convention fails CPL006.
    bparts = [("R1", "1k", R0402, 0, 0, 30, "B.Cu"), ("R2", "1k", R0402, 5, 0, 30, "B.Cu"),
              ("R3", "1k", R0402, 10, 0, 45, "B.Cu")]
    r2 = bom_run(tmp_path, bparts, _bom_for(bparts), _cpl(["R1,0,0,Bottom,30", "R2,5,0,Bottom,30", "R3,10,0,Bottom,315"]))
    assert refs(r2, "CPL006", ("error",)) == ["R3"]
    # 4-pad tactile switch with paired pad numbers 1,1,2,2 counts as 4 physical pads -> CPL007!
    sw_pcb = tmp_path / "sw.kicad_pcb"
    sw_pcb.write_text(
        '(kicad_pcb (footprint "Button_Switch_SMD:SW_SPST_TL3342" (layer "F.Cu") (at 0 0 0)'
        ' (property "Reference" "SW1") (property "Value" "SW")'
        ' (pad "1" smd rect (at -2 -1) (size 1 1) (layers "F.Cu" "F.Mask" "F.Paste"))'
        ' (pad "1" smd rect (at 2 -1) (size 1 1) (layers "F.Cu" "F.Mask" "F.Paste"))'
        ' (pad "2" smd rect (at -2 1) (size 1 1) (layers "F.Cu" "F.Mask" "F.Paste"))'
        ' (pad "2" smd rect (at 2 1) (size 1 1) (layers "F.Cu" "F.Mask" "F.Paste"))))'
    )
    r3 = B.run(str(sw_pcb), csv(tmp_path, "b.csv", HDR + "SW,SW1,SW_SPST_TL3342,C1,~"),
               csv(tmp_path, "c.csv", _cpl(["SW1,0,0,Top,0"])))
    assert "CPL007" in ids(r3, ("warning",))
    # Huge integer pos_tol fails closed with BOM016 instead of OverflowError.
    r4 = B.run(None, csv(tmp_path, "b2.csv", HDR + "1k,R1,R_0402,C1,~"), None, pos_tol=10**400)
    assert r4.could_not_run and "BOM016" in ids(r4, ("error",))

