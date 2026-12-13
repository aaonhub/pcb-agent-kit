import json
import tomllib

import pytest

from conftest import DEMO
from pcbkit.checks import bringup


def _toml(v):
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k} = {_toml(x)}" for k, x in v.items()) + " }"
    return json.dumps(v, ensure_ascii=False) if isinstance(v, str) else repr(v)


def good_reading(c: dict, rail_ohms: float = 2000.0) -> str:
    """A reading that satisfies the check's limits (including Gate 5C cross-checks)."""
    lim = c.get("limit", {})
    if c.get("cross"):
        cr = c["cross"]
        rt, rb = cr["rt"], cr["rb"]
        r_l = 1.0 / (1.0 / rail_ohms - 1.0 / (rt + rb))
        val = (rb * (rt + r_l)) / (rb + rt + r_l) if cr["leg"] == "gnd" else (rt * (rb + r_l)) / (rt + rb + r_l)
        return f"{val:.1f} Ω"
    if c.get("bench_mode") == "ocv_window":
        return "3.75 V"
    if c.get("phase") == 8 and c.get("item", "").startswith(("Battery lead polarity", "Cell polarity")):
        return "3.75 V"
    if "v_abs_max" in lim:
        return "0.01 V"
    if "v_min" in lim:
        if c.get("phase") == 8 and c.get("item", "").startswith("First real cell") and " -> " not in c.get("item", ""):
            return "3.70 V"
        return f"{(lim['v_min'] + lim['v_max']) / 2:.3f} V"
    if "v_explain_below" in lim:
        return "0.52 V"
    if "i_min" in lim or "i_max" in lim:
        lo = lim.get("i_min", 0.0)
        hi = lim.get("i_max", 10.0)
        val = (lo + hi) / 2 if hi < 0.1 else max(lo * 2, 0.05)
        return f"{val:.6g} A"
    if "t_max" in lim:
        return "28.0 °C"
    if "max_ohms" in lim:
        lo = lim.get("min_ohms", 0)
        return f"{(lo + lim['max_ohms']) / 2 if lo else lim['max_ohms'] * 0.5:.2f} Ω"
    if "min_ohms" in lim:
        return f"{max(lim['min_ohms'] * 2, lim.get('explain_below', 0) * 2):.0f} Ω"
    if c.get("measure") or c.get("bench"):
        unit = c.get("unit") or "V"
        return f"1.00 {unit}" if unit != "ohm" else "1000 Ω"
    return "seen: all match, photo 12"


def changed_netlist(tmp_path):
    """The good demo with the divider bottom resistor changed: a different plan."""
    text = (DEMO / "good/demo.net").read_text().replace('(ref "R4") (value "20k")', '(ref "R4") (value "33k")')
    path = tmp_path / "changed.net"
    path.write_text(text)
    return str(path)


def make_log(tmp_path, mutate=None, rework="", extra="", board_over=None):
    bringup.run(str(DEMO / "good/demo.net"), str(tmp_path), title="demo")
    data = tomllib.loads((tmp_path / "bringup-log.toml").read_text())
    board = {**data["board"], "revision": "A", "serial": "001", "operator": "Sam", **(board_over or {})}
    out = ["[board]\n" + "".join(f"{k} = {_toml(v)}\n" for k, v in board.items())]
    for c in data["check"]:
        c = dict(c, result="PASS", actual=good_reading(c))
        if c.get("bench"):
            c["bench_expected"] = "3.0 to 4.20 V" if c.get("bench_mode") == "ocv_window" else c["actual"]
        if c.get("need_note"):
            c["note"] = "all rails/polarities verified per schematic, reverse reading > 10 kΩ"
        if mutate:
            mutate(c)
        out.append("[[check]]\n" + "".join(f"{k} = {_toml(v)}\n" for k, v in c.items()))
    path = tmp_path / "filled.toml"
    path.write_text("\n".join(out) + extra + rework)
    return str(path)


def rules(r):
    return {f.rule for f in r.findings if f.severity == "error"}


def test_fresh_log_stops(tmp_path):
    bringup.run(str(DEMO / "good/demo.net"), str(tmp_path), title="demo")
    r = bringup.gate(str(tmp_path / "bringup-log.toml"), 6)
    assert r.summary["verdict"] == "STOP"
    assert rules(r) == {"GATE02", "GATE08"}


def test_all_pass_is_complete_not_go(tmp_path):
    r = bringup.gate(make_log(tmp_path), 6)
    assert r.count("error") == 0, [f.message for f in r.findings]
    assert r.summary["verdict"] == "CHECKLIST COMPLETE"
    assert "authorizes power" in r.summary["meaning"]


def test_netlist_match(tmp_path):
    path = make_log(tmp_path)
    assert "GATE11" not in rules(bringup.gate(path, 6, str(DEMO / "good/demo.net")))
    assert "GATE11" in rules(bringup.gate(path, 6, changed_netlist(tmp_path)))


def test_failure_stops(tmp_path):
    def fail_fb(c):
        if c["id"].startswith("5C"):
            c["result"], c["actual"] = "FAIL", "0.3 Ω"
    r = bringup.gate(make_log(tmp_path, fail_fb), 6)
    assert r.summary["verdict"] == "STOP" and "GATE01" in rules(r)


def test_later_phase_failure_still_stops(tmp_path):
    def fail(c):
        if c["phase"] == 7:
            c["result"] = "FAIL"
    assert "GATE01" in rules(bringup.gate(make_log(tmp_path, fail), 6))


@pytest.mark.parametrize("actual", ["", "x", "ok", "PASS", "fine"])
def test_measured_pass_needs_a_number(tmp_path, actual):
    def blank(c):
        if c["id"] == "5A-02":
            c["actual"] = actual
    assert "GATE04" in rules(bringup.gate(make_log(tmp_path, blank), 6))


def test_visual_critical_pass_needs_description(tmp_path):
    def blank(c):
        if c["id"] == "2-01":
            c["actual"] = "ok"
    assert "GATE04" in rules(bringup.gate(make_log(tmp_path, blank), 6))


@pytest.mark.parametrize("cid,actual", [("5A-02", "0 Ω"), ("5A-02", "3 Ω"), ("5A-01", "-0.4 V"), ("0B-01", "200 kΩ")])
def test_reading_outside_limit_is_not_a_pass(tmp_path, cid, actual):
    def bad(c):
        if c["id"] == cid:
            c["actual"] = actual
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, bad), 6))


def test_low_reading_needs_explanation(tmp_path):
    def low(c):
        if c["id"] == "5A-02":
            c["actual"] = "400 Ω"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, low), 6))

    def explained(c):
        if c["id"] == "5A-02":
            c["actual"], c["note"] = "400 Ω", "LED string load; known-good board reads 410 Ω"
    assert "GATE10" not in rules(bringup.gate(make_log(tmp_path, explained), 6))


def test_open_reads_as_infinity():
    assert bringup.reading("OL") == float("inf")
    assert bringup.reading("4.7 kΩ") == pytest.approx(4700)
    assert bringup.reading("1.2 MΩ") == pytest.approx(1.2e6)
    assert bringup.reading("-0,02 V") == pytest.approx(-0.02)
    assert bringup.reading("ok") is None
    assert bringup.reading("1,000 Ω") is None   # locale-ambiguous: 1000 or 1.000


def test_bench_expected_required_and_compared(tmp_path):
    def empty(c):
        if c["id"] == "5C-01":
            c["bench_expected"] = ""
    assert "GATE09" in rules(bringup.gate(make_log(tmp_path, empty), 6))

    def off(c):
        if c["id"] == "5C-01":
            c["bench_expected"], c["actual"] = "18 kΩ", "15.5 kΩ"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, off), 6))


def test_open_bottom_divider_reading_fails_the_limit(tmp_path):
    # demo divider: Rt 100k, Rb 20k. An open bottom reads Rt + R_L (> 100 kΩ) on FB->GND.
    def open_bottom(c):
        if c["id"] == "5C-01":
            c["actual"] = c["bench_expected"] = "150 kΩ"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, open_bottom), 6))


def test_na_needs_note(tmp_path):
    def na(c):
        if c["id"] == "0-04":
            c["result"], c["note"] = "NA", ""
    assert "GATE03" in rules(bringup.gate(make_log(tmp_path, na), 6))


def test_critical_na_needs_second_person(tmp_path):
    # Non-waivable safety checks (5A shorts, 5C feedback, 2-01 polarity) cannot be NA even with a second person.
    def na_short(c):
        if c["id"] == "5A-02":
            c["result"], c["note"], c["na_approved_by"] = "NA", "not fitted", "Alex"
    assert "GATE03" in rules(bringup.gate(make_log(tmp_path, na_short), 6))

    # Waivable critical checks (e.g. Phase 6 live rail or Phase 7 subsystem) still need a second named person and risk_accepted.
    def na_waivable(c, who=None, risk="optional secondary rail unpopulated; no downstream loads powered"):
        if c["id"] == "6-08":
            c["result"], c["note"] = "NA", "optional secondary rail not populated on this rev"
            if who:
                c["na_approved_by"] = who
            if risk is not None:
                c["risk_accepted"] = risk
    assert "GATE03" in rules(bringup.gate(make_log(tmp_path, na_waivable), 7))
    assert "GATE03" in rules(bringup.gate(make_log(tmp_path, lambda c: na_waivable(c, "sam")), 7))
    assert "GATE03" in rules(bringup.gate(make_log(tmp_path, lambda c: na_waivable(c, "Alex", risk=None)), 7))
    assert "GATE03" not in rules(bringup.gate(make_log(tmp_path, lambda c: na_waivable(c, "Alex")), 7))


def test_all_na_cannot_complete(tmp_path):
    def na(c):
        c["result"], c["note"], c["actual"] = "NA", "skipped", ""
    r = bringup.gate(make_log(tmp_path, na), 6)
    assert r.summary["verdict"] == "STOP" and "GATE03" in rules(r)


def test_rework_must_be_rechecked(tmp_path):
    rework = '\n[[rework]]\nwhat = "cleared bridge on U2"\nafter_phase = 5\nrechecked = false\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=rework), 6))


def test_rework_rechecked_must_be_boolean(tmp_path):
    rework = '\n[[rework]]\nwhat = "cleared bridge on U2"\nafter_phase = 5\nrechecked = "true"\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=rework), 6))


def test_rework_must_list_rail_checks(tmp_path):
    part = '\n[[rework]]\nwhat = "U2"\nafter_phase = 5\nrechecked = true\nrechecked_ids = ["5A-02"]\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=part), 6))
    path = make_log(tmp_path)
    data = tomllib.loads(open(path).read())
    ids_5ab = [c["id"] for c in data["check"] if c.get("gate") in ("5A", "5B") and c.get("critical")]
    miss_5c = f'\n[[rework]]\nwhat = "U2"\nafter_phase = 5\nrechecked = true\nrechecked_ids = {json.dumps(ids_5ab)}\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=miss_5c), 6))
    ids = [c["id"] for c in data["check"] if c.get("gate") in ("5A", "5B", "5C") and c.get("critical")]
    no_rr = f'\n[[rework]]\nwhat = "U2"\nafter_phase = 5\nrechecked = true\nrechecked_ids = {json.dumps(ids)}\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=no_rr), 6))
    rr_map = {c["id"]: c["actual"] for c in data["check"] if c["id"] in ids}
    full = (f'\n[[rework]]\nwhat = "U2"\nafter_phase = 5\nrechecked = true\nrechecked_ids = {json.dumps(ids)}\n'
            f'rechecked_readings = {_toml(rr_map)}\n')
    assert "GATE05" not in rules(bringup.gate(make_log(tmp_path, rework=full), 6))


def test_empty_log_stops(tmp_path):
    path = tmp_path / "empty.toml"
    path.write_text('[board]\nname = "x"\nrevision = "A"\nserial = "1"\noperator = "Sam"\n')
    r = bringup.gate(str(path), 6)
    assert r.summary["verdict"] == "STOP" and "GATE06" in rules(r)


@pytest.mark.parametrize("field,value", [("phase", 99), ("expected", "anything"), ("critical", False),
                                         ("limit", {"min_ohms": 0.0})])
def test_edited_plan_stops(tmp_path, field, value):
    def edit(c):
        if c["id"] == "5A-02":
            c[field] = value
    assert "GATE07" in rules(bringup.gate(make_log(tmp_path, edit), 6))


def test_extra_checks_allowed_and_gated(tmp_path):
    ok = '\n[[extra]]\nid = "X-01"\nphase = 5\nitem = "load switch node"\nexpected = "> 1 kΩ"\nactual = "12 kΩ"\nresult = "PASS"\n'
    r = bringup.gate(make_log(tmp_path, extra=ok), 6)
    assert r.count("error") == 0
    bad = ok.replace('"PASS"', '"OPEN"')
    assert "GATE02" in rules(bringup.gate(make_log(tmp_path, extra=bad), 6))


@pytest.mark.parametrize("missing", ["serial", "operator", "revision"])
def test_phase5_needs_board_identity(tmp_path, missing):
    r = bringup.gate(make_log(tmp_path, board_over={missing: ""}), 5)
    assert "GATE08" in rules(r)


@pytest.mark.parametrize("text", ['result = "MAYBE"', 'actual = 3.3', 'phase = "6"', 'limit = "x"'])
def test_schema_errors_cannot_run(tmp_path, text):
    path = tmp_path / "bad.toml"
    path.write_text(f'[board]\nname = "x"\n[[check]]\nid = "A-01"\nphase = 5\n{text}\n')
    with pytest.raises(ValueError):
        bringup.gate(str(path), 6)


def test_bad_phase_cannot_run(tmp_path):
    with pytest.raises(ValueError):
        bringup.gate(make_log(tmp_path), 42)


def test_rerun_keeps_existing_log(tmp_path):
    bringup.run(str(DEMO / "good/demo.net"), str(tmp_path), title="demo")
    log = tmp_path / "bringup-log.toml"
    log.write_text(log.read_text() + "\n# my readings\n")
    r = bringup.run(str(DEMO / "good/demo.net"), str(tmp_path), title="demo")
    assert "# my readings" in log.read_text()
    assert "BU003" in {f.rule for f in r.findings} and r.count("error") == 0


def test_rerun_with_changed_plan_refuses(tmp_path):
    bringup.run(str(DEMO / "good/demo.net"), str(tmp_path), title="demo")
    plan_before = (tmp_path / "bringup-plan.md").read_text()
    r = bringup.run(changed_netlist(tmp_path), str(tmp_path), title="demo")
    assert "BU003" in rules(r)
    assert (tmp_path / "bringup-plan.md").read_text() == plan_before


def test_force_archives_old_log(tmp_path):
    bringup.run(str(DEMO / "good/demo.net"), str(tmp_path), title="demo")
    bringup.run(changed_netlist(tmp_path), str(tmp_path), title="demo", force=True)
    assert list(tmp_path.glob("bringup-log.*.toml"))


def test_high_voltage_board_refused(tmp_path):
    net = tmp_path / "hv.net"
    net.write_text('(export (version "E") (components (comp (ref "C1") (value "1u")) (comp (ref "C2") (value "1u")))'
                   ' (nets (net (code "1") (name "+120V") (node (ref "C1") (pin "1")) (node (ref "C2") (pin "1")))'
                   ' (net (code "2") (name "GND") (node (ref "C1") (pin "2")) (node (ref "C2") (pin "2")))))')
    r = bringup.run(str(net), str(tmp_path / "out"), title="hv")
    assert "BU006" in rules(r) and not (tmp_path / "out" / "bringup-log.toml").exists()


def test_markdown_cells_escaped():
    md = bringup.render_markdown([{"id": "X", "phase": 5, "item": "a | b", "how": "x\ny", "expected": "e"}], "t")
    assert "a \\| b" in md and "x<br>y" in md


def test_dead_check_is_a_voltage_limit():
    from pcbkit.netlist import load
    from pcbkit.analysis import analyze
    checks = bringup.plan(analyze(load(str(DEMO / "good/demo.net")).fitted()))
    dead = next(c for c in checks if c["gate"] == "5A" and "dead" in c["item"])
    assert dead["limit"] == {"v_abs_max": 0.1}


def test_phase6_order():
    from pcbkit.netlist import load
    from pcbkit.analysis import analyze
    items = [c["item"] for c in bringup.plan(analyze(load(str(DEMO / "good/demo.net")).fitted())) if c["phase"] == 6]
    idx = {k: next(i for i, it in enumerate(items) if it.startswith(k)) for k in
           ("PSU voltage", "Current limit", "Over-voltage", "Instrument", "Stop rule", "Leads connected", "Idle current")}
    assert list(idx.values()) == sorted(idx.values())
