"""Regression tests for Area A (bringup & gate) loop-1 triage fixes."""
from __future__ import annotations

import json
import math
import tomllib
from pathlib import Path

import pytest

from conftest import DEMO
from pcbkit.analysis import analyze
from pcbkit.checks import bringup, guide_lint
from pcbkit.netlist import Component, Netlist, Node
from tests.test_gate import good_reading, make_log, rules

P, PI, PO = "passive", "power_in", "power_out"


def _make(parts: dict, dnp: tuple = (), lib: dict | None = None) -> Netlist:
    comps, nets = {}, {}
    for ref, (value, pins) in parts.items():
        comps[ref] = Component(ref, value, dnp=ref in dnp, lib=(lib or {}).get(ref, ""))
        for pin, (net, fn, typ) in pins.items():
            nets.setdefault(net, []).append(Node(ref, pin, fn, typ))
    return Netlist("inline", comps, nets)


def _r(a, b, value="100k"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def _c(a, b="GND", value="10uF"):
    return (value, {"1": (a, "", P), "2": (b, "", P)})


def _write_net(tmp_path: Path, name: str, nl: Netlist) -> Path:
    comps = []
    for ref, c in nl.components.items():
        dnp = ' (property (name "DNP") (value "yes"))' if c.dnp else ""
        comps.append(f'(comp (ref "{ref}") (value "{c.value}"){dnp})')
    nets = []
    for idx, (net, nodes) in enumerate(nl.nets.items(), 1):
        ns = " ".join(f'(node (ref "{n.ref}") (pin "{n.pin}") (pinfunction "{n.pinfunction}") (pintype "{n.pintype}"))' for n in nodes)
        nets.append(f'(net (code "{idx}") (name "{net}") {ns})')
    p = tmp_path / name
    p.write_text(f'(export (version "E") (components {" ".join(comps)}) (nets {" ".join(nets)}))', encoding="utf-8")
    return p


def _log_from_checks(tmp_path: Path, checks: list[dict], mutate=None, extra="", rework="", board_over=None) -> str:
    txt = bringup.render_toml(checks, "inline")
    data = tomllib.loads(txt)
    board = {**data["board"], "revision": "A", "serial": "S1", "operator": "Sam", **(board_over or {})}
    out = ["[board]\n" + "".join(f"{k} = {bringup._toml_val(v)}\n" for k, v in board.items())]
    for c in data["check"]:
        c = dict(c, result="PASS", actual=good_reading(c))
        if c.get("bench"):
            c["bench_expected"] = "3.0 to 4.20 V" if c.get("bench_mode") == "ocv_window" else c["actual"]
        if c.get("need_note"):
            c["note"] = "all rails/polarities verified per schematic, reverse reading > 10 kΩ"
        if mutate:
            mutate(c)
        out.append("[[check]]\n" + "".join(f"{k} = {bringup._toml_val(v)}\n" for k, v in c.items()))
    p = tmp_path / "log.toml"
    p.write_text("\n".join(out) + extra + rework, encoding="utf-8")
    return str(p)


# ---------------------------------------------------------------- reading parser & units
def test_parse_reading_strict_units_and_rejections():
    assert bringup.parse_reading(".003 Ω") == (pytest.approx(0.003), "ohm")
    assert bringup.parse_reading("5e8 Ω") == (pytest.approx(5e8), "ohm")
    assert bringup.parse_reading("5 GΩ") == (pytest.approx(5e9), "ohm")
    assert bringup.parse_reading("0L") == (float("inf"), None)
    assert bringup.parse_reading("OL") == (float("inf"), None)
    assert bringup.parse_reading("50 mA") == (pytest.approx(0.05), "A")
    assert bringup.parse_reading("28.5 °C") == (pytest.approx(28.5), "°C")
    assert bringup.parse_reading("1 MΩ") == (pytest.approx(1e6), "ohm")
    assert bringup.parse_reading("1 mΩ") == (pytest.approx(1e-3), "ohm")
    for bad in ("TP12 0 Ω", "TP1001 0 Ω", "0.2 Ω with SW1 open", "+3.3V: 0.00 V", "5 V measured",
                "> 1 kΩ", "4.75 to 5.25 V", "OL / > 1 MΩ", "250 mΩ (max 40 MΩ)", "500 UV", "1e999 V", "3.3"):
        assert bringup.parse_reading(bad) is None, bad


def test_unit_mismatch_and_disallowed_ol_fail_gate(tmp_path):
    # Resistance check given millivolts -> unit mismatch
    def mv_for_ohm(c):
        if c["id"] == "5A-02":
            c["actual"] = "3.3 mV"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, mv_for_ohm), 6))

    # Live voltage rail given ohms -> unit mismatch
    def ohm_for_v(c):
        if c["id"] == "6-08":
            c["actual"] = "3.3 Ω"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, ohm_for_v), 7))

    # OL rejected on ESD strap, PSU voltage, current limit, and ferrite-joined pair
    for cid in ("0-02", "0-05", "6-01", "6-02"):
        def set_ol(c, target=cid):
            if c["id"] == target:
                c["actual"] = "OL"
                if c.get("bench"):
                    c["bench_expected"] = "1.00 V" if target == "6-01" else "0.1 A"
        assert "GATE10" in rules(bringup.gate(make_log(tmp_path, set_ol), 6)), cid

    # Joined ferrite rail pair rejects OL even though it has no 'limit' dict
    nl = _make({"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("GND", "GND", PI)}),
                "FB1": _r("+3V3", "+3V3_A", "600R@100MHz"), "C1": _c("+5V"), "C2": _c("+3V3"), "C3": _c("+3V3_A")})
    cs = bringup.plan(analyze(nl))
    ferrite_id = next(c["id"] for c in cs if c["gate"] == "5B" and "FB1" in c["item"])
    def ol_ferrite(c):
        if c["id"] == ferrite_id:
            c["actual"] = "OL"
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs, ol_ferrite), 6))


# ---------------------------------------------------------------- non-waivable NA & placeholders
def test_nonwaivable_checks_and_placeholder_approvals(tmp_path):
    for cid in ("0-01", "0B-01", "2-01", "5A-02", "5B-01", "5C-01", "6-01"):
        def waive(c, target=cid):
            if c["id"] == target:
                c["result"], c["note"], c["na_approved_by"] = "NA", "real engineering reason", "Alex"
        assert "GATE03" in rules(bringup.gate(make_log(tmp_path, waive), 6)), cid

    # Placeholder approver, missing risk_accepted, or empty operator before Phase 5 rejected on waivable critical check
    extra = ('\n[[extra]]\nid = "X-C1"\nphase = 2\nitem = "waivable critical"\nexpected = "ok"\n'
             'critical = true\nresult = "NA"\nnote = "not populated"\nrisk_accepted = "optional feature omitted on rev A"\nna_approved_by = "?"\n')
    assert "GATE03" in rules(bringup.gate(make_log(tmp_path, extra=extra), 4))
    extra_ok_approver = extra.replace('na_approved_by = "?"', 'na_approved_by = "Alex"')
    assert "GATE03" in rules(bringup.gate(make_log(tmp_path, extra=extra_ok_approver, board_over={"operator": ""}), 4))
    extra_no_risk = extra_ok_approver.replace('risk_accepted = "optional feature omitted on rev A"\n', "")
    assert "GATE03" in rules(bringup.gate(make_log(tmp_path, extra=extra_no_risk), 4))
    assert "GATE03" not in rules(bringup.gate(make_log(tmp_path, extra=extra_ok_approver), 4))

    # Placeholder note on explain_below and NA rejected
    def bad_note(c):
        if c["id"] == "5A-02":
            c["actual"], c["note"] = "400 Ω", "ok"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, bad_note), 6))

    # Placeholder identity rejected in GATE08
    assert "GATE08" in rules(bringup.gate(make_log(tmp_path, board_over={"serial": "TBD"}), 5))


def test_nonmeasured_noncritical_and_negative_pass_rejected(tmp_path):
    def blank_paste(c):
        if c["id"] == "1-01":
            c["actual"] = "ok"
    assert "GATE04" in rules(bringup.gate(make_log(tmp_path, blank_paste), 6))

    def neg_obs(c):
        if c["id"] == "2-01":
            c["actual"] = "D1 polarity reversed on board"
    assert "GATE04" in rules(bringup.gate(make_log(tmp_path, neg_obs), 6))

    def good_negated_obs(c):
        if c["id"] == "2-01":
            c["actual"] = "no reversed diodes, no bridges, photo 99"
    assert "GATE04" not in rules(bringup.gate(make_log(tmp_path, good_negated_obs), 6))


# ---------------------------------------------------------------- bench_expected 0, OL, range
def test_bench_expected_zero_ol_and_range(tmp_path):
    # Active-low enable expected 0 V, actual 3.3 V must fail
    def wrong_zero(c):
        if c["id"] == "6-10":
            c["bench_expected"], c["actual"] = "0 V", "3.3 V"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, wrong_zero), 7))

    def right_zero(c):
        if c["id"] == "6-10":
            c["bench_expected"], c["actual"] = "0 V", "0.02 V"
    assert "GATE10" not in rules(bringup.gate(make_log(tmp_path, right_zero), 7))

    # bench_expected = OL rejects finite short
    ex_ol = ('\n[[extra]]\nid = "X-OL"\nphase = 5\nitem = "isolated return"\nexpected = "OL"\n'
             'bench = true\nopen_ok = true\nunit = "ohm"\nbench_expected = "OL"\nactual = "10 Ω"\nresult = "PASS"\n')
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, extra=ex_ol), 6))
    assert "GATE10" not in rules(bringup.gate(make_log(tmp_path, extra=ex_ol.replace("10 Ω", "OL")), 6))

    # Range bench_expected accepts in-range and rejects out-of-range
    ex_rng = ('\n[[extra]]\nid = "X-RNG"\nphase = 5\nitem = "cell OCV"\nexpected = "3.0-4.2V"\n'
              'bench = true\nunit = "V"\nbench_expected = "3.0 to 4.20 V"\nactual = "3.85 V"\nresult = "PASS"\n')
    assert "GATE10" not in rules(bringup.gate(make_log(tmp_path, extra=ex_rng), 6))
    for bad in ("1.2 V", "-3.8 V", "4.35 V"):
        assert "GATE10" in rules(bringup.gate(make_log(tmp_path, extra=ex_rng.replace("3.85 V", bad)), 6)), bad


# ---------------------------------------------------------------- Gate 5C cross-check, ambiguity, tied, unresolved, programming
def test_gate_5c_cross_check_and_ambiguity(tmp_path):
    # R_out > 1.1*(Rt+Rb) fails GATE10 (demo: Rt=100k, Rb=20k -> 1.1*120k = 132k)
    def high_rout(c):
        if c["id"] == "5A-02":
            c["actual"] = "150 kΩ"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, high_rout), 6))

    # R_out == Rt + Rb (120 kΩ) must not divide by zero; healthy FB-GND = 20 kΩ, FB-OUT = 100 kΩ
    def exact_sum(c):
        if c["id"] == "5A-02":
            c["actual"] = "120 kΩ"
        elif c["id"] == "5C-01":
            c["bench_expected"] = c["actual"] = "20 kΩ"
        elif c["id"] == "5C-02":
            c["bench_expected"] = c["actual"] = "100 kΩ"
    assert "GATE10" not in rules(bringup.gate(make_log(tmp_path, exact_sum), 6))

    # Inconsistent bench_expected vs Gate 5A R_out fails GATE10
    def wrong_be(c):
        if c["id"] == "5C-02":
            c["bench_expected"] = c["actual"] = "50 kΩ"  # healthy for R_out=2k is ~18.06 kΩ
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, wrong_be), 6))

    # Ambiguous open-top (Rt=200k, Rb=10k, R_out=5k -> healthy=13.95k, open_top=15.12k, diff=8.4% < 20%) needs note
    nl = _make({"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("FB", "FB", "input"), "4": ("GND", "GND", PI)}),
                "R1": _r("+3V3", "FB", "200k"), "R2": _r("FB", "GND", "10k"), "C1": _c("+5V"), "C2": _c("+3V3")})
    cs = bringup.plan(analyze(nl))
    id_5a = next(c["id"] for c in cs if c["gate"] == "5A" and c["item"].startswith("+3V3"))
    id_5c_out = next(c["id"] for c in cs if c["gate"] == "5C" and "to +3V3" in c["item"])
    def ambig(c, with_note=False):
        if c["id"] == id_5a:
            c["actual"] = "5000 Ω"
        elif c["id"] == id_5c_out:
            c["bench_expected"] = c["actual"] = "13.95 kΩ"
            c["note"] = "inspected R1/R2 fillets at 20x, both wetted" if with_note else ""
        elif c.get("cross") and c["id"] != id_5c_out:
            c["bench_expected"] = c["actual"] = good_reading(c, rail_ohms=5000.0)
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs, lambda c: ambig(c, False)), 6))
    assert "GATE10" not in rules(bringup.gate(_log_from_checks(tmp_path, cs, lambda c: ambig(c, True)), 6))

    # Floating-reference LM317: shorted OUT-to-ADJ (0 Ω) fails min_ohms
    lm = _make({"U1": ("LM317", {"1": ("+12V", "IN", PI), "2": ("+3V3", "OUT", PO), "3": ("ADJ", "ADJ", "input")}),
                "R1": _r("+3V3", "ADJ", "240"), "R2": _r("ADJ", "GND", "390"), "C1": _c("+12V"), "C2": _c("+3V3")})
    lm_cs = bringup.plan(analyze(lm))
    lm_out = next(c for c in lm_cs if c["gate"] == "5C" and "to +3V3" in c["item"])
    assert lm_out["limit"]["min_ohms"] > 100
    def short_rt(c):
        if c["id"] == lm_out["id"]:
            c["bench_expected"] = c["actual"] = "0 Ω"
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, lm_cs, short_rt), 6))


def test_gate_5c_tied_unresolved_negative_and_programming(tmp_path):
    # Fixed-output tied FB checks continuity <= 2 Ω and rejects OL
    tied_nl = _make({"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("+3V3", "FB", "input"), "4": ("GND", "GND", PI)}),
                     "C1": _c("+5V"), "C2": _c("+3V3")})
    tcs = bringup.plan(analyze(tied_nl))
    tc = next(c for c in tcs if c["gate"] == "5C")
    assert tc["limit"] == {"max_ohms": 2.0} and tc.get("open_ok") is False

    # Missing top divider resistor (top DNP) is unresolved and cannot pass even with matching numbers
    miss_nl = _make({"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("FB", "FB", "input"), "4": ("GND", "GND", PI)}),
                     "R2": _r("FB", "GND", "10k"), "C1": _c("+5V"), "C2": _c("+3V3")})
    mcs = bringup.plan(analyze(miss_nl))
    mc = next(c for c in mcs if c["gate"] == "5C")
    assert mc.get("unresolved") is True
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, mcs), 6))

    # Negative rail swaps 5C probes; _negative agrees with netlint
    neg_nl = _make({"U1": ("InvReg", {"1": ("+5V", "VIN", PI), "2": ("-5V", "VOUT", PO), "3": ("FB", "FB", "input"), "4": ("GND", "GND", PI)}),
                    "R1": _r("-5V", "FB", "100k"), "R2": _r("FB", "GND", "20k"), "C1": _c("+5V"), "C2": _c("-5V")})
    ncs = [c for c in bringup.plan(analyze(neg_nl)) if c["gate"] == "5C"]
    assert all("negative rail: probes swapped" in c["how"] for c in ncs)
    assert bringup._negative("V_MINUS") and not bringup._negative("+5V-2")

    # Programming resistor enforces min_ohms (rejects 0 Ω); NTC on TS allows 12.5 kΩ at 20 °C
    chg_nl = _make({"U1": ("BQ24075", {"1": ("VBUS", "IN", PI), "2": ("VBAT", "BAT", PO), "3": ("ISET_N", "ISET", "input"),
                                       "4": ("TS_N", "TS", "input"), "5": ("GND", "GND", PI)}),
                    "R1": _r("ISET_N", "GND", "1k"), "RT1": _r("TS_N", "GND", "10k"), "C1": _c("VBUS"), "C2": _c("VBAT")})
    ccs = bringup.plan(analyze(chg_nl))
    iset = next(c for c in ccs if c["gate"] == "5C" and "ISET" in c["item"])
    ntc = next(c for c in ccs if c["gate"] == "5C" and "TS" in c["item"])
    assert iset["limit"]["min_ohms"] >= 500 and ntc["limit"]["max_ohms"] >= 14000
    def bad_iset_good_ntc(c):
        if c["id"] == iset["id"]:
            c["actual"] = "0 Ω"
        elif c["id"] == ntc["id"]:
            c["actual"] = "12.5 kΩ"
    errs = bringup.gate(_log_from_checks(tmp_path, ccs, bad_iset_good_ntc), 6).findings
    assert any(f.rule == "GATE10" and iset["id"] in f.message for f in errs)
    assert not any(f.rule == "GATE10" and ntc["id"] in f.message for f in errs)


# ---------------------------------------------------------------- Gate 5B parallel equiv, power tree, low-Z
def test_gate_5b_parallel_resistors_power_tree_and_low_z(tmp_path):
    # Two parallel 100 Ω resistors -> 50 Ω equivalent, critical with min/max rejecting 0 Ω and OL
    nl = _make({"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("GND", "GND", PI)}),
                "R1": _r("+3V3", "+3V3_A", "100"), "R2": _r("+3V3", "+3V3_A", "100"),
                "C1": _c("+5V"), "C2": _c("+3V3"), "C3": _c("+3V3_A")})
    cs = bringup.plan(analyze(nl))
    par = next(c for c in cs if c["gate"] == "5B" and "+3V3_A" in c["item"] and "+3V3 " in c["item"] + " ")
    assert "50 Ω" in par["expected"] and par["critical"] and par["limit"]["min_ohms"] == pytest.approx(25.0)
    # Power-tree linked pair (+5V to +3V3 via U1) is critical with min_ohms=10, explain_below=1000
    pt_pair = next(c for c in cs if c["gate"] == "5B" and "+5V" in c["item"] and "+3V3 " in c["item"] + " ")
    assert pt_pair["critical"] and pt_pair.get("no_waive") and pt_pair["limit"] == {"min_ohms": 10.0, "explain_below": 1000.0}
    def explain_low_z(c):
        if c["id"] == pt_pair["id"]:
            c["actual"], c["note"] = "200 Ω", "two 100 Ω core rails to GND; diode mode confirms no bridge"
    assert "GATE10" not in rules(bringup.gate(_log_from_checks(tmp_path, cs, explain_low_z), 6))


# ---------------------------------------------------------------- Scope refusal & multi-ground & DNP
def test_scope_refusal_hv_span_mains_and_unusable_plan(tmp_path):
    # ±36 V rails -> 72 V rail-to-rail span -> BU006
    span_nl = _make({"C1": _c("+36V"), "C2": _c("-36V"), "C3": _c("+36V"), "C4": _c("-36V")})
    p_span = _write_net(tmp_path, "span.net", span_nl)
    r_span = bringup.run(str(p_span))
    assert "BU006" in rules(r_span) and r_span.sections["checks"] == []

    # Mains net -> BU006
    ac_nl = _make({"C1": _c("+5V"), "C2": _c("+5V"), "R1": _r("AC_L", "AC_N", "100k")})
    p_ac = _write_net(tmp_path, "ac.net", ac_nl)
    r_ac = bringup.run(str(p_ac))
    assert "BU006" in rules(r_ac) and r_ac.sections["checks"] == []

    # gate(--netlist) cannot bypass BU006
    assert "GATE11" in rules(bringup.gate(make_log(tmp_path), 6, str(p_ac)))

    # BU001 clears checks even without --out
    empty_nl = _make({"R1": _r("A", "B", "1k")})
    r_empty = bringup.run(str(_write_net(tmp_path, "empty.net", empty_nl)))
    assert "BU001" in rules(r_empty) and r_empty.sections["checks"] == []


def test_single_endpoint_dnp_load_and_multi_ground_domains(tmp_path):
    # Regulator output whose load is DNP still gets checked; DNP part is listed in 0-04
    nl = _make({"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("GND", "GND", PI)}),
                "C1": _c("+5V"), "R99": _r("+3V3", "GND", "1k")}, dnp=("R99",))
    p = _write_net(tmp_path, "dnp.net", nl)
    r = bringup.run(str(p), str(tmp_path / "out"), title="dnp")
    cs = r.sections["checks"]
    assert any(c["gate"] == "5A" and c["item"].startswith("+3V3") for c in cs)
    q = next(c for c in cs if c["id"] == "0-04")
    assert "R99" in q["how"]

    # Multi-ground board infers local return and renders Markdown warning + 5D domain check
    mg = _make({"C1": _c("+5V", "GND"), "C2": _c("+5V", "GND"),
                "C3": _c("+12V_ISO", "GND_ISO"), "C4": _c("+12V_ISO", "GND_ISO")})
    pm = _write_net(tmp_path, "mg.net", mg)
    rm = bringup.run(str(pm), str(tmp_path / "mg_out"), title="mg")
    md = (tmp_path / "mg_out" / "bringup-plan.md").read_text()
    assert "> **WARNING:**" in md and "GND_ISO" in md
    assert any(c["gate"] == "5A" and "+12V_ISO to GND_ISO" in c["item"] for c in rm.sections["checks"])
    assert any(c["gate"] == "5D" and "Return domain GND_ISO to GND" in c["item"] for c in rm.sections["checks"])


# ---------------------------------------------------------------- Gate 5D interfaces
def test_gate_5d_interfaces_grounds_diode_and_esd(tmp_path):
    nl = _make({
        "C1": _c("+3V3"), "C2": _c("VBUS"), "C3": _c("+3V3"), "C4": _c("VBUS"),
        "R1": _r("I2C1_SDA", "+3V3", "10k"), "R2": _r("I2C1_SDA", "+3V3", "10k"),
        "R3": _r("I2C1_SCL", "+3V3", "4.7k"),
        "R4": _r("I2C2_SDA", "+3V3", "4.7k"), "R5": _r("I2C2_SCL", "+3V3", "4.7k"),
        "R6": _r("CC1", "GND", "5.1k"), "R7": _r("CC2", "GND", "5.1k"),
        "J1": ("USB_C", {"1": ("VBUS", "VBUS", P), "2": ("USB_DP", "D+", P), "3": ("USB_DM", "D-", P),
                         "4": ("CC1", "CC1", P), "5": ("CC2", "CC2", P), "6": ("GND", "GND", P)}),
    })
    cs = bringup.plan(analyze(nl))
    items = [c["item"] for c in cs]
    # Parallel pull-ups on I2C1_SDA (10k || 10k = 5k)
    sda1 = next(c for c in cs if c["item"] == "I2C I2C1_SDA to +3V3")
    assert "5 kΩ" in sda1["expected"] and sda1["limit"]["max_ohms"] == pytest.approx(6000.0)
    # Both buses paired separately + to-GND checks
    assert "I2C I2C1_SDA to I2C1_SCL" in items and "I2C I2C2_SDA to I2C2_SCL" in items
    assert "I2C I2C1_SDA to GND" in items and "I2C I2C2_SCL to GND" in items
    # USB separate to-GND, to-VBUS, D+-to-D-, CC-to-VBUS, CC1-to-CC2, diode USB + DMM voltage
    assert "USB USB_DP to GND" in items and "USB USB_DP to VBUS" in items and "USB USB_DP to USB_DM" in items
    assert "USB-C CC1 to VBUS" in items and "USB-C CC1 to CC2" in items
    assert "Diode signature USB USB_DP" in items and "DMM diode-mode open-circuit test voltage" in items
    # Steady 0.00 V on diode signature requires note
    diode = next(c for c in cs if c["item"] == "Diode signature +3V3")
    def zero_diode(c):
        if c["id"] == diode["id"]:
            c["actual"], c["note"] = "0.00 V", ""
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs, zero_diode), 6))


# ---------------------------------------------------------------- Phase 6 pre-checks, multi-source, Phase 7
def test_phase6_pre_checks_multi_source_and_phase7_order(tmp_path):
    # Leaving Phase 6 pre-power check (6-01) OPEN must stop gate(--phase 6)
    def open_psu(c):
        if c["id"] == "6-01":
            c["result"] = "OPEN"
    assert "GATE02" in rules(bringup.gate(make_log(tmp_path, open_psu), 6))

    # Multi-source board with VEXT and +12V_JACK gets per-permutation source isolation + same-step PSU off/polarity
    nl = _make({"J1": ("USB", {"1": ("VBUS", "VBUS", P), "2": ("GND", "GND", P)}),
                "J2": ("Jack", {"1": ("+12V_JACK", "", P), "2": ("GND", "GND", P)}),
                "U1": ("LDO", {"1": ("+12V_JACK", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("GND", "GND", PI)}),
                "C1": _c("VBUS"), "C2": _c("+12V_JACK"), "C3": _c("+3V3")})
    cs = bringup.plan(analyze(nl))
    isos = [c for c in cs if c["phase"] == 6 and c["item"].startswith("Source isolation:")]
    assert len(isos) == 2
    assert all("Turn PSU output OFF" in c["how"] and "polarity" in c["how"] for c in isos)
    # Unpowered alternate source VBUS uses bench=True so 0 V can pass
    vbus_live = next(c for c in cs if c["phase"] == 6 and c["item"] == "VBUS live")
    assert vbus_live.get("bench") is True and vbus_live["limit"]["v_min"] <= 0
    # Phase 7 VBUS direction appears BEFORE Minimal firmware boots
    p7 = [c["item"] for c in cs if c["phase"] == 7]
    assert p7.index(next(x for x in p7 if x.startswith("VBUS direction"))) < p7.index("Minimal firmware boots")


# ---------------------------------------------------------------- Phase 8 battery safety
def test_phase8_battery_safety_sequence(tmp_path):
    nl = _make({
        "U2": ("Charger", {"1": ("VBUS", "IN", PI), "2": ("VSYS", "OUT", PO), "3": ("VBAT", "BAT", PO), "4": ("GND", "GND", PI)}),
        "J1": ("JST", {"1": ("VBAT", "", P), "2": ("GND", "", P)}),
        "J2": ("USB", {"1": ("VBUS", "VBUS", P), "2": ("GND", "GND", P)}),
        "C1": _c("VBUS"), "C2": _c("VSYS"), "C3": _c("VBAT"),
    })
    cs = bringup.plan(analyze(nl))
    p8 = [c for c in cs if c["phase"] == 8]
    # Pre-cell checks block gate --phase 8 when OPEN
    ocv = next(c for c in p8 if c["item"].startswith("Cell open-circuit voltage"))
    assert ocv.get("pre") is True
    def open_ocv(c):
        if c["id"] == ocv["id"]:
            c["result"] = "OPEN"
    assert "GATE02" in rules(bringup.gate(_log_from_checks(tmp_path, cs, open_ocv), 8))
    # Polarity requires positive signed voltage
    pol = next(c for c in p8 if "polarity" in c["item"].lower())
    assert pol.get("measure") and pol["limit"]["v_min"] >= 0.5
    # First real cell disconnects PSU and separates charge voltage (no +1%), current (pre-charge note), temp (<=45 C)
    first = next(c for c in p8 if c["item"].startswith("First real cell"))
    assert "DISCONNECT" in first["how"] and "polarity" in first["how"] and "fire-safe" in first["how"]
    chg_v = next(c for c in p8 if c["item"].startswith("First charge voltage"))
    assert "+1%" not in chg_v["expected"]
    chg_i = next(c for c in p8 if c["item"].startswith("First charge current"))
    assert "pre-charge" in chg_i["how"] and chg_i["limit"]["i_min"] == 0.0
    chg_t = next(c for c in p8 if c["item"].startswith("First charge temperature"))
    assert chg_t["limit"]["t_max"] == 45.0


# ---------------------------------------------------------------- Schema, rework, archive, netlist hash
def test_schema_rework_archiving_and_netlist_hash(tmp_path):
    # Unknown top-level key, duplicate ID, extra phase=10, unknown limit key, NaN limit, non-string board field
    for bad_toml in (
        '[board]\nname = "x"\n[[checks]]\nid = "A-01"\nphase = 0\n',
        '[board]\nname = "x"\nserial = 0\n[[check]]\nid = "A-01"\nphase = 0\n',
        '[board]\nname = "x"\n[[check]]\nid = "A-01"\nphase = 0\n[[extra]]\nid = "A-01"\nphase = 0\n',
        '[board]\nname = "x"\n[[check]]\nid = "A-01"\nphase = 0\n[[extra]]\nid = "X-01"\nphase = 10\n',
        '[board]\nname = "x"\n[[check]]\nid = "A-01"\nphase = 0\nlimit = { bogus = 1.0 }\n',
        '[board]\nname = "x"\n[[check]]\nid = "A-01"\nphase = 0\nlimit = { min_ohms = nan }\n',
        '[board]\nname = "x"\n[[check]]\nid = "A-01"\nphase = 0\ncritical = "false"\n',
    ):
        p = tmp_path / "bad.toml"
        p.write_text(bad_toml, encoding="utf-8")
        with pytest.raises(ValueError):
            bringup.gate(str(p), 6)

    # Rework: after_phase=10 -> GATE05; non-string rechecked_ids -> GATE05 (no crash); after_phase=4 does not deadlock phase 5
    rw_10 = '\n[[rework]]\nwhat = "U1"\nafter_phase = 10\nrechecked = false\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=rw_10), 10))
    rw_bad_el = '\n[[rework]]\nwhat = "U1"\nafter_phase = 5\nrechecked = true\nrechecked_ids = [123]\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=rw_bad_el), 6))
    rw_early = '\n[[rework]]\nwhat = "paste"\nafter_phase = 4\nrechecked = true\nrechecked_ids = ["4-01"]\n'
    assert "GATE05" not in rules(bringup.gate(make_log(tmp_path, rework=rw_early), 5))

    # Collision-safe archiving & BU005 warning when archiving a FAIL log
    out = tmp_path / "run_out"
    bringup.run(str(DEMO / "good/demo.net"), str(out), title="demo")
    log = out / "bringup-log.toml"
    log.write_text(log.read_text().replace('result = "OPEN"', 'result = "FAIL"', 1), encoding="utf-8")
    r1 = bringup.run(str(DEMO / "good/demo.net"), str(out), title="demo", force=True)
    assert any(f.rule == "BU005" and f.severity == "warning" for f in r1.findings)
    r2 = bringup.run(str(DEMO / "good/demo.net"), str(out), title="demo", force=True)
    assert len(list(out.glob("bringup-log.*.toml"))) == 2

    # Canonical netlist digest: harmless whitespace/re-export keeps log; real non-plan component edit trips BU003
    net_ws = tmp_path / "demo_reexport.net"
    net_ws.write_text((DEMO / "good/demo.net").read_text() + "\n", encoding="utf-8")
    r_same = bringup.run(str(net_ws), str(out), title="demo")
    assert r_same.count("error") == 0 and any(f.rule == "BU003" and f.severity == "info" for f in r_same.findings)

    net_edit = tmp_path / "demo_rev2.net"
    net_edit.write_text((DEMO / "good/demo.net").read_text().replace('(value "100nF")', '(value "1uF")', 1), encoding="utf-8")
    r_diff = bringup.run(str(net_edit), str(out), title="demo")
    assert "BU003" in rules(r_diff)

    # HTML markup escaped in Markdown rendering
    md = bringup.render_markdown([{"id": "X", "phase": 5, "item": "<script>alert(1)</script>", "how": "< 10 Ω", "expected": "e"}], "t")
    assert "&lt;script>" in md and "< 10 Ω" in md

    # Updated bringup-standard.md remains clean under guide_lint
    gl = guide_lint.run(str(Path(DEMO).parents[1] / "docs/bringup-standard.md"))
    assert [f.rule for f in gl.findings if f.severity in ("error", "warning")] == []


# ================================================================ Loop-2 triage regression tests
def test_l2_scope_mains_and_energy(tmp_path):
    for mnet in ("AC_IN", "ACIN", "VAC", "230VAC", "L", "N", "LINE", "LIVE", "+HV", "HVDC"):
        nl = _make({"C1": _c("+5V"), "C2": _c("+5V"), "R1": _r(mnet, "GND", "100k")})
        r = bringup.run(str(_write_net(tmp_path, f"{mnet.replace('+', 'P')}.net", nl)))
        assert "BU006" in rules(r) and r.sections["checks"] == []
        assert r.summary["checks"] == 0 and r.summary["critical"] == 0

    # Scope check 0-01 explicitly screens high-fault-current battery packs / stored energy and unknown-voltage rails
    nl_unk = _make({"C1": _c("VIN"), "C2": _c("VIN")})
    cs = bringup.plan(analyze(nl_unk))
    s0 = next(c for c in cs if c["id"] == "0-01")
    assert "VIN" in s0["how"] and "stored energy" in s0["how"] and "battery pack" in s0["expected"]


def test_l2_parser_neg_pass_and_ol_range(tmp_path):
    # Case-sensitive _OPEN rejects 'OL mΩ'; comma ambiguity catches scientific notation while allowing '0,125 A'; underflow rejected
    assert bringup.parse_reading("OL mΩ") is None
    assert bringup.parse_reading("OL MΩ") == (float("inf"), "ohm")
    assert bringup.parse_reading("1,000e3 Ω") is None
    assert bringup.parse_reading("1e-999 V") is None
    assert bringup.parse_reading("0,125 A") == (pytest.approx(0.125), "A")
    assert bringup.parse_expected("1e-999 V to 5 V") is None

    # _NEG_PREFIX word boundary on '0' and expanded _NEG_PASS vocabulary + comma-list negation
    for bad_txt in ("D10 reversed", "C100 shorted", "found 10 bridged pins", "cell swelling",
                    "polarity incorrect", "D3 backwards", "tombstoned R4", "charger mismatch",
                    "solder bridge on U3", "no bridges; D1 reversed"):
        def set_bad(c, txt=bad_txt):
            if c["id"] == "2-01":
                c["actual"] = txt
        assert "GATE04" in rules(bringup.gate(make_log(tmp_path, set_bad), 6)), bad_txt

    for ok_txt in ("no shorted, bridged or reversed parts, photo 14", "0 bridges, 0 shorts, all marks match"):
        def set_ok(c, txt=ok_txt):
            if c["id"] == "2-01":
                c["actual"] = txt
        assert "GATE04" not in rules(bringup.gate(make_log(tmp_path, set_ok), 6)), ok_txt

    # Trivial placeholders rejected on qualitative PASS
    for triv in ("ok.", "all good", "looks fine", "aaa", "123", "test123"):
        def set_triv(c, txt=triv):
            if c["id"] == "1-01":
                c["actual"] = txt
        assert "GATE04" in rules(bringup.gate(make_log(tmp_path, set_triv), 6)), triv

    # OL on high-resistance 0B or 0-05 mat requires meter range in note
    def ol_no_note(c):
        if c["id"] == "0B-01":
            c["actual"], c["note"] = "OL", ""
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, ol_no_note), 6))

    def ol_with_note(c):
        if c["id"] in ("0B-01", "0-05"):
            c["actual"], c["note"] = "OL", "40 MΩ auto-range DMM; mat verified dissipative per spec"
    assert "GATE10" not in rules(bringup.gate(make_log(tmp_path, ol_with_note), 6))

    # Negative resistance rejected even on max_ohms-only checks (5D-01 ground bond)
    def neg_ohm(c):
        if c["id"] == "5D-01":
            c["actual"] = "-0.2 Ω"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, neg_ohm), 6))


def test_l2_strict_bounds_and_sub10_low_z_override(tmp_path):
    # Strict boundaries: 1 MΩ fails 0B (> 1 MΩ), 0.1 V fails 5A-01 (< 0.1 V), 0.5 Ω fails 5D-01 (< 0.5 Ω)
    for cid, val in (("0B-01", "1 MΩ"), ("5A-01", "0.1 V"), ("5D-01", "0.5 Ω")):
        def at_edge(c, target=cid, v=val):
            if c["id"] == target:
                c["actual"] = v
        assert "GATE10" in rules(bringup.gate(make_log(tmp_path, at_edge), 6)), cid

    # Gate 5A sub-10-Ω legitimate low-Z load: fails solo, fails dead short (<0.5 Ω), passes >=0.5 Ω with note + 2nd person
    def lowz(c, val="5.0 Ω", note="schematic 5 Ω bleed R12 verified; known-good board reads 5.1 Ω", who="Alex"):
        if c["id"] == "5A-02":
            c["actual"], c["note"] = val, note
            if who:
                c["low_z_approved_by"] = who
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, lambda c: lowz(c, who="")), 6))
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, lambda c: lowz(c, val="0.2 Ω")), 6))
    assert "GATE10" not in rules(bringup.gate(make_log(tmp_path, lowz), 6))


def test_l2_bare_board_dnp_nettie_and_ground_inference(tmp_path):
    # DNP-only copper rail included in Phase 0B; exposed 1-pin connector rail kept in _usable_rails; full DNP list not truncated
    parts = {"C1": _c("+5V"), "C2": _c("+5V"), "J1": ("Conn", {"1": ("+12V_EXT", "", P), "2": ("GND", "", P)}),
             "R_DNP": _r("+24V_OPT", "GND", "10k")}
    dnp_extra = tuple(f"R{i}" for i in range(10, 26))
    for rref in dnp_extra:
        parts[rref] = _r("+5V", "GND", "10k")
    nl = _make(parts, dnp=("R_DNP", *dnp_extra))
    p = _write_net(tmp_path, "dnp_bare.net", nl)
    r = bringup.run(str(p))
    cs = r.sections["checks"]
    assert any(c["gate"] == "0B" and "+24V_OPT" in c["item"] for c in cs)
    assert any(c["gate"] == "5A" and c["item"].startswith("+12V_EXT") for c in cs)
    q04 = next(c for c in cs if c["id"] == "0-04")
    assert q04["critical"] and "R25" in q04["how"] and "..." not in q04["how"]
    assert next(c for c in cs if c["id"] == "0-02").get("no_waive") is True
    assert next(c for c in cs if c["id"] == "3-01").get("no_waive") is True

    # Bare-copper NetTie between two rails gets <= 2 Ω continuity check instead of > 1 MΩ isolation deadlock
    nt_nl = _make({"C1": _c("+3V3"), "C2": _c("+3V3"), "C3": _c("+3V3_A"), "C4": _c("+3V3_A"),
                   "NT1": ("NetTie_2", {"1": ("+3V3", "", P), "2": ("+3V3_A", "", P)})},
                  lib={"NT1": "Device:NetTie_2"})
    nt_cs = bringup.plan(analyze(nt_nl))
    assert any(c["gate"] == "0B" and "copper tie" in c["item"] and c["limit"] == {"max_ohms": 2.0} for c in nt_cs)

    # CHASSIS never becomes default gnd; power-tree return beats cross-domain cap; 3 grounds get all pairs; actual ground preserved
    mg = _make({
        "U1": ("LDO", {"1": ("+12V", "VIN", PI), "2": ("+5V", "VOUT", PO), "3": ("GND_A", "GND", PI)}),
        "C_CROSS": _c("+5V", "GND_B", "1nF"),
        "C1": _c("+12V", "GND_A"), "C2": _c("+5V", "GND_A"),
        "C3": _c("+3V3_B", "GND_B"), "C4": _c("+3V3_B", "GND_B"),
        "J_SH": ("Shield", {"1": ("CHASSIS", "", P), "2": ("CHASSIS", "", P), "3": ("CHASSIS", "", P), "4": ("CHASSIS", "", P)}),
        "U2": ("BQ24075", {"1": ("+5V", "IN", PI), "2": ("VBAT", "BAT", PO), "3": ("ISET_N", "ISET", "input"), "4": ("GND_B", "GND", PI)}),
        "R_IS": _r("ISET_N", "GND_B", "1k"),
    })
    mg_cs = bringup.plan(analyze(mg))
    assert any(c["gate"] == "5A" and c["item"].startswith("+5V to GND_A") for c in mg_cs)
    assert any(c["gate"] == "5C" and "ISET" in c["item"] and "GND_B" in c["how"] for c in mg_cs)
    dom_items = [c["item"] for c in mg_cs if c["gate"] == "5D" and c["item"].startswith("Return domain")]
    assert len(dom_items) == 3  # all 3 pairs across GND_A, GND_B, CHASSIS


def test_l2_gate_5b_joins_switches_kelvin_and_reverse_clamp(tmp_path):
    # Ferrite join (r_eq <= 1 Ω) is critical, no_waive, with max_ohms rejecting 50 kΩ open part
    nl_fb = _make({"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("GND", "GND", PI)}),
                   "FB1": _r("+3V3", "+3V3_A", "600R@100MHz"), "C1": _c("+5V"), "C2": _c("+3V3"), "C3": _c("+3V3_A")})
    cs_fb = bringup.plan(analyze(nl_fb))
    fb_row = next(c for c in cs_fb if c["gate"] == "5B" and "FB1" in c["item"])
    assert fb_row["critical"] and fb_row["no_waive"] and fb_row["limit"]["max_ohms"] <= 50.0
    def open_fb(c):
        if c["id"] == fb_row["id"]:
            c["actual"] = "50 kΩ"
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs_fb, open_fb), 6))

    # Two parallel 1.5 kΩ resistors (750 Ω equiv < 1 kΩ) detected as joined; dangling snubber excluded from refs
    nl_par = _make({"R1": _r("+5V", "+5V_F", "1.5k"), "R2": _r("+5V", "+5V_F", "1.5k"),
                    "R_SNUB": _r("+5V_F", "SNUB", "100"), "C_SNUB": _c("SNUB", "GND", "10nF"),
                    "C1": _c("+5V"), "C2": _c("+5V_F")})
    cs_par = bringup.plan(analyze(nl_par))
    par_row = next(c for c in cs_par if c["gate"] == "5B")
    assert "750 Ω" in par_row["expected"] and "R_SNUB" not in par_row["item"]

    # Parallel switches (SW1 and SW2) both listed; 3-pin SPDT switch handled; 4-pin Kelvin shunt handled
    nl_sw = _make({"SW1": ("SPDT", {"1": ("+5V", "", P), "2": ("+5V_SW", "", P), "3": ("+3V3", "", P)}),
                   "SW2": _r("+5V", "+5V_SW", "SW"),
                   "R_K": ("0.1R", {"1": ("+3V3", "", P), "2": ("+3V3", "", P), "3": ("+3V3_S", "", P), "4": ("+3V3_S", "", P)}),
                   "C1": _c("+5V"), "C2": _c("+5V_SW"), "C3": _c("+3V3"), "C4": _c("+3V3_S")})
    cs_sw = bringup.plan(analyze(nl_sw))
    sw_row = next(c for c in cs_sw if c["gate"] == "5B" and "+5V_SW" in c["item"] and "+5V " in c["item"] + " ")
    assert "SW1" in sw_row["item"] and "SW2" in sw_row["item"] and sw_row.get("need_note") is True
    assert "backwards clamp" in sw_row["expected"]
    k_row = next(c for c in cs_sw if c["gate"] == "5B" and "R_K" in c["item"])
    assert k_row["limit"]["max_ohms"] == 5.0


def test_l2_gate_5c_open_top_physics_range_reject_and_programming(tmp_path):
    # True open-top physics: Rt=100k, Rb=4.7k, R_out=48k -> healthy(FB->OUT)=48.3k, true open_top=Rb+R_out=52.7k (9.1% <= 20%)
    nl = _make({"U1": ("LDO", {"1": ("+12V", "VIN", PI), "2": ("+5V", "VOUT", PO), "3": ("FB", "FB", "input"), "4": ("GND", "GND", PI)}),
                "R1": _r("+5V", "FB", "100k"), "R2": _r("FB", "GND", "4.7k"), "C1": _c("+12V"), "C2": _c("+5V")})
    cs = bringup.plan(analyze(nl))
    id_5a = next(c["id"] for c in cs if c["gate"] == "5A" and c["item"].startswith("+5V"))
    id_5c_g = next(c["id"] for c in cs if c["gate"] == "5C" and "to GND" in c["item"])
    id_5c_o = next(c["id"] for c in cs if c["gate"] == "5C" and "to +5V" in c["item"])
    def open_top_case(c, with_note=False):
        if c["id"] == id_5a:
            c["actual"] = "48 kΩ"
        elif c["id"] == id_5c_g:
            c["bench_expected"] = c["actual"] = "4.59 kΩ"
        elif c["id"] == id_5c_o:
            c["bench_expected"], c["actual"] = "48.3 kΩ", "52.7 kΩ"
            c["note"] = "inspected R1/R2 fillets at 20x, both wetted" if with_note else ""
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs, lambda c: open_top_case(c, False)), 6))
    assert "GATE10" not in rules(bringup.gate(_log_from_checks(tmp_path, cs, lambda c: open_top_case(c, True)), 6))

    # Range bench_expected on Gate 5C rejected; >5% bench_expected discrepancy rejected
    def range_5c(c):
        if c["id"] == "5C-02":
            c["bench_expected"] = "15 kΩ to 110 kΩ"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, range_5c), 6))

    def stacked_5c(c):
        if c["id"] == "5C-02":
            c["bench_expected"], c["actual"] = "20.5 kΩ", "20.5 kΩ"  # >5% above healthy ~18.06 kΩ
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, stacked_5c), 6))

    # Unknown-value divider splits into 2 scalar rows (FB->GND and FB->OUT)
    unk_nl = _make({"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("FB", "FB", "input"), "4": ("GND", "GND", PI)}),
                    "R1": _r("+3V3", "FB", "TBD"), "R2": _r("FB", "GND", "10k"), "C1": _c("+5V"), "C2": _c("+3V3")})
    unk_5c = [c for c in bringup.plan(analyze(unk_nl)) if c["gate"] == "5C"]
    assert len(unk_5c) == 2 and all(c.get("need_note") and not c.get("unresolved") for c in unk_5c)

    # Tied-FB with bleed resistor still gets tied continuity + Phase 4 fillet inspection
    tied_nl = _make({"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("+3V3", "FB", "input"), "4": ("GND", "GND", PI)}),
                     "R_BL": _r("+3V3", "GND", "1k"), "C1": _c("+5V"), "C2": _c("+3V3")})
    tcs = bringup.plan(analyze(tied_nl))
    assert any(c["gate"] == "4" and "Fixed-output feedback pin" in c["item"] for c in tcs)
    assert any(c["gate"] == "5C" and c["limit"] == {"max_ohms": 2.0} for c in tcs)

    # Programming resistors: half-value ISET fails; parallel TS bias + NTC combines cleanly; 0 Ω strap needs note
    chg_nl = _make({"U1": ("BQ25601", {"1": ("VBUS", "IN", PI), "2": ("VBAT", "BAT", PO), "3": ("ISET_N", "ISET", "input"),
                                       "4": ("TS_N", "TS", "input"), "5": ("TMR_N", "TMR", "input"), "6": ("GND", "GND", PI)}),
                    "R1": _r("ISET_N", "GND", "1k"), "RT2": _r("TS_N", "GND", "30.1k"), "NTC1": _r("TS_N", "GND", "10k"),
                    "R_STR": _r("TMR_N", "GND", "0R"), "C1": _c("VBUS"), "C2": _c("VBAT")})
    ccs = bringup.plan(analyze(chg_nl))
    iset = next(c for c in ccs if c["gate"] == "5C" and "ISET" in c["item"])
    ts_c = next(c for c in ccs if c["gate"] == "5C" and "TS" in c["item"])
    tmr = next(c for c in ccs if c["gate"] == "5C" and "TMR" in c["item"])
    assert iset["limit"]["min_ohms"] >= 850.0  # rejects 500 Ω half-value wrong resistor
    assert ts_c["limit"]["min_ohms"] < 7500.0 < ts_c["limit"]["max_ohms"]  # 30.1k || 10k = 7.5k passes!
    assert tmr.get("need_note") is True


def test_l2_gate_5d_usb_multiport_i2c_straps_and_diode(tmp_path):
    # Multi-port USB-C with USB_5V, case-varied D+/D-, low I2C pull-up, series R_BST bootstrap, unparseable pull-up, known pull-down
    nl = _make({
        "J1": ("USB_C_A", {"1": ("USB_5V_A", "VBUS", P), "2": ("CC1_A", "CC1", P), "3": ("CC2_A", "CC2", P),
                           "4": ("usb_dp", "D+", P), "5": ("USB_DM", "D-", P), "6": ("GND", "GND", P)}),
        "J2": ("USB_C_B", {"1": ("USB_5V_B", "VBUS", P), "2": ("CC1_B", "CC1", P), "3": ("CC2_B", "CC2", P), "4": ("GND", "GND", P)}),
        "R1": _r("CC1_A", "GND", "5.1k"), "R2": _r("CC2_A", "GND", "5.1k"),
        "R3": _r("CC1_B", "GND", "5.1k"), "R4": _r("CC2_B", "GND", "5.1k"),
        "R_SDA": _r("SDA", "+3V3", "680"), "R_SCL": _r("SCL", "+3V3", "680"),
        "U1": ("Buck", {"1": ("USB_5V_A", "VIN", PI), "2": ("SW", "SW", PO), "3": ("BST_N", "BST", "input"), "4": ("GND", "GND", PI)}),
        "R_BST": _r("BST_N", "BST_MID", "4.7"), "C_BST": _c("BST_MID", "SW", "100nF"), "L1": _r("SW", "+3V3", "4.7uH"),
        "U2": ("MCU", {"1": ("+3V3", "VDD", PI), "2": ("BOOT0", "BOOT0", "input"), "3": ("NRST", "NRST", "input"), "4": ("GND", "GND", PI)}),
        "R_PD": _r("BOOT0", "GND", "10k"), "C_B0": _c("BOOT0", "+3V3", "100nF"),
        "R_PU": _r("NRST", "+3V3", "TBD"),
        "C1": _c("USB_5V_A"), "C2": _c("USB_5V_B"), "C3": _c("+3V3"),
    })
    cs = bringup.plan(analyze(nl))
    items = [c["item"] for c in cs]
    # Multi-port CC pairs kept per port (not CC1_A to CC1_B), matched to own port VBUS
    assert "USB-C CC1_A to CC2_A" in items and "USB-C CC1_B to CC2_B" in items
    assert "USB-C CC1_A to CC1_B" not in items
    assert "USB-C CC1_B to USB_5V_B" in items
    # Case-insensitive D+/D- pairing and reverse-bias probe polarity to VBUS
    assert "USB usb_dp to USB_DM" in items
    dp_vbus = next(c for c in cs if c["item"] == "USB usb_dp to USB_5V_A")
    assert "BLACK on" in dp_vbus["how"] and "RED on" in dp_vbus["how"]
    # I2C 680 Ω pull-up allows 780 Ω to GND
    sda_g = next(c for c in cs if c["item"] == "I2C SDA to GND")
    assert sda_g["limit"]["min_ohms"] <= 350.0
    # Series R_BST excluded as bootstrap; MCU BOOT0 with cap to +3V3 kept as strap with max_ohms on pull-down
    assert not any("BST_N" in c["item"] for c in cs)
    b0_pd = next(c for c in cs if c["gate"] == "5D" and "BOOT0" in c["item"] and "pull-down" in c["item"])
    assert b0_pd["limit"]["max_ohms"] == pytest.approx(12000.0) and b0_pd["open_ok"] is False
    # Unparseable pull-up 'TBD' does NOT get max_ohms=5.0
    nrst_pu = next(c for c in cs if c["gate"] == "5D" and "NRST" in c["item"] and "pull-up" in c["item"])
    assert nrst_pu.get("bench") is True and "max_ohms" not in nrst_pu["limit"]
    # DMM diode check uses DC VOLTS; diode signatures reject -2.5 V and 24 V
    dmm = next(c for c in cs if "DMM diode-mode" in c["item"])
    assert "DC VOLTS" in dmm["how"] and dmm["limit"]["v_max"] == 5.5
    dsig = next(c for c in cs if c["item"] == "Diode signature +3V3")
    for bad_v in ("-2.5 V", "24 V"):
        def bad_d(c, bv=bad_v):
            if c["id"] == dsig["id"]:
                c["actual"] = bv
        assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs, bad_d), 6)), bad_v


def test_l2_phase6_7_8_9_bounds_sources_and_battery_safety(tmp_path):
    # 6-01 PSU rejects range and rejects 24 V on 5 V board; 6-07 / 7 peak / 7 ripple enforce max_bound
    def psu_range(c):
        if c["id"] == "6-01":
            c["bench_expected"], c["actual"] = "0.1 to 60 V", "5.0 V"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, psu_range), 6))

    def psu_high(c):
        if c["id"] == "6-01":
            c["bench_expected"], c["actual"] = "24 V", "24 V"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, psu_high), 6))

    def ripple_and_peak(c, peak_act="3.32 V", rip_act="12 mV"):
        if c["phase"] == 7 and "start-up monotonicity" in c["item"] and "+3V3" in c["item"]:
            c["bench_expected"], c["actual"] = "3.6 V", peak_act
        elif c["phase"] == 7 and "ripple" in c["item"] and "+3V3" in c["item"]:
            c["bench_expected"], c["actual"] = "50 mV", rip_act
    assert "GATE10" not in rules(bringup.gate(make_log(tmp_path, ripple_and_peak), 8))
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, lambda c: ripple_and_peak(c, peak_act="3.96 V")), 8))
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, lambda c: ripple_and_peak(c, rip_act="55 mV")), 8))

    # Optional tighter bench_expected on known live rail enforces component abs-max (3.45 V rejected against 3.20-3.40 V)
    def tight_rail(c):
        if c["id"] == "6-08":
            c["bench_expected"], c["actual"] = "3.20 to 3.40 V", "3.45 V"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, tight_rail), 7))

    # Fused source pair (VIN_RAW --F1-- VIN) collapses to one source so no Phase 6 isolation deadlock
    nl_fuse = _make({"J1": ("Jack", {"1": ("VIN_RAW", "", P), "2": ("GND", "", P)}),
                     "F1": _r("VIN_RAW", "VIN", "2A"),
                     "U1": ("LDO", {"1": ("VIN", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("GND", "GND", PI)}),
                     "C1": _c("VIN_RAW"), "C2": _c("VIN"), "C3": _c("+3V3")})
    assert not [c for c in bringup.plan(analyze(nl_fuse)) if c["phase"] == 6 and "Source isolation" in c["item"]]

    # USB + battery board (no aux DC input): Phase 7 does NOT demand non-VBUS bench source; Phase 8 charge V/I/T bounds & ordering
    nl_ub = _make({"U2": ("Charger", {"1": ("VBUS", "IN", PI), "2": ("VSYS", "OUT", PO), "3": ("VBAT", "BAT", PO), "4": ("GND", "GND", PI)}),
                   "J1": ("JST", {"1": ("VBAT", "", P), "2": ("GND", "", P)}),
                   "J2": ("USB", {"1": ("VBUS", "VBUS", P), "2": ("GND", "GND", P)}),
                   "C1": _c("VBUS"), "C2": _c("VSYS"), "C3": _c("VBAT")})
    cs_ub = bringup.plan(analyze(nl_ub))
    vbus_p7 = next(c for c in cs_ub if c["phase"] == 7 and "VBUS direction" in c["item"])
    assert vbus_p7.get("no_waive") is True and "No non-VBUS bench input" in vbus_p7["how"]
    chg_v = next(c for c in cs_ub if c["item"].startswith("First charge voltage"))
    chg_t = next(c for c in cs_ub if c["item"].startswith("First charge temperature"))
    assert "NEVER touch" in chg_v["expected"] and chg_t["limit"]["t_min"] == 0.0
    # Scalar 4.20 V charge voltage rejects 4.50 V; sub-0 °C charge temp rejected; polarity mismatch vs OCV rejected
    def bad_chg_v(c):
        if c["id"] == chg_v["id"]:
            c["bench_expected"], c["actual"] = "4.20 V", "4.50 V"
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs_ub, bad_chg_v), 9))
    def cold_chg(c):
        if c["id"] == chg_t["id"]:
            c["actual"] = "-5 °C"
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs_ub, cold_chg), 9))
    # Skipping PSU battery-path before First real cell is rejected
    psu_bat = next(c for c in cs_ub if c["item"].startswith("Battery path on bench supply first"))
    def skip_psu_bat(c):
        if c["id"] == psu_bat["id"]:
            c["result"] = "OPEN"
    assert "GATE02" in rules(bringup.gate(_log_from_checks(tmp_path, cs_ub, skip_psu_bat), 8))

    # Primary battery board (no charger): no First charge rows, gets primary-cell isolation row
    nl_prim = _make({"BT1": ("CR2032", {"1": ("VBAT", "", P), "2": ("GND", "", P)}),
                     "U1": ("LDO", {"1": ("VBAT", "VIN", PI), "2": ("+1V8", "VOUT", PO), "3": ("GND", "GND", PI)}),
                     "C1": _c("VBAT"), "C2": _c("+1V8")})
    cs_prim = bringup.plan(analyze(nl_prim))
    assert not any(c["item"].startswith("First charge") for c in cs_prim)
    assert any("Primary / non-rechargeable" in c["item"] for c in cs_prim)

    # Cell-free board gets non-critical Phase 9 dry fit without cell reconnect + coating clean/dry/mask row
    demo_cs = bringup.run(str(DEMO / "good/demo.net")).sections["checks"]
    p9_dry = next(c for c in demo_cs if c["phase"] == 9 and "dry fit" in c["item"].lower())
    assert not p9_dry.get("critical") and "cell" not in p9_dry["item"].lower()
    assert any(c["phase"] == 9 and "conformal coating" in c["item"].lower() for c in demo_cs)


def test_l2_schema_rework_archive_and_gate_integrity(tmp_path):
    # Unknown keys, mixed-unit limits, conflicting unit, extra open_ok with finite max, malformed cross -> ValueError
    for bad_toml in (
        '[board]\nname = "x"\nbogus = "1"\n[[check]]\nid = "A-01"\nphase = 0\n',
        '[board]\nname = "x"\n[[extra]]\nid = "X-1"\nphase = 5\nlimits = { min_ohms = 100 }\n',
        '[board]\nname = "x"\n[[extra]]\nid = "X-1"\nphase = 5\nlimit = { min_ohms = 10, v_max = 5 }\n',
        '[board]\nname = "x"\n[[extra]]\nid = "X-1"\nphase = 5\nunit = "V"\nlimit = { min_ohms = 10 }\n',
        '[board]\nname = "x"\n[[extra]]\nid = "X-1"\nphase = 5\nopen_ok = true\nlimit = { max_ohms = 10 }\n',
        '[board]\nname = "x"\n[[check]]\nid = "A-01"\nphase = 5\ncross = { rail_id = "5A-02", rt = 0, rb = 10, leg = "gnd" }\n',
        '[board]\nname = "x"\n[[check]]\nid = "A-01"\nphase = 5\n[[rework]]\nwhat = "x"\nrecheck_readings = {}\n',
    ):
        p = tmp_path / "bad_l2.toml"
        p.write_text(bad_toml, encoding="utf-8")
        with pytest.raises(ValueError):
            bringup.gate(str(p), 6)

    # Qualitative extra with measure = false passes with descriptive text
    ex_vis = '\n[[extra]]\nid = "X-VIS"\nphase = 5\nitem = "conformal mask"\nexpected = "masked"\nmeasure = false\nactual = "all 3 connectors taped"\nresult = "PASS"\n'
    assert bringup.gate(make_log(tmp_path, extra=ex_vis), 6).count("error") == 0

    # Clearing netlist_sha256 fails GATE11 when --netlist is passed
    assert "GATE11" in rules(bringup.gate(make_log(tmp_path, board_over={"netlist_sha256": ""}), 6, str(DEMO / "good/demo.net")))

    # Different board title on rerun fails BU003
    out = tmp_path / "board_dir"
    bringup.run(str(DEMO / "good/demo.net"), str(out), title="board-SN001")
    assert "BU003" in rules(bringup.run(str(DEMO / "good/demo.net"), str(out), title="board-SN002"))

    # --force on corrupted non-list check table does not crash with TypeError or leave .tmp files
    (out / "bringup-log.toml").write_text('[board]\nname = "x"\ncheck = "corrupt"\n', encoding="utf-8")
    r_f = bringup.run(str(DEMO / "good/demo.net"), str(out), title="board-SN001", force=True)
    assert r_f.count("error") == 0 and not list(out.glob(".*.tmp"))

    # Same-phase rework (after_phase = 6 gated at phase 6) enforced; un-rechecked rework stops any phase; empty rechecked_ids fails
    rw_same = '\n[[rework]]\nwhat = "replaced U1"\nafter_phase = 6\nrechecked = false\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=rw_same), 6))
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=rw_same), 5))
    rw_empty = '\n[[rework]]\nwhat = "paste"\nafter_phase = 4\nrechecked = true\nrechecked_ids = []\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=rw_empty), 5))

    # Already-recorded out-of-bounds PASS in current phase is caught immediately (not ignored)
    def bad_p6_live(c):
        if c["id"] == "6-08":
            c["actual"] = "9.5 V"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, bad_p6_live), 6))

    # Markdown clearly marks [PRE] rows
    md = bringup.render_markdown([{"id": "6-01", "phase": 6, "item": "PSU", "how": "h", "expected": "e", "critical": True, "pre": True}], "t")
    assert "[PRE] PSU" in md


# ================================================================ Loop-3 triage regression tests
def test_l3_ocv_window_phase8_invariants_and_bare_pads(tmp_path):
    nl = _make({
        "U2": ("CN3065", {"1": ("VBUS", "IN", PI), "2": ("VSYS", "OUT", PO), "3": ("VBAT", "BAT", PO), "4": ("GND", "GND", PI)}),
        "J1": ("JST", {"1": ("VBAT", "", P), "2": ("GND", "", P)}),
        "J2": ("USB", {"1": ("VBUS", "VBUS", P), "2": ("GND", "GND", P)}),
        "C1": _c("VBUS"), "C2": _c("VSYS"), "C3": _c("VBAT"),
    })
    cs = bringup.plan(analyze(nl))
    # 8-01 power-removal check is pre=True and blocks gate --phase 8 when OPEN
    p8_01 = next(c for c in cs if c["phase"] == 8 and "Off-board wiring" in c["item"])
    assert p8_01.get("pre") is True
    assert "GATE02" in rules(bringup.gate(_log_from_checks(tmp_path, cs, lambda c: c.update(result="OPEN") if c["id"] == p8_01["id"] else None), 8))

    ocv = next(c for c in cs if c["item"].startswith("Cell open-circuit voltage"))
    pol = next(c for c in cs if c["item"].startswith("Battery lead polarity"))
    first_cell = next(c for c in cs if c["item"].startswith("First real cell"))
    chg_i = next(c for c in cs if c["item"].startswith("First charge current"))

    # Scalar bench_expected on ocv_window (e.g. "4.20 V" with 0.8 V deeply discharged cell) MUST FAIL GATE10
    def scalar_ocv(c):
        if c["id"] == ocv["id"]:
            c["bench_expected"], c["actual"] = "4.20 V", "0.8 V"
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs, scalar_ocv), 8))

    # Zero-lower-bound OCV range ("0 to 60 V") MUST FAIL GATE10
    def zero_ocv_rng(c):
        if c["id"] == ocv["id"]:
            c["bench_expected"], c["actual"] = "0 to 60 V", "3.75 V"
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs, zero_ocv_rng), 8))

    # Same-cell polarity vs OCV cross-check ACTUALLY EXECUTES and rejects mismatch (3.20 V vs 3.75 V)
    def mismatch_pol(c):
        if c["id"] == pol["id"]:
            c["actual"] = "3.20 V"
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs, mismatch_pol), 8))

    # First charge cannot PASS while First real cell is OPEN
    def open_real_cell(c):
        if c["id"] == first_cell["id"]:
            c["result"] = "OPEN"
    assert "GATE02" in rules(bringup.gate(_log_from_checks(tmp_path, cs, open_real_cell), 8))

    # First charge current rejects 0 A (strict=True on i_min=0.0)
    def zero_chg_i(c):
        if c["id"] == chg_i["id"]:
            c["bench_expected"], c["actual"] = "500 mA", "0 A"
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs, zero_chg_i), 9))

    # Bare battery pads: never solder a live cell directly; polarity tag matches OCV tag
    bare_nl = _make({
        "U2": ("BQ24075", {"1": ("VBUS", "IN", PI), "2": ("VSYS", "OUT", PO), "3": ("VBAT", "BAT", PO), "4": ("GND", "GND", PI)}),
        "TP1": ("TP", {"1": ("VBAT", "", P)}),
        "J2": ("USB", {"1": ("VBUS", "VBUS", P), "2": ("GND", "GND", P)}),
        "C1": _c("VBUS"), "C2": _c("VSYS"), "C3": _c("VBAT"),
    })
    bare_cs = bringup.plan(analyze(bare_nl))
    bare_pol = next(c for c in bare_cs if c["item"].startswith("Cell polarity"))
    bare_first = next(c for c in bare_cs if c["item"].startswith("First real cell"))
    assert "NEVER solder a live cell" in bare_pol["how"] and "pigtail" in bare_first["how"]
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, bare_cs, lambda c: c.update(actual="3.10 V") if c["id"] == bare_pol["id"] else None), 8))

    # Primary-cell board with a non-charger programming resistor gets measured primary-cell isolation (rejects 20 mA)
    prim_nl = _make({
        "BT1": ("CR2032", {"1": ("VBAT", "", P), "2": ("GND", "", P)}),
        "U1": ("LDO", {"1": ("VBAT", "VIN", PI), "2": ("+1V8", "VOUT", PO), "3": ("ILIM_N", "ILIM", "input"), "4": ("GND", "GND", PI)}),
        "R1": _r("ILIM_N", "GND", "10k"), "C1": _c("VBAT"), "C2": _c("+1V8"),
    })
    prim_cs = bringup.plan(analyze(prim_nl))
    assert not any(c["item"].startswith("First charge") for c in prim_cs)
    prim_iso = next(c for c in prim_cs if "Primary / non-rechargeable" in c["item"])
    assert prim_iso.get("measure") is True and prim_iso["limit"]["i_max"] <= 1e-4
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, prim_cs, lambda c: c.update(actual="20 mA") if c["id"] == prim_iso["id"] else None), 9))
    assert "GATE04" in rules(bringup.gate(_log_from_checks(tmp_path, prim_cs, lambda c: c.update(actual="20 mA charging") if c["id"] == prim_iso["id"] else None), 9))
    assert "GATE10" not in rules(bringup.gate(_log_from_checks(tmp_path, prim_cs, lambda c: c.update(actual="0 A") if c["id"] == prim_iso["id"] else None), 9))


def test_l3_scope_drop_sources_chassis_and_bare_ties(tmp_path):
    # Phase 0 scope check 0-01 is measured (v_abs_max=60 V): "120 V" fails GATE10, "120 V DC" fails GATE04
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, lambda c: c.update(actual="120 V") if c["id"] == "0-01" else None), 1))
    assert "GATE04" in rules(bringup.gate(make_log(tmp_path, lambda c: c.update(actual="120 V DC") if c["id"] == "0-01" else None), 1))
    assert "GATE10" not in rules(bringup.gate(make_log(tmp_path, lambda c: c.update(actual="5.0 V") if c["id"] == "0-01" else None), 1))

    # _scope_violations catches > 60 V even on bare-only DNP nets
    hv_dnp = _make({"C1": _c("+5V"), "C2": _c("+5V"), "R_HV": _r("+120V_OPT", "GND", "100k")}, dnp=("R_HV",))
    r_hv = bringup.run(str(_write_net(tmp_path, "hv_dnp.net", hv_dnp)))
    assert "BU006" in rules(r_hv)

    # Distinct external connectors J1 (VBUS) and J2 (VEXT) joined by 0R or diode are NEVER collapsed in drop_sources
    two_conn = _make({
        "J1": ("USB_C", {"1": ("VBUS", "VBUS", P), "2": ("GND", "GND", P)}),
        "J2": ("DC_Jack", {"1": ("+5V_EXT", "", P), "2": ("GND", "GND", P)}),
        "R_LINK": _r("VBUS", "+5V_EXT", "0R"),
        "U1": ("LDO", {"1": ("VBUS", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("GND", "GND", PI)}),
        "C1": _c("VBUS"), "C2": _c("+5V_EXT"), "C3": _c("+3V3"),
    })
    tc_cs = bringup.plan(analyze(two_conn))
    isos = [c for c in tc_cs if c["phase"] == 6 and c["item"].startswith("Source isolation:")]
    assert len(isos) == 2

    # Chassis-only ground (no circuit ground) fails BU002
    ch_only = _make({"C1": _c("+5V", "CHASSIS"), "C2": _c("+5V", "CHASSIS")})
    assert "BU002" in rules(bringup.run(str(_write_net(tmp_path, "chassis.net", ch_only))))

    # Single-rail multi-ground board gets bare-board AND 5A rail-to-non-return-ground checks
    sr_mg = _make({"C1": _c("+5V", "GND"), "C2": _c("+5V", "GND"), "J1": ("Shield", {"1": ("CHASSIS", "", P)})})
    sr_cs = bringup.plan(analyze(sr_mg))
    assert any(c["gate"] == "0B" and "non-return ground" in c["item"] for c in sr_cs)
    assert any(c["gate"] == "5A" and "non-return / chassis" in c["item"] for c in sr_cs)

    # 2-rail board whose only pair is bare-copper-tied omits impossible > 1 MΩ all-pairs isolation; Unbridged jumper is NOT a bare tie
    tied2 = _make({"C1": _c("+3V3"), "C2": _c("+3V3"), "C3": _c("+3V3_A"), "C4": _c("+3V3_A"),
                   "NT1": ("NetTie_2", {"1": ("+3V3", "", P), "2": ("+3V3_A", "", P)})},
                  lib={"NT1": "Device:NetTie_2"})
    t2_cs = bringup.plan(analyze(tied2))
    assert not any(c["gate"] == "0B" and "all pairs" in c["item"] for c in t2_cs)
    assert any(c["gate"] == "0B" and "copper tie" in c["item"] for c in t2_cs)

    unbr = _make({"C1": _c("+3V3"), "C2": _c("+3V3"), "C3": _c("+5V"), "C4": _c("+5V"),
                  "SJ1": ("SolderJumper_2_Unbridged", {"1": ("+3V3", "", P), "2": ("+5V", "", P)})})
    assert not bringup._is_bare_copper_tie(unbr.components["SJ1"])


def test_l3_parser_neg_pass_second_person_and_rework(tmp_path):
    # Comma-clause defect bypasses, 0 Ω/V measurements, fixed/cleared, bulging, pin open all caught; Gate 5B "leads reversed" & DNP "not fitted" allowed
    for bad in ("no bridges, polarity reversed", "no photo, D1 polarity reversed", "no issues found, D3 reversed",
                "0 V measured, cell swollen", "found 0 Ω short on 3V3", "fixed bridge on U2", "cell bulging", "U3 pin 4 open"):
        assert bringup._has_negative_pass(bad), bad
    for ok in ("no shorted, bridged or reversed parts, photo 14", "0 bridges, 0 shorts, all marks match",
               "leads reversed: 4.5 kΩ; reverse-polarity reading > 10 kΩ", "DNP parts not fitted, verified clear"):
        assert not bringup._has_negative_pass(ok), ok

    # Unicode digits rejected; Unicode minus accepted
    assert bringup.parse_reading("\uff11e-999 V") is None
    assert bringup.parse_reading("\uff11,000e3 Ω") is None
    assert bringup.parse_reading("\u22125.0 V") == (pytest.approx(-5.0), "V")

    # Second-person check rejects punctuation spoofing ("Alex." vs "Alex") and trivial names ("foo")
    assert not bringup._second_person_ok("Alex.", "Alex")
    assert not bringup._second_person_ok("foo", "Alex")
    assert bringup._second_person_ok("Jordan", "Alex")

    # Future-dated after_phase=9 does NOT bypass rework validation at phase 6; missing after_phase fails GATE05
    rw_fut = '\n[[rework]]\nwhat = "replaced U1"\nafter_phase = 9\nrechecked = true\nrechecked_ids = ["5A-02"]\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=rw_fut), 6))
    rw_no_ap = '\n[[rework]]\nwhat = "replaced U1"\nrechecked = true\nrechecked_ids = ["5A-02"]\n'
    assert "GATE05" in rules(bringup.gate(make_log(tmp_path, rework=rw_no_ap), 6))

    # Two successive reworks with slightly drifted readings PASS when [[check]] matches the latest rework
    p_base = make_log(tmp_path)
    data = tomllib.loads(Path(p_base).read_text())
    ids_req = [c["id"] for c in data["check"] if c.get("gate") in ("5A", "5B", "5C") and c.get("critical")]
    rr1 = {c["id"]: ("2100 Ω" if c["id"] == "5A-02" else c["actual"]) for c in data["check"] if c["id"] in ids_req}
    # Update 5C cross-check readings in rr1 for 2100 Ω
    for c in data["check"]:
        if c["id"] in rr1 and c.get("cross"):
            rr1[c["id"]] = good_reading(c, rail_ohms=2100.0)
    rr2 = {c["id"]: c["actual"] for c in data["check"] if c["id"] in ids_req}
    two_rw = (f'\n[[rework]]\nwhat = "cleared bridge #1 on U1"\nafter_phase = 5\nrechecked = true\n'
              f'rechecked_ids = {json.dumps(ids_req)}\nrechecked_readings = {bringup._toml_val(rr1)}\n'
              f'\n[[rework]]\nwhat = "touched up R4 joint"\nafter_phase = 5\nrechecked = true\n'
              f'rechecked_ids = {json.dumps(ids_req)}\nrechecked_readings = {bringup._toml_val(rr2)}\n')
    assert "GATE05" not in rules(bringup.gate(make_log(tmp_path, rework=two_rw), 6))

    # Unreadable archive log emits GATE11 warning instead of silent pass
    (tmp_path / "bringup-log.20260101-000000.toml").write_text("= corrupt toml [", encoding="utf-8")
    r_arch = bringup.gate(make_log(tmp_path), 6)
    assert any(f.rule == "GATE11" and f.severity == "warning" and "could not be read" in f.message for f in r_arch.findings)


def test_l3_gate5_physics_and_phase6_7_9_fixes(tmp_path):
    # DMM diode-mode test voltage runs BEFORE Gate 5B; unknown VIN vs +3V3 does NOT invert hi/lo polarity
    nl = _make({
        "U1": ("LDO", {"1": ("VIN", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("GND", "GND", PI)}),
        "FL1": ("EMI_Filter", {"1": ("VIN", "IN", P), "2": ("GND", "GND", P), "3": ("VIN_F", "OUT", P)}),
        "D1": ("TVS", {"1": ("VIN_F", "K", P), "2": ("GND", "A", P)}),
        "R_BL": _r("VIN_F", "GND", "100k"),
        "C1": _c("VIN"), "C2": _c("+3V3"),
    })
    cs = bringup.plan(analyze(nl))
    idx_dmm = next(i for i, c in enumerate(cs) if "DMM diode-mode" in c["item"])
    idx_5b = next(i for i, c in enumerate(cs) if c["gate"] == "5B")
    assert idx_dmm < idx_5b
    # FL1 3-pin feedthrough filter with GND shield recognized as joined in 5B
    assert any(c["gate"] == "5B" and "FL1" in c["item"] for c in cs)
    # VIN (unknown V) to +3V3 uses U1 input->output direction (body diode conducts +3V3 -> VIN, NOT VIN -> +3V3)
    vin_3v3 = next(c for c in cs if c["gate"] == "5B" and "VIN" in c["item"] and "+3V3" in c["item"])
    assert "from +3V3 to VIN" in vin_3v3["expected"] and "VIN into lower/output rail +3V3" in vin_3v3["expected"]

    # Gate 5B sub-ohm shunt rejects 0 Ω; parallel 50 Ω rejects exact 25 Ω; low_z_approved_by works on Gate 5B >= 0.5 Ω
    nl_5b = _make({
        "R_SH": ("0.2R", {"1": ("+5V", "", P), "2": ("+5V_S", "", P)}),
        "R1": _r("+3V3", "+3V3_A", "100"), "R2": _r("+3V3", "+3V3_A", "100"),
        "C1": _c("+5V"), "C2": _c("+5V_S"), "C3": _c("+3V3"), "C4": _c("+3V3_A"),
    })
    cs_5b = bringup.plan(analyze(nl_5b))
    sh_row = next(c for c in cs_5b if c["gate"] == "5B" and "R_SH" in c["item"])
    par_row = next(c for c in cs_5b if c["gate"] == "5B" and "R1" in c["item"])
    assert sh_row["limit"]["min_ohms"] > 0
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs_5b, lambda c: c.update(actual="0 Ω") if c["id"] == sh_row["id"] else None), 6))
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, cs_5b, lambda c: c.update(actual="25 Ω") if c["id"] == par_row["id"] else None), 6))
    # low_z_approved_by allows 5 Ω on unjoined 5B pair with 2nd person
    unjoined_5b = next(c for c in cs_5b if c["gate"] == "5B" and "+5V" in c["item"] and "+3V3" in c["item"] and "joined" not in c["item"])
    def ok_5b_lowz(c):
        if c["id"] == unjoined_5b["id"]:
            c["actual"], c["note"], c["low_z_approved_by"] = "5.0 Ω", "two 2.5 ohm core loads to GND; diode mode confirms no bridge", "Alex"
    assert "GATE10" not in rules(bringup.gate(_log_from_checks(tmp_path, cs_5b, ok_5b_lowz), 6))

    # Gate 5C: high-Z hz_override NEVER excuses > 1.10*healthy (open bottom); Gate 5A not-PASS fails 5C cross-check
    hz_nl = _make({"U1": ("LDO", {"1": ("+5V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("FB", "FB", "input"), "4": ("GND", "GND", PI)}),
                   "R1": _r("+3V3", "FB", "600k"), "R2": _r("FB", "GND", "1M"), "C1": _c("+5V"), "C2": _c("+3V3")})
    hz_cs = bringup.plan(analyze(hz_nl))
    hz_5a = next(c for c in hz_cs if c["gate"] == "5A" and c["item"].startswith("+3V3"))
    hz_5c_g = next(c for c in hz_cs if c["gate"] == "5C" and "to GND" in c["item"])
    def hz_open_hi(c):
        if c["id"] == hz_5a["id"]:
            c["actual"] = "1.6 MΩ"
        elif c["id"] == hz_5c_g["id"]:
            c["bench_expected"], c["actual"], c["note"] = "1.5 MΩ", "1.5 MΩ", "high-Z note should not excuse open resistor"
    assert "GATE10" in rules(bringup.gate(_log_from_checks(tmp_path, hz_cs, hz_open_hi), 6))

    # 2 Ω strap resistor does not create inverted min_ohms > max_ohms; 100k/10k EN divider lowers min_ohms below 10k; fixed R on TS not NTC
    div_nl = _make({
        "U1": ("Buck", {"1": ("+12V", "VIN", PI), "2": ("+3V3", "VOUT", PO), "3": ("EN_N", "EN", "input"), "4": ("GND", "GND", PI)}),
        "R_TOP": _r("EN_N", "+12V", "100k"), "R_BOT": _r("EN_N", "GND", "10k"),
        "U2": ("MCU", {"1": ("+3V3", "VDD", PI), "2": ("BOOT0", "BOOT0", "input"), "3": ("GND", "GND", PI)}),
        "R_LOW": _r("BOOT0", "GND", "2R"),
        "U3": ("BQ24075", {"1": ("+12V", "IN", PI), "2": ("VBAT", "BAT", PO), "3": ("TS_N", "TS", "input"), "4": ("GND", "GND", PI)}),
        "R_FIX": _r("TS_N", "GND", "10k"),
        "C1": _c("+12V"), "C2": _c("+3V3"), "C3": _c("VBAT"),
    })
    div_cs = bringup.plan(analyze(div_nl))
    b0_row = next(c for c in div_cs if c["gate"] == "5D" and "BOOT0" in c["item"])
    assert b0_row["limit"]["min_ohms"] < b0_row["limit"]["max_ohms"]
    en_up = next(c for c in div_cs if c["gate"] == "5D" and "EN_N" in c["item"] and "pull-up" in c["item"])
    assert en_up["limit"]["min_ohms"] < 10000.0
    ts_row = next(c for c in div_cs if c["gate"] == "5C" and "TS" in c["item"])
    assert ts_row["limit"]["min_ohms"] >= 8000.0 and ts_row["limit"]["max_ohms"] <= 11500.0  # fixed 10k, NOT 0.5x-1.5x NTC!

    # Phase 6/7/9: start-up peak rejects 0 V; ripple rejects -5 mV; exact_5pct rejects "0 to 60 V"; Phase 7 VBUS order enforced; Phase 9 dry fit pre=True
    def zero_peak(c):
        if c["phase"] == 7 and "start-up monotonicity" in c["item"] and "+3V3" in c["item"]:
            c["bench_expected"], c["actual"] = "3.6 V", "0 V"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, zero_peak), 8))

    def neg_ripple(c):
        if c["phase"] == 7 and "ripple" in c["item"] and "+3V3" in c["item"]:
            c["bench_expected"], c["actual"] = "-10 mV to 50 mV", "-5 mV"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, neg_ripple), 8))

    def wide_exact5(c):
        if c["id"] == "6-10":
            c["bench_expected"], c["actual"] = "0 to 60 V", "3.3 V"
    assert "GATE10" in rules(bringup.gate(make_log(tmp_path, wide_exact5), 7))

    def open_vbus_p7(c):
        if c["phase"] == 7 and c["item"].startswith("VBUS direction"):
            c["result"] = "OPEN"
    assert "GATE02" in rules(bringup.gate(make_log(tmp_path, open_vbus_p7), 7))

    # Hierarchical I2C sheet with "SDA" in sheet path still pairs SDA/SCL; USB D+/D- with letter suffix pairs cleanly
    hier_nl = _make({
        "C1": _c("+3V3"), "C2": _c("+3V3"),
        "R1": _r("/SDA_BUS/SDA", "+3V3", "4.7k"), "R2": _r("/SDA_BUS/SCL", "+3V3", "4.7k"),
        "J1": ("USB_C", {"1": ("VBUS", "VBUS", P), "2": ("USB_DP_A", "D+", P), "3": ("USB_DM_A", "D-", P), "4": ("GND", "GND", P)}),
        "C3": _c("VBUS"), "C4": _c("VBUS"),
    })
    h_cs = bringup.plan(analyze(hier_nl))
    h_items = [c["item"] for c in h_cs]
    assert "I2C /SDA_BUS/SDA to /SDA_BUS/SCL" in h_items
    assert "USB USB_DP_A to USB_DM_A" in h_items
    dp_vbus = next(c for c in h_cs if c["item"] == "USB USB_DP_A to VBUS")
    assert dp_vbus.get("critical") and dp_vbus.get("no_waive")
    i2c_pu = next(c for c in h_cs if c["item"] == "I2C /SDA_BUS/SDA to +3V3")
    assert "BLACK on" in i2c_pu["how"] and "RED on" in i2c_pu["how"]
