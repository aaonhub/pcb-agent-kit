"""Footprint check regressions from the round-1 review triage (matching, nets, functions, transforms, lint)."""
import tomllib

from pcbkit.checks import footprint
from tests.test_footprint import (P4, STD, coverage, fp, fp002, ids, make_board, pad, paste_report, run, spec,
                                  spec4)


def rows(**extra):
    return [{"number": n, "x": x, "y": y, **extra} for n, x, y in P4]


# ---- pin-spec matching ------------------------------------------------------------------

def test_45_degree_pad_fails_the_size_check(tmp_path):
    board_pads = [pad(n, x, y, angle=45 if n == "1" else None) for n, x, y in P4]
    b = make_board(tmp_path, fp("U1", "X", board_pads))
    r = run(tmp_path, b, spec(rows(w=1.0, h=0.8)))
    assert "FP002" in ids(r, "error") and "FP001" not in ids(r)


def test_paste_only_numbered_pad_is_not_a_land(tmp_path):
    board_pads = [pad(n, x, y) for n, x, y in P4] + [pad("1", 5, 5, layers='"F.Paste"')]
    b = make_board(tmp_path, fp("U1", "X", board_pads))
    assert ids(run(tmp_path, b, spec4())) == ["FP001"]


def test_bare_net_name_matches_hierarchical_net(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", [pad(n, x, y, net="/power/EN" if n == "1" else "N" + n) for n, x, y in P4]))
    body = spec([{**e, "net": "EN" if e["number"] == "1" else "N" + e["number"]} for e in rows()])
    assert ids(run(tmp_path, b, body)) == ["FP001"]


def test_ambiguous_bare_net_name_is_an_error(tmp_path):
    u1 = fp("U1", "X", [pad(n, x, y, net="/a/EN" if n == "1" else "N" + n) for n, x, y in P4])
    r1 = fp("R1", "R", [pad("1", 0, 0, net="/b/EN")])
    b = make_board(tmp_path, u1, r1)
    body = spec([{**e, "net": "EN"} for e in rows() if e["number"] == "1"] + [e for e in rows() if e["number"] != "1"])
    f = fp002(run(tmp_path, b, body))
    assert f and f[0].severity == "error" and "full hierarchical name" in f[0].message


def test_empty_net_means_unconnected(tmp_path):
    body = spec([{**e, "net": ""} if e["number"] == "1" else e for e in rows()])
    wired = make_board(tmp_path, fp("U1", "X", [pad(n, x, y, net="GND" if n == "1" else "") for n, x, y in P4]))
    f = fp002(run(tmp_path, wired, body))
    assert f and f[0].severity == "error" and "unconnected" in f[0].message
    free = make_board(tmp_path, fp("U1", "X", [pad(n, x, y, net="unconnected-(U1-Pad1)" if n == "1" else "")
                                               for n, x, y in P4]))
    assert ids(run(tmp_path, free, body)) == ["FP001"]


def test_split_pad_with_net_on_second_entry_reports_not_raises(tmp_path):
    split = [{"number": "1", "x": -0.85, "y": 0.65}, {"number": "1", "x": -0.85, "y": 2.0, "net": "GND"}]
    body = spec(split + [e for e in rows() if e["number"] != "1"])
    board_pads = [pad("1", -0.85, 2.0, net="VCC")] + [pad(n, x, y, net="VCC" if n == "1" else "") for n, x, y in P4]
    f = fp002(run(tmp_path, make_board(tmp_path, fp("U1", "X", board_pads)), body))
    assert f and f[0].severity == "error" and "GND" in f[0].message


# ---- pin function ---------------------------------------------------------------------------

def test_io_is_one_token_and_spaced_slash_splits():
    ok = footprint._function_ok
    assert not ok("PA0/I/O", "PA1/I/O")
    assert ok("PA0 / ADC", "ADC") and ok("I/O", "IO")
    assert ok("PB0//RESET", "!RESET") and not ok("PB0//RESET", "RESET")   # "//" = alternative, active low
    assert ok("/EN_B", "~{EN_B}") and not ok("/EN_B", "!EN")             # active-low channel-B enable


def test_differential_suffix_and_generic_primary():
    ok = footprint._function_ok
    assert not ok("OUT_N", "OUT_B") and ok("OUT_N", "OUT_N") and ok("OUT_N", "/OUT") and not ok("OUT", "OUT_N")
    assert not ok("PA0/GPIO", "GPIO/PA1")
    assert ok("GPIO", "PA0/GPIO")


# ---- 180° downgrade -------------------------------------------------------------------------

def test_180_with_split_pad_sizes_on_the_wrong_copies_stays_an_error(tmp_path):
    split = [{"number": "1", "x": -0.85, "y": 0.65, "w": 1.0, "h": 0.8},
             {"number": "1", "x": -0.85, "y": 2.0, "w": 0.5, "h": 0.5}]
    body = spec(split + [e for e in rows(w=1.0, h=0.8) if e["number"] != "1"])
    # Rotated 180°, but each copy of pad 1 has the other copy's size.
    board_pads = ([pad("1", 0.85, -0.65, w=0.5, h=0.5), pad("1", 0.85, -2.0, w=1.0, h=0.8)]
                  + [pad(n, -x, -y) for n, x, y in P4 if n != "1"])
    f = fp002(run(tmp_path, make_board(tmp_path, fp("U1", "X", board_pads)), body))
    assert f and f[0].severity == "error"


def test_unverified_function_is_reported_beside_a_180_warning(tmp_path):
    body = spec(rows(function="X"))
    b = make_board(tmp_path, fp("U1", "X", [pad(n, -x, -y) for n, x, y in P4]))
    r = run(tmp_path, b, body)
    assert "FP002" in ids(r, "warning") and "FP006" in ids(r)


def test_asymmetric_peg_keeps_180_an_error(tmp_path):
    rotated = [pad(n, -x, -y) for n, x, y in P4]
    b = make_board(tmp_path, fp("U1", "X", rotated + [pad("", 3, 0, kind="np_thru_hole")]))
    f = fp002(run(tmp_path, b, spec4()))
    assert f and f[0].severity == "error" and "pegs" in f[0].hint
    sym = [pad("", 3, 0, kind="np_thru_hole"), pad("", -3, 0, kind="np_thru_hole")]
    f = fp002(run(tmp_path, make_board(tmp_path, fp("U1", "X", rotated + sym)), spec4()))
    assert f and f[0].severity == "warning"


# ---- FP003: a spec that checks nothing ------------------------------------------------------

def test_missing_ref_is_an_error(tmp_path):
    b = make_board(tmp_path, fp("U1", "X", [pad(n, x, y) for n, x, y in P4]))
    r = run(tmp_path, b, spec4(head='refs = ["U1", "U9"]'))
    assert "FP003" in ids(r, "error")


def test_library_match_does_not_hide_a_board_miss(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "X.kicad_mod").write_text('(footprint "X" (layer "F.Cu")\n  ' + "\n  ".join(pad(n, x, y) for n, x, y in P4) + ")")
    b = make_board(tmp_path, fp("R1", "R_0402", [pad("1", 0, 0)]))
    s = tmp_path / "s.toml"
    s.write_text(spec4(head='footprint = "X"'))
    r = footprint.check_specs(s, b, libs=[lib])
    f = [f for f in r.findings if f.rule == "FP003"]
    assert f and f[0].severity == "error" and "only library footprints" in f[0].message


# ---- spec validation ------------------------------------------------------------------------

def test_unknown_top_level_key_is_rejected():
    data = tomllib.loads('tolerance_mm = 0.1\n' + spec4())
    assert any("unknown top-level key" in e for e in footprint.validate_spec(data))


def test_tolerance_must_be_below_half_the_pad_spacing():
    data = tomllib.loads(spec4(extra="tolerance_mm = 0.7"))
    assert any("closest pad spacing" in e for e in footprint.validate_spec(data))
    assert not footprint.validate_spec(tomllib.loads(spec4(extra="tolerance_mm = 0.5")))


def test_assignment_handles_long_augmenting_paths():
    n = 3000
    # Left i fits right i or i+1, the last left only right 0: the only full matching shifts every pad by one.
    m = footprint._assign(n, n, lambda i, j: j == 0 if i == n - 1 else j in (i, i + 1))
    assert m is not None and len(m) == n and m[n - 1] == 0


# ---- lint_board -----------------------------------------------------------------------------

def lint(tmp_path, *pads_, layer="F.Cu", extra=""):
    return footprint.lint_board(make_board(tmp_path, fp("U1", "X", list(pads_), layer=layer, extra=extra)))


def test_wrong_side_paste_is_fp010_even_with_right_copper(tmp_path):
    r = lint(tmp_path, pad("1", 0, 0, layers='"F.Cu" "F.Mask" "B.Paste"'), pad("2", 2, 0))
    assert "FP010" in ids(r, "error")


def test_collapsed_paste_opening_warns(tmp_path):
    r = lint(tmp_path, pad("1", 0, 0, extra="(solder_paste_margin -0.6)"), pad("2", 2, 0))
    assert any(f.rule == "FP012" and "to nothing" in f.message for f in r.findings)


def test_custom_pad_without_paste_counts_when_there_are_no_apertures(tmp_path):
    p1 = pad("1", 0, 0, layers='"F.Cu" "F.Mask"').replace(" rect ", " custom ")
    r = lint(tmp_path, p1, pad("2", 2, 0))
    assert any(f.rule == "FP012" and "['1']" in f.message for f in r.findings)


def test_split_pad_without_net_warns(tmp_path):
    r = lint(tmp_path, pad("1", 0, 0, net="GND"), pad("1", 0, 2), pad("2", 2, 0, net="X"))
    assert "FP013" in ids(r, "warning")


def test_copper_tiles_count_as_ep_apertures(tmp_path):
    # Nine pasted 1 x 1 mm copper tiles cover the whole unpasted 3 x 3 mm EP: 100%, an over-paste warning.
    tiles = [pad("4", x, y, w=1.0, h=1.0) for x in (-1, 0, 1) for y in (-1, 0, 1)]
    r = paste_report(tmp_path, panes=tiles, ep_layers='"F.Cu" "F.Mask"')
    assert coverage(r) == 100


def test_aperture_centred_outside_the_ep_counts_its_overlap(tmp_path):
    # Paste-only 3 x 1 mm aperture centred 0.1 mm outside the 3 x 3 mm EP edge: 3 x 0.4 mm of it lies on the EP.
    r = paste_report(tmp_path, panes=[pad("", 0, 1.6, w=3.0, h=1.0, layers='"F.Paste"')], ep_layers='"F.Cu" "F.Mask"')
    assert coverage(r) == 13   # 1.2 of 9 mm2; below 20%, so also a low-coverage warning


def test_ep_without_any_paste_warns(tmp_path):
    r = paste_report(tmp_path, ep_layers='"F.Cu" "F.Mask"')
    f = [f for f in r.findings if f.rule == "FP014"]
    assert f and f[0].severity == "warning" and coverage(r) == 0


def test_full_paste_with_round_aperture_on_top_is_100(tmp_path):
    rnd = pad("", 0, 0, w=1.0, h=1.0, layers='"F.Paste"').replace(" rect ", " circle ")
    assert coverage(paste_report(tmp_path, panes=[rnd])) == 100


def test_split_pad_functions_match_per_physical_pad(tmp_path):
    split = [{"number": "1", "x": -0.85, "y": 0.65, "function": "VDD"},
             {"number": "1", "x": -0.85, "y": 2.0, "function": "EN"}]
    body = spec(split + [e for e in rows() if e["number"] != "1"])
    # Swapped functions on the two pad-1 copies must fail FP004.
    swapped = ([pad("1", -0.85, 0.65, fn="EN"), pad("1", -0.85, 2.0, fn="VDD")]
               + [pad(n, x, y) for n, x, y in P4 if n != "1"])
    assert "FP004" in ids(run(tmp_path, make_board(tmp_path, fp("U1", "X", swapped)), body), "error")
    # Missing pinfunction on one copy must emit FP006, not pass silently.
    missing = ([pad("1", -0.85, 0.65, fn="VDD"), pad("1", -0.85, 2.0, fn="")]
               + [pad(n, x, y) for n, x, y in P4 if n != "1"])
    assert "FP006" in ids(run(tmp_path, make_board(tmp_path, fp("U1", "X", missing)), body))


def test_ambiguous_bare_vs_leading_slash_net_is_error(tmp_path):
    u1 = fp("U1", "X", [pad(n, x, y, net="/RESET" if n == "1" else "N" + n) for n, x, y in P4])
    r1 = fp("R1", "R", [pad("1", 0, 0, net="RESET")])
    b = make_board(tmp_path, u1, r1)
    body = spec([{**e, "net": "RESET"} if e["number"] == "1" else e for e in rows()])
    f = fp002(run(tmp_path, b, body))
    assert f and f[0].severity == "error" and "full hierarchical name" in f[0].message


def test_tht_180_rotation_stays_an_error(tmp_path):
    tht = [pad(n, -x, -y, kind="thru_hole", layers='"*.Cu" "*.Mask"') for n, x, y in P4]
    b = make_board(tmp_path, fp("U1", "X", tht))
    f = fp002(run(tmp_path, b, spec4()))
    assert f and f[0].severity == "error" and "Through-hole" in f[0].hint


def test_unnumbered_copper_exposed_pad_checked_by_fp014(tmp_path):
    sig = [pad(str(i), -2.0 + 0.5 * i, 2.0, w=0.3, h=0.8) for i in range(1, 5)]
    ep = pad("", 0, 0, w=3.0, h=3.0, layers=STD)
    b = make_board(tmp_path, fp("U1", "QFN", sig + [ep]))
    r = footprint.lint_board(b)
    assert coverage(r) == 100


# ---- Loop-2 triage regressions ------------------------------------------------------------------

def test_l2_shared_unconnected_net_fails_fp002(tmp_path):
    body = spec([{**e, "net": ""} if e["number"] == "1" else e for e in rows()])
    u1 = fp("U1", "X", [pad(n, x, y, net="unconnected-(U1-Pad1)" if n in ("1", "2") else "") for n, x, y in P4])
    f = fp002(run(tmp_path, make_board(tmp_path, u1), body))
    assert f and f[0].severity == "error"


def test_l2_chebyshev_tol_guard_and_single_slash_active_low_net(tmp_path):
    # Diagonal pads at (0,0) and (1,1): Chebyshev gap = 1.0 -> half = 0.5, so tol=0.6 must fail validate_spec.
    diag = spec([{"number": "1", "x": 0.0, "y": 0.0}, {"number": "2", "x": 1.0, "y": 1.0}], extra="tolerance_mm = 0.6")
    assert any("closest pad spacing" in e for e in footprint.validate_spec(tomllib.loads(diag)))
    # Ambiguous bare EN when both EN and /power/EN exist must fail even on pad with net EN.
    u1 = fp("U1", "X", [pad(n, x, y, net="EN" if n == "1" else "N" + n) for n, x, y in P4])
    r1 = fp("R1", "R", [pad("1", 0, 0, net="/power/EN")])
    body = spec([{**e, "net": "EN"} if e["number"] == "1" else e for e in rows()])
    assert fp002(run(tmp_path, make_board(tmp_path, u1, r1), body))
    # Single-slash /RESET must not match active-high RESET.
    u2 = fp("U1", "X", [pad(n, x, y, net="/RESET" if n == "1" else "N" + n) for n, x, y in P4])
    body2 = spec([{**e, "net": "RESET"} if e["number"] == "1" else e for e in rows()])
    assert fp002(run(tmp_path, make_board(tmp_path, u2), body2))


def test_l2_fn_token_nEN_B_and_circle_45_deg(tmp_path):
    assert not footprint._function_ok("nEN_B", "nEN")
    assert footprint._function_ok("en_n", "EN_N")
    # Circular pad rotated 45 degrees passes size check.
    cpads = [pad(n, x, y, w=0.8, h=0.8, angle=45 if n == "1" else None).replace(" rect ", " circle ") for n, x, y in P4]
    b = make_board(tmp_path, fp("U1", "X", cpads))
    assert ids(run(tmp_path, b, spec(rows(w=0.8, h=0.8)))) == ["FP001"]


def test_l2_180_offset_expected_centroid_and_hole_kind_stay_error(tmp_path):
    # Spec pads shifted by +2mm in X (expected centroid = (2, 0)), board pads centered at (0, 0) rotated 180°.
    shifted_spec = [{"number": n, "x": x + 2.0, "y": y} for n, x, y in P4]
    b = make_board(tmp_path, fp("U1", "X", [pad(n, -x, -y) for n, x, y in P4]))
    f = fp002(run(tmp_path, b, spec(shifted_spec)))
    assert f and f[0].severity == "error"
    # NPTH peg paired with plated thru_hole of same size must stay error.
    rot = [pad(n, -x, -y) for n, x, y in P4]
    holes = [pad("", 3, 0, kind="np_thru_hole"), pad("", -3, 0, kind="thru_hole", layers='"*.Cu" "*.Mask"')]
    f2 = fp002(run(tmp_path, make_board(tmp_path, fp("U1", "X", rot + holes)), spec4()))
    assert f2 and f2[0].severity == "error"


def test_l2_fp010_wildcard_cu_fp012_partial_warning_and_remote_aperture(tmp_path):
    # *.Cu on SMD pad triggers FP010 error.
    assert "FP010" in ids(lint(tmp_path, pad("1", 0, 0, layers='"*.Cu" "F.Mask" "F.Paste"')), "error")
    # Single unpasted SMD pad on multi-pin part is FP012 warning (not info).
    r = lint(tmp_path, pad("1", 0, 0, layers='"F.Cu" "F.Mask"'), pad("2", 2, 0))
    assert any(f.rule == "FP012" and f.severity == "warning" for f in r.findings)
    # Remote paste-only aperture must NOT suppress FP012 for an unpasted custom pad elsewhere.
    c1 = pad("1", 0, 0, layers='"F.Cu" "F.Mask"').replace(" rect ", " custom ")
    remote_ap = pad("", 10, 10, w=0.5, h=0.5, layers='"F.Paste"')
    r2 = lint(tmp_path, c1, pad("2", 2, 0), remote_ap)
    assert any(f.rule == "FP012" and "['1']" in f.message for f in r2.findings)
    # Custom exposed pad with zero paste reports 0% warning (not unverified info).
    sig = [pad(str(i), -2.0 + 0.5 * i, 2.0, w=0.3, h=0.8) for i in range(1, 5)]
    ep = pad("5", 0, 0, w=3.0, h=3.0, layers='"F.Cu" "F.Mask"').replace(" rect ", " custom ")
    r3 = footprint.lint_board(make_board(tmp_path, fp("U1", "QFN", sig + [ep])))
    assert any(f.rule == "FP014" and f.severity == "warning" and f.data.get("coverage_pct") == 0 for f in r3.findings)


