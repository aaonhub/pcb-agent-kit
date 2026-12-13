"""Tests for Area D triage fixes: CLI review discovery/JSON/bringup and process docs."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from pcbkit.cli import main

ROOT = Path(__file__).resolve().parents[1]
DEMO_GOOD = ROOT / "examples/demo-board/good"


def _copy_good(dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for f in ("demo.kicad_pcb", "demo.net", "bom.csv", "cpl.csv", "pinspec.toml", "assembly-guide.md"):
        shutil.copy(DEMO_GOOD / f, dst / f)


def test_review_json_output_and_stale_json_cleanup(tmp_path, capsys):
    proj = tmp_path / "proj"
    _copy_good(proj)
    out = tmp_path / "out"
    out.mkdir()
    # Plant a stale pcbkit report for a check that will NOT run (kicad)
    (out / "kicad.json").write_text('{"check": "kicad", "findings": [], "counts": {"error": 0, "warning": 0, "info": 0}}\n', encoding="utf-8")
    rc = main(["review", str(proj), "--out", str(out), "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["check"] == "review" and data["exit_code"] == 0
    assert "pcb" in data["inputs"] and any("kicad" in s for s in data["skipped"])
    assert not (out / "kicad.json").exists()
    # summary.md retains info findings (such as NL006/FP001)
    summary = (out / "summary.md").read_text(encoding="utf-8")
    assert "INFO" in summary and "## Inputs" in summary and "## Skipped checks" in summary


def test_review_kicad_flag_without_kicad_files_fails_closed(tmp_path, capsys):
    proj = tmp_path / "onlynet"
    proj.mkdir()
    shutil.copy(DEMO_GOOD / "demo.net", proj / "demo.net")
    rc = main(["review", str(proj), "--out", str(tmp_path / "out"), "--kicad", "--json"])
    assert rc == 2
    data = json.loads(capsys.readouterr().out)
    assert any(f["rule"] == "RV003" for r in data["reports"] for f in r["findings"])


def test_review_detects_stale_netlist_and_multiple_boards(tmp_path, capsys):
    proj = tmp_path / "stale"
    _copy_good(proj)
    # Make demo.net older than demo.kicad_pcb by 60 seconds
    pcb_mtime = (proj / "demo.kicad_pcb").stat().st_mtime
    os.utime(proj / "demo.net", (pcb_mtime - 60, pcb_mtime - 60))
    rc = main(["review", str(proj), "--out", str(tmp_path / "out1"), "--json"])
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert any(f["rule"] == "RV002" for r in data["reports"] for f in r["findings"])

    # Multiple .kicad_pcb files raise RV001
    shutil.copy(DEMO_GOOD / "demo.kicad_pcb", proj / "other.kicad_pcb")
    os.utime(proj / "demo.net", (pcb_mtime + 10, pcb_mtime + 10))
    rc = main(["review", str(proj), "--out", str(tmp_path / "out2"), "--json"])
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert any(f["rule"] == "RV001" for r in data["reports"] for f in r["findings"])


def test_review_prefers_root_schematic_and_lints_all_guides_and_uppercase_pos(tmp_path, capsys):
    proj = tmp_path / "multi"
    _copy_good(proj)
    # Rename cpl.csv to UPPERCASE POS.CSV
    (proj / "cpl.csv").rename(proj / "BOARD_POS.CSV")
    # Add a second bad guide under docs/ and a sub-sheet schematic sorting before demo.kicad_sch
    (proj / "analog.kicad_sch").write_text("(kicad_sch)\n", encoding="utf-8")
    (proj / "demo.kicad_sch").write_text("(kicad_sch)\n", encoding="utf-8")
    (proj / "docs").mkdir()
    (proj / "docs/bringup-guide.md").write_text("# Bring-up\n1. Turn on the bench supply to power the board.\n", encoding="utf-8")
    # Also ensure --out == proj does NOT exclude guides!
    rc = main(["review", str(proj), "--out", str(proj), "--json"])
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert data["inputs"]["sch"] == "demo.kicad_sch"
    assert data["inputs"]["cpl"] == "BOARD_POS.CSV"
    assert len(data["inputs"]["guides"]) == 2
    assert any(f["rule"] == "GL005" for r in data["reports"] if r["check"] == "guide" for f in r["findings"])


def test_review_passes_pretty_libs_for_spec_without_pcb(tmp_path, capsys):
    proj = tmp_path / "libonly"
    proj.mkdir()
    (proj / "pinspec.toml").write_text(
        '[[part]]\nname = "dummy"\nfootprint = "dummy"\nsource = "test p.1"\nview = "top"\n'
        'pads = [{number = "1", x = -1.0, y = 0.0, w = 0.8, h = 0.8}, {number = "2", x = 1.0, y = 0.0, w = 0.8, h = 0.8}]\n',
        encoding="utf-8",
    )
    pretty = proj / "demo.pretty"
    pretty.mkdir()
    (pretty / "dummy.kicad_mod").write_text(
        '(footprint "dummy" (layer "F.Cu") '
        '(pad "1" smd rect (at -1 0) (size 0.8 0.8) (layers "F.Cu" "F.Mask" "F.Paste")) '
        '(pad "2" smd rect (at 1 0) (size 0.8 0.8) (layers "F.Cu" "F.Mask" "F.Paste")))\n',
        encoding="utf-8",
    )
    rc = main(["review", str(proj), "--out", str(tmp_path / "out"), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert data["inputs"].get("libs") == ["demo.pretty"]
    assert any(f["rule"] == "FP001" for r in data["reports"] for f in r["findings"])


def test_bringup_without_out_handles_errors_and_shows_warnings(tmp_path, capsys):
    # Empty rails -> BU001 error: must NOT raise KeyError and must NOT print a broken plan
    norail = tmp_path / "norail.net"
    norail.write_text("(export (version E) (components (comp (ref R1) (value 10k))) "
                      "(nets (net (code 1) (name SIG) (node (ref R1) (pin 1)))))\n", encoding="utf-8")
    rc = main(["bringup", str(norail)])
    out = capsys.readouterr()
    assert rc == 1 and "BU001" in out.out and "# Bring-up plan" not in out.out

    # Multiple grounds -> BU004 warning printed on stderr alongside plan on stdout
    twognd = tmp_path / "twognd.net"
    twognd.write_text(
        "(export (version E)"
        " (components (comp (ref R1) (value 10k)) (comp (ref R2) (value 10k)) (comp (ref R3) (value 10k)))"
        " (nets (net (code 1) (name +3V3) (node (ref R1) (pin 1)) (node (ref R3) (pin 1)))"
        "       (net (code 2) (name GND) (node (ref R1) (pin 2)) (node (ref R3) (pin 2)))"
        "       (net (code 3) (name AGND) (node (ref R2) (pin 1)) (node (ref R2) (pin 2)))))\n",
        encoding="utf-8",
    )
    rc = main(["bringup", str(twognd)])
    out = capsys.readouterr()
    assert rc == 0 and "# Bring-up plan" in out.out and "BU004" in out.err


def test_converge_cli_json_on_malformed_ledger(tmp_path, capsys):
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "convergence.toml").write_text("[review]\nname = 'x'\n", encoding="utf-8")
    rc = main(["converge", "gate", str(bad), "--json"])
    assert rc == 2
    data = json.loads(capsys.readouterr().out)
    assert data["check"] == "converge" and "fatal" in data


def test_l2_review_refuses_bringup_on_stale_subsheet_and_mismatched_sch_net(tmp_path, capsys):
    proj = tmp_path / "subproj"
    _copy_good(proj)
    # Add a hierarchical sub-sheet in a subfolder that is newer than demo.net
    sub = proj / "sheets"
    sub.mkdir()
    sub_sch = sub / "power.kicad_sch"
    sub_sch.write_text("(kicad_sch)\n", encoding="utf-8")
    t_now = sub_sch.stat().st_mtime
    os.utime(proj / "demo.net", (t_now - 30, t_now - 30))
    os.utime(proj / "demo.kicad_pcb", (t_now - 60, t_now - 60))
    out = tmp_path / "out_sub"
    rc = main(["review", str(proj), "--out", str(out), "--json"])
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert any(f["rule"] == "RV002" and "power.kicad_sch" in f["message"] for r in data["reports"] for f in r["findings"])
    # Rejected netlist must NOT produce bringup-plan.md or bringup-log.toml!
    assert not (out / "bringup-plan.md").exists() and not (out / "bringup-log.toml").exists()

    # No PCB present: mismatched sch vs net stem must emit RV002 and skip bringup
    nopcb = tmp_path / "nopcb"
    nopcb.mkdir()
    (nopcb / "alpha.kicad_sch").write_text("(kicad_sch)\n", encoding="utf-8")
    shutil.copy(DEMO_GOOD / "demo.net", nopcb / "beta.net")
    t2 = (nopcb / "beta.net").stat().st_mtime
    os.utime(nopcb / "alpha.kicad_sch", (t2 - 10, t2 - 10))
    out2 = tmp_path / "out_nopcb"
    rc2 = main(["review", str(nopcb), "--out", str(out2), "--json"])
    assert rc2 == 1
    data2 = json.loads(capsys.readouterr().out)
    assert any(f["rule"] == "RV002" for r in data2["reports"] for f in r["findings"])
    assert not (out2 / "bringup-plan.md").exists()


def test_l2_review_stale_cleanup_missing_dir_and_user_file_safety(tmp_path, capsys):
    # Missing project folder must return exit 2 WITHOUT creating --out
    ghost_out = tmp_path / "should_not_exist"
    rc0 = main(["review", str(tmp_path / "no_such_proj"), "--out", str(ghost_out), "--json"])
    assert rc0 == 2 and not ghost_out.exists()
    assert "fatal" in json.loads(capsys.readouterr().out)

    # Stale erc.json, drc.json, bringup-plan.md cleaned when --kicad omitted / bringup skipped
    proj = tmp_path / "proj"
    _copy_good(proj)
    out = tmp_path / "out"
    out.mkdir()
    (out / "erc.json").write_text('{"sheets": []}\n', encoding="utf-8")
    (out / "drc.json").write_text('{"violations": []}\n', encoding="utf-8")
    rc = main(["review", str(proj), "--out", str(out), "--json"])
    assert rc == 0
    capsys.readouterr()
    assert not (out / "erc.json").exists() and not (out / "drc.json").exists()

    # Non-pcbkit user file in --out == proj is preserved
    user_json = proj / "bom.json"
    user_json.write_text('{"my_custom_inventory": [1, 2, 3]}\n', encoding="utf-8")
    # Remove bom/cpl CSV so bom check doesn't overwrite bom.json
    (proj / "bom.csv").unlink()
    (proj / "cpl.csv").unlink()
    rc2 = main(["review", str(proj), "--out", str(proj), "--json"])
    assert rc2 == 0
    capsys.readouterr()
    assert user_json.exists() and "my_custom_inventory" in user_json.read_text(encoding="utf-8")


def test_l2_review_guide_discovery_ancestor_out_and_text_skipped(tmp_path, capsys):
    outer = tmp_path / "outer"
    proj = outer / "proj"
    _copy_good(proj)
    # Hand-written bringup-plan.md in project root (not generated header) must be linted!
    (proj / "bringup-plan.md").write_text("# Custom Bring-up\n1. Turn on bench supply.\n", encoding="utf-8")
    # --out is an ANCESTOR of proj -> must NOT skip guides in proj!
    rc = main(["review", str(proj), "--out", str(outer)])
    assert rc == 1
    out_txt = capsys.readouterr().out
    assert "Skipped checks:" in out_txt and "KiCad ERC/DRC was not run" in out_txt
    assert "bringup-plan.md" in (outer / "summary.md").read_text(encoding="utf-8")

    # --out docs must still lint hand-written guides inside docs/
    docs = proj / "docs"
    docs.mkdir()
    (docs / "hand-guide.md").write_text("# Hand guide\n1. Turn on power.\n", encoding="utf-8")
    rc2 = main(["review", str(proj), "--out", str(docs), "--json"])
    assert rc2 == 1
    data2 = json.loads(capsys.readouterr().out)
    assert any("hand-guide.md" in g for g in data2["inputs"]["guides"])


def test_l2_cli_validation_json_gate_netlist_and_multi_pinspec_dedup(tmp_path, capsys):
    # Invalid --tol and --stencil-mm emit JSON exit 2
    for bad_argv in (
        ["bom", "--pcb", "x.kicad_pcb", "--bom", "b.csv", "--tol", "-0.5", "--json"],
        ["bom", "--pcb", "x.kicad_pcb", "--bom", "b.csv", "--tol", "nan", "--json"],
        ["footprint", "--pcb", "x.kicad_pcb", "--stencil-mm", "nan", "--json"],
        ["review", str(DEMO_GOOD), "--stencil-mm", "-0.1", "--json"],
    ):
        rc = main(bad_argv)
        assert rc == 2
        assert "fatal" in json.loads(capsys.readouterr().out)

    # gate without --netlist or --allow-no-netlist fails closed with JSON exit 2
    rc_g = main(["gate", "missing.toml", "--phase", "6", "--json"])
    assert rc_g == 2
    assert "--netlist" in json.loads(capsys.readouterr().out)["fatal"]

    # duplicate --cmd name reports clear error
    rc_dup = main(["converge", "run", str(tmp_path), "--loop", "1", "--round", "blind",
                   "--cmd", "gpt=echo a", "--cmd", "gpt=echo b", "--json"])
    assert rc_dup == 2
    assert "duplicate --cmd" in json.loads(capsys.readouterr().out)["fatal"]

    # Multiple pinspec*.toml files deduplicate board-wide FP007/FP010-FP019 findings
    proj = tmp_path / "mp"
    _copy_good(proj)
    shutil.copy(proj / "pinspec.toml", proj / "pinspec-extra.toml")
    rc_m = main(["review", str(proj), "--out", str(tmp_path / "out_mp"), "--json"])
    assert rc_m == 0
    data_m = json.loads(capsys.readouterr().out)
    fp_rep = next(r for r in data_m["reports"] if r["check"] == "footprint")
    fp16 = [f for f in fp_rep["findings"] if f["rule"] == "FP016"]
    assert len(fp16) <= 1 and fp_rep["summary"].get("board")


def test_l2_fp002_180_rotation_offset_enforced_in_bom():
    from pcbkit.checks import bom
    r_bad = bom.run(str(DEMO_GOOD / "demo.kicad_pcb"), str(DEMO_GOOD / "bom.csv"),
                    str(DEMO_GOOD / "cpl.csv"), expected_rot_offsets={"Y1": 180.0})
    assert any(f.rule == "CPL006" and f.severity == "error" and f.ref == "Y1" for f in r_bad.findings)
    r_ok = bom.run(str(DEMO_GOOD / "demo.kicad_pcb"), str(DEMO_GOOD / "bom.csv"),
                   str(DEMO_GOOD / "cpl.csv"), expected_rot_offsets={"Y1": 0.0})
    assert not any(f.rule == "CPL006" and f.ref == "Y1" for f in r_ok.findings)


def test_l2_netlist_rejects_duplicate_components_or_nets_sections(tmp_path):
    import pytest
    from pcbkit import netlist
    dup_nets = tmp_path / "dup.net"
    dup_nets.write_text(
        '(export (version "E")'
        ' (components (comp (ref "R1") (value "10k")))'
        ' (nets (net (code "1") (name "GND") (node (ref "R1") (pin "1"))))'
        ' (nets (net (code "2") (name "VCC") (node (ref "R1") (pin "2")))))'
    )
    with pytest.raises(ValueError, match="appears more than once|duplicate"):
        netlist.from_kicad_netlist(dup_nets)


def test_l3_review_ambiguity_stale_pcb_and_mismatched_sch_block_bringup(tmp_path, capsys):
    # 1. Multiple boards WITH a netlist matching alphabetically first board -> RV001 MUST block bringup
    proj = tmp_path / "amb_pcb"
    _copy_good(proj)
    shutil.copy(DEMO_GOOD / "demo.kicad_pcb", proj / "zebra.kicad_pcb")
    out1 = tmp_path / "out1"
    rc1 = main(["review", str(proj), "--out", str(out1), "--json"])
    assert rc1 == 1
    data1 = json.loads(capsys.readouterr().out)
    assert any(f["rule"] == "RV001" for r in data1["reports"] for f in r["findings"])
    assert not (out1 / "bringup-plan.md").exists() and not (out1 / "bringup-log.toml").exists()

    # 2. Multiple netlists even when <board>.net exists -> RV001 MUST block bringup
    proj2 = tmp_path / "amb_net"
    _copy_good(proj2)
    shutil.copy(DEMO_GOOD / "demo.net", proj2 / "old_rev.net")
    out2 = tmp_path / "out2"
    rc2 = main(["review", str(proj2), "--out", str(out2), "--json"])
    assert rc2 == 1
    data2 = json.loads(capsys.readouterr().out)
    assert any(f["rule"] == "RV001" for r in data2["reports"] for f in r["findings"])
    assert not (out2 / "bringup-plan.md").exists()

    # 3. PCB older than schematic (even when netlist is fresh) -> RV002 MUST fire and skip bringup
    proj3 = tmp_path / "stale_pcb"
    _copy_good(proj3)
    sch = proj3 / "demo.kicad_sch"
    sch.write_text("(kicad_sch)\n", encoding="utf-8")
    t_now = sch.stat().st_mtime
    os.utime(proj3 / "demo.net", (t_now + 5, t_now + 5))
    os.utime(proj3 / "demo.kicad_pcb", (t_now - 60, t_now - 60))
    out3 = tmp_path / "out3"
    rc3 = main(["review", str(proj3), "--out", str(out3), "--json"])
    assert rc3 == 1
    data3 = json.loads(capsys.readouterr().out)
    assert any(f["rule"] == "RV002" and "older than schematic" in f["message"] for r in data3["reports"] for f in r["findings"])
    assert not (out3 / "bringup-plan.md").exists()

    # 4. Sole unrelated schematic alongside matching board and netlist -> RV002 MUST fire
    proj4 = tmp_path / "wrong_sch"
    _copy_good(proj4)
    wsch = proj4 / "other_board.kicad_sch"
    wsch.write_text("(kicad_sch)\n", encoding="utf-8")
    t4 = (proj4 / "demo.kicad_pcb").stat().st_mtime
    os.utime(wsch, (t4 - 10, t4 - 10))
    out4 = tmp_path / "out4"
    rc4 = main(["review", str(proj4), "--out", str(out4), "--json"])
    assert rc4 == 1
    data4 = json.loads(capsys.readouterr().out)
    assert any(f["rule"] == "RV002" and "other_board.kicad_sch" in f["message"] for r in data4["reports"] for f in r["findings"])


def test_l3_review_ownership_safety_docs_subdir_and_token_matching(tmp_path, capsys):
    # 1. Nothing-to-check must NOT delete unrelated files in --out
    empty = tmp_path / "empty"
    empty.mkdir()
    out_u = tmp_path / "user_out"
    out_u.mkdir()
    user_bom = out_u / "bom.json"
    user_bom.write_text('{"$schema": "https://cyclonedx.org/schema", "components": []}\n', encoding="utf-8")
    rc0 = main(["review", str(empty), "--out", str(out_u), "--json"])
    assert rc0 == 2
    capsys.readouterr()
    assert user_bom.exists()

    # 2. --out docs/sub keeps guides under docs/sub, ignores BUILD.md & purpose.csv, records stencil_mm & hashes
    proj = tmp_path / "docs_sub"
    _copy_good(proj)
    (proj / "BUILD.md").write_text("# Build instructions\nRun cmake.\n", encoding="utf-8")
    (proj / "purpose.csv").write_text("col1,col2\na,b\n", encoding="utf-8")
    sub = proj / "docs" / "assembly"
    sub.mkdir(parents=True)
    (sub / "hand-guide.md").write_text("# Hand guide\n1. Turn on power.\n", encoding="utf-8")
    rc = main(["review", str(proj), "--out", str(sub), "--json"])
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert "docs/assembly/hand-guide.md" in data["inputs"]["guides"]
    assert "BUILD.md" not in data["inputs"]["guides"]
    assert data["inputs"]["cpl"] == "cpl.csv"
    assert data["inputs"]["stencil_mm"] == 0.12 and "demo.kicad_pcb" in data["input_hashes"]

    # 3. Handwritten bringup-plan.md inside --out is NEVER deleted or overwritten (exit 2)
    sub2 = proj / "docs" / "manual"
    sub2.mkdir(parents=True)
    hand_plan = sub2 / "bringup-plan.md"
    hand_plan.write_text("# Bring-up plan (handwritten)\n1. Turn on power.\n", encoding="utf-8")
    rc_hp = main(["review", str(proj), "--out", str(sub2), "--json"])
    assert rc_hp == 2
    assert "refusing to overwrite" in json.loads(capsys.readouterr().out)["fatal"]
    assert hand_plan.exists() and "handwritten" in hand_plan.read_text(encoding="utf-8")

    # 4. Refuses to overwrite unrelated user bom.json (CycloneDX $schema) in --out
    proj2 = tmp_path / "clobber"
    _copy_good(proj2)
    out2 = tmp_path / "out_clobber"
    out2.mkdir()
    (out2 / "bom.json").write_text('{"$schema": "https://cyclonedx.org/schema", "components": []}\n', encoding="utf-8")
    rc2 = main(["review", str(proj2), "--out", str(out2), "--json"])
    assert rc2 == 2
    assert "refusing to overwrite" in json.loads(capsys.readouterr().out)["fatal"]
    assert "cyclonedx" in (out2 / "bom.json").read_text(encoding="utf-8")


def test_l3_multi_pinspec_fp002_rot_offset_and_cli_validation(tmp_path, capsys):
    # Multi-pinspec FP002 rotation_offset_deg must pass unprefixed ref to bom.run
    proj = tmp_path / "mp_rot"
    _copy_good(proj)
    # Create a second spec with Y1 rotated 180 deg from demo.kicad_pcb (origin-centred 4-pad SMD)
    spec_text = (proj / "pinspec.toml").read_text(encoding="utf-8")
    # Flip Y1 x,y signs -> pure 180 deg rotation -> FP002 warning with rotation_offset_deg = 180
    import re as _re
    rot_spec = _re.sub(r"x\s*=\s*(-?[\d.]+)", lambda m: f"x = {-float(m.group(1)):g}", spec_text)
    rot_spec = _re.sub(r"y\s*=\s*(-?[\d.]+)", lambda m: f"y = {-float(m.group(1)):g}", rot_spec)
    # Keep only Y1 in the second spec so U1 stays clean in pinspec.toml
    y1_part = rot_spec.split("[[part]]")[1]
    (proj / "pinspec-rot.toml").write_text("[[part]]" + y1_part, encoding="utf-8")
    rc = main(["review", str(proj), "--out", str(tmp_path / "out_rot"), "--json"])
    data = json.loads(capsys.readouterr().out)
    bom_rep = next(r for r in data["reports"] if r["check"] == "bom")
    assert rc == 1
    assert any(f["rule"] == "CPL006" and f["ref"] == "Y1" for f in bom_rep["findings"])

    # CLI validation: invalid --phase, --timeout, --jobs, and whitespace-padded duplicate --cmd
    for bad_argv in (
        ["gate", "x.toml", "--phase", "-1", "--allow-no-netlist", "--json"],
        ["gate", "x.toml", "--phase", "11", "--allow-no-netlist", "--json"],
        ["converge", "run", str(tmp_path), "--loop", "1", "--round", "blind", "--cmd", "gpt=echo a", "--timeout", "nan", "--json"],
        ["converge", "run", str(tmp_path), "--loop", "1", "--round", "blind", "--cmd", "gpt=echo a", "--jobs", "0", "--json"],
        ["converge", "run", str(tmp_path), "--loop", "1", "--round", "blind", "--cmd", "gpt=echo a", "--cmd", " gpt =echo b", "--json"],
    ):
        rc_b = main(bad_argv)
        assert rc_b == 2
        assert "fatal" in json.loads(capsys.readouterr().out)

