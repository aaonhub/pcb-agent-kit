"""Footprint checks: pin-spec matching, view folding, function check, transforms, paste and layer lint."""
import pytest

from pcbkit import board as boardmod
from pcbkit.checks import footprint

STD = '"F.Cu" "F.Mask" "F.Paste"'


def pad(num, x, y, w=1.0, h=0.8, layers=STD, net="", fn="", extra="", kind="smd", angle=None):
    at = f"{x} {y}" + (f" {angle}" if angle is not None else "")
    n = f'(net 1 "{net}")' if net else ""
    f = f'(pinfunction "{fn}")' if fn else ""
    return f'(pad "{num}" {kind} rect (at {at}) (size {w} {h}) (layers {layers}) {n} {f} {extra})'


def fp(ref, name, pads, layer="F.Cu", extra="", angle=0):
    return (f'(footprint "lib:{name}" (layer "{layer}") (at 10 10 {angle}) {extra}\n'
            f'  (property "Reference" "{ref}") (property "Value" "v")\n  ' + "\n  ".join(pads) + ")")


def make_board(tmp_path, *fps):
    p = tmp_path / "t.kicad_pcb"
    p.write_text("(kicad_pcb (version 20240108)\n" + "\n".join(fps) + ")\n")
    return boardmod.load_board(p)


def spec_file(tmp_path, body):
    p = tmp_path / "pinspec.toml"
    p.write_text(body)
    return p


def run(tmp_path, board, spec_body):
    return footprint.check_specs(spec_file(tmp_path, spec_body), board)


def spec(pads, head='refs = ["U1"]', view="top", extra=""):
    rows = ",\n".join("  { " + ", ".join(f'{k} = {v!r}'.replace("'", '"') if isinstance(v, str) else f"{k} = {v}"
                                         for k, v in p.items()) + " }" for p in pads)
    return f'[[part]]\nname = "T"\n{head}\nsource = "ds p1"\nview = "{view}"\n{extra}\npads = [\n{rows}\n]\n'


# Four-pad part, pin 1 lower-left, counter-clockwise (top view).
P4 = [("1", -0.85, 0.65), ("2", 0.85, 0.65), ("3", 0.85, -0.65), ("4", -0.85, -0.65)]


def pads4(mapping=None, **kw):
    return [pad(n, x, y, **kw) for n, x, y in P4]


def spec4(**kw):
    return spec([{"number": n, "x": x, "y": y} for n, x, y in P4], **kw)


def ids(report, sev=None):
    return [f.rule for f in report.findings if sev is None or f.severity == sev]


# ---- 1. bottom view folding -------------------------------------------------------------

def mirrored(axis):
    return [pad(n, -x if axis == "x" else x, -y if axis == "y" else y) for n, x, y in P4]


def test_bottom_flip_x_matches_left_right_mirror(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", mirrored("x")))
    r = run(tmp_path, b, spec4(view="bottom_flip_x"))
    assert ids(r) == ["FP001"]


def test_bottom_flip_y_matches_top_bottom_mirror(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", mirrored("y")))
    r = run(tmp_path, b, spec4(view="bottom_flip_y"))
    assert ids(r) == ["FP001"]


def test_flip_x_does_not_match_a_y_mirrored_board(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", mirrored("y")))
    r = run(tmp_path, b, spec4(view="bottom_flip_x"))
    # A y-mirror is a 180 degree rotation of the x-mirror, so the diagnosis is the rotation warning.
    assert "FP001" not in ids(r) and ids(r, "warning") == ["FP002"]


def test_bare_bottom_errors_and_names_both_folds(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", mirrored("x")))
    r = run(tmp_path, b, spec4(view="bottom"))
    assert "FP001" in ids(r)
    e = [f for f in r.findings if f.rule == "FP005"]
    assert len(e) == 1 and e[0].severity == "error"
    assert "bottom_flip_x" in e[0].hint and "bottom_flip_y" in e[0].hint


def test_bad_lib_error_names_library_not_spec(tmp_path):
    bad = tmp_path / "broken.kicad_mod"
    bad.write_text("(not_a_footprint)")
    r = footprint.run(None, str(spec_file(tmp_path, spec4(view="top"))), [str(bad)])
    assert r.could_not_run
    assert any("broken.kicad_mod" in f.message and "cannot use pin spec" not in f.message for f in r.findings)


def test_invalid_stencil_mm_exits_2(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", mirrored("x")))
    r = footprint.run(str(b), None, [], stencil_mm=0.0)
    assert r.could_not_run and any(f.rule == "FP000" for f in r.findings)


def test_explicit_views_do_not_warn(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", mirrored("x")))
    assert "FP005" not in ids(run(tmp_path, b, spec4(view="bottom_flip_x")))


def test_unknown_view_rejected(tmp_path):
    with pytest.raises(ValueError):
        footprint.load_spec(spec_file(tmp_path, spec4(view="sideways")))


# ---- 2. pin function --------------------------------------------------------------------

def fn_spec(fn):
    return spec([{"number": "1", "x": 0, "y": 0, "function": fn}])


def test_function_mismatch_is_an_error(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", [pad("1", 0, 0, fn="GND")]))
    r = run(tmp_path, b, fn_spec("VDD"))
    assert ids(r, "error") == ["FP004"]
    assert "FP001" not in ids(r)


def test_function_match_is_case_insensitive_and_accepts_alternatives(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", [pad("1", 0, 0, fn="PA0/Vdd")]))
    assert ids(run(tmp_path, b, fn_spec("vdd"))) == ["FP001"]


def test_function_not_verified_when_board_pad_has_none(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", [pad("1", 0, 0)]))
    r = run(tmp_path, b, fn_spec("VDD"))
    assert ids(r) == ["FP006"] and r.findings[0].severity == "warning"
    assert "not verified" in r.findings[0].message


def test_active_low_notation_is_kept(tmp_path):
    for board_fn, spec_fn, ok in [("EN", "/EN", False), ("/EN", "EN", False), ("~{EN}", "/EN", True),
                                  ("nEN", "EN#", True), ("EN_N", "~EN", True), ("EN", "en", True),
                                  ("PA0/EN", "EN", True), ("PA0//EN", "EN", False)]:
        assert footprint._function_ok(spec_fn, board_fn) is ok, (board_fn, spec_fn)
    b = make_board(tmp_path, fp("U1", "X", [pad("1", 0, 0, fn="EN")]))
    assert ids(run(tmp_path, b, fn_spec("/EN")), "error") == ["FP004"]


# ---- 3. tolerance -----------------------------------------------------------------------

def test_default_tolerance_accepts_library_rounding(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", [pad("1", 0.025, -0.0249, w=1.025)]))
    r = run(tmp_path, b, spec([{"number": "1", "x": 0, "y": 0, "w": 1.0, "h": 0.8}]))
    assert ids(r) == ["FP001"]


def test_tolerance_is_a_spec_option(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", [pad("1", 0.025, 0)]))
    body = spec([{"number": "1", "x": 0, "y": 0}], extra="tolerance_mm = 0.01")
    assert ids(run(tmp_path, b, body), "error") == ["FP002"]


def test_bad_tolerance_rejected(tmp_path):
    with pytest.raises(ValueError):
        footprint.load_spec(spec_file(tmp_path, spec4(extra="tolerance_mm = 0")))


# ---- 4. rotation vs mirror --------------------------------------------------------------

def test_rotation_180_is_a_warning(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", [pad(n, -x, -y) for n, x, y in P4]))
    r = run(tmp_path, b, spec4())
    f = [f for f in r.findings if f.rule == "FP002"]
    assert len(f) == 1 and f[0].severity == "warning"
    assert "rotated 180" in f[0].hint and "rotation, not a mirror" in f[0].hint
    assert r.exit_code == 0


def test_mirror_stays_an_error(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", mirrored("x")))
    f = [f for f in run(tmp_path, b, spec4()).findings if f.rule == "FP002"]
    assert f[0].severity == "error" and "mirrored left-right" in f[0].hint


def test_transform_found_when_origin_is_at_pin_1(tmp_path):
    # Spec is centred; the board footprint has its origin at pin 1, and is mirrored top-bottom.
    pads = [pad(n, x + 0.85, -y + 0.65) for n, x, y in P4]
    b = make_board(tmp_path, fp("U1", "X", pads))
    f = [f for f in run(tmp_path, b, spec4()).findings if f.rule == "FP002"]
    assert f and f[0].severity == "error"
    assert "mirrored top-bottom" in f[0].hint and "centroid" in f[0].hint


def test_origin_offset_rotation_stays_an_error(tmp_path):
    # Pad centroid is offset from footprint origin (0, 0), so a 180° CPL rotation shifts pins off the lands.
    pads = [pad(n, -x + 0.85, -y + 0.65) for n, x, y in P4]
    b = make_board(tmp_path, fp("U1", "X", pads))
    f = [f for f in run(tmp_path, b, spec4()).findings if f.rule == "FP002"]
    assert f and f[0].severity == "error" and "centroid" in f[0].hint and "origin" in f[0].hint


# ---- 5. paste ---------------------------------------------------------------------------

def paste_report(tmp_path, ep_extra="", fp_extra="", panes=(), ep_layers=STD):
    sig = [pad(str(i), -2.0 + 0.5 * i, 2.0, w=0.3, h=0.8) for i in range(1, 4)]
    ep = pad("4", 0, 0, w=3.0, h=3.0, layers=ep_layers, extra=ep_extra)
    b = make_board(tmp_path, fp("U1", "QFN", sig + [ep] + list(panes), extra=fp_extra))
    return footprint.lint_board(b)


def coverage(r):
    f = [f for f in r.findings if f.rule == "FP014"]
    return f[0].data["coverage_pct"] if f else None


def test_paste_ratio_scales_each_edge(tmp_path):
    # ratio -0.1 -> each side x0.8 -> area 64%, no warning. The old formula gave 81%.
    assert coverage(paste_report(tmp_path, ep_extra="(solder_paste_margin_ratio -0.1)")) is None


def test_full_paste_warns(tmp_path):
    assert coverage(paste_report(tmp_path)) == 100


def test_paste_margin_adds_per_edge(tmp_path):
    r = paste_report(tmp_path, ep_extra="(solder_paste_margin -0.1)")  # 2.8 x 2.8 = 87%
    assert coverage(r) == 87


def test_footprint_level_paste_ratio_is_inherited(tmp_path):
    assert coverage(paste_report(tmp_path, fp_extra="(solder_paste_margin_ratio -0.1)")) is None
    b = make_board(tmp_path, fp("U1", "Q", [pad("1", 0, 0, extra="(solder_paste_margin_ratio -0.2)")],
                                extra="(solder_paste_margin_ratio -0.1) (solder_paste_margin 0.05)"))
    p = b.footprints[0].pads[0]
    assert (p.paste_ratio, p.paste_margin) == (-0.2, 0.05)  # own ratio wins, margin inherited


def test_footprint_level_paste_margin_is_inherited(tmp_path):
    r = paste_report(tmp_path, fp_extra="(solder_paste_margin -0.3)")  # 2.4 x 2.4 = 64%
    assert coverage(r) is None


def test_window_panes_inside_ep_count(tmp_path):
    panes = [pad("", x, y, w=1.2, h=1.2, layers='"F.Paste"') for x in (-0.75, 0.75) for y in (-0.75, 0.75)]
    r = paste_report(tmp_path, panes=panes, ep_layers='"F.Cu" "F.Mask"')  # 4 * 1.44 / 9 = 64%
    assert coverage(r) is None
    panes = [pad("", x, y, w=1.4, h=1.4, layers='"F.Paste"') for x in (-0.75, 0.75) for y in (-0.75, 0.75)]
    assert coverage(paste_report(tmp_path, panes=panes, ep_layers='"F.Cu" "F.Mask"')) == 87


def test_paste_apertures_outside_ep_are_ignored(tmp_path):
    far = [pad("", x, 5.0, w=2.0, h=2.0, layers='"F.Paste"') for x in (-3, 0, 3)]
    r = paste_report(tmp_path, panes=far, ep_layers='"F.Cu" "F.Mask"')
    assert coverage(r) == 0   # none of the far apertures counts; 0% is itself an FP014 warning


def test_ep_found_with_three_signal_pads(tmp_path):
    # 3 signal pads + EP = 4 electrical pads: the old gate of 6 skipped this.
    assert coverage(paste_report(tmp_path)) == 100


# ---- 6. spec matching -------------------------------------------------------------------

def two_parts(tmp_path):
    return make_board(tmp_path, fp("U1", "SOT-23-5", [pad("1", 0, 0)]), fp("U2", "SOT-23-5", [pad("1", 0, 0)]))


BODY1 = spec([{"number": "1", "x": 0, "y": 0}], head='refs = ["U1"]\nfootprint = "SOT-23*"')


def test_refs_and_footprint_use_and(tmp_path):
    r = run(tmp_path, two_parts(tmp_path), BODY1)
    assert [f.ref for f in r.findings if f.rule == "FP001"] == ["U1 (SOT-23-5)"]


def test_footprint_only_still_matches_all(tmp_path):
    body = spec([{"number": "1", "x": 0, "y": 0}], head='footprint = "SOT-23*"')
    assert ids(run(tmp_path, two_parts(tmp_path), body)).count("FP001") == 2


def test_ref_with_wrong_footprint_glob_is_reported(tmp_path):
    body = spec([{"number": "1", "x": 0, "y": 0}], head='refs = ["U1"]\nfootprint = "QFN*"')
    r = run(tmp_path, two_parts(tmp_path), body)
    assert ids(r) == ["FP003"] and "QFN*" in r.findings[0].message


def test_each_listed_ref_is_checked_for_fp003(tmp_path):
    body = spec([{"number": "1", "x": 0, "y": 0}], head='refs = ["U1", "U99"]')
    r = run(tmp_path, two_parts(tmp_path), body)
    assert ids(r).count("FP001") == 1
    miss = [f for f in r.findings if f.rule == "FP003"]
    assert len(miss) == 1 and miss[0].ref == "U99" and "U99" in miss[0].message


def test_all_refs_found_no_fp003(tmp_path):
    body = spec([{"number": "1", "x": 0, "y": 0}], head='refs = ["U1", "U2"]')
    assert "FP003" not in ids(run(tmp_path, two_parts(tmp_path), body))


# ---- 7. wildcard layers -----------------------------------------------------------------

def lint_ids(tmp_path, layers):
    b = make_board(tmp_path, fp("R1", "R_0402", [pad("1", -0.5, 0, layers=layers), pad("2", 0.5, 0, layers=STD)]))
    return {f.rule for f in footprint.lint_board(b).findings}


def test_wildcard_mask_and_paste_are_accepted(tmp_path):
    assert not lint_ids(tmp_path, '"F.Cu" "*.Mask" "*.Paste"') & {"FP010", "FP011", "FP012"}


def test_missing_mask_still_warns(tmp_path):
    assert "FP011" in lint_ids(tmp_path, '"F.Cu" "F.Paste"')


def test_missing_paste_still_noted(tmp_path):
    assert "FP012" in lint_ids(tmp_path, '"F.Cu" "F.Mask"')


def test_wildcard_mask_on_bottom_footprint(tmp_path):
    b = make_board(tmp_path, fp("R1", "R_0402", [pad("1", 0, 0, layers='"B.Cu" "*.Mask" "*.Paste"')], layer="B.Cu"))
    assert not {f.rule for f in footprint.lint_board(b).findings} & {"FP010", "FP011", "FP012"}


# ---- 8. review fixes: severity, one-to-one matching, spec validation, paste, DNP ------------

def fp002(r):
    return [f for f in r.findings if f.rule == "FP002"]


def test_180_with_wrong_net_stays_an_error(tmp_path):
    body = spec([{"number": n, "x": x, "y": y, "net": "A"} for n, x, y in P4])
    b = make_board(tmp_path, fp("U1", "X", [pad(n, -x, -y, net="B") for n, x, y in P4]))
    f = fp002(run(tmp_path, b, body))
    assert f[0].severity == "error" and "rotated 180" in f[0].hint and "footprint-local" in f[0].hint


def test_180_with_wrong_size_or_extra_pad_stays_an_error(tmp_path):
    body = spec([{"number": n, "x": x, "y": y, "w": 1.0, "h": 0.8} for n, x, y in P4])
    b = make_board(tmp_path, fp("U1", "X", [pad(n, -x, -y, w=1.5) for n, x, y in P4]))
    assert fp002(run(tmp_path, b, body))[0].severity == "error"
    b = make_board(tmp_path, fp("U1", "X", [pad(n, -x, -y) for n, x, y in P4] + [pad("5", 3, 3)]))
    assert fp002(run(tmp_path, b, spec4()))[0].severity == "error"


def test_quadrant_only_180_never_downgrades(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", [pad(n, -x * 1.5, -y * 1.5) for n, x, y in P4]))
    f = fp002(run(tmp_path, b, spec4()))
    assert f[0].severity == "error" and "pin order" in f[0].hint


def test_one_pad_cannot_satisfy_two_expected_pads(tmp_path):
    body = spec([{"number": "1", "x": 0, "y": 0}, {"number": "1", "x": 0.02, "y": 0}])
    b = make_board(tmp_path, fp("U1", "X", [pad("1", 0, 0)]))
    r = run(tmp_path, b, body)
    assert ids(r, "error") == ["FP002"] and "appears 1 time" in r.findings[0].message


def test_split_pads_match_in_multiplicity(tmp_path):
    body = spec([{"number": "1", "x": -1, "y": 0}, {"number": "1", "x": 1, "y": 0}])
    good = make_board(tmp_path, fp("U1", "X", [pad("1", -1, 0), pad("1", 1, 0)]))
    assert ids(run(tmp_path, good, body)) == ["FP001"]
    bad = make_board(tmp_path, fp("U1", "X", [pad("1", -1, 0), pad("1", -1, 0)]))
    assert ids(run(tmp_path, bad, body), "error") == ["FP002"]


def test_attributes_must_hold_on_the_same_pad(tmp_path):
    # Pad A has the right place but wrong size; pad B has the right size but the wrong place.
    body = spec([{"number": "1", "x": 0, "y": 0, "w": 1.0, "h": 0.8}])
    b = make_board(tmp_path, fp("U1", "X", [pad("1", 0, 0, w=2.0), pad("1", 3, 0, w=1.0)]))
    r = run(tmp_path, b, body)
    assert ids(r, "error") == ["FP002"]


def bad_spec(tmp_path, body):
    p = tmp_path / "bad.toml"
    p.write_text(body)
    return footprint.run(None, str(p), [str(tmp_path)])


def good_pcb(tmp_path):
    p = tmp_path / "g.kicad_pcb"
    p.write_text("(kicad_pcb\n" + fp("U1", "X", [pad("1", 0, 0)]) + ")\n")
    return str(p)


def test_bad_specs_are_could_not_run(tmp_path):
    ok_pad = '{ number = "1", x = 0, y = 0 }'
    head = 'name = "T"\nsource = "ds"\n'
    bodies = [
        "",                                                              # empty
        "[[parts]]\n" + head + f'refs = ["U1"]\npads = [{ok_pad}]\n',    # misspelled collection
        "[[part]]\n" + head + f'refs = ["U1"]\ntolerance_mm = inf\npads = [{ok_pad}]\n',
        "[[part]]\n" + head + f'refs = ["U1"]\ntolerance_mm = nan\npads = [{ok_pad}]\n',
        "[[part]]\n" + head + f'refs = "U1"\npads = [{ok_pad}]\n',     # string, not a list
        "[[part]]\n" + head + 'refs = ["U1"]\npads = [{ x = 0, y = 0 }]\n',   # no number
        "[[part]]\n" + head + 'refs = ["U1"]\npads = [{ number = "1", x = 0 }]\n',  # no y
        "[[part]]\n" + head + 'refs = ["U1"]\npads = [{ number = "1", x = "0", y = 0 }]\n',  # string coordinate
    ]
    for body in bodies:
        spec_p = tmp_path / "s.toml"
        spec_p.write_text(body)
        r = footprint.run(good_pcb(tmp_path), str(spec_p), [])
        assert r.could_not_run and r.exit_code == 2, body


def test_nothing_to_compare_is_could_not_run(tmp_path):
    spec_p = spec_file(tmp_path, spec([{"number": "1", "x": 0, "y": 0}]))
    assert footprint.run(None, str(spec_p), []).exit_code == 2             # spec alone
    assert footprint.run(None, None, [str(tmp_path)]).exit_code == 2       # libs, no spec
    other = tmp_path / "other.toml"
    other.write_text(spec([{"number": "1", "x": 0, "y": 0}], head='refs = ["U77"]'))
    r = footprint.run(good_pcb(tmp_path), str(other), [])                  # nothing matched
    assert r.exit_code == 2 and "FP003" in ids(r)
    r = footprint.run(good_pcb(tmp_path), str(spec_p), [])
    assert r.exit_code == 0 and not r.could_not_run


def test_refs_are_exact_not_substring(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", [pad("1", 0, 0)]))
    body = spec([{"number": "1", "x": 0, "y": 0}], head='refs = ["U10"]')
    assert "FP001" not in ids(run(tmp_path, b, body))


def test_all_paste_missing_is_reported(tmp_path):
    b = make_board(tmp_path, fp("R1", "R", [pad("1", -0.5, 0, layers='"F.Cu" "F.Mask"'),
                                           pad("2", 0.5, 0, layers='"F.Cu" "F.Mask"')]))
    f = [f for f in footprint.lint_board(b).findings if f.rule == "FP012"]
    assert len(f) == 1 and f[0].severity == "warning"


def test_overlapping_apertures_count_once(tmp_path):
    # Two 2 x 2 apertures overlapping by half on a 3 x 3 pad: union is 6 mm2 = 67%, not 89%.
    panes = [pad("", x, 0, w=2.0, h=2.0, layers='"F.Paste"') for x in (-0.5, 0.5)]
    r = paste_report(tmp_path, panes=panes, ep_layers='"F.Cu" "F.Mask"')
    assert coverage(r) is None
    panes = [pad("", x, 0, w=3.0, h=3.0, layers='"F.Paste"') for x in (-0.5, 0.5)]  # union 4 x 3 clipped to 3 x 3
    assert coverage(paste_report(tmp_path, panes=panes, ep_layers='"F.Cu" "F.Mask"')) == 100


def test_aperture_centred_outside_but_overlapping_ep_counts(tmp_path):
    big = [pad("", 2.0, 0, w=3.0, h=3.0, layers='"F.Paste"')]  # centre x=2 (outside 3 mm EP), overlaps x 0.5..1.5
    assert coverage(paste_report(tmp_path, panes=big, ep_layers='"F.Cu" "F.Mask"')) is None  # 1.0 x 3 = 33%
    big = [pad("", 1.6, 0, w=6.0, h=3.0, layers='"F.Paste"')]  # covers x -1.4..4.6 -> 2.9 x 3 = 97%
    assert coverage(paste_report(tmp_path, panes=big, ep_layers='"F.Cu" "F.Mask"')) == 97


def test_round_apertures_use_pi_r_squared_and_custom_is_not_verified(tmp_path):
    def circ(x, y, d):
        return f'(pad "" smd circle (at {x} {y}) (size {d} {d}) (layers "F.Paste"))'
    r = paste_report(tmp_path, panes=[circ(0, 0, 2.9)], ep_layers='"F.Cu" "F.Mask"')  # pi*1.45^2/9 = 73%
    assert coverage(r) is None and not [f for f in r.findings if f.rule == "FP014"]
    r = paste_report(tmp_path, panes=[circ(0, 0, 3.0)], ep_layers='"F.Cu" "F.Mask"')  # pi*2.25/9 = 78.5%
    assert not [f for f in r.findings if f.rule == "FP014"]
    r = paste_report(tmp_path, panes=[circ(-0.5, 0, 2.0), circ(0.5, 0, 2.0)], ep_layers='"F.Cu" "F.Mask"')
    assert any("not verified" in f.message for f in r.findings if f.rule == "FP014")
    cust = '(pad "" smd custom (at 0 0) (size 1 1) (layers "F.Paste"))'
    r = paste_report(tmp_path, panes=[cust], ep_layers='"F.Cu" "F.Mask"')
    assert any("not verified" in f.message for f in r.findings if f.rule == "FP014")


def test_board_level_paste_clearance_is_read(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    ep = pad("4", 0, 0, w=3.0, h=3.0)
    sig = [pad(str(i), -2.0 + 0.5 * i, 2.0, w=0.3, h=0.8) for i in range(1, 4)]
    p.write_text("(kicad_pcb (setup (pad_to_paste_clearance_ratio -0.2))\n" + fp("U1", "Q", sig + [ep]) + ")\n")
    b = boardmod.load_board(p)
    assert b.paste_ratio == -0.2
    assert coverage(footprint.lint_board(b)) is None   # 0.6 x 0.6 = 36%


def test_dnp_follows_netlist_rules(tmp_path):
    def dnp_of(extra):
        b = make_board(tmp_path, fp("R1", "R", [pad("1", 0, 0)], extra=extra))
        return b.footprints[0].dnp
    assert dnp_of('(property "DNP" "x")') and dnp_of('(property "Dnp" "yes")')
    assert dnp_of("(dnp yes)") and dnp_of("(dnp)") and dnp_of("(attr smd dnp)")
    assert not dnp_of("(dnp no)") and not dnp_of('(property "DNP" "no")') and not dnp_of("")


# ---- 9. second audit -------------------------------------------------------------------

def test_180_stays_error_when_net_fails(tmp_path):
    test_180_with_wrong_net_stays_an_error(tmp_path)
    b = make_board(tmp_path, fp("U1", "X", [pad(n, -x, -y) for n, x, y in P4]))
    assert fp002(run(tmp_path, b, spec4()))[0].severity == "warning"   # geometry-only 180 stays a warning


def test_function_canonical_active_low_and_generic_tokens():
    ok = footprint._function_ok
    assert ok("/EN", "!EN") and ok("nRST", "RST_N") and ok("EN#", "~{EN}")
    assert not ok("Node", "NODE_X") and not ok("EN", "nEN")
    assert not ok("PA0/GPIO", "PA1/GPIO")
    assert ok("PA0/GPIO", "PA0/GPIO") and ok("vdd", "PA0/Vdd")


def test_np_and_unnumbered_pads_ignored_by_matching(tmp_path):
    # Extras must not move the centroid; offset-origin 180° stays an error, while origin-centred 180° with
    # symmetric holes is a warning.
    extra = [pad("", 5, 5), pad("", 0.85 - 5, 0.65, kind="np_thru_hole"), pad("", 0.85 + 5, 0.65, kind="np_thru_hole")]
    b = make_board(tmp_path, fp("U1", "X", [pad(n, -x + 0.85, -y + 0.65) for n, x, y in P4] + extra))
    f = fp002(run(tmp_path, b, spec4()))
    assert f and f[0].severity == "error" and "centroid" in f[0].hint   # centroid unmoved by the extras
    sym = [pad("", 5, 5), pad("", -5, 0, kind="np_thru_hole"), pad("", 5, 0, kind="np_thru_hole")]
    b2 = make_board(tmp_path, fp("U1", "X", [pad(n, -x, -y) for n, x, y in P4] + sym))
    f2 = fp002(run(tmp_path, b2, spec4()))
    assert f2 and f2[0].severity == "warning"


def test_oval_and_circle_area():
    import math
    c = boardmod.Pad("1", "smd", "circle", 0, 0, 0, 2.0, 2.0, [])
    o = boardmod.Pad("1", "smd", "oval", 0, 0, 0, 3.0, 1.0, [])
    assert abs(c.area - math.pi) < 1e-9
    assert abs(o.area - (3 - (4 - math.pi) / 4)) < 1e-9


def test_schema_errors_are_could_not_run_never_exceptions(tmp_path):
    bodies = ['[part]\nname = "x"\nsource = "s"\nrefs = ["U1"]\n',
              '[[part]]\nsource = "s"\nrefs = ["U1"]\npads = [{ number = "1", x = "1.0", y = 0 }]\n',
              '[[part]]\nsource = "s"\nrefs = ["U1"]\npads = ["1"]\n',
              '[[part]]\nsource = "s"\nrefs = ["U1"]\npads = [{ number = "1", y = 0 }]\n',
              'part = 3\n']
    for body in bodies:
        p = tmp_path / "s.toml"
        p.write_text(body)
        r = footprint.run(good_pcb(tmp_path), str(p), [])
        assert r.exit_code == 2 and r.findings[-1].rule == "FP000", body


def test_empty_or_wrong_root_is_value_error(tmp_path):
    for text in ("()", "(foo)"):
        for loader in (boardmod.load_board, boardmod.load_footprint_file):
            p = tmp_path / "x.kicad"
            p.write_text(text)
            with pytest.raises(ValueError):
                loader(p)


def test_dnp_case_insensitive_names_and_value_field(tmp_path):
    def d(extra, value="v"):
        b = make_board(tmp_path, fp("R1", "R", [pad("1", 0, 0)], extra=extra).replace('"Value" "v"', f'"Value" "{value}"'))
        return b.footprints[0].dnp
    assert d('(property "dnp" "yes")') and d('(property "dNp" "Y")') and d('(property "DNP" "1")')
    assert all(d("", v) for v in ("DNP", "dni", "Do Not Populate", "nc/dnp"))
    assert not d("", "10k") and not d('(property "DNP" "maybe")')


def test_duplicate_refs_are_reported(tmp_path):
    b = make_board(tmp_path, fp("R1", "R", [pad("1", 0, 0)]), fp("R1", "R", [pad("1", 0, 0)]), fp("R2", "R", [pad("1", 0, 0)]))
    assert b.duplicate_refs() == {"R1": 2}
    r = footprint.lint_board(b)
    f = [f for f in r.findings if f.rule == "FP007"]
    assert len(f) == 1 and f[0].severity == "error" and r.exit_code == 1


def test_docs_agree_on_bottom_view():
    import pathlib
    root = pathlib.Path(footprint.__file__).resolve().parents[2]
    for doc in ("docs/checks.md", "skills/pcb-design-review/SKILL.md"):
        t = (root / doc).read_text()
        assert "bottom_flip_x" in t and "bottom_flip_y" in t and "FP005" in t, doc
