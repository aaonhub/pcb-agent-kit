"""The demo boards: the good one is clean, the buggy one trips exactly the planted rules."""
import importlib.util
import subprocess
import sys

import pytest

from conftest import DEMO, ROOT
from pcbkit.checks import bom, bringup, footprint, guide_lint, netlint


def rules(report, severity=("error", "warning")):
    return sorted({f.rule for f in report.findings if f.severity in severity})


def test_generator_matches_committed_files(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("gen_demo", ROOT / "tools" / "gen_demo.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    monkeypatch.setattr(gen, "OUT", tmp_path)
    gen.main()
    for variant in ("good", "buggy"):
        for name in ("demo.kicad_pcb", "demo.net", "bom.csv", "cpl.csv", "pinspec.toml"):
            assert (tmp_path / variant / name).read_text() == (DEMO / variant / name).read_text(), (variant, name)


@pytest.mark.parametrize("variant", ["good", "buggy"])
def test_board_netlist_agree(variant):
    from pcbkit import netlist
    a = netlist.load(DEMO / variant / "demo.kicad_pcb")
    b = netlist.load(DEMO / variant / "demo.net")
    assert set(a.components) == set(b.components)
    assert {k: sorted((n.ref, n.pin) for n in v) for k, v in a.nets.items()} == \
           {k: sorted((n.ref, n.pin) for n in v) for k, v in b.nets.items()}


def test_footprint_good():
    r = footprint.run(str(DEMO / "good/demo.kicad_pcb"), str(DEMO / "good/pinspec.toml"), [])
    assert r.count("error") == 0 and r.count("warning") == 0


def test_footprint_buggy_names_the_mirror():
    r = footprint.run(str(DEMO / "buggy/demo.kicad_pcb"), str(DEMO / "buggy/pinspec.toml"), [])
    errs = [f for f in r.findings if f.severity == "error"]
    assert [f.rule for f in errs] == ["FP002"]
    assert errs[0].ref.startswith("Y1")
    assert "mirrored top-bottom" in errs[0].hint and "bottom-view" in errs[0].hint


def test_bom_good():
    r = bom.run(str(DEMO / "good/demo.kicad_pcb"), str(DEMO / "good/bom.csv"), str(DEMO / "good/cpl.csv"))
    assert r.count("error") == 0
    assert rules(r) == ["CPL007"]


def test_bom_buggy():
    r = bom.run(str(DEMO / "buggy/demo.kicad_pcb"), str(DEMO / "buggy/bom.csv"), str(DEMO / "buggy/cpl.csv"))
    assert rules(r, ("error",)) == ["BOM003", "BOM005", "BOM007", "BOM009", "CPL004", "CPL006"]
    by_rule = {f.rule: f for f in r.findings}
    assert by_rule["BOM003"].ref == "R9"
    assert by_rule["BOM005"].ref == "R3"
    assert by_rule["CPL004"].ref == "C4"
    assert by_rule["CPL006"].ref == "U1"


def test_netlint_good():
    r = netlint.run(str(DEMO / "good/demo.net"))
    assert r.count("error") == 0 and r.count("warning") == 0


def test_netlint_buggy():
    r = netlint.run(str(DEMO / "buggy/demo.net"))
    errs = sorted((f.rule, f.ref) for f in r.findings if f.severity == "error")
    assert errs == [("NL002", "U1"), ("NL002", "U2"), ("NL012", "U1")]
    assert "NL005" in rules(r)
    nl012 = next(f for f in r.findings if f.rule == "NL012")
    assert "R6" in nl012.message and "+3V3" in nl012.message


def test_guides():
    assert rules(guide_lint.run(str(DEMO / "good/assembly-guide.md"))) == []
    bad = rules(guide_lint.run(str(DEMO / "buggy/assembly-guide.md")))
    for rule in ("GL001", "GL003", "GL005", "GL009", "GL012", "GL014"):
        assert rule in bad


def test_bringup_plan_has_feedback_cold_check(tmp_path):
    rep = bringup.run(str(DEMO / "good/demo.net"), str(tmp_path), title="demo")
    plan = (tmp_path / "bringup-plan.md").read_text()
    assert "LDO_FB" in plan and "16.7 kΩ" in plan and "20 kΩ" in plan
    assert "CC1" in plan and "5.1" in plan
    assert (tmp_path / "bringup-log.toml").exists()
    assert rep.count("error") == 0


def test_cli_review_exit_codes(tmp_path):
    def run(variant):
        return subprocess.run([sys.executable, "-m", "pcbkit", "review", str(DEMO / variant), "--out",
                               str(tmp_path / variant), "-q"], cwd=ROOT, capture_output=True, text=True)
    assert run("good").returncode == 0
    bad = run("buggy")
    assert bad.returncode == 1
    summary = (tmp_path / "buggy" / "summary.md").read_text()
    for check in ("footprint", "bom", "netlint", "bringup", "guide"):
        assert f"| {check} |" in summary


def test_bottom_side_footprint_matches_top_view_spec(tmp_path):
    """KiCad stores a flipped footprint's pads with Y negated and 180° added (checked against pcbnew 9)."""
    import re
    text = (DEMO / "good/demo.kicad_pcb").read_text()
    start = text.index('(footprint "demo:Oscillator_SMD_2520')
    end = text.index("\n  )", start)
    block = text[start:end]
    flipped = block.replace('(layer "F.Cu")', '(layer "B.Cu")').replace("(at 130.0 108.0 0)", "(at 130.0 108.0 180)")
    flipped = re.sub(r"\(at (-?[\d.]+) (-?[\d.]+) 0\) \(size",
                     lambda m: f"(at {m.group(1)} {-float(m.group(2)):g} 180) (size", flipped)
    flipped = flipped.replace('"F.Cu" "F.Paste" "F.Mask"', '"B.Cu" "B.Paste" "B.Mask"').replace('"F.', '"B.')
    assert flipped != block
    board = tmp_path / "flipped.kicad_pcb"
    board.write_text(text[:start] + flipped + text[end:])
    r = footprint.run(str(board), str(DEMO / "good/pinspec.toml"), [])
    assert r.count("error") == 0, r.to_text()
