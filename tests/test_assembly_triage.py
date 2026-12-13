"""Regression tests for Area C triage fixes across sexp, report, kicad, guide_lint, template and docs."""
from __future__ import annotations

import json
import math
import os
import stat
import sys
from pathlib import Path

import pytest

from conftest import ROOT
from pcbkit import report as reportmod
from pcbkit import sexp
from pcbkit.checks import guide_lint, kicad
from tests.test_guide_lint import BASE
from tests.test_guide_lint_r2 import BRINGUP, GUIDE


def _lint_report(tmp_path: Path, text: str):
    p = tmp_path / "guide.md"
    p.write_text(text, encoding="utf-8")
    return guide_lint.run(str(p))


def _lint(tmp_path: Path, text: str, sev=("error", "warning")) -> set[str]:
    return {f.rule for f in _lint_report(tmp_path, text).findings if f.severity in sev}


# ---- sexp.py ------------------------------------------------------------------------------------

def test_sexp_rejects_trailing_content():
    with pytest.raises(sexp.SexpError):
        sexp.parse("(a 1))")
    with pytest.raises(sexp.SexpError):
        sexp.parse("(a 1) (b 2)")
    with pytest.raises(sexp.SexpError):
        sexp.parse("(a 1) trailing")
    assert sexp.parse("(a 1)  \n\t ") == ["a", "1"]


def test_sexp_strips_leading_utf8_bom():
    assert sexp.parse("\ufeff(kicad_pcb (version 20240108))") == ["kicad_pcb", ["version", "20240108"]]


def test_sexp_preserves_unknown_escape_backslash():
    tree = sexp.parse(r'(net "foo\bar" "a\nb" "c\"d")')
    assert tree[1] == r"foo\bar"
    assert tree[2] == "a\nb"
    assert tree[3] == 'c"d'


def test_sexp_value_rejects_nested_list():
    tree = sexp.parse("(footprint (layer (nested)))")
    with pytest.raises(sexp.SexpError):
        sexp.value(tree, "layer")


def test_sexp_floats_rejects_nonfinite_and_malformed():
    for bad in ("(at nan 0)", "(at 1 inf)", "(at -inf 2)", "(at bad 2)", "(size 1.0 oops)", "(at (x) 1.0)"):
        node = sexp.parse(bad)
        with pytest.raises(sexp.SexpError):
            sexp.floats(node)
    assert sexp.floats(sexp.parse("(at 10 20 90 unlocked)")) == [10.0, 20.0, 90.0]
    assert sexp.floats(sexp.parse("(at 10 20 (unlocked yes))")) == [10.0, 20.0]


# ---- report.py ----------------------------------------------------------------------------------

def test_report_to_text_shows_could_not_run_and_exit_code():
    r = reportmod.Report("kicad", could_not_run=True)
    txt = r.to_text()
    assert "COULD NOT RUN" in txt and "exit 2" in txt


def test_report_validates_severity_without_assert():
    r = reportmod.Report("bom")
    with pytest.raises(ValueError):
        r.add("X001", "fatal", "bad severity")
    with pytest.raises(ValueError):
        reportmod.Finding("X001", "critical", "bad severity")


def test_report_to_json_rejects_nan():
    r = reportmod.Report("bom")
    r.summary["x"] = math.nan
    with pytest.raises(ValueError):
        r.to_json()


# ---- kicad.py -----------------------------------------------------------------------------------

def _write_fake_kicad_cli(tmp_path: Path, erc_payload=None, drc_payload=None, has_refill: bool = True) -> Path:
    script = tmp_path / "fake-kicad-cli.py"
    code = f"""#!{sys.executable}
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["version"]:
    print("9.0.0")
    sys.exit(0)
if args[:3] == ["pcb", "drc", "--help"]:
    print("Usage: drc {'--refill-zones' if has_refill else ''}")
    sys.exit(0)
out = Path(args[args.index("--output") + 1])
if args[:2] == ["sch", "erc"]:
    out.write_text({json.dumps(erc_payload) if isinstance(erc_payload, str) else json.dumps(json.dumps(erc_payload))}, encoding="utf-8")
    sys.exit(0)
if args[:2] == ["pcb", "drc"]:
    out.write_text({json.dumps(drc_payload) if isinstance(drc_payload, str) else json.dumps(json.dumps(drc_payload))}, encoding="utf-8")
    sys.exit(0)
sys.exit(1)
"""
    script.write_text(code, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def test_kicad_cli_whitespace_and_bad_quotes(tmp_path):
    old = os.environ.get("KICAD_CLI")
    try:
        os.environ["KICAD_CLI"] = "   "
        r = kicad.run(str(tmp_path / "a.kicad_sch"), None, str(tmp_path / "out"))
        assert r.could_not_run and any(f.rule == "KC000" for f in r.findings)
        os.environ["KICAD_CLI"] = '"unterminated'
        r = kicad.run(str(tmp_path / "a.kicad_sch"), None, str(tmp_path / "out"))
        assert r.could_not_run and any(f.rule == "KC000" for f in r.findings)
    finally:
        if old is None:
            os.environ.pop("KICAD_CLI", None)
        else:
            os.environ["KICAD_CLI"] = old


def test_kicad_exclusions_unknown_severity_parity_and_refill(tmp_path):
    sch = tmp_path / "board.kicad_sch"
    pcb = tmp_path / "board.kicad_pcb"
    sch.write_text("")
    pcb.write_text("(kicad_pcb)")
    # 7 excluded violations must be individually listed as warnings (not collapsed, not info).
    excl = [{"type": "clearance", "severity": "error", "excluded": True, "description": f"excl #{i}",
             "items": [{"description": f"pad {i}"}]} for i in range(7)]
    # Unknown severity + string "false" for excluded must fail closed as error.
    odd = [{"type": "mystery", "severity": "fatal", "excluded": "false", "description": "weird"}]
    parity = [{"type": "footprint_mismatch", "severity": "warning", "excluded": False, "description": "mismatch"}]
    erc = {"sheets": [{"path": "/", "violations": []}]}
    drc = {"violations": excl + odd, "unconnected_items": [], "schematic_parity": parity}
    cli = _write_fake_kicad_cli(tmp_path, erc_payload=erc, drc_payload=drc, has_refill=False)
    old = os.environ.get("KICAD_CLI")
    try:
        os.environ["KICAD_CLI"] = str(cli)
        r = kicad.run(str(sch), str(pcb), str(tmp_path / "out"))
    finally:
        if old is None:
            os.environ.pop("KICAD_CLI", None)
        else:
            os.environ["KICAD_CLI"] = old
    assert not r.could_not_run
    excl_findings = [f for f in r.findings if f.rule == "DRC:clearance" and "EXCLUDED:" in f.message]
    assert len(excl_findings) == 7 and all(f.severity == "warning" for f in excl_findings)
    assert any(f.rule == "DRC:mystery" and f.severity == "error" for f in r.findings)
    assert any(f.rule == "PARITY:footprint_mismatch" and f.severity == "error" for f in r.findings)
    assert any(f.rule == "KC004" and f.severity == "warning" for f in r.findings)


def test_kicad_missing_sections_and_malformed_entries_fail_closed(tmp_path):
    sch = tmp_path / "board.kicad_sch"
    pcb = tmp_path / "board.kicad_pcb"
    other = tmp_path / "other.kicad_sch"
    sch.write_text("")
    pcb.write_text("(kicad_pcb)")
    other.write_text("")
    old = os.environ.get("KICAD_CLI")
    try:
        # Empty ERC sheets + DRC missing unconnected_items -> could_not_run.
        cli = _write_fake_kicad_cli(tmp_path, erc_payload={"sheets": []},
                                    drc_payload={"violations": [], "schematic_parity": []})
        os.environ["KICAD_CLI"] = str(cli)
        r = kicad.run(str(sch), str(pcb), str(tmp_path / "out1"))
        assert r.could_not_run and {f.rule for f in r.findings if f.severity == "error"} >= {"KC001", "KC002"}

        # Malformed non-dict violation entry -> could_not_run, never AttributeError.
        cli2 = _write_fake_kicad_cli(tmp_path, erc_payload={"sheets": [{"violations": [None]}]},
                                     drc_payload={"violations": ["bad"], "unconnected_items": [], "schematic_parity": []})
        os.environ["KICAD_CLI"] = str(cli2)
        r2 = kicad.run(str(sch), str(pcb), str(tmp_path / "out2"))
        assert r2.could_not_run and {f.rule for f in r2.findings if f.severity == "error"} >= {"KC001", "KC002"}

        # Missing schematic_parity when parity was requested -> KC002 could_not_run.
        cli3 = _write_fake_kicad_cli(tmp_path, erc_payload={"sheets": [{"violations": []}]},
                                     drc_payload={"violations": [], "unconnected_items": []})
        os.environ["KICAD_CLI"] = str(cli3)
        r3 = kicad.run(str(sch), str(pcb), str(tmp_path / "out3"))
        assert r3.could_not_run and any(f.rule == "KC002" for f in r3.findings)

        # Board-only emits KC003 warning; mismatched schematic emits KC003 error.
        r_pcb = kicad.run(None, str(pcb), str(tmp_path / "out4"))
        assert any(f.rule == "KC003" and f.severity == "warning" for f in r_pcb.findings)
        r_mis = kicad.run(str(other), str(pcb), str(tmp_path / "out5"))
        assert any(f.rule == "KC003" and f.severity == "error" for f in r_mis.findings)
    finally:
        if old is None:
            os.environ.pop("KICAD_CLI", None)
        else:
            os.environ["KICAD_CLI"] = old


# ---- guide_lint.py ------------------------------------------------------------------------------

def test_guide_unreadable_and_bad_utf8_are_could_not_run(tmp_path):
    r = guide_lint.run(str(tmp_path / "missing.md"))
    assert r.could_not_run and r.exit_code == 2 and any(f.rule == "GL000" for f in r.findings)
    bad = tmp_path / "bad.md"
    bad.write_bytes(b"\xff\xfe\x00")
    r2 = guide_lint.run(str(bad))
    assert r2.could_not_run and r2.exit_code == 2 and any(f.rule == "GL000" for f in r2.findings)


def test_guide_energize_and_sentence_level_power_filtering(tmp_path):
    # "Energize the board" is recognized as power.
    text = BASE.replace("8. Set the bench supply current limit to 50 mA and power on. Switch off at once if the current limit trips or a part gets hot.",
                        "8. Energize the board without a limit.")
    assert {"GL009", "GL016"} <= _lint(tmp_path, text)
    # Unloaded PSU setup in the same step as actual board power must NOT discard the step.
    combo = ("1. Wear an ESD strap.\n2. Reflow.\n"
             "3. Set the PSU with nothing connected to 5 V. Then apply power to the board.\n"
             "4. Short check: VBUS to GND.\n")
    assert "GL005" in _lint(tmp_path, combo) and "GL009" in _lint(tmp_path, combo)


def test_guide_one_step_bypass_and_same_step_ordering_fail(tmp_path):
    attack = ("1. Apply power with the current limit disabled. Measure each rail to GND. "
              "Check rail-to-rail isolation. Use a thermal camera. Stop if the meter beeps. Log readings.\n")
    rules = _lint(tmp_path, attack, ("error",))
    assert {"GL005", "GL007", "GL009", "GL016"} <= rules


def test_guide_mechanical_before_cold_checks_without_reflow_and_tht(tmp_path):
    text = ("1. Touch up J1 and solder connector header pins.\n"
            "2. Short check: VBUS to GND. Rail-to-rail: VBUS to +3V3.\n"
            "3. Set current limit to 50 mA and power on. Switch off if current limit trips.\n"
            "4. Log readings.\n")
    assert "GL006" in _lint(tmp_path, text, ("error",))


def test_guide_feedback_negation_one_end_and_fixed_output(tmp_path):
    bad1 = GUIDE.replace("6. Measure the feedback node to GND and to +3V3 with a meter.",
                         "6. Measure FB to GND only and leave the output untouched.") + "11. Power the buck regulator.\n"
    assert "GL008" in _lint(tmp_path, bad1, ("error",))
    bad2 = GUIDE.replace("6. Measure the feedback node to GND and to +3V3 with a meter.",
                         "6. Measure the rails, not the feedback divider.") + "11. Power the buck regulator.\n"
    assert "GL008" in _lint(tmp_path, bad2, ("error",))
    fixed = (BRINGUP.replace("3. Measure the feedback node to GND and to +3V3 with a meter.\n", "")
             + "7. The board uses only a fixed-output LDO with no external feedback divider.\n")
    assert "GL008" not in _lint(tmp_path, fixed)


def test_guide_gl009_limit_ordering_disabled_and_first_power_lead(tmp_path):
    p_orig = "8. Set the bench supply current limit to 50 mA and power on. Switch off at once if the current limit trips or a part gets hot."
    # Narrower POWER_ACTION used to miss "Turn the PSU on. Set the current limit."
    assert "GL009" in _lint(tmp_path, GUIDE.replace(p_orig, "8. Turn the PSU on. Set the current limit to 50 mA. Switch off if hot."))
    # Disabled or trip-only limit must fail GL009.
    assert "GL009" in _lint(tmp_path, GUIDE.replace(p_orig, "8. The current limit is disabled. Turn the PSU on. Switch off if hot."))
    assert "GL009" in _lint(tmp_path, GUIDE.replace(p_orig, "8. Turn the PSU on. Switch off if the PSU hits its current limit."))
    # Safe "First power: set the current limit to 100 mA, then turn the output on" must pass GL009.
    assert "GL009" not in _lint(tmp_path, GUIDE.replace(p_orig, "8. First power: set the current limit to 100 mA, then turn the output on. Switch off if hot."))
    # Step power-1 mentioning a thermal camera (not injection) must still count for current limit.
    split_ok = GUIDE.replace(p_orig, "8. Set the current limit to 50 mA and ready the thermal camera.\n9. Turn the output on. Switch off if hot.")
    assert "GL009" not in _lint(tmp_path, split_ok)


def test_guide_gl011_gl017_battery_clauses_and_protection(tmp_path):
    # Two-sentence hookup caught.
    assert "GL011" in _lint(tmp_path, GUIDE + "10. Take the LiPo battery. Plug it in.\n")
    # "With no power applied, connect the battery" must NOT be suppressed by "no".
    assert "GL011" in _lint(tmp_path, GUIDE + "10. With no power applied, connect the battery.\n")
    # Bare "reversed" without verification verb does not pass polarity.
    assert "GL011" in _lint(tmp_path, GUIDE + "10. JST leads are often reversed. Connect the battery through a fuse.\n")
    # "Unplug the cell and connect the PSU to VIN" must NOT false-trigger GL011.
    assert "GL011" not in _lint(tmp_path, GUIDE + "10. Unplug the cell and connect the PSU to VIN.\n")
    # Heading "## Connect the battery" must not trigger GL011.
    assert "GL011" not in _lint(tmp_path, GUIDE + "## Phase 8: Connect the battery\n10. Verify polarity, then connect the cell through a fuse.\n")
    # Real cell without fuse or current-limited path fails GL017; with fuse passes both GL011 and GL017.
    assert "GL017" in _lint(tmp_path, GUIDE + "10. Check polarity with a DMM, then connect the LiPo battery.\n", ("error",))
    ok = GUIDE + "10. Check polarity with a DMM, then connect the LiPo battery through an inline fuse.\n"
    assert not ({"GL011", "GL017"} & _lint(tmp_path, ok))


def test_guide_gl015_usb_reconnection_and_stale_polarity(tmp_path):
    # Phase 2 connector polarity + Phase 5 USB unplug + Phase 6 USB host -> Phase 8 PSU on VBAT MUST fail GL015!
    text = (GUIDE
            + "10. Disconnect USB before cold checks.\n"
            + "11. Connect the USB host and flash firmware.\n"
            + "12. Feed the battery connector from the bench supply at 3.7 V with a 200 mA current limit.\n")
    f15 = [f for f in _lint_report(tmp_path, text).findings if f.rule == "GL015"]
    assert len(f15) == 2  # both USB disconnect AND battery connector polarity must fire
    assert "cannot sink charge current" in f15[0].hint
    # USB unplug AFTER PSU hookup in the same step must fail GL015.
    late_usb = GUIDE + "10. Check VBAT polarity. Feed VBAT from the bench PSU with a 100 mA limit. Then unplug USB.\n"
    assert "GL015" in _lint(tmp_path, late_usb)


def test_guide_gl012_gl014_gl003_gl001_reflow_and_placeholders(tmp_path):
    # GL012: coating before clean in same step, and negated drying.
    assert "GL012" in _lint(tmp_path, GUIDE + "10. Coat the board, then clean flux with IPA and dry.\n")
    assert "GL012" in _lint(tmp_path, GUIDE + "10. Clean flux with IPA. Do not dry. Apply conformal coating.\n")
    # GL014: power between rework and recheck fails.
    assert "GL014" in _lint(tmp_path, GUIDE + "10. Touch up U1.\n11. Apply power.\n12. Re-check shorts.\n")
    # GL003: polarity after reflow fails.
    late_pol = BASE.replace("3. Apply paste and place parts. Check polarity of D1.", "3. Apply paste and place parts.") + "10. Check polarity of D1.\n"
    assert "GL003" in _lint(tmp_path, late_pol)
    # GL001: "ESD diodes" alone does not satisfy ESD handling.
    assert "GL001" in _lint(tmp_path, BASE.replace("1. Wear an ESD strap.", "1. Kit the ESD diodes and resistors."))
    # Factory-built guide with "unproven" and late "hot air" rework must NOT trigger assembly/reflow false positives.
    factory = (BRINGUP
               + "7. Isolate the unproven regulator before raising voltage.\n"
               + "8. Rework any bad joint with hot air, then re-check every rail to GND.\n")
    assert _lint(tmp_path, factory) == set()
    # Explicitly assembly-only guide gets GL004 info and no GL005 error.
    asm_only = "# Assembly-only guide\n1. Wear an ESD strap.\n2. Bare board: meter GND short.\n3. Apply paste, place parts, check polarity of D1.\n4. Reflow.\n5. Log readings.\n"
    assert "GL005" not in _lint(tmp_path, asm_only)
    # Unreplaced placeholder fails GL018; mains/120V fails GL019.
    assert "GL018" in _lint(tmp_path, GUIDE + "10. Set current limit to CURRENT_LIMIT mA.\n", ("error",))
    assert "GL019" in _lint(tmp_path, GUIDE + "10. Connect the 120 V AC mains supply.\n", ("error",))
    # Lowercase "step N" splits into separate steps.
    assert len(guide_lint.split_steps("step 1 Do A.\nstep 2 Do B.\n")) == 2


# ---- template and docs safety verification ------------------------------------------------------

def test_template_and_assembly_doc_safety_fixes():
    tpl = (ROOT / "templates/assembly-guide.md").read_text(encoding="utf-8")
    assert "3.7 V" not in tpl and "BAT_SIM_V" in tpl
    assert "boost converter, charge pump" in tpl and "any datasheet minimum load" in tpl
    assert "rated for the maximum credible fault voltage" in tpl
    assert "SOURCE_B into SOURCE_A" in tpl and "physically disconnect" in tpl
    assert "independent DMM" in tpl and "Release RESET" in tpl
    assert "fire-safe surface" in tpl and "VBUS and every other input contact" in tpl
    assert "ISET, ILIM, TMR, TS/NTC" in tpl and "pcbkit gate bringup-log.toml --phase 6" in tpl
    assert "SERIAL_NO" in tpl and "OPERATOR_NAME" in tpl and "APPROVER_NAME" in tpl

    doc = (ROOT / "docs/assembly.md").read_text(encoding="utf-8")
    assert "without touching a hot, swelling, hissing, venting or burning cell" in doc
    assert "every critical Gate 5A and 5B check" in doc
    assert "let dry completely" in doc and "under 0.1 V DC" in doc


# ---- Loop-2 triage regressions ------------------------------------------------------------------

def test_l2_sexp_locked_trailing_and_nested_list():
    for bad in ("(at 1 locked NaN)", "(at 10 unlocked 20)", "(at (bad))", "(size (bad))"):
        with pytest.raises(sexp.SexpError):
            sexp.floats(sexp.parse(bad))
    tree = sexp.parse("(root (nets a) (nets b))")
    with pytest.raises(sexp.SexpError):
        sexp.unique_child(tree, "nets")
    assert sexp.unique_child(sexp.parse("(root (nets a))"), "nets") == ["nets", "a"]


def test_l2_report_finding_mutation_and_none_rejected():
    f = reportmod.Finding("R001", "error", "msg")
    with pytest.raises(ValueError):
        f.severity = "bogus"
    with pytest.raises(ValueError):
        reportmod.Finding("R001", "error", "msg", ref=None)
    with pytest.raises(ValueError):
        f.ref = None


def test_l2_kicad_parity_excl_unhashable_pro_ignore_zones_and_summary(tmp_path):
    sch = tmp_path / "board.kicad_sch"
    pcb = tmp_path / "board.kicad_pcb"
    pro = tmp_path / "board.kicad_pro"
    sch.write_text("")
    # Unfilled copper zone on disk must trigger KC004 error even with --refill-zones.
    pcb.write_text('(kicad_pcb (zone (net 1) (net_name "GND") (layer "F.Cu") (polygon (pts (xy 0 0) (xy 1 0) (xy 0 1)))))')
    pro.write_text(json.dumps({
        "erc": {"rule_severities": {"pin_not_connected": "ignore"}},
        "board": {"design_settings": {"rule_severities": {"clearance": "ignore", "silk_overlap": "ignore"}}},
    }))
    parity_excl = [{"type": "footprint_mismatch", "severity": "error", "excluded": True, "description": "par"}]
    ign_viol = [{"type": "custom_rule", "severity": "ignore", "excluded": False, "description": "ign"}]
    erc = {"sheets": [{"path": "/subsheet/", "violations": [
        {"type": "pin", "severity": "warning", "excluded": True, "description": "e",
         "items": [{"description": f"it{i}"} for i in range(5)]}
    ]}]}
    drc = {"violations": ign_viol, "unconnected_items": [], "schematic_parity": parity_excl}
    cli = _write_fake_kicad_cli(tmp_path, erc_payload=erc, drc_payload=drc, has_refill=True)
    old = os.environ.get("KICAD_CLI")
    try:
        os.environ["KICAD_CLI"] = str(cli)
        r = kicad.run(str(sch), str(pcb), str(tmp_path / "out1"))
        assert any(f.rule == "PARITY:footprint_mismatch" and f.severity == "error" for f in r.findings)
        assert any(f.rule == "DRC:custom_rule" and f.severity == "warning" for f in r.findings)
        assert any(f.rule == "KC004" and f.severity == "error" for f in r.findings)
        assert any(f.rule == "KC005" and f.severity == "error" and "clearance" in f.message for f in r.findings)
        assert any(f.rule == "KC005" and f.severity == "warning" and "silk_overlap" in f.message for f in r.findings)
        # ERC sheet path & full item list preserved on exclusions.
        erc_f = next(f for f in r.findings if f.rule == "ERC:pin")
        assert "/subsheet/" in erc_f.message and "it4" in erc_f.message

        # Unhashable list severity fails closed with KC002 could_not_run, and summary flags remain False on failed DRC.
        bad_drc = {"violations": [{"type": "x", "severity": ["error"], "description": "bad"}],
                   "unconnected_items": [], "schematic_parity": []}
        cli2 = _write_fake_kicad_cli(tmp_path, erc_payload={"sheets": [{"path": "/", "violations": []}]},
                                     drc_payload=bad_drc, has_refill=True)
        os.environ["KICAD_CLI"] = str(cli2)
        r2 = kicad.run(str(sch), str(pcb), str(tmp_path / "out2"))
        assert r2.could_not_run and r2.summary["zones_refilled"] is False and r2.summary["schematic_parity_checked"] is False
    finally:
        if old is None:
            os.environ.pop("KICAD_CLI", None)
        else:
            os.environ["KICAD_CLI"] = old


def test_l2_guide_lint_power_negation_hv_and_gates(tmp_path):
    # Apply 5 V to VIN recognized as power; empty/unrecognized guide does not silently default to assembly-only.
    assert "GL005" in _lint(tmp_path, "1. Apply 5 V to VIN. Log readings.\n", ("error",))
    assert "GL005" in _lint(tmp_path, "# Empty guide\n", ("error",))
    # Clause-level injection filtering does not hide genuine power.
    assert "GL005" in _lint(tmp_path, "1. Apply power and inject a test signal.\n", ("error",))
    # GL019 numeric >60V / >30V AC / bipolar span, clause-level scope exemption, no false alarm on 1.240 V.
    assert "GL019" in _lint(tmp_path, GUIDE + "10. Apply 72 V DC to VIN.\n", ("error",))
    assert "GL019" in _lint(tmp_path, GUIDE + "10. Connect 325 V DC bus.\n", ("error",))
    assert "GL019" in _lint(tmp_path, GUIDE + "10. Apply 1 kV test pulse.\n", ("error",))
    assert "GL019" in _lint(tmp_path, GUIDE + "10. Use a mains-powered scope and connect 230 V AC.\n", ("error",))
    assert "GL019" not in _lint(tmp_path, GUIDE + "10. Expect 1.240 V on REF and 3.380 V on rail. Scope ground is tied to mains earth.\n", ("error",))
    # Negations: skip, omit, without, trailing "is not required".
    assert "GL007" in _lint(tmp_path, GUIDE.replace("Rail-to-rail: VBUS to +3V3.", "Skip rail-to-rail isolation."), ("error",))
    assert "GL011" in _lint(tmp_path, GUIDE + "10. Without checking polarity or a fuse, connect the LiPo battery.\n", ("error",))
    assert "GL017" in _lint(tmp_path, GUIDE + "10. Without checking polarity or a fuse, connect the LiPo battery.\n", ("error",))
    # GL007 negated single-rail, GL008 fixed+buck, same-step post-power FB, 3V3 modifier, negated output end.
    assert "GL007" in _lint(tmp_path, GUIDE.replace("Rail-to-rail: VBUS to +3V3.", "This is not a single-rail board."), ("error",))
    assert "GL008" in _lint(tmp_path, GUIDE.replace("6. Measure the feedback node to GND and to +3V3 with a meter.",
                                                    "6. Measure the 3V3 feedback divider from FB to GND."), ("error",))
    assert "GL008" in _lint(tmp_path, GUIDE.replace("6. Measure the feedback node to GND and to +3V3 with a meter.",
                                                    "6. Measure the feedback divider to GND, not to the output rail."), ("error",))
    # GL009: heading before power, indicator LED, disabled limit, laptop first power.
    p_orig = "8. Set the bench supply current limit to 50 mA and power on. Switch off at once if the current limit trips or a part gets hot."
    assert "GL009" in _lint(tmp_path, GUIDE.replace(p_orig, "## Phase 6: Current-limited power\n8. Switch on the bench PSU without a current limit. Switch off if hot."), ("error",))
    assert "GL009" in _lint(tmp_path, GUIDE.replace(p_orig, "8. Locate the current-limit indicator. Power on. Switch off if hot."), ("error",))
    assert "GL009" in _lint(tmp_path, GUIDE.replace(p_orig, "8. Plug the board into your laptop. Switch off if hot."), ("error",))
    # Safe "Set the current limit, turn output off" must not trigger DISABLED_LIMIT.
    assert "GL009" not in _lint(tmp_path, GUIDE.replace(p_orig, "8. Set the current limit to 50 mA, turn output off.\n9. Turn the PSU on. Switch off if hot."), ("error",))
    # GL011/GL015/GL017: cross-step pronoun, mixed PSU/battery clause, late fuse, USB reconnect in same sentence, plug PSU into J_BAT.
    assert "GL011" in _lint(tmp_path, GUIDE + "10. Take the LiPo battery.\n11. Plug it in.\n", ("error",))
    assert "GL011" in _lint(tmp_path, GUIDE + "10. Red is positive. Connect the LiPo battery through a fuse.\n", ("error",))
    assert "GL017" in _lint(tmp_path, GUIDE + "10. Verify polarity with a DMM. Connect the battery. Install the fuse.\n", ("error",))
    assert "GL011" in _lint(tmp_path, GUIDE + "10. With the bench PSU removed from VBAT, plug in the LiPo battery.\n", ("error",))
    assert "GL015" in _lint(tmp_path, GUIDE + "10. Disconnect USB and connect USB.\n11. Plug the bench PSU into J_BAT.\n", ("error",))
    # GL016: debugger disconnect and hot-air rework do not satisfy stop rule.
    no_stop = GUIDE.replace(" Switch off at once if the current limit trips or a part gets hot.", "")
    assert "GL016" in _lint(tmp_path, no_stop + "10. Disconnect the debugger if the regulator overheats.\n", ("error",))
    assert "GL016" in _lint(tmp_path, no_stop + "10. Unplug USB before hot-air rework.\n", ("error",))
    # GL014: non-electrical recheck and same-step power before recheck fail.
    assert "GL014" in _lint(tmp_path, GUIDE + "10. Rework the connector. Apply power. Recheck alignment.\n", ("warning",))
    # GL012: drying after coating fails; "Coat the board first, then clean" fails.
    assert "GL012" in _lint(tmp_path, GUIDE + "10. Clean flux with IPA. Apply conformal coating. Let dry for 30 min.\n", ("warning",))
    assert "GL012" in _lint(tmp_path, GUIDE + "10. Coat the board first, then clean flux with IPA and dry.\n", ("warning",))
    # GL002: bare PCB on grounded ESD mat does not satisfy bare_short; GL003 same-step order.
    assert "GL002" in _lint(tmp_path, BASE.replace("2. Bare board: meter VBUS to GND before paste.", "2. Place the bare PCB on a grounded ESD mat."), ("warning",))
    assert "GL003" in _lint(tmp_path, BASE.replace("3. Apply paste and place parts. Check polarity of D1.\n4. Reflow.", "3. Apply paste and place parts.\n4. Reflow the board. Check polarity of D1."), ("error",))
    # GL000 embedded NUL path fails closed instead of ValueError.
    r_nul = guide_lint.run("bad\x00path.md")
    assert r_nul.could_not_run and any(f.rule == "GL000" for f in r_nul.findings)


def test_l2_template_and_assembly_doc_updates():
    tpl = (ROOT / "templates/assembly-guide.md").read_text(encoding="utf-8")
    assert "--netlist BOARD_NETLIST" in tpl and "0.1 to 0.2 V" in tpl and "42.4 Vpk" in tpl
    assert "buck-boost, SEPIC, flyback" in tpl and "P >= V_src^2 / R" in tpl and "|V| <= 0.2 V DC" in tpl
    assert "CELL_MIN_TEMP_C" in tpl and "CELL_FUSE_A" in tpl and "BAT_SIM_CURRENT_LIMIT" in tpl
    assert "mask connectors, switches, test pads and MEMS" in tpl and "cure completely" in tpl
    assert "reverse-polarity protection" in tpl and "rechargeable cells with an onboard charger ONLY" in tpl
    assert "Keep USB hosts unplugged until Phase 7" in tpl
    doc = (ROOT / "docs/assembly.md").read_text(encoding="utf-8")
    assert "pcbkit bom --json" in doc and "30 Vrms AC and 42.4 V peak" in doc and "through an inline fuse" in doc
    assert "unverified warning" in doc and "let coating cure completely" in doc
    assert "Never reach for or unplug a hot, swelling, hissing, venting or burning lithium cell" in doc


# ---- Loop-3 triage regressions ------------------------------------------------------------------

def test_l3_report_control_escape_and_sexp_iterative_walk_and_unique_value():
    from pcbkit.report import Report
    rep = Report("bom\nFAKE")
    rep.summary["k\r1"] = "v\x1b[31m"
    rep.add("BOM001", "error", "bad\nINFO FAKE: ok", ref="R1\r\nFAKE", net="N1\nX", hint="h\nline2")
    txt = rep.to_text()
    assert "\nINFO FAKE" not in txt and "\\n" in txt and "\\r" in txt and "\\x1b" in txt

    # Iterative walk handles >1500 nested levels without RecursionError.
    deep = sexp.parse("(a " * 1500 + "(leaf 1)" + ")" * 1500)
    assert len(list(sexp.walk(deep, "leaf"))) == 1
    # Duplicate scalar child rejected by sexp.value().
    dup = sexp.parse('(node (ref "R1") (ref "R2"))')
    with pytest.raises(sexp.SexpError):
        sexp.value(dup, "ref")


def test_l3_kicad_stale_zones_downgraded_rules_and_validation(tmp_path):
    sch = tmp_path / "board.kicad_sch"
    pcb = tmp_path / "board.kicad_pcb"
    pro = tmp_path / "board.kicad_pro"
    dru = tmp_path / "board.kicad_dru"
    sch.write_text("")
    # Filled copper zone on F.Cu (so _board_zone_state sees filled=True, unfilled=0).
    pcb.write_text(
        '(kicad_pcb (zone (net 1) (net_name "GND") (layer "F.Cu") '
        '(filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 10 0) (xy 0 10)))))'
    )
    # Critical rule downgraded to "warning" -> KC005 error; custom .kicad_dru -> KC005 warning.
    pro.write_text(json.dumps({"board": {"design_settings": {"rule_severities": {"shorting_items": "warning"}}}}))
    dru.write_text('(version 1)\n(rule "relax" (constraint clearance (min 0mm)))\n')
    # Fake CLI that reports a short ONLY when --refill-zones is NOT passed (simulating stale on-disk zone fill!).
    script = tmp_path / "stale-cli.py"
    script.write_text(f"""#!{sys.executable}
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args == ["version"]:
    print("9.0.0"); sys.exit(0)
if args[:3] == ["pcb", "drc", "--help"]:
    print("--refill-zones"); sys.exit(0)
out = Path(args[args.index("--output") + 1])
if args[:2] == ["sch", "erc"]:
    out.write_text(json.dumps({{"source": "board.kicad_sch", "sheets": [{{"path": "/", "violations": []}}]}}))
    sys.exit(0)
if args[:2] == ["pcb", "drc"]:
    if "--refill-zones" in args:
        out.write_text(json.dumps({{"source": "board.kicad_pcb", "violations": [], "unconnected_items": [], "schematic_parity": []}}))
    else:
        out.write_text(json.dumps({{"source": "board.kicad_pcb", "violations": [{{"type": "shorting_items", "severity": "error", "description": "stale short"}}], "unconnected_items": []}}))
    sys.exit(0)
""")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    old = os.environ.get("KICAD_CLI")
    try:
        os.environ["KICAD_CLI"] = str(script)
        r = kicad.run(str(sch), str(pcb), str(tmp_path / "out"))
        assert any(f.rule == "KC004" and f.severity == "error" and "stale" in f.message for f in r.findings)
        assert any(f.rule == "KC005" and f.severity == "error" and "shorting_items" in f.message for f in r.findings)
        assert any(f.rule == "KC005" and f.severity == "warning" and ".kicad_dru" in f.message for f in r.findings)

        # Partial multilayer zone (F.Cu + B.Cu configured, only F.Cu filled) -> KC004 error.
        pcb2 = tmp_path / "multi.kicad_pcb"
        pcb2.write_text(
            '(kicad_pcb (zone (net 1) (net_name "GND") (layers "F.Cu" "B.Cu") '
            '(filled_polygon (layer "F.Cu") (pts (xy 0 0) (xy 10 0) (xy 0 10)))))'
        )
        r2 = kicad.run(None, str(pcb2), str(tmp_path / "out2"))
        assert any(f.rule == "KC004" and f.severity == "error" for f in r2.findings)

        # Corrupt .kicad_pcb -> KC004 error (not treated as zero zones).
        pcb_bad = tmp_path / "corrupt.kicad_pcb"
        pcb_bad.write_text("(kicad_pcb (unclosed")
        r3 = kicad.run(None, str(pcb_bad), str(tmp_path / "out3"))
        assert any(f.rule == "KC004" and f.severity == "error" for f in r3.findings)

        # Malformed violation with null description & excluded=true -> KC002 could_not_run + stale drc.json removed.
        out4 = tmp_path / "out4"
        out4.mkdir()
        (out4 / "drc.json").write_text('{"stale": true}')
        bad_cli = _write_fake_kicad_cli(tmp_path, erc_payload={"sheets": [{"path": "/", "violations": []}]},
                                        drc_payload={"violations": [{"description": None, "excluded": True}], "unconnected_items": []})
        os.environ["KICAD_CLI"] = str(bad_cli)
        r4 = kicad.run(None, str(pcb), str(out4))
        assert r4.could_not_run and any(f.rule == "KC002" for f in r4.findings)
        assert not (out4 / "drc.json").exists()

        # Unwritable out_dir (path is an existing file) -> KC000 could_not_run, no unhandled OSError.
        file_as_dir = tmp_path / "not_a_dir"
        file_as_dir.write_text("x")
        r5 = kicad.run(None, str(pcb), str(file_as_dir))
        assert r5.could_not_run and any(f.rule == "KC000" for f in r5.findings)
    finally:
        if old is None:
            os.environ.pop("KICAD_CLI", None)
        else:
            os.environ["KICAD_CLI"] = old


def test_l3_footprint_fixes(tmp_path):
    from pcbkit.checks import footprint
    from tests.test_footprint import P4, STD, fp, fp002, ids, make_board, pad, run, spec, spec4

    # 1. Off-center Pin-1 origin SMD footprint rotated 180° about (0,0) stays FP002 ERROR (not warning!).
    pin1_spec = [{"number": n, "x": x + 0.85, "y": y + 0.65} for n, x, y in P4]
    pin1_rot = [pad(n, -(x + 0.85), -(y + 0.65)) for n, x, y in P4]
    f_pin1 = fp002(run(tmp_path, make_board(tmp_path, fp("U1", "X", pin1_rot)), spec(pin1_spec)))
    assert f_pin1 and f_pin1[0].severity == "error"

    # 2. Inner-only copper SMD pad fails _land and triggers FP010 error.
    b_in = make_board(tmp_path, fp("U1", "X", [pad("1", 0, 0, layers='"In1.Cu"')]))
    assert "FP010" in ids(footprint.lint_board(b_in), "error")
    assert not footprint._land(b_in.footprints[0].pads[0])

    # 3. _fn_token: EN_B != /EN, ~{CS_N} == /CS == CS_N, nA == /A, NA != /A.
    assert not footprint._function_ok("EN_B", "/EN")
    assert footprint._function_ok("~{CS_N}", "/CS") and footprint._function_ok("~{CS_N}", "CS_N")
    assert footprint._function_ok("nA", "/A") and not footprint._function_ok("NA", "/A")

    # 4. _net_ok: /EN specifies global EN even when /power/EN exists; A/B/EN does not match EN.
    u1 = fp("U1", "X", [pad(n, x, y, net="EN" if n == "1" else "N" + n) for n, x, y in P4])
    r1 = fp("R1", "R", [pad("1", 0, 0, net="/power/EN")])
    b_amb = make_board(tmp_path, u1, r1)
    assert ids(run(tmp_path, b_amb, spec([{"number": n, "x": x, "y": y, "net": "/EN" if n == "1" else "N" + n} for n, x, y in P4]))) == ["FP001"]
    u_lit = fp("U1", "X", [pad(n, x, y, net="A/B/EN" if n == "1" else "N" + n) for n, x, y in P4])
    assert fp002(run(tmp_path, make_board(tmp_path, u_lit), spec([{"number": n, "x": x, "y": y, "net": "EN" if n == "1" else "N" + n} for n, x, y in P4])))

    # 5. FP011 flags unnumbered thermal pad without mask and through-hole pad without mask.
    b_nomask = make_board(tmp_path, fp("U1", "QFN", [pad("1", -2, 0), pad("", 0, 0, w=3, h=3, layers='"F.Cu"')]))
    assert "FP011" in ids(footprint.lint_board(b_nomask), "warning")
    b_tht = make_board(tmp_path, fp("J1", "HDR", [pad("1", 0, 0, kind="thru_hole", layers='"*.Cu"')]))
    assert "FP011" in ids(footprint.lint_board(b_tht), "warning")

    # 6. FP012: circular aperture whose bbox corner clips a rect pad does NOT suppress FP012.
    circ_miss = pad("", 0, 0, w=2.0, h=2.0, layers='"F.Paste"').replace(" rect ", " circle ")
    rect_corner = pad("1", 1.0, 1.0, w=0.4, h=0.4, layers='"F.Cu" "F.Mask"')  # [0.8, 1.2]^2, dist^2 = 1.28 > 1.0
    assert "FP012" in ids(footprint.lint_board(make_board(tmp_path, fp("U1", "X", [rect_corner, circ_miss]))), "warning")

    # 7. FP014: 0.5, 0.5, 3.0 mm² (exactly 6x median) checked; trapezoid returns unverified warning.
    b_ep3 = make_board(tmp_path, fp("U1", "PAK", [pad("1", -2, 0, w=0.5, h=1.0), pad("2", 2, 0, w=0.5, h=1.0), pad("3", 0, 0, w=1.5, h=2.0)]))
    assert "FP014" in ids(footprint.lint_board(b_ep3), "warning")
    trap_ep = pad("4", 0, 0, w=3.0, h=3.0, layers='"F.Cu" "F.Mask"').replace(" rect ", " rect ")
    trap_ap = pad("", 0, 0, w=2.0, h=2.0, layers='"F.Paste"').replace(" rect ", " trapezoid ")
    sig = [pad(str(i), -2 + 0.5 * i, 2.5, w=0.3, h=0.8) for i in range(1, 4)]
    r_trap = footprint.lint_board(make_board(tmp_path, fp("U1", "QFN", sig + [trap_ep, trap_ap])))
    assert any(f.rule == "FP014" and "not verified" in f.message for f in r_trap.findings)

    # 8. Non-numeric stencil_mm and 10**400 fail cleanly without TypeError/OverflowError.
    r_st = footprint.run(str(b_ep3), None, [], stencil_mm="bad")
    assert r_st.could_not_run and "FP000" in ids(r_st, "error")
    assert footprint.validate_spec({"part": [{"name": "X", "refs": ["U1"], "source": "ds", "tolerance_mm": 10**400, "pads": [{"number": "1", "x": 0, "y": 0}]}]})


def test_l3_bom_bottom_comp_45deg_pkg_and_critical(tmp_path):
    from pcbkit.checks import bom as B
    from tests.test_bom import HDR, R0402, _cpl, _grid, bom_run, csv, ids, pcb

    # 1. CRITICAL: bottom part at 90° with 180° FP002 offset and unchanged 90° CPL must FAIL CPL006!
    bparts = [("R1", "1k", R0402, 0, 0, 30, "B.Cu"), ("R2", "1k", R0402, 5, 0, 30, "B.Cu"),
              ("U1", "LDO", "Package_TO_SOT_SMD:SOT-23-5", 10, 0, 90, "B.Cu")]
    bfile = pcb(tmp_path, bparts)
    bomf = csv(tmp_path, "b.csv", HDR + "1k,R1,0402,C1,~\n1k,R2,0402,C1,~\nLDO,U1,SOT-23-5,C2,~")
    cplf = csv(tmp_path, "c.csv", _cpl(["R1,0,0,Bottom,30", "R2,5,0,Bottom,30", "U1,10,0,Bottom,90"]))
    r = B.run(bfile, bomf, cplf, expected_rot_offsets={"U1": 180})
    assert any(f.rule == "CPL006" and f.severity == "error" and f.ref == "U1" for f in r.findings)

    # 2. Missing rotation cannot skip required expected_rot_offsets!
    cpl_bad = csv(tmp_path, "cb.csv", _cpl(["R1,0,0,Bottom,30", "R2,5,0,Bottom,30", "U1,10,0,Bottom,bad"]))
    r_miss = B.run(bfile, bomf, cpl_bad, expected_rot_offsets={"U1": 180})
    assert any(f.rule == "CPL006" and f.severity == "error" and f.ref == "U1" for f in r_miss.findings)

    # 3. CRITICAL: two bottom 45° resistors exported at 45° and 315° -> CPL017 error!
    r45_parts = [("R1", "1k", R0402, 0, 0, 45, "B.Cu"), ("R2", "1k", R0402, 5, 0, 45, "B.Cu")]
    r45 = bom_run(tmp_path, r45_parts, HDR + "1k,R1,0402,C1,~\n1k,R2,0402,C1,~",
                  _cpl(["R1,0,0,Bottom,45", "R2,5,0,Bottom,315"]))
    assert "CPL017" in ids(r45, ("error",))

    # 4. BOM007 catches 0603 mixed with non-chip SOD-123 under one LCSC code.
    p_mix = [("D1", "x", "Resistor_SMD:R_0603_1608Metric", 0, 0, 0, "F.Cu"),
             ("D2", "x", "Diode_SMD:D_SOD-123", 5, 0, 0, "F.Cu")]
    r_mix = bom_run(tmp_path, p_mix, HDR + "x,D1,0603,C99,~\nx,D2,SOD-123,C99,~")
    assert "BOM007" in ids(r_mix, ("error",))

    # 5. C_1206_3216Metric ceramic is NOT polarized; EasyEDA Mid X + Ref X header is accepted; 16MHz == 16 MHz; 10MR != 10mR.
    assert not B.is_polarized("C1", "Capacitor_SMD:C_1206_3216Metric", "10uF", npads=2)
    assert B._values_equal("Y1", "16MHz", "Y1", "16 MHz")
    assert not B._values_equal("NTC1", "10MR", "NTC1", "10mR")
    ea_cpl = csv(tmp_path, "ea.csv", "Designator,Mid X,Mid Y,Ref X,Ref Y,Layer,Rotation\nR1,0,0,1,1,Top,0")
    assert "R1" in B.load_cpl(ea_cpl, B.Report("bom"))

    # 6. Cross-side Y offset caught even when bottom X is mirrored.
    tgrid = _grid("F.Cu") + _grid("B.Cu")
    tbom = HDR + "\n".join(f"1k,{p[0]},0402,C1,~" for p in tgrid)
    trows = [f"{p[0]},{p[3]},{p[4]},Top,0" if p[6] == "F.Cu" else f"{p[0]},{-p[3]},{p[4] + 10},Bottom,0" for p in tgrid]
    r_y = bom_run(tmp_path, tgrid, tbom, _cpl(trows))
    assert any(f.rule == "CPL011" and "Y origin" in f.message for f in r_y.findings)


def test_l3_guide_lint_critical_and_major_fixes(tmp_path):
    # 1. CRITICAL L3B-gemini-52: GL019 catches compact 120VAC/230VAC/48Vrms/400VDC/50Vpk, separate +48V/-24V span, and clause-exemption bypass.
    for bad in (
        "10. Connect 120VAC input.\n",
        "10. Apply 230VAC to the terminal.\n",
        "10. Feed 48Vrms AC into J1.\n",
        "10. Apply 400VDC bus power.\n",
        "10. Apply 50Vpk AC signal.\n",
        "10. Apply +48 V on J1 and -24 V on J2.\n",
        "10. Apply 120 V DC with no mains connection.\n",
    ):
        assert "GL019" in _lint(tmp_path, GUIDE + bad, ("error",)), bad
    assert "GL019" not in _lint(tmp_path, GUIDE + "10. Use 100 V X7R capacitors on VIN.\n", ("error",))

    # 2. CRITICAL L3B-gemini-53: POLARITY rejects "Confirm PSU leads are removed" / "Check leads for nicks".
    assert "GL011" in _lint(tmp_path, GUIDE + "10. Confirm PSU leads are removed, then plug in the LiPo cell through an inline fuse.\n", ("error",))
    assert "GL011" in _lint(tmp_path, GUIDE + "10. Check the battery leads for nicks, then connect the LiPo cell through an inline fuse.\n", ("error",))

    # 3. CRITICAL L3B-gemini-54: GL015 catches same-step post-verb USB_ON and output-off-without-disconnect.
    assert "GL015" in _lint(tmp_path, GUIDE + "10. Unplug USB. Check VBAT polarity. Set a 200 mA current limit and connect the bench PSU to VBAT. Plug in the USB charger.\n", ("error",))
    assert "GL015" in _lint(tmp_path, GUIDE + "10. Unplug USB. Check VBAT polarity. Set a 200 mA current limit and connect the bench PSU to VBAT.\n11. Turn the PSU output off. Plug in USB.\n", ("error",))
    assert "GL015" in _lint(tmp_path, GUIDE + "10. Unplug USB. Check VBAT polarity. Set the bench PSU to 3.7 V with a 200 mA limit. Connect it to VBAT. Plug in USB.\n", ("error",))

    # 4. MAJOR L3B-gemini-57: "(board disconnected)" unloaded PSU setup is not misidentified as first power.
    unloaded_then_raw = (
        "1. Wear an ESD strap.\n2. Bare board: meter VBUS to GND.\n3. Apply paste and place parts. Check polarity of D1.\n"
        "4. Reflow.\n5. Short check: VBUS to GND. Rail-to-rail: VBUS to +3V3.\n6. Measure FB to GND and to +3V3.\n"
        "7. PSU setup (board disconnected): set PSU to 5 V, turn output on, set 100 mA current limit, turn output off.\n"
        "8. Plug the board into your laptop. Switch off at once if a part gets hot.\n9. Log readings.\n"
    )
    assert "GL009" in _lint(tmp_path, unloaded_then_raw, ("error",))

    # 5. MAJOR L3B-gemini-58: GL016 rejects routine "set current limit, turn output off".
    no_stop = GUIDE.replace(" Switch off at once if the current limit trips or a part gets hot.", "")
    assert "GL016" in _lint(tmp_path, no_stop + "10. Set a 200 mA current limit, then turn the output off.\n", ("error",))
    assert "GL016" in _lint(tmp_path, no_stop + "10. Turn the fan off if the regulator overheats.\n", ("error",))

    # 6. MAJOR L3B-gemini-59 / L3B-fable-57: GL010 emits error on burn-through, freeze spray, 2000 mA, 1 V / 0.5 A, even without power.
    assert "GL010" in _lint(tmp_path, "1. Burn through the short.\n", ("error",))
    assert "GL010" in _lint(tmp_path, GUIDE + "10. Inject current into the shorted rail. Set the PSU to 2000 mA.\n", ("error",))
    assert "GL010" in _lint(tmp_path, GUIDE + "10. Inject current at 1 V and 0.5 A.\n", ("error",))

    # 7. MAJOR L3B-gemini-60 / L3B-fable-64: GL017 rejects "inline resistor" and unrelated "Turn off current-limited PSU".
    assert "GL017" in _lint(tmp_path, GUIDE + "10. Turn off the current-limited bench PSU. Verify cell polarity. Connect the LiPo cell.\n", ("error",))
    assert "GL017" in _lint(tmp_path, GUIDE + "10. Verify cell polarity. Connect the LiPo cell through an inline resistor.\n", ("error",))

    # 8. MAJOR L3B-gemini-65 / L3B-gemini-66 / L3B-gemini-70 / L3B-gemini-71 / L3B-gemini-78 / L3B-fable-53 / L3B-fable-62:
    assert "GL005" in _lint(tmp_path, GUIDE.replace("Short check: VBUS to GND and +3V3 to GND.", "Use a short ground spring."), ("error",))
    assert "GL007" in _lint(tmp_path, GUIDE.replace("Rail-to-rail: VBUS to +3V3.", "U2 is a rail-to-rail op-amp."), ("error",))
    assert "GL008" not in _lint(tmp_path, GUIDE.replace("6. Measure the feedback node to GND and to +3V3 with a meter.", "6. Measure FB to GND and FB to 3.3V with a meter."), ("error",))
    assert "GL012" not in _lint(tmp_path, GUIDE.replace("1. Wear an ESD strap.", "1. Wear an ESD strap. Skin oils seed corrosion under coating."), ("warning",))
    assert "GL013" in _lint(tmp_path, GUIDE.replace("9. Record readings in the log.", "9. Do not keep a log."), ("warning",))
    assert "GL009" in _lint(tmp_path, GUIDE.replace(
        "8. Set the bench supply current limit to 50 mA and power on. Switch off at once if the current limit trips or a part gets hot.",
        "8. Turn the output on, look at the meter, set a 100 mA current limit. Switch off at once if a part gets hot."
    ), ("error",))
    assert "GL009" in _lint(tmp_path, GUIDE.replace(
        "8. Set the bench supply current limit to 50 mA and power on. Switch off at once if the current limit trips or a part gets hot.",
        "8. Locate the current-limit knob. Turn on the output. Switch off at once if a part gets hot."
    ), ("error",))
    assert len(guide_lint.sentences("Do not apply power, e.g. plug in the USB.")) == 1


