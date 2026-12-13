"""Generate a board-specific bring-up plan from the netlist, and gate progress through it.

``pcbkit bringup`` writes the plan as Markdown (for the bench) and as a TOML log (for the
agent and the record). Fill in ``actual`` and ``result`` while working at the bench.

``pcbkit gate`` reads the log and asks: "is the checklist before phase N (plus any unpowered
pre-power / pre-cell checks of phase N) complete and consistent?"
It exits 0 only when every required check passed with a reading inside its limits (or is NA with
a note, and a second person's approval on a waivable critical check), nothing failed, every
rework was re-checked, and the plan was not edited. Exit 0 is not permission to power: a named
person authorizes that. `--phase 10` asks whether every phase (0 to 9) is finished.

Phases follow docs/bringup-standard.md.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
import tomllib
from pathlib import Path

from ..analysis import (BOOTSTRAP_PIN, Analysis, _pin_name, active_low, analyze, is_battery_rail, power_tree,
                        probe_point, resistors)
from ..netlist import load
from ..report import Report
from ..values import is_ac_net, is_chassis, is_ground, parse_value, rail_voltage, short_net

PHASES = {
    0: "Bench, ESD, bare PCB and parts",
    1: "Paste print",
    2: "Placement and polarity",
    3: "Reflow",
    4: "Post-reflow optical inspection (unpowered)",
    5: "Unpowered electrical gates",
    6: "Current-limited first power and rail validation",
    7: "Clocks, firmware and one-at-a-time subsystems",
    8: "Off-board wiring, battery and fragile peripherals",
    9: "Enclosure, coating and sign-off",
}

DONE = 10   # `gate --phase 10` asks "is every phase finished?"
STOP = ("< 10 Ω in Ω mode = STOP, do not power (unless a schematic-verified low-Z load >= 0.5 Ω lead-nulled is explained in note and "
        "approved by a second person in low_z_approved_by); 10 Ω-1 kΩ = explain it (known-good board or datasheet) before power")


MAX_V = 60.0     # this standard covers low-voltage DC boards only; above it, or anything mains-connected, is out of scope

# A reading is one number, an SI prefix (case-sensitive: m = milli, M = mega) and a unit, and nothing else.
# Prose, ranges, test-point names and conditions go in note, so 'TP12 0 Ω' or '0.2 Ω with SW1 open' is no reading.
_READ = re.compile(r"(?P<num>[-+]?(?:[0-9]+(?:[.,][0-9]+)?|[.,][0-9]+)(?:[eE][-+]?[0-9]+)?)\s*(?P<pfx>[pnu\u00b5\u03bcmkKMG]?)\s*"
                   r"(?P<unit>\u03a9|\u2126|(?i:ohms?)|(?i:v)|(?i:a)|(?i:hz)|°[Cc])")
_OPEN = re.compile(r"(?i:O\.?L\.?|0\.?L|open|overload|∞)(?:\s*(?P<uohm>[kMG]?(?:\u03a9|\u2126|(?i:ohms?))))?")
_RANGE = re.compile(
    r"(?P<lo>[-+]?(?:[0-9]+(?:[.,][0-9]+)?|[.,][0-9]+)(?:[eE][-+]?[0-9]+)?)\s*"
    r"(?P<lpfx>[pnu\u00b5\u03bcmkKMG]?)\s*(?P<lunit>\u03a9|\u2126|(?i:ohms?)|(?i:v)|(?i:a)|(?i:hz)|°[Cc])?\s*"
    r"(?:to|\u2013|\u2014|-)\s*"
    r"(?P<hi>[-+]?(?:[0-9]+(?:[.,][0-9]+)?|[.,][0-9]+)(?:[eE][-+]?[0-9]+)?)\s*"
    r"(?P<hpfx>[pnu\u00b5\u03bcmkKMG]?)\s*(?P<hunit>\u03a9|\u2126|(?i:ohms?)|(?i:v)|(?i:a)|(?i:hz)|°[Cc])"
)
_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "\u00b5": 1e-6, "\u03bc": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9,
         "": 1.0}
_UNIT = {"\u03c9": "ohm", "\u2126": "ohm", "ohm": "ohm", "ohms": "ohm", "v": "V", "a": "A", "hz": "Hz", "°c": "°C"}
PLACEHOLDER = {"", "x", "ok", "okay", "-", "--", "pass", "passed", "tbd", "?", "y", "yes", "yep", "yup", "true", "done",
               "n/a", "n.a", "na", "fine", "good", "all good", "looks good", "looks fine", "seems good", "seems fine",
               "probably fine", "lgtm", "none", "nil", "skip", "skipped", "same", "as above", "see above",
               "-/-", "...", "check", "checked", "checked ok", "verified", "confirmed", "correct", "nominal",
               "complete", "completed", "as expected", "passed ok", "test", "asdf"}
_NEG_PASS = re.compile(
    r"(?<!leads\s)(?<!probes\s)\breversed\b"
    r"|\breverse\s+polarity(?!\s+(?:reading|resistance|check|test|measurement|protection))\b"
    r"|\b(fail(?:ed|ure|s|ing)?|wrong|backward(?:s)?|incorrect(?:ly)?|short(?:ed|s|ing)?|"
    r"bridg(?:ed|e|es|ing)|swollen|swelling|puffy|bulg(?:ed|ing|e)|dent(?:ed|s)?|"
    r"leak(?:s|ed|ing)?|vent(?:ed|ing)|punctur(?:ed|e)|damag(?:ed|e)|crack(?:ed|s|ing)?|"
    r"melt(?:ed|ing)?|scorch(?:ed|ing)?|corrod(?:ed|ing)|deform(?:ed|ity)|"
    r"burnt|burned|smok(?:e|ed|ing)|overheat(?:ed|ing)?|over-?volt(?:ed|age)?|"
    r"tombston(?:ed|e|es|ing)|solder\s+balls?|bent\s+(?:pin|lead|tab)s?|rotated|"
    r"missing|misalign(?:ed)?|lifted|cold\s+joint|"
    r"open\s+(?:joint|pad|pin|circuit|resistor|fuse|leg|part)|pin\s+\w+\s+open|"
    r"mismatch(?:ed)?|out\s+of\s+scope|unverified|skipped|disconnected|"
    r"not\s+(?:checked|verified|tested|fitted|populated|measured|done))\b",
    re.I,
)
_NEG_WORD = re.compile(r"(?:\b(?:no|not|zero|without|none|never)\b|(?<![A-Za-z0-9])0(?![.,0-9])\b)", re.I)
_MEAS_AFTER_ZERO = re.compile(r"^\s*(?:[pnu\u00b5\u03bcmkKMG]?(?:\u03a9|\u2126|ohms?|v|a|hz|°c)\b)", re.I)

LIMIT_KEYS = frozenset({
    "min_ohms", "max_ohms", "explain_below",
    "v_min", "v_max", "v_abs_max", "v_explain_below",
    "i_min", "i_max", "t_min", "t_max",
})
_LIMIT_UNIT = {
    "min_ohms": "ohm", "max_ohms": "ohm", "explain_below": "ohm",
    "v_min": "V", "v_max": "V", "v_abs_max": "V", "v_explain_below": "V",
    "i_min": "A", "i_max": "A", "t_min": "°C", "t_max": "°C",
}


def _is_placeholder(text) -> bool:
    t = str(text or "").strip()
    norm = re.sub(r"[.!?,;]+$", "", t).strip().lower()
    return not t or norm in PLACEHOLDER or not any(ch.isalnum() for ch in t)


def _is_trivial_text(text) -> bool:
    """Stricter check for qualitative PASS descriptions and technical notes (rejects 'aaa', '123', 'test123')."""
    if _is_placeholder(text):
        return True
    t = re.sub(r"[.!?,;]+$", "", str(text or "").strip())
    alnum = [ch.lower() for ch in t if ch.isalnum()]
    if len(alnum) < 2 or not any(ch.isalpha() for ch in alnum):
        return True
    if len(set(alnum)) == 1:
        return True
    if re.fullmatch(r"(?:test|dummy|foo|bar|baz|abc|asdf|qwer|xxx)\d*", t, re.I):
        return True
    return False


def _has_negative_pass(text: str) -> bool:
    """True if a qualitative PASS description asserts a defect/failure without negation ('polarity reversed')."""
    for m in _NEG_PASS.finditer(text):
        before = text[max(0, m.start() - 80):m.start()]
        # Do not let a negation carry across a sentence/clause boundary.
        clause = re.split(r"[.;:\n]|\b(?:but|however|except)\b", before, flags=re.I)[-1]
        matched = m.group(0).lower()
        if matched in ("not fitted", "not populated") and re.search(
                r"\b(?:dnp|dni|dnf|optional|unpopulated|no\s+cell|cell)\b", clause, re.I):
            continue
        # Check direct negation in the same comma-free segment (never treating '0 Ω' or '0 V' measurements as negation).
        tail = clause.rsplit(",", 1)[-1]
        negated = False
        for nm in _NEG_WORD.finditer(tail):
            after_neg = tail[nm.end():]
            if nm.group(0) == "0" and _MEAS_AFTER_ZERO.match(after_neg):
                continue
            words = [w for w in re.split(r"\s+", after_neg.strip()) if w]
            if len(words) <= 4:
                negated = True
                break
        if negated:
            continue
        # Allow comma-separated defect lists like "no shorted, bridged or reversed parts" ONLY when every
        # comma-separated item after the negation word is itself a defect term (never across arbitrary clauses).
        if "," in clause:
            for nm in _NEG_WORD.finditer(clause):
                after_neg = clause[nm.end():]
                if nm.group(0) == "0" and _MEAS_AFTER_ZERO.match(after_neg):
                    continue
                parts = [p.strip() for p in re.split(r",|\b(?:or|and|nor)\b", after_neg, flags=re.I) if p.strip()]
                if parts and len(parts) <= 4 and all(_NEG_PASS.fullmatch(p) for p in parts):
                    negated = True
                    break
        if not negated:
            return True
    return False


def _canon_unit(u: str) -> str:
    key = u.lower()
    if key not in _UNIT:
        raise ValueError(f"unsupported unit {u!r}")
    return _UNIT[key]


def _ambig_comma(num: str) -> bool:
    """True for locale-ambiguous comma numbers like '1,000' or '1,000e3' (not leading-zero decimals like '0,125')."""
    return bool(re.fullmatch(r"[-+]?[1-9][0-9]{0,2},[0-9]{3}(?:[eE][-+]?[0-9]+)?", num))


def _underflowed_zero(num: str, val: float) -> bool:
    """True when a nonzero mantissa underflows floating-point to 0.0 (e.g. '1e-999')."""
    mant = re.split(r"[eE]", num, maxsplit=1)[0]
    return val == 0.0 and any(ch in "123456789" for ch in mant)


def parse_reading(text) -> tuple[float, str | None] | None:
    """(value, unit) of a bench reading: '4.7 kΩ' -> (4700, 'ohm'), 'OL' -> (inf, None), '-0.02 V' -> (-0.02, 'V').
    None unless the whole text is one reading with its unit."""
    t = str(text or "").strip().replace("\u2212", "-")
    mo = _OPEN.fullmatch(t)
    if mo:
        return float("inf"), ("ohm" if mo["uohm"] else None)
    m = _READ.fullmatch(t)
    if not m or (m["unit"].lower() == "°c" and m["pfx"]):
        return None
    num = m["num"]
    if _ambig_comma(num):
        return None     # '1,000' is 1000 or 1.000 depending on locale: ask for an unambiguous number
    val = float(num.replace(",", ".")) * _MULT[m["pfx"]]
    if not math.isfinite(val) or _underflowed_zero(num, val):
        return None
    return val, _canon_unit(m["unit"])


def parse_expected(text) -> tuple[str, float, str | None] | tuple[str, float, float, str] | None:
    """Parse bench_expected: either ('exact', value, unit) or ('range', lo, hi, unit)."""
    p = parse_reading(text)
    if p is not None:
        return ("exact", p[0], p[1])
    t = str(text or "").strip().replace("\u2212", "-")
    m = _RANGE.fullmatch(t)
    if not m:
        return None
    if m["hunit"].lower() == "°c" and (m["hpfx"] or m["lpfx"]):
        return None
    for part in (m["lo"], m["hi"]):
        if _ambig_comma(part):
            return None
    hunit = _canon_unit(m["hunit"])
    lunit = _canon_unit(m["lunit"]) if m["lunit"] else hunit
    if lunit != hunit:
        return None
    lpfx = m["lpfx"] if (m["lpfx"] or m["lunit"]) else m["hpfx"]
    lo = float(m["lo"].replace(",", ".")) * _MULT[lpfx]
    hi = float(m["hi"].replace(",", ".")) * _MULT[m["hpfx"]]
    if not (math.isfinite(lo) and math.isfinite(hi)) or _underflowed_zero(m["lo"], lo) or _underflowed_zero(m["hi"], hi) or lo > hi:
        return None
    return ("range", lo, hi, hunit)


def reading(text) -> float | None:
    """The value of a bench reading ('4.7 kΩ' -> 4700, 'OL' -> inf), or None if the text is not one reading."""
    p = parse_reading(text)
    return p[0] if p else None


def _fmt_ohms(x: float) -> str:
    for unit, div in (("MΩ", 1e6), ("kΩ", 1e3)):
        if x >= div:
            return f"{x / div:.3g} {unit}"
    return f"{x:.3g} Ω"


SWITCH_PREFIX = ("SW", "S", "JP", "SJ")
VBUS_NET = re.compile(
    r"(^|[_/+])(V_?BUS|V_?USB|USB_?5V|5V_?USB|\d+V\d*_?USB)"
    r"(?:$|_(?!(?:SENSE|SNS|MON|DET|DIV|ADC|FB|EN|PG|FLT|FAULT|STAT|CTRL|MEAS|REF)\b)[A-Z0-9_]+|\d+)$",
    re.I,
)
SOURCE_NET = re.compile(
    r"(^|[_/+])(?:(?:V_?BUS|V_?USB|USB_?5V|5V_?USB|V_?IN|VCC_?IN|VDD_?IN|POE_?IN|"
    r"V_?DC_?IN|V_?EXT|DC_?IN|CHG_?IN|EXT_?PWR|PWR_?IN|ADAPT(?:ER)?|JACK|\d+V\d*_?(?:IN|JACK|USB|EXT|DC))"
    r"(?:$|_(?!(?:SENSE|SNS|MON|DET|DIV|ADC|FB|EN|PG|FLT|FAULT|STAT|CTRL|MEAS|REF|LINK)\b)[A-Z0-9_]+|\d+)"
    r"|V_?DC)$",
    re.I,
)
NEG_RAIL = re.compile(r"^(?:[ADPV]?VEE\w*|V_?NEG\w*|NEG(?:_?\d|$)|-|V-(?:\d|$)|(?:VS|VCC|VDD)-)|(^|_)MINUS$", re.I)    # matches netlint._negative
MAINS_NET = re.compile(
    r"(^|[_/+-])(MAINS\w*|AC_?(?:IN\w*|[LN]\d?|LINE|LIVE|NEUT\w*|[12])|ACIN\w*|LINE_?AC|LIVE_?AC|NEUTRAL|"
    r"\d+V_?AC\w*|VAC(?:_?(?:IN|L|N|\d+))?|HIGH_?VOLT\w*|HVDC\w*|VHV\w*|"
    r"HV(?:[+-]|_(?:BUS|RAIL|DC|IN|OUT|POS|NEG|PWR|\d+\w*))?)$"
    r"|^(?:L[123]?|N1?|LINE|LIVE|HOT)$",
    re.I,
)
_BARE_TIE = re.compile(r"\bnet_?tie\w*|(?<![a-z])bridged", re.I)
_BRIDGED_PINS = re.compile(r"(?<![a-z])bridged([1-9])([1-9])", re.I)
_POLY_FUSE = re.compile(r"poly|fuse|resettable", re.I)
_PTC_FUSE = re.compile(r"\bptc\b", re.I)
_THERM_WORD = re.compile(r"therm|ntc|sensor|temp", re.I)
_SIGNAL_HOP = re.compile(r"(^|[_/])(FB\d*|SENSE\w*|SNS\w*|ADC\w*|DIV\w*|MON\w*|MEAS\w*|TS\d*|NTC\d*)($|_)", re.I)
_CONNECTOR_PFX = ("J", "CN", "P", "CON", "BT", "BAT", "B", "W")
_EXT_CONN_PFX = ("J", "CN", "P", "CON")


def _negative(net: str) -> bool:
    """True for a negative power rail; matches netlint._negative."""
    v = rail_voltage(net)
    return (v is not None and v < 0) or (v is None and bool(NEG_RAIL.search(short_net(net))))


def _is_bare_copper_tie(comp) -> bool:
    return comp.prefix == "NT" or bool(_BARE_TIE.search(comp.ident()))


def _bare_tie_pin_pairs(comp, pins: dict[str, str]) -> list[tuple[str, str]]:
    """Return non-ground net pairs joined in bare copper by a NetTie or Bridged solder jumper."""
    if not _is_bare_copper_tie(comp):
        return []
    m_bp = _BRIDGED_PINS.search(comp.ident())
    if m_bp:
        n1, n2 = pins.get(m_bp.group(1)), pins.get(m_bp.group(2))
        if n1 and n2 and n1 != n2 and not is_ground(n1) and not is_ground(n2):
            return [(n1, n2)]
        return []
    nets = [n for n in dict.fromkeys(pins.values()) if not is_ground(n)]
    if 2 <= len(nets) <= 4 and len(pins) <= 6:
        return [(nets[i], nets[j]) for i in range(len(nets)) for j in range(i + 1, len(nets))]
    return []


def _join_graph(nl, rails_set: set[str] | None = None) -> dict[str, list[tuple[str, str, float, str, bool]]]:
    """Parts that join two non-ground nets at low resistance, both ways: inductors, ferrites, fuses, polyfuses,
    net ties, bridged jumpers, resistors <= 100 kΩ ('link', filtered to equiv < 1 kΩ), 4-pin Kelvin shunts,
    and switches/jumpers ('switch'). net -> [(net, ref, ohms, kind, reactive_or_fuse)]."""
    g: dict[str, list[tuple[str, str, float, str, bool]]] = {}

    def link(a: str, b: str, ref: str, ohm: float, kind: str, reactive: bool) -> None:
        g.setdefault(a, []).append((b, ref, ohm, kind, reactive))
        g.setdefault(b, []).append((a, ref, ohm, kind, reactive))

    for ref, comp in nl.components.items():
        pins = nl.pins_of(ref)
        nets = [n for n in dict.fromkeys(pins.values()) if not is_ground(n)]
        if len(nets) < 2:
            continue
        if _is_bare_copper_tie(comp):
            bt_pairs = _bare_tie_pin_pairs(comp, pins)
            for na, nb in bt_pairs:
                link(na, nb, ref, 0.0, "link", False)
            # For 3-pad partial bridged jumpers (e.g. SolderJumper_3_Bridged12), unbridged pads are not linked.
            continue
        if comp.prefix == "R" and len(pins) == 4 and comp.ohms is not None and comp.ohms <= 10.0:
            # 4-terminal Kelvin current-sense shunt: connect its two power rails (or its two distinct nets)
            cand = ([n for n in nets if n in rails_set] if (rails_set and len(nets) > 2) else nets)
            if len(cand) == 2:
                link(cand[0], cand[1], ref, comp.ohms, "link", False)
            continue
        if comp.prefix in SWITCH_PREFIX and 2 <= len(nets) <= 6:
            for i in range(len(nets)):
                for j in range(i + 1, len(nets)):
                    link(nets[i], nets[j], ref, 0.0, "switch", False)
            continue
        # 2-pin or feedthrough/shielded-ground (3-4 pin with ground shield pin(s)) L/FB/F/FL/PTC links
        is_poly_rt = (
            comp.prefix == "RT"
            and (comp.ohms is None or comp.ohms <= 10.0)
            and (bool(_POLY_FUSE.search(comp.ident()))
                 or (bool(_PTC_FUSE.search(comp.ident())) and not _THERM_WORD.search(comp.ident())))
        )
        if comp.prefix in ("L", "FB", "F", "FL", "PTC") or is_poly_rt:
            if len(nets) == 2 and (len(pins) == 2 or (len(pins) <= 4 and all(n in nets or is_ground(n) for n in pins.values()))):
                link(nets[0], nets[1], ref, 0.0, "link", True)
            continue
        if len(pins) != 2 or len(nets) != 2 or any(is_ground(x) for x in pins.values()):
            continue
        if comp.prefix == "R" and comp.ohms is not None and comp.ohms <= 100000.0:
            link(nets[0], nets[1], ref, comp.ohms, "link", False)
    return g


def _passive_filter_nodes(nl, rails_set: set[str]) -> set[str]:
    """Nets allowed as intermediate hops for rail-joining paths: rails or power-filter nodes touching only passives
    (including shunt TVS/ESD diodes and bleed resistors to ground)."""
    ok = set(rails_set)
    for net, nodes in nl.nets.items():
        if is_ground(net) or net in ok or not nodes or _SIGNAL_HOP.search(short_net(net)):
            continue
        valid = True
        for n in nodes:
            if n.ref not in nl.components or len(nl.pins_of(n.ref)) > 4:
                valid = False
                break
            comp = nl.components[n.ref]
            if comp.prefix in ("L", "FB", "F", "FL", "PTC", "NT", "C", "CP", "SW", "S", "JP", "SJ", "TP"):
                continue
            if comp.prefix == "R":
                other = nl.other_net(n.ref, net)
                if other and is_ground(other):
                    continue  # shunt bleed resistor to ground of any value is harmless on a filter node
                if comp.ohms is not None and comp.ohms < 10000.0:
                    continue
                valid = False
                break
            if comp.prefix in ("D", "Z", "ZD", "TVS", "ESD") and len(nl.pins_of(n.ref)) == 2:
                other = nl.other_net(n.ref, net)
                if other and is_ground(other):
                    continue  # shunt TVS/clamp diode to ground on an input filter node
                valid = False
                break
            valid = False
            break
        if valid:
            ok.add(net)
    return ok


def _join_path(g, src: str, dst: str, switches: bool, allowed: set[str] | None = None,
               skip_refs: set[str] | None = None, zero_only: bool = False) -> list[tuple[str, float, str, bool]] | None:
    """The shortest chain of joining parts from src to dst, through allowed non-ground nodes: [(ref, ohms, kind, reactive)]."""
    prev: dict[str, tuple[str, str, float, str, bool] | None] = {src: None}
    queue = [src]
    while queue:
        net = queue.pop(0)
        if net == dst:
            out = []
            while prev[net]:
                before, ref, ohm, kind, reactive = prev[net]
                out.append((ref, ohm, kind, reactive))
                net = before
            return out[::-1]
        for n2, ref, ohm, kind, reactive in g.get(net, []):
            if skip_refs and ref in skip_refs:
                continue
            if zero_only and (kind == "switch" or ohm > 1e-6):
                continue
            if n2 not in prev and (switches or kind != "switch") and (allowed is None or n2 == dst or n2 in allowed):
                prev[n2] = (net, ref, ohm, kind, reactive)
                queue.append(n2)
    return None


def _all_switches(g, src: str, dst: str, allowed: set[str]) -> list[str]:
    """Find every switch/jumper ref across all parallel switch paths between src and dst."""
    found: set[str] = set()
    blocked: set[str] = set()
    while True:
        spath = _join_path(g, src, dst, switches=True, allowed=allowed, skip_refs=found | blocked)
        if not spath:
            break
        sws = [x[0] for x in spath if x[2] == "switch"]
        if not sws:
            # Skip non-switch high-R bypass edges on this path so parallel switch paths are still found.
            blocked.update(x[0] for x in spath)
            continue
        found.update(sws)
    return sorted(found)


def _join_equiv(g, src: str, dst: str, allowed: set[str]) -> tuple[list[str], float | None, bool] | None:
    """Return (refs, equivalent_ohms, has_reactive_or_fuse) for the non-switch joining network between src and dst
    (only when equivalent_ohms < 1000 Ω), or None if disconnected or >= 1 kΩ. Uses nodal conductance analysis so
    parallel and series paths compute exact equivalent resistance and lists only current-carrying parts."""
    shortest = _join_path(g, src, dst, switches=False, allowed=allowed)
    if not shortest:
        return None
    # Fast exact check: pure 0-ohm path (ferrites, inductors, fuses, 0R links) takes priority over parallel resistors.
    zpath = _join_path(g, src, dst, switches=False, allowed=allowed, zero_only=True)
    if zpath:
        return [x[0] for x in zpath], 0.0, any(x[3] for x in zpath)
    # Collect the connected component of non-switch link edges within allowed nodes.
    comp_nodes = {src}
    queue = [src]
    edges: dict[str, tuple[str, str, float, bool]] = {}
    while queue:
        u = queue.pop(0)
        for v, ref, ohm, kind, reactive in g.get(u, []):
            if kind == "switch" or (v != dst and v not in allowed):
                continue
            edges.setdefault(ref, (u, v, ohm, reactive))
            if v not in comp_nodes:
                comp_nodes.add(v)
                queue.append(v)
    # Union-find to contract 0-ohm links (ferrites, inductors, fuses, 0R jumpers)
    parent = {n: n for n in comp_nodes}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for u, v, ohm, _ in edges.values():
        if ohm <= 1e-6:
            ru, rv = find(u), find(v)
            if ru != rv:
                parent[ru] = rv
    s_root, d_root = find(src), find(dst)
    if s_root == d_root:
        return [x[0] for x in shortest], 0.0, any(x[3] for x in shortest)
    # Solve G * V = I with V[d_root] = 0 and I[s_root] = 1 A
    roots = sorted({find(n) for n in comp_nodes} - {d_root})
    idx = {r: i for i, r in enumerate(roots)}
    n = len(roots)
    mat = [[0.0] * (n + 1) for _ in range(n)]
    mat[idx[s_root]][n] = 1.0
    res_edges: list[tuple[str, str, str, str, str, float, bool]] = []
    for ref, (u, v, ohm, reactive) in sorted(edges.items()):
        if ohm <= 1e-6:
            continue
        ru, rv = find(u), find(v)
        if ru == rv:
            continue
        res_edges.append((ref, u, v, ru, rv, ohm, reactive))
        cond = 1.0 / ohm
        if ru in idx:
            mat[idx[ru]][idx[ru]] += cond
        if rv in idx:
            mat[idx[rv]][idx[rv]] += cond
        if ru in idx and rv in idx:
            mat[idx[ru]][idx[rv]] -= cond
            mat[idx[rv]][idx[ru]] -= cond
    # Gaussian elimination with partial pivoting
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(mat[r][col]))
        if abs(mat[piv][col]) < 1e-18:
            return [x[0] for x in shortest], None, any(x[3] for x in shortest)
        mat[col], mat[piv] = mat[piv], mat[col]
        scale = mat[col][col]
        for j in range(col, n + 1):
            mat[col][j] /= scale
        for row in range(n):
            if row != col and mat[row][col]:
                f = mat[row][col]
                for j in range(col, n + 1):
                    mat[row][j] -= f * mat[col][j]
    r_eq = mat[idx[s_root]][n]
    if not math.isfinite(r_eq) or r_eq < 0:
        return [x[0] for x in shortest], None, any(x[3] for x in shortest)
    if r_eq >= 1000.0:
        return None
    volts_r = {r: mat[i][n] for r, i in idx.items()}
    volts_r[d_root] = 0.0
    # Keep only resistive edges that carry non-negligible test current (drops dangling snubbers / dead branches)
    used_refs: list[str] = []
    attach_by_root: dict[str, set[str]] = {s_root: {src}, d_root: {dst}}
    has_reactive = False
    tol_v = 1e-9 * max(r_eq, 1e-6)
    for ref, u, v, ru, rv, ohm, reactive in res_edges:
        if abs(volts_r.get(ru, 0.0) - volts_r.get(rv, 0.0)) > tol_v:
            used_refs.append(ref)
            attach_by_root.setdefault(ru, set()).add(u)
            attach_by_root.setdefault(rv, set()).add(v)
            has_reactive = has_reactive or reactive
    # Include series 0-ohm links inside supernodes that connect distinct current-carrying attachment nodes
    for nodes_in_super in attach_by_root.values():
        if len(nodes_in_super) < 2:
            continue
        ordered = sorted(nodes_in_super)
        base = ordered[0]
        for other in ordered[1:]:
            zp = _join_path(g, base, other, switches=False, allowed=allowed, zero_only=True)
            if zp:
                for ref, _, _, reactive in zp:
                    if ref not in used_refs:
                        used_refs.append(ref)
                    has_reactive = has_reactive or reactive
    return (sorted(used_refs) or [x[0] for x in shortest]), r_eq, has_reactive


def _usable_rails(a: Analysis, pt=None) -> list[str]:
    """Rails to include in per-rail checks: >1 fitted endpoint, isolated intermediate node, driven by a power output,
    or exposed on a connector/holder/wire-pad/test-point."""
    nl = a.nl
    pt = pt or power_tree(nl)
    driven = {n for part in pt.parts.values() for n in part.outputs}
    out = []
    for r in a.rails:
        nodes = nl.nets.get(r, [])
        if (len(nodes) > 1 or r in a.intermediate or r in driven
                or any(n.pintype == "power_out" for n in nodes)
                or any(n.ref in nl.components and nl.components[n.ref].prefix in (*_CONNECTOR_PFX, "TP") for n in nodes)):
            out.append(r)
    return out


def _scope_violations(a: Analysis, extra_nets: list[str] | None = None) -> list[str]:
    """Return human-readable reasons the board is above MAX_V or mains-connected (out of scope for BU006)."""
    reasons: list[str] = []
    all_nets = list(dict.fromkeys(list(a.rails) + list(a.nl.nets.keys()) + list(extra_nets or [])))
    high = [x for x in all_nets if abs(rail_voltage(x) or 0) > MAX_V]
    if high:
        reasons.append(f"rails/nets above {MAX_V:g} V ({', '.join(high[:6])})")
    known = [(x, v) for x in all_nets if (v := rail_voltage(x)) is not None]
    if len(known) >= 2:
        lo_n, lo_v = min(known, key=lambda kv: kv[1])
        hi_n, hi_v = max(known, key=lambda kv: kv[1])
        if hi_v - lo_v > MAX_V and not high:
            reasons.append(f"rail-to-rail span {hi_n} to {lo_n} ({hi_v - lo_v:g} V) exceeds {MAX_V:g} V")
    mains = sorted(n for n in all_nets if MAINS_NET.search(short_net(n)) or is_ac_net(n))
    if mains:
        reasons.append(f"mains or high-voltage net(s) ({', '.join(mains[:6])})")
    return reasons


def _find_sources(a: Analysis, pt, rails: list[str], graph, allowed_join: set[str]) -> list[str]:
    """Identify distinct external bench input sources, collapsing internal downstream taps while NEVER
    collapsing two nets that terminate on distinct external connectors."""
    nl = a.nl
    pt_outputs = {n for part in pt.parts.values() for n in part.outputs}
    pt_inputs = {n for part in pt.parts.values() for n in part.inputs}
    raw_sources = [n for n in rails if not is_battery_rail(n) and (
        SOURCE_NET.search(short_net(n))
        or (n in pt_inputs and n not in pt_outputs and nl.refs_on(n, _EXT_CONN_PFX))
    )]
    drop_sources: set[str] = set()
    for i_s, s1 in enumerate(raw_sources):
        for s2 in raw_sources[i_s + 1:]:
            s1_conns = set(nl.refs_on(s1, _EXT_CONN_PFX))
            s2_conns = set(nl.refs_on(s2, _EXT_CONN_PFX))
            # Never collapse two sources that belong to distinct external power connectors: direct or diode-joined
            # external ports MUST keep Phase 6/7/8 back-feed isolation tests.
            if s1_conns and s2_conns and not (s1_conns & s2_conns):
                continue
            eq_s = _join_equiv(graph, s1, s2, allowed_join)
            same_path = (eq_s is not None and eq_s[1] is not None and eq_s[1] <= 10.0)
            if not same_path:
                if any(n2 == s2 for n2, _ in pt.links.get(s1, [])):
                    drop_sources.add(s2)
                    continue
                if any(n2 == s1 for n2, _ in pt.links.get(s2, [])):
                    drop_sources.add(s1)
                    continue
            if same_path:
                if s1 in a.intermediate and s2 not in a.intermediate:
                    drop_sources.add(s1)
                elif s2 in a.intermediate and s1 not in a.intermediate:
                    drop_sources.add(s2)
                elif s2_conns and not s1_conns:
                    drop_sources.add(s1)
                else:
                    drop_sources.add(s2)
    return [s for s in raw_sources if s not in drop_sources]


def plan(a: Analysis, dnp_refs: list[str] | None = None, bare_only_rails: list[str] | None = None) -> list[dict]:
    nl = a.nl
    pt = power_tree(nl)
    checks: list[dict] = []

    def add(phase, gate, item, how, expected, critical=False, limit=None, measure=False, bench=False, pre=False,
            cross=None, no_waive=False, unit=None, open_ok=None, unresolved=False, need_note=False,
            strict=False, bench_mode=None):
        c = {"id": f"{gate}-{len([c for c in checks if c['gate'] == gate]) + 1:02d}", "phase": phase,
             "gate": gate, "item": item, "how": how, "expected": expected}
        if critical:
            c["critical"] = True
        if measure or limit or bench:
            c["measure"] = True
        if limit:
            c["limit"] = {k: float(v) for k, v in limit.items()}
        if bench:
            c["bench"] = True
        if bench_mode:
            c["bench_mode"] = bench_mode
        if pre:
            c["pre"] = True     # done with no power before this phase's first power or cell step: gated with the phase
        if no_waive:
            c["no_waive"] = True
        if unit:
            c["unit"] = unit
        if open_ok is not None:
            c["open_ok"] = bool(open_ok)
        if unresolved:
            c["unresolved"] = True
        if need_note:
            c["need_note"] = True
        if strict:
            c["strict"] = True
        if cross:
            c["cross"] = cross  # the gate recomputes the healthy divider reading from the logged Gate 5A reading
        checks.append(c)
        return c["id"]

    def ohms(ref):
        return parse_value(nl.components[ref].value) if ref in nl.components else None

    circuit_gnds = [g for g in a.grounds if not is_chassis(g)] or a.grounds
    gnd = circuit_gnds[0] if circuit_gnds else "GND"
    multi_gnd = len(a.grounds) > 1
    rails = _usable_rails(a, pt)
    volts = {r: rail_voltage(r) for r in rails}
    ambig_gnd_rails: set[str] = set()

    def rail_gnd(net: str) -> str:
        """Infer a rail's local return ground when multiple return nets exist; prefer power-tree return over caps,
        then fall back to circuit_gnds[0] (never chassis/earth when a circuit ground exists)."""
        if not multi_gnd:
            return gnd
        out_part_gs = set()
        part_gs = set()
        for part in pt.parts.values():
            if net in part.outputs:
                for n2 in nl.nets_of(part.ref):
                    if n2 in circuit_gnds:
                        out_part_gs.add(n2)
            if net in part.inputs or net in part.outputs:
                for n2 in nl.nets_of(part.ref):
                    if n2 in circuit_gnds:
                        part_gs.add(n2)
        if len(out_part_gs) == 1:
            return next(iter(out_part_gs))
        if len(part_gs) == 1:
            return next(iter(part_gs))
        cap_gs = set()
        for ref in nl.refs_on(net, ("C", "CP")):
            other = nl.other_net(ref, net)
            if other and other in circuit_gnds:
                cap_gs.add(other)
        if len(cap_gs) == 1:
            return next(iter(cap_gs))
        if len(circuit_gnds) == 1:
            return circuit_gnds[0]
        ambig_gnd_rails.add(net)
        return gnd

    def local_gnd(net: str, ic: str | None = None) -> str:
        """Infer the local circuit return ground for a signal/sense/interface net when multiple grounds exist."""
        if not multi_gnd:
            return gnd
        if ic and ic in nl.components:
            ic_gs = {n2 for n2 in nl.nets_of(ic) if n2 in circuit_gnds}
            if len(ic_gs) == 1:
                return next(iter(ic_gs))
        # Check components attached to `net` (connectors, ICs, ESD parts, resistors, caps) for a unique circuit return
        comp_gs: set[str] = set()
        for node in nl.nets.get(net, []):
            for n2 in nl.nets_of(node.ref):
                if n2 in circuit_gnds:
                    comp_gs.add(n2)
        if len(comp_gs) == 1:
            return next(iter(comp_gs))
        return rail_gnd(net)

    def gnd_probe_for(g: str) -> str:
        return probe_point(a, g) if g in a.grounds else "a GND pad"

    def ohm_probe(net: str, ret: str | None = None, high_r: bool = False) -> str:
        rg = ret or rail_gnd(net)
        gp = gnd_probe_for(rg)
        note_multi = f" (return domain: verify {rg} is this rail's return)" if multi_gnd else ""
        rng_hint = ", auto-range or >= 2 MΩ range (never OL from a low-Ω/continuity range)" if high_r else " (auto-range, never OL from continuity mode)"
        if _negative(net):
            return f"Ω mode{rng_hint}, RED on {gp}, BLACK on {probe_point(a, net)} (negative rail: probes swapped){note_multi}"
        return f"Ω mode{rng_hint}, BLACK on {gp}, RED on {probe_point(a, net)}{note_multi}"

    # Detect bare-copper net ties / bridged jumpers joining rails so Phase 0B does not deadlock valid copper ties.
    bare_ties: dict[frozenset[str], list[str]] = {}
    for ref, comp in nl.components.items():
        for na, nb in _bare_tie_pin_pairs(comp, nl.pins_of(ref)):
            bare_ties.setdefault(frozenset((na, nb)), []).append(ref)

    bare_extra = [r for r in (bare_only_rails or []) if r not in rails]
    all_bare_rails = rails + bare_extra
    unknown_v_rails = [r for r in all_bare_rails if rail_voltage(r) is None]
    unk_hint = f" Verify unknown-voltage rails ({', '.join(unknown_v_rails)}) explicitly." if unknown_v_rails else ""

    # Phase 0
    add(0, "0", "Board is in scope",
        f"Read the schematic: highest DC voltage anywhere, rail-to-rail span, any AC (> 30 Vrms / > 42.4 Vpk) or mains connection, "
        f"battery pack capacity/fault current and stored energy.{unk_hint} Record highest DC rail voltage or rail-to-rail span in actual (e.g. '5.0 V'), "
        "and confirm no mains, <= 30 Vrms / <= 42.4 Vpk AC, and low stored energy / fuseable battery pack in note",
        f"every rail and rail-to-rail span at most {MAX_V:g} V DC, <= 30 Vrms / <= 42.4 Vpk AC, nothing mains-connected, "
        "and no high-fault-current battery pack or high-energy capacitor bank (cells small enough for an inline fuse/current limit)",
        critical=True, no_waive=True, measure=True, limit={"v_abs_max": MAX_V}, unit="V", open_ok=False, need_note=True)
    add(0, "0", "ESD wrist strap loop", "Meter the wrist strap loop to ground",
        "0.5 MΩ to 10 MΩ (~1 MΩ personal-safety series resistor; 0 Ω or OL = STOP)",
        critical=True, no_waive=True, measure=True, limit={"min_ohms": 5e5, "max_ohms": 1e7}, open_ok=False)
    add(0, "0", "Board serial and revision marked", "Write rev + serial on the board edge", "matches BOM/CPL/errata revision")
    dnp_note = f" ({', '.join(dnp_refs)})" if dnp_refs else ""
    add(0, "0", "DNP and erratum parts quarantined", f"Remove every DNP bag{dnp_note} and erratum part from the bench",
        "none on the bench", critical=True)
    add(0, "0", "ESD dissipative mat", "Meter the mat to earth ground (or dedicated megohmmeter if mat exceeds DMM range)",
        "dissipative 1 MΩ to 1 GΩ (1e6 to 1e9 Ω) to earth; if > DMM range (OL), record meter range and megohmmeter/spec confirmation in note",
        critical=True, measure=True, limit={"min_ohms": 1e6, "max_ohms": 1e9}, open_ok=True)
    add(0, "0", "Moisture-sensitive parts (MSL) floor life",
        "Check humidity indicator cards AND elapsed floor-life / bag-open exposure history for all moisture-sensitive parts (MSL-2 and higher: RF modules, QFNs, BGAs, MEMS, IMUs)",
        "within component MSL floor life, or baked per J-STD-033 and datasheet (never in non-bakeable tape/reels or ESD bags)")
    for net in all_bare_rails:
        rg = rail_gnd(net)
        dnp_tag = " (DNP-only fitted net; bare copper present)" if net in bare_extra else ""
        add(0, "0B", f"Bare board: {net} to {rg}{dnp_tag}", ohm_probe(net, rg, high_r=True),
            "OL (note meter >= 2 MΩ range) or > 1 MΩ on bare copper",
            critical=True, no_waive=True, limit={"min_ohms": 1e6}, strict=True, need_note=(net in ambig_gnd_rails))
    if len(all_bare_rails) >= 2:
        # Compute transitive closure of bare-copper ties so A-B + B-C chains are excluded from > 1 MΩ isolation.
        bt_parent = {r: r for r in all_bare_rails}

        def _bt_find(x: str) -> str:
            while bt_parent[x] != x:
                bt_parent[x] = bt_parent[bt_parent[x]]
                x = bt_parent[x]
            return x

        for pair_nets in bare_ties:
            if pair_nets <= set(all_bare_rails):
                na, nb = sorted(pair_nets)
                ra, rb_t = _bt_find(na), _bt_find(nb)
                if ra != rb_t:
                    bt_parent[ra] = rb_t
        untied_bare_pairs = [
            (all_bare_rails[i], all_bare_rails[j])
            for i in range(len(all_bare_rails))
            for j in range(i + 1, len(all_bare_rails))
            if _bt_find(all_bare_rails[i]) != _bt_find(all_bare_rails[j])
        ]
        if untied_bare_pairs:
            tied_desc = ""
            if bare_ties:
                tied_list = [f"{'/'.join(sorted(k))} ({', '.join(v)})" for k, v in bare_ties.items() if k <= set(all_bare_rails)]
                if tied_list:
                    tied_desc = f" (excluding intentional bare-copper ties: {'; '.join(tied_list)})"
            add(0, "0B", "Bare board: rail-to-rail isolation (all pairs)",
                f"Ω mode (auto-range or >= 2 MΩ range) between every unjoined pair of rails ({', '.join(all_bare_rails)}){tied_desc} on bare copper; "
                "record the lowest reading and note all pairs checked",
                "OL (note meter >= 2 MΩ range) or > 1 MΩ between every unjoined rail pair on bare copper",
                critical=True, no_waive=True, limit={"min_ohms": 1e6}, strict=True, need_note=(len(untied_bare_pairs) > 1))
        for pair_nets, tie_refs in sorted(bare_ties.items(), key=lambda kv: sorted(kv[0])):
            if pair_nets <= set(all_bare_rails):
                na, nb = sorted(pair_nets)
                add(0, "0B", f"Bare board: copper tie {na} to {nb} ({', '.join(tie_refs)})",
                    f"Ω mode between {na} and {nb} across bare-copper tie {', '.join(tie_refs)}",
                    "<= 2 Ω (intentional bare-copper net tie / bridged jumper)",
                    critical=True, no_waive=True, limit={"max_ohms": 2.0}, open_ok=False)
    if multi_gnd:
        if all_bare_rails:
            add(0, "0B", "Bare board: rails to non-return ground domains",
                f"Ω mode (auto-range or >= 2 MΩ range) between every rail ({', '.join(all_bare_rails)}) and every non-return / isolated / chassis ground domain ({', '.join(a.grounds)}) on bare copper; "
                "record the lowest reading and list all pairs checked in note",
                "OL (note meter >= 2 MΩ range) or > 1 MΩ between every rail and non-return ground domain on bare copper",
                critical=True, no_waive=True, limit={"min_ohms": 1e6}, strict=True, need_note=True)
        for i_g, g1 in enumerate(a.grounds):
            for g2 in a.grounds[i_g + 1:]:
                add(0, "0B", f"Bare board: return domain {g2} to {g1}",
                    f"Ω mode (auto-range or >= 2 MΩ range) between bare copper pads of {g2} and {g1}",
                    "per schematic: <= 2 Ω if bare-copper bonded, or OL / > 1 MΩ if isolated; write expected in bench_expected",
                    critical=True, bench=True, unit="ohm", open_ok=True)
    # Phases 1-4 (generic)
    add(1, "1", "Paste print inspected", "Microscope on fine pitch, exposed pads, no-paste areas",
        "clean bricks, no bridges; exposed pads per datasheet stencil spec (typically 50-65% window-pane coverage); acoustic ports and DNP pads clear")
    add(2, "2", "Pre-reflow polarity sweep and photo",
        "Check every diode cathode, directional vs bidirectional TVS, LED, IC pin 1, FET marking, polarized cap (tantalum + stripe vs electrolytic - stripe) against both assembly drawing and schematic net polarity (including negative rails)",
        "all match the schematic and assembly drawing; photo saved", critical=True, no_waive=True)
    add(3, "3", "Reflow profile and equipment",
        "Closed-loop reflow oven or hot plate under fume extraction (never a food oven); board-mounted thermocouples on hottest/coldest thermal masses of a spare board; MSL parts <= lowest component-specific pass limit (at most 3 passes)",
        "ramp 1-3 °C/s, soak, TAL and peak per paste datasheet without exceeding the lowest component J-STD-020 thermal limit; cool < 4 °C/s; within component MSL pass limit",
        critical=True, no_waive=True)
    add(4, "4", "Post-reflow inspection and photo", "Oblique light at 10x on fine pitch, under passives, DNP pads, back side",
        "no bridges, opens, tombstones, solder balls or back-side beads; photo saved")
    for d in a.dividers:
        refs = ", ".join(d.refs())
        if refs:
            add(4, "4", f"Feedback divider joints {refs} ({d.ic})", "Both fillets visible under magnification",
                "both ends wetted; the regulator's FB pin joint too", critical=True, no_waive=True)
        elif d.tied and d.ic:
            add(4, "4", f"Fixed-output feedback pin joint ({d.ic} pin {d.pin})",
                "Inspect regulator FB/VSENSE pin solder fillet under 10x oblique light",
                "FB pin wetted to output pad with no bridge or open", critical=True, no_waive=True)

    # 5A rails to ground
    rail_5a: dict[str, str] = {}
    if rails:
        add(5, "5A", "Board is dead before any Ω reading",
            f"DC volts on every rail ({', '.join(rails)}) to its return with all sources and cells unplugged "
            "(fit any soldered backup coin cell ONLY in Phase 8 after unpowered gates; on a factory-built board with a permanently soldered backup cell, "
            "never discharge or apply Ω/diode mode to that live backup rail — check it in DC volts only); "
            "record the largest magnitude on unpowered rails and list all probed rails in note",
            "|V| < 0.1 V on every unpowered rail, either polarity (discharge capacitors through a bleed resistor if not)",
            critical=True, no_waive=True, limit={"v_abs_max": 0.1}, strict=True, need_note=(len(rails) > 1))
    for net in rails:
        rg = rail_gnd(net)
        why = f" (isolated node {a.intermediate[net]})" if net in a.intermediate else ""
        rail_5a[net] = add(
            5, "5A", f"{net} to {rg}{why}", ohm_probe(net, rg),
            f"> 1 kΩ settled in Ω mode; {STOP} (if screening in continuity mode first, any steady beep requires measuring settled Ω). "
            "Record the settled Ω reading: Gate 5C uses it",
            critical=True, no_waive=True, limit={"min_ohms": 10, "explain_below": 1000},
            need_note=(net in ambig_gnd_rails),
        )
    if multi_gnd and rails:
        add(5, "5A", "Rails to non-return / chassis ground domains",
            f"Ω mode (auto-range) between every rail ({', '.join(rails)}) and every non-return / isolated / chassis ground domain ({', '.join(a.grounds)}); "
            "record the lowest reading and list all pairs checked in note",
            "> 1 kΩ or OL between every rail and isolated/chassis return (10 Ω-1 kΩ requires note explaining intentional coupling; < 10 Ω = STOP)",
            critical=True, no_waive=True, limit={"min_ohms": 10, "explain_below": 1000}, need_note=True)
    # Qualify DMM diode-mode compliance voltage BEFORE Gate 5B uses diode mode (and before Gate 5D diode signatures).
    if rails or a.usb_nets:
        add(5, "5A", "DMM diode-mode open-circuit test voltage",
            "Before ANY diode-mode probing (Gates 5B and 5D): read meter manual or measure the first meter's diode-mode open-circuit output using a second DMM set to DC VOLTS (never diode mode on both meters); verify it is safe for the lowest-voltage pins on this board",
            "recorded (typically 2-3 V open-circuit at ~1 mA, <= 5.5 V; note pin tolerance if > 3.6 V on low-voltage logic) so diode-mode probing is safe and OL/junction readings can be interpreted",
            measure=True, limit={"v_min": 0.5, "v_max": 5.5}, open_ok=False)
    # 5B rail to rail
    joined: dict[frozenset, str] = {}
    for net, nxt in pt.links.items():
        for n2, how in nxt:
            joined.setdefault(frozenset((net, n2)), how)
    # Sort known-voltage rails high-to-low, placing unknown-voltage rails last (never assuming unknown == 0 V).
    order = sorted(rails, key=lambda r: (volts[r] is None, -(volts[r] or 0.0)))
    graph = _join_graph(nl, set(rails))
    allowed_join = _passive_filter_nodes(nl, set(rails))
    # Directed power-tree input->output edges to disambiguate unknown-voltage rail direction when available.
    pt_dir_edges: set[tuple[str, str]] = set()
    for part in pt.parts.values():
        for pin_in in part.inputs:
            for pin_out in part.outputs:
                if pin_in != pin_out:
                    pt_dir_edges.add((pin_in, pin_out))
    for i, hi in enumerate(order):
        for lo in order[i + 1:]:
            how = joined.get(frozenset((hi, lo)))
            eq = _join_equiv(graph, hi, lo, allowed_join)
            if eq:
                refs_list, r_eq, has_reactive = eq
                refs = ", ".join(refs_list)
                if r_eq is None:
                    add(5, "5B", f"{hi} to {lo} (joined through {refs})",
                        f"Ω between {probe_point(a, hi)} and {probe_point(a, lo)}",
                        f"compute equivalent resistance of {refs} from schematic and write in bench_expected; OL = open part",
                        critical=True, no_waive=True, bench=True, unit="ohm", open_ok=False, need_note=True)
                elif r_eq > 1.0:
                    # Deliberate nonzero series/parallel resistor(s): reject both a 0 Ω / doubled-parallel bridge and an open part.
                    hi_lim = max(1.5 * r_eq, r_eq + (50.0 if has_reactive else 2.0))
                    add(5, "5B", f"{hi} to {lo} (joined through {refs})",
                        f"Ω between {probe_point(a, hi)} and {probe_point(a, lo)}",
                        f"≈ {_fmt_ohms(r_eq)} plus lead/inductor DCR (equivalent of {refs}; if low-Z ground loads shunt this below 0.5x, explain in note with low_z_approved_by). "
                        "~0 Ω = bridged resistor; OL = open part",
                        critical=True, no_waive=True,
                        limit={"min_ohms": 0.5 * r_eq, "max_ohms": hi_lim}, strict=True, open_ok=False)
                else:
                    # Joined through ferrites, inductors, fuses, 0 Ω links, or <= 1 Ω shunts: enforce upper bound against open part.
                    hi_lim = 50.0 if has_reactive else 5.0
                    lim_5b: dict[str, float] = {"max_ohms": hi_lim}
                    if r_eq >= 0.05:
                        lim_5b["min_ohms"] = round(0.25 * r_eq, 4)
                    shunt_note = (f" (for a nonzero {_fmt_ohms(r_eq)} shunt, zero leads or use 4-wire Kelvin check to distinguish from a 0 Ω bridge)"
                                  if r_eq >= 0.05 else "")
                    add(5, "5B", f"{hi} to {lo} (joined through {refs})",
                        f"Ω between {probe_point(a, hi)} and {probe_point(a, lo)}",
                        f"≈ {_fmt_ohms(r_eq)} plus lead/part DCR (<= {hi_lim:g} Ω through {refs}){shunt_note}. Far higher or OL means an open fuse/ferrite/link",
                        critical=True, no_waive=True, limit=lim_5b, open_ok=False)
            elif how:
                sw = _all_switches(graph, hi, lo, allowed_join)
                cond = f" with {', '.join(sw)} open (off)" if sw else ""
                vh, vl = volts[hi], volts[lo]
                if vh is not None and vl is not None and vh > vl:
                    dir_hi, dir_lo = hi, lo
                    dir_known = True
                elif (hi, lo) in pt_dir_edges and (lo, hi) not in pt_dir_edges:
                    dir_hi, dir_lo = hi, lo
                    dir_known = True
                elif (lo, hi) in pt_dir_edges and (hi, lo) not in pt_dir_edges:
                    dir_hi, dir_lo = lo, hi
                    dir_known = True
                else:
                    dir_hi, dir_lo = hi, lo
                    dir_known = False
                if dir_known:
                    dir_text = (f"confirm junction drop AND polarity in diode mode (a step-down regulator body diode conducts from {dir_lo} to {dir_hi}; "
                                f"forward conduction from {dir_hi} into {dir_lo} is a FAULT/backwards clamp unless schematic intentionally places a forward diode/boost path there; "
                                "reverse-blocking devices may read OL both ways)")
                else:
                    dir_text = ("confirm junction drop AND polarity in diode mode against the schematic (verify which rail has the higher nominal voltage; "
                                "forward conduction from the higher-voltage rail into the lower-voltage rail is a FAULT/backwards clamp unless schematic intentionally places a forward diode/converter path there)")
                add(5, "5B", f"{hi} to {lo} (joined through {how}){cond}",
                    f"Ω between {probe_point(a, hi)} and {probe_point(a, lo)}{cond}, then leads reversed; record the higher reading in actual "
                    "and record reverse-polarity resistance + diode-mode drop & conducting direction in note",
                    f"> 1 kΩ or OL in at least one polarity (10 Ω-1 kΩ only if explained by known low-Z rails; < 10 Ω >= 0.5 Ω only with schematic-verified low-Z ground loads in note + low_z_approved_by). "
                    f"Low in one polarity only, through {how}: {dir_text}. Low both ways (< 10 Ω unexplained) = a bridge",
                    critical=True, no_waive=True, limit={"min_ohms": 10, "explain_below": 1000}, need_note=True)
            else:
                sw = _all_switches(graph, hi, lo, allowed_join)
                cond = f" with {', '.join(sw)} open (off)" if sw else ""
                vh, vl = volts[hi], volts[lo]
                if vh is not None and vl is not None and vh > vl:
                    dir_hi, dir_lo, dir_known = hi, lo, True
                elif (hi, lo) in pt_dir_edges and (lo, hi) not in pt_dir_edges:
                    dir_hi, dir_lo, dir_known = hi, lo, True
                elif (lo, hi) in pt_dir_edges and (hi, lo) not in pt_dir_edges:
                    dir_hi, dir_lo, dir_known = lo, hi, True
                else:
                    dir_hi, dir_lo, dir_known = hi, lo, False
                if dir_known:
                    dir_text = (f"If low in one polarity only, verify conducting polarity in diode mode (a step-down regulator body diode conducts from {dir_lo} to {dir_hi}; "
                                f"conduction from higher/input rail {dir_hi} into lower/output rail {dir_lo} with RED on {dir_hi}, BLACK on {dir_lo} "
                                "is a FAULT/backwards clamp unless schematic intentionally puts a forward diode or divider+clamp path there).")
                else:
                    dir_text = ("If low in one polarity only, verify nominal rail voltages in the schematic and check conducting polarity in diode mode: "
                                "conduction from a higher-voltage rail into a lower-voltage rail is a FAULT/backwards clamp unless schematic intentionally puts a forward diode or divider+clamp path there.")
                add(5, "5B", f"{hi} to {lo}{cond}",
                    f"Ω between {probe_point(a, hi)} and {probe_point(a, lo)}{cond}, then leads reversed; record the higher reading in actual "
                    "and record reverse-polarity resistance (plus diode-mode drop & polarity if low one way) in note",
                    "> 1 kΩ or OL in at least one polarity (10 Ω-1 kΩ requires note explaining healthy low-Z rails to GND; < 10 Ω >= 0.5 Ω requires low_z_approved_by). "
                    f"{dir_text} Low both ways (< 10 Ω unexplained) = a bridge that kills every part on the lower rail",
                    critical=True, no_waive=True, limit={"min_ohms": 10, "explain_below": 1000}, need_note=True)
    # 5C feedback and programming
    for d in a.dividers:
        node = f"{d.ic} pin {d.pin}" if d.ic else probe_point(a, d.net)
        outs = sorted({t[2] for t in d.top if t[2] != "?"})
        tb = d.top_bottom(ohms)
        rng = d.fb_to_gnd_range(ohms)
        if d.tied:
            alt_pts = [n for n in nl.nets.get(d.net, []) if n.ref != d.ic]
            out_pt = (f"{alt_pts[0].ref} pin {alt_pts[0].pin}" if alt_pts
                      else f"a separate pad/trace on {d.net} away from {d.ic} pin {d.pin}")
            add(5, "5C", f"Feedback pin {d.net} ({d.ic}) continuity to output",
                f"Ω directly from {node} to a separate pad on {d.net} ({out_pt}) — not the IC pin itself",
                "<= 2 Ω including lead resistance (or < 1 Ω lead-nulled; confirms low-resistance continuity from the fixed-output FB pin to the output rail; also inspect fillets visually; OL or high Ω = open FB joint)",
                critical=True, no_waive=True, limit={"max_ohms": 2.0}, open_ok=False)
            continue
        if not d.top and not d.bottom:
            fb_rg = rail_gnd(outs[0]) if outs else local_gnd(d.net, d.ic)
            add(5, "5C", f"Feedback pin {d.net} ({d.ic}) has no divider and is not tied to an output",
                f"Ω from {node} to {fb_rg} and to the output",
                "UNRESOLVED: an open or floating FB can drive the output to its maximum. Fix the schematic/netlist "
                "(netlint NL006) and regenerate the plan before first power",
                critical=True, no_waive=True, unresolved=True, limit={"min_ohms": 10}, open_ok=False)
            continue
        if d.led and d.bottom and not d.top:
            # Current-mode LED driver with sense resistor to GND on FB
            led_gnd = local_gnd(d.net, d.ic)
            raw_bvals = [parse_value(v) for _, v in d.bottom]
            has_zero_b = any(v == 0.0 for v in raw_bvals)
            has_unk_b = any(v is None or v < 0 for v in raw_bvals)
            if has_zero_b:
                add(5, "5C", f"LED sense node {d.net} ({d.ic}) to {led_gnd}",
                    f"Ω from {node} to {gnd_probe_for(led_gnd)}",
                    "UNRESOLVED: 0 Ω resistor across LED current-sense node disables current regulation. Fix BOM/schematic and regenerate",
                    critical=True, no_waive=True, unresolved=True, limit={"min_ohms": 0.0}, open_ok=False)
                continue
            r_sense = (1.0 / sum(1.0 / v for v in raw_bvals)) if (raw_bvals and not has_unk_b) else None
            lim_led = ({"min_ohms": max(0.0, 0.5 * r_sense), "max_ohms": max(1.5 * r_sense, r_sense + 2.0)}
                       if r_sense is not None else {"min_ohms": 0.0})
            zero_hint = " (zero meter leads or use 4-wire Kelvin check so lead resistance cannot mask a 0 Ω bridge)" if (r_sense is not None and r_sense <= 1.0) else ""
            add(5, "5C", f"LED sense node {d.net} ({d.ic}) to {led_gnd}",
                f"Ω from {node} to {gnd_probe_for(led_gnd)}{zero_hint}",
                (f"≈ {_fmt_ohms(r_sense)} current-sense resistor (per LED driver datasheet; OL = open sense resistor)"
                 if r_sense is not None else "per LED driver datasheet (unknown branch value); write scalar in bench_expected"),
                critical=True, no_waive=True, limit=lim_led, bench=(r_sense is None),
                bench_mode=("exact_10pct" if r_sense is None else None), open_ok=False)
            continue
        if not d.top or not d.bottom:
            miss = "top" if not d.top else "bottom"
            fb_rg = rail_gnd(outs[0]) if outs else local_gnd(d.net, d.ic)
            if d.floating:
                why_miss = ("open/missing bottom ADJ-to-GND resistor drives output toward input"
                            if miss == "bottom" else "missing top OUT-to-ADJ resistor leaves feedback loop broken")
            else:
                why_miss = ("missing top resistor drives output to its maximum"
                            if miss == "top" else "missing bottom resistor removes divider attenuation (verify schematic)")
            add(5, "5C", f"Feedback node {d.net} ({d.ic}) is missing its {miss} divider resistor",
                f"Ω from {node} to {fb_rg} and to {', '.join(outs) or 'the output'}",
                f"UNRESOLVED: missing or DNP {miss} divider resistor ({why_miss}). "
                "Fix the design/BOM (netlint NL006) and regenerate the plan before first power",
                critical=True, no_waive=True, unresolved=True, limit={"min_ohms": 10}, open_ok=False)
            continue
        if tb and len(outs) == 1:
            rt, rb = tb
            out = outs[0]
            rg = rail_gnd(out)
            gp = gnd_probe_for(rg)
            is_neg = _negative(out)
            high_z = max(rt, rb) >= 5e5
            if d.floating:
                gnd_risk = (" On this floating-reference regulator (LM317 class) the open ADJ-to-GND resistor drives "
                            "the output to its maximum.")
                out_risk = (". A shorted OUT-to-ADJ resistor removes regulation and drives the output toward input (less dropout/protection)")
            else:
                gnd_risk = " A shorted bottom resistor also drives the output to its maximum."
                out_risk = " and the output then runs to its maximum"
            has_5a = out in rail_5a
            rout_src = f"From the {out} Gate 5A reading R_out" if has_5a else f"First measure {out} to {rg} as R_out; from R_out"
            formula = (f"Rt = {_fmt_ohms(rt)}, Rb = {_fmt_ohms(rb)}. {rout_src}, "
                       f"R_L = 1/(1/R_out - 1/(Rt+Rb)); R_out >= 0.98*(Rt+Rb) (up to 1.1*(Rt+Rb)) means R_L is effectively open; "
                       f"R_out > 1.1*(Rt+Rb) means a divider part is open or wrong value: STOP.")
            hz_note = " (High-MΩ nanopower divider: DMM test voltage may pull readings lower via IC ESD/bias paths — note datasheet/known-good expectation if lower, never above 1.1x healthy.)" if high_z else ""
            p_gnd = (f"Ω, RED on {gp}, BLACK on {node} (negative rail: probes swapped)" if is_neg
                     else f"Ω, RED on {node}, BLACK on {gp}")
            p_out = (f"Ω, RED on {node}, BLACK on {probe_point(a, out)} (negative rail: probes swapped)" if is_neg
                     else f"Ω, RED on {probe_point(a, out)}, BLACK on {node}")
            cross_gnd = {"rail_id": rail_5a[out], "rt": rt, "rb": rb, "leg": "gnd", "floating": bool(d.floating)} if has_5a else None
            cross_out = {"rail_id": rail_5a[out], "rt": rt, "rb": rb, "leg": "out", "floating": bool(d.floating)} if has_5a else None
            lo_lim = max(1000.0, 0.1 * rng[0]) if high_z else 0.9 * rng[0]
            bmode_5c = "cross_exact" if has_5a else "exact_10pct"
            add(5, "5C", f"Feedback node {d.net} ({d.ic}) to {rg}", p_gnd,
                f"{formula} Healthy = Rb ∥ (Rt + R_L), between {_fmt_ohms(rng[0])} and {_fmt_ohms(rng[1])}. "
                f"Open bottom reads Rt + R_out instead.{gnd_risk} Write the single computed value in bench_expected (not a range); PASS within 10%. "
                f"If Rt + R_out (or swapped Rt/Rb) is within 20% of healthy, inspect both resistor markings and joints under magnification and say so in note.{hz_note}",
                critical=True, no_waive=True, limit={"min_ohms": lo_lim, "max_ohms": 1.1 * rng[1]},
                bench=True, bench_mode=bmode_5c, open_ok=False, cross=cross_gnd)
            add(5, "5C", f"Feedback node {d.net} ({d.ic}) to {out}", p_out,
                f"{formula} Healthy = Rt ∥ (Rb + R_L), between {_fmt_ohms(rng[0])} and {_fmt_ohms(rt)}. Open top reads Rb + R_out{out_risk}. "
                f"Write the single computed value in bench_expected (not a range); PASS within 10%. If Rb + R_out (or swapped Rt/Rb) is within 20% of healthy "
                f"this reading cannot distinguish an open top or swapped divider: inspect both resistor markings and joints under magnification and say so in note.{hz_note}",
                critical=True, no_waive=True, limit={"min_ohms": lo_lim, "max_ohms": 1.1 * rt},
                bench=True, bench_mode=bmode_5c, open_ok=False, cross=cross_out)
        elif not outs:
            add(5, "5C", f"Feedback node {d.net} ({d.ic}) has no identified output rail",
                f"Ω from {node} to {local_gnd(d.net, d.ic)} and to the output",
                "UNRESOLVED: no output net identified on top divider leg. Fix schematic/BOM (netlint NL006) and regenerate.",
                critical=True, no_waive=True, unresolved=True, limit={"min_ohms": 10}, open_ok=False)
        else:
            # Unknown resistor value(s) or multiple top nets: split into separate scalar rows (FB->GND and FB->each output).
            fb_rg = rail_gnd(outs[0])
            add(5, "5C", f"Feedback node {d.net} ({d.ic}) to {fb_rg} (manual calculation)",
                f"Ω from {node} to {gnd_probe_for(fb_rg)}",
                "Manual calculation required (unknown value or multi-output divider): compute expected FB-to-GND resistance from BOM/datasheet, "
                "write scalar in bench_expected and show calculation in note; never ~0 Ω or OL",
                critical=True, no_waive=True, limit={"min_ohms": 10}, bench=True, bench_mode="exact_10pct", open_ok=False, need_note=True)
            for out_n in outs:
                add(5, "5C", f"Feedback node {d.net} ({d.ic}) to {out_n} (manual calculation)",
                    f"Ω from {node} to {probe_point(a, out_n)}",
                    f"Manual calculation required (unknown value or multi-output divider): compute expected FB-to-{out_n} resistance from BOM/datasheet, "
                    "write scalar in bench_expected and show calculation in note; never ~0 Ω or OL",
                    critical=True, no_waive=True, limit={"min_ohms": 10}, bench=True, bench_mode="exact_10pct", open_ok=False, need_note=True)
    for p in a.programming:
        p_gnd = local_gnd(p["net"], p["ic"])
        if not p["parts"]:
            add(5, "5C", f"{p['ic']} {p['function']} pin ({p['net']}) has no resistor", f"Ω from {p['ic']} pin {p['pin']} to {gnd_probe_for(p_gnd)}",
                "matches the datasheet truth table for this pin's intended state; write expected (or OL) in bench_expected first",
                critical=True, no_waive=True, bench=True, unit="ohm", open_ok=True)
            continue
        # Group programming parts sharing the same far-end net so parallel resistors / TS bias+NTC networks combine properly.
        by_end: dict[str, list[tuple[str, str]]] = {}
        for ref, val, other in p["parts"]:
            end_key = other or "its other end"
            by_end.setdefault(end_key, []).append((ref, val))
        # Precompute per-end nominal resistance so 2-end dividers (e.g. TS bias + NTC to REGN and GND) account for the parallel other leg.
        end_nom: dict[str, float] = {}
        for ek, eitems in by_end.items():
            evs = [parse_value(val) for _, val in eitems]
            if evs and all(v is not None and v > 0 for v in evs):
                end_nom[ek] = 1.0 / sum(1.0 / v for v in evs)
        for end_net, items in by_end.items():
            to_probe = gnd_probe_for(end_net) if end_net in a.grounds else (probe_point(a, end_net) if end_net in nl.nets else end_net)
            to_desc = f"{end_net} ({to_probe})" if to_probe != end_net else end_net
            refs_lbl = ", ".join(r for r, _ in items)
            parsed_items = []
            for ref, val in items:
                v = parse_value(val)
                comp_txt = nl.components[ref].ident() if ref in nl.components else str(val)
                is_ntc_part = (ref.upper().startswith(("RT", "TH", "NTC"))
                               or bool(re.search(r"\b(?:ntc|therm(?:istor)?)\b", f"{val} {comp_txt}", re.I)))
                parsed_items.append((ref, val, v, is_ntc_part))
            if any(v == 0.0 for _, _, v, _ in parsed_items):
                add(5, "5C", f"{p['ic']} {p['function']} strap {refs_lbl}", f"Ω from {p['ic']} pin {p['pin']} to {to_desc}",
                    "<= 5 Ω (deliberate 0 Ω strap: confirm in note that this matches the datasheet truth table and does not disable a safety timer)",
                    critical=True, no_waive=True, limit={"max_ohms": 5.0}, measure=True, open_ok=False, need_note=True)
            elif all(v is not None and v > 0 for _, _, v, _ in parsed_items):
                lo_g = sum(1.0 / ((0.5 if ntc else 0.85) * v) for _, _, v, ntc in parsed_items)
                hi_g = sum(1.0 / ((1.5 if ntc else 1.1) * v) for _, _, v, ntc in parsed_items)
                nom_g = sum(1.0 / v for _, _, v, _ in parsed_items)
                r_nom, r_min, r_max = 1.0 / nom_g, 1.0 / lo_g, 1.0 / hi_g
                other_noms = [rv for ek, rv in end_nom.items() if ek != end_net]
                div_note = ""
                if other_noms:
                    r_other = 1.0 / sum(1.0 / rv for rv in other_noms)
                    r_par_lo = (r_min * (0.5 * r_other)) / (r_min + 0.5 * r_other)
                    r_min = min(r_min, r_par_lo)
                    div_note = f"; divider network: parallel other leg ({_fmt_ohms(r_other)} + rail-to-GND) can lower reading"
                if r_nom <= 1.0:
                    lim = {"min_ohms": max(0.0, 0.25 * r_nom), "max_ohms": max(2.0, 2.0 * r_nom)}
                    exp = f"≈ {_fmt_ohms(r_nom)} low-value resistor ({refs_lbl}; zero leads, verify against datasheet truth table; OL = open)"
                elif any(ntc for _, _, _, ntc in parsed_items):
                    lim = {"min_ohms": max(1.0, r_min), "max_ohms": r_max}
                    exp = (f"≈ {_fmt_ohms(r_nom)} at 25 °C (equivalent of {refs_lbl}, allowing ~0.5x–1.5x NTC drift across bench temps{div_note}; "
                           "verify against charger datasheet TS truth table; 0 Ω or OL = FAIL)")
                else:
                    lim = {"min_ohms": max(1.0, r_min), "max_ohms": r_max}
                    par_hint = ("verify each parallel resistor joint visually as well as the combined reading"
                                if len(parsed_items) > 1 else "so half-value wrong part, 0 Ω bridge, and open joint all fail")
                    exp = (f"≈ {_fmt_ohms(r_nom)} (equivalent of {refs_lbl}: 0.85x–1.1x measured from IC pin{div_note}; "
                           f"{par_hint} — verify against datasheet truth table)")
                add(5, "5C", f"{p['ic']} {p['function']} resistor {refs_lbl}", f"Ω from {p['ic']} pin {p['pin']} to {to_desc}",
                    exp, critical=True, no_waive=True, limit=lim, measure=True, open_ok=False)
            else:
                vals_lbl = ", ".join(f"{r}={val}" for r, val in items)
                add(5, "5C", f"{p['ic']} {p['function']} resistor {refs_lbl}", f"Ω from {p['ic']} pin {p['pin']} to {to_desc}",
                    f"per datasheet ({vals_lbl}); write expected scalar (or OL if datasheet requires open) in bench_expected",
                    critical=True, no_waive=True, limit={"min_ohms": 0.0}, bench=True, bench_mode="exact_10pct", open_ok=True)

    # 5D grounds, interfaces, straps and diode signatures
    if a.grounds:
        add(5, "5D", f"Ground bond continuity on {gnd}",
            f"Zero/subtract meter lead resistance, then Ω between {gnd_probe_for(gnd)} and connector shells / mounting / test pads bonded to {gnd}",
            "< 0.5 Ω lead-corrected on bonded returns (shells floating/RC-coupled or battery returns behind a shunt/FET follow the schematic, not 0 Ω)",
            critical=True, no_waive=True, limit={"max_ohms": 0.5}, strict=True, measure=True, open_ok=False)
        for i_g, g1 in enumerate(a.grounds):
            for g2 in a.grounds[i_g + 1:]:
                # Keep "Return domain <other> to <gnd>" ordering when gnd is involved.
                a_g, b_g = (g2, g1) if g1 == gnd else ((g1, g2) if g2 == gnd else (g2, g1))
                add(5, "5D", f"Return domain {a_g} to {b_g}",
                    f"Ω between {gnd_probe_for(a_g)} and {gnd_probe_for(b_g)}",
                    "per schematic: < 0.5 Ω if star-bonded, OL if isolated, or shunt/RC value if coupled; write expected in bench_expected",
                    critical=True, bench=True, unit="ohm", open_ok=True)
    vbus_nets = [n for n in rails if VBUS_NET.search(short_net(n))]
    vbus_net = vbus_nets[0] if vbus_nets else None

    def _port_vbus(net: str) -> list[str]:
        """Return the VBUS net(s) sharing a connector with `net` (by VBUS_NET name OR connector VBUS pinfunction),
        falling back to the board's VBUS rail(s)."""
        conns = set(nl.refs_on(net, _EXT_CONN_PFX))
        matched = [vn for vn in vbus_nets if conns and (conns & set(nl.refs_on(vn, _EXT_CONN_PFX)))]
        if not matched and conns:
            for c_ref in sorted(conns):
                for n_name, nodes in nl.nets.items():
                    if is_ground(n_name):
                        continue
                    if any(nd.ref == c_ref and re.match(r"^V_?BUS\w*$", _pin_name(nd.pinfunction or "") or "", re.I) for nd in nodes):
                        if n_name not in matched:
                            matched.append(n_name)
        return matched or ([vbus_net] if len(vbus_nets) == 1 else vbus_nets)

    cc_rd_vals: dict[str, float] = {}
    for net in a.cc_nets:
        cc_rs = [(r, parse_value(v), o) for r, v, o in resistors(nl, net) if o and is_ground(o)]
        cc_vals = [(v, o) for _, v, o in cc_rs if v is not None and v > 0]
        cc_gnd = cc_vals[0][1] if cc_vals else local_gnd(net)
        if len(cc_vals) == 1 and 4000 <= cc_vals[0][0] <= 6500:
            v = cc_vals[0][0]
            cc_rd_vals[net] = v
            add(5, "5D", f"USB-C {net} to {cc_gnd}", f"Ω at {probe_point(a, net)} to {gnd_probe_for(cc_gnd)}",
                f"≈ {_fmt_ohms(v)} sink Rd pull-down (missing/OL or ~0 Ω = FAIL)",
                limit={"min_ohms": 0.85 * v, "max_ohms": 1.15 * v}, measure=True, open_ok=False)
        else:
            add(5, "5D", f"USB-C {net} to {cc_gnd}", f"Ω at {probe_point(a, net)} to {gnd_probe_for(cc_gnd)}",
                "≈ 5.1 kΩ for a sink without a CC controller (each pin on its own); a controller or source port per datasheet; "
                "write expected (or OL if controller datasheet requires) in bench_expected",
                limit={"min_ohms": 100}, bench=True, open_ok=True)
        for vn in _port_vbus(net):
            add(5, "5D", f"USB-C {net} to {vn}",
                f"Ω, BLACK on {probe_point(a, net)}, RED on {probe_point(a, vn)} (polarity avoids forward-biasing a VBUS TVS)",
                f"> 1 kΩ or OL (not shorted to {vn}; exact reading depends on {vn}-to-GND load, Rd and ESD/CC-controller protection; ~0 Ω = bridge)",
                critical=True, no_waive=True, limit={"min_ohms": 1000}, measure=True)
    # Pair CC1/CC2 per connector (or by stripped net prefix) so multi-port USB-C boards check every receptacle's own pair.
    cc_groups: dict[str, list[str]] = {}
    for net in a.cc_nets:
        conns = sorted(nl.refs_on(net, _EXT_CONN_PFX))
        if conns:
            for c_ref in conns:
                cc_groups.setdefault(f"conn:{c_ref}", []).append(net)
        else:
            gkey = "pfx:" + re.sub(r"CC_?[12]", "CC*", net, flags=re.I).upper()
            cc_groups.setdefault(gkey, []).append(net)
    seen_cc_pairs: set[frozenset[str]] = set()
    for gkey, grp in cc_groups.items():
        if len(grp) >= 2:
            for idx_c in range(len(grp)):
                for jdx_c in range(idx_c + 1, len(grp)):
                    c1, c2 = grp[idx_c], grp[jdx_c]
                    pkey = frozenset((c1, c2))
                    if pkey in seen_cc_pairs:
                        continue
                    seen_cc_pairs.add(pkey)
                    if c1 in cc_rd_vals and c2 in cc_rd_vals:
                        s_rd = cc_rd_vals[c1] + cc_rd_vals[c2]
                        add(5, "5D", f"USB-C {c1} to {c2}",
                            f"Ω between {probe_point(a, c1)} and {probe_point(a, c2)}",
                            f"≈ {_fmt_ohms(s_rd)} for two separate sink pull-downs (not bridged together; OL = missing Rd; never ~0 Ω)",
                            critical=True, no_waive=True, limit={"min_ohms": 0.5 * s_rd, "max_ohms": 1.2 * s_rd},
                            measure=True, open_ok=False)
                    else:
                        add(5, "5D", f"USB-C {c1} to {c2}",
                            f"Ω between {probe_point(a, c1)} and {probe_point(a, c2)}",
                            "≈ 10.2 kΩ for two separate 5.1 kΩ sink pull-downs, or per CC controller datasheet (not bridged together; never ~0 Ω)",
                            critical=True, no_waive=True, limit={"min_ohms": 1000}, measure=True)
        elif len(grp) == 1 and gkey.startswith("conn:"):
            c_ref = gkey.split(":", 1)[1]
            cc_nodes = [n for n in nl.nets.get(grp[0], []) if n.ref == c_ref]
            if len(cc_nodes) >= 2:
                add(5, "5D", f"USB-C {c_ref} CC1/CC2 separation ({grp[0]})",
                    f"Verify {c_ref} CC1 and CC2 pins are not merged onto one net {grp[0]} (netlint NL005)",
                    "UNRESOLVED: CC1 and CC2 appear merged on one net; separate them with individual 5.1 kΩ Rd resistors and regenerate",
                    critical=True, no_waive=True, unresolved=True, limit={"min_ohms": 1000}, open_ok=False)
    for net in a.usb_nets:
        ug = local_gnd(net)
        add(5, "5D", f"USB {net} to {ug}",
            f"Ω, BLACK on {gnd_probe_for(ug)}, RED on {probe_point(a, net)} (reverse-bias polarity avoids forward-biasing lower ESD diode)",
            "> 10 kΩ (15 kΩ host pull-downs pass > 10 kΩ; explain in note if a PHY / ESD / pull-up path expects 1–10 kΩ); never ~0 Ω",
            limit={"min_ohms": 1000, "explain_below": 10000}, measure=True)
        for vn in _port_vbus(net):
            add(5, "5D", f"USB {net} to {vn}",
                f"Ω, BLACK on {probe_point(a, net)}, RED on {probe_point(a, vn)} (reverse-bias polarity avoids forward-biasing upper ESD steering diode)",
                "> 1 kΩ (not shorted to VBUS; allow for ESD/PHY path)",
                critical=True, no_waive=True, limit={"min_ohms": 1000}, measure=True)
    # Pair USB D+ and D- by bus prefix (case-insensitive, supporting numeric or letter port suffixes like _A / _FS)
    usb_pairs: dict[str, dict[str, str]] = {}
    for net in a.usb_nets:
        sn = short_net(net)
        prefix = net[:len(net) - len(sn)]
        sn_u = sn.upper()
        if re.search(r"(?:D\+|DP|D_P|DATA\+|DPLUS)(?:_?[A-Z0-9]+)?$", sn_u):
            key = (prefix + re.sub(r"(?:D\+|DP|D_P|DATA\+|DPLUS)(?=(?:_?[A-Z0-9]+)?$)", "D*", sn, flags=re.I)).upper()
            usb_pairs.setdefault(key, {})["p"] = net
        elif re.search(r"(?:D-|DM|DN|D_N|DATA-|DMINUS)(?:_?[A-Z0-9]+)?$", sn_u):
            key = (prefix + re.sub(r"(?:D-|DM|DN|D_N|DATA-|DMINUS)(?=(?:_?[A-Z0-9]+)?$)", "D*", sn, flags=re.I)).upper()
            usb_pairs.setdefault(key, {})["n"] = net
    for pair in usb_pairs.values():
        if "p" in pair and "n" in pair:
            add(5, "5D", f"USB {pair['p']} to {pair['n']}",
                f"Ω between {probe_point(a, pair['p'])} and {probe_point(a, pair['n'])}",
                "> 1 kΩ (D+ and D- not shorted to each other)", limit={"min_ohms": 1000}, measure=True)
    # I2C: parallel pull-ups per bus (all pull-up rails), separate to-rail and to-GND checks, and per-bus SDA-to-SCL pairing
    i2c_buses: dict[str, dict[str, str]] = {}
    for net in a.i2c_nets:
        up = [(r, parse_value(v), o) for r, v, o in resistors(nl, net) if o in a.rails]
        by_rail: dict[str, list[tuple[str, float]]] = {}
        for ref, v, o in up:
            if v and v > 0:
                by_rail.setdefault(o, []).append((ref, v))
        min_pu_eq: float | None = None
        if by_rail:
            for prail, items in by_rail.items():
                r_eq = 1.0 / sum(1.0 / v for _, v in items)
                min_pu_eq = r_eq if min_pu_eq is None else min(min_pu_eq, r_eq)
                refs = ", ".join(r for r, _ in items)
                add(5, "5D", f"I2C {net} to {prail}",
                    f"Ω, BLACK on {probe_point(a, net)}, RED on {probe_point(a, prail)} (reverse-bias polarity avoids forward-biasing upper CMOS ESD diode)",
                    f"≈ {_fmt_ohms(r_eq)} (pull-up {refs}; allow for parallel PHY/level-shifter paths; OL = missing/open pull-up)",
                    limit={"min_ohms": max(100.0, 0.25 * r_eq), "max_ohms": 1.2 * r_eq}, measure=True, open_ok=False)
        else:
            add(5, "5D", f"I2C {net} pull-up check", f"Ω, BLACK on {probe_point(a, net)}, RED on its logic rail",
                "no pull-up found in the netlist: confirm a pull-up exists on the bus and write expected in bench_expected",
                limit={"min_ohms": 100}, bench=True, open_ok=False)
        ig = local_gnd(net)
        gnd_min = min(1000.0, 0.5 * min_pu_eq) if (min_pu_eq is not None and min_pu_eq < 1000.0) else 1000.0
        add(5, "5D", f"I2C {net} to {ig}", f"Ω from {probe_point(a, net)} to {gnd_probe_for(ig)}",
            f"> {_fmt_ohms(gnd_min)} to {ig} (catches an SDA/SCL short to ground that a pull-up-only check misses)",
            limit={"min_ohms": gnd_min}, measure=True)
        sn = short_net(net)
        prefix = net[:len(net) - len(sn)]
        if "SDA" in sn.upper():
            key = (prefix + re.sub(r"SDA", "I2C*", sn, flags=re.I)).upper()
            i2c_buses.setdefault(key, {})["sda"] = net
        elif "SCL" in sn.upper():
            key = (prefix + re.sub(r"SCL", "I2C*", sn, flags=re.I)).upper()
            i2c_buses.setdefault(key, {})["scl"] = net
    for bus in i2c_buses.values():
        if "sda" in bus and "scl" in bus:
            add(5, "5D", f"I2C {bus['sda']} to {bus['scl']}",
                f"Ω between {probe_point(a, bus['sda'])} and {probe_point(a, bus['scl'])}",
                "about the two pull-ups in series (allow for parallel PHY/level-shifter paths); never ~0 Ω",
                limit={"min_ohms": 100}, measure=True)

    sw_nets = set(nl.switch_nets())

    def _is_sw_target(net_name: str, ic_ref: str) -> bool:
        if net_name in a.rails:
            return False
        if net_name in sw_nets:
            return True
        if nl.refs_on(net_name, "L"):
            return True
        return any(n.ref == ic_ref and re.match(r"^(SW|LX|PH|SWN)\d*$", _pin_name(n.pinfunction or "") or "-", re.I)
                   for n in nl.nets.get(net_name, []))

    def bootstrap(e):    # converter BOOT/BST pin with C_BST (directly or via series R_BST) to a switch node is not a strap
        if not BOOTSTRAP_PIN.match(_pin_name(e["function"]) or "-"):
            return False
        cand_nets = {e["net"]}
        for r_ref in nl.refs_on(e["net"], "R"):
            o_r = nl.other_net(r_ref, e["net"])
            if o_r and not is_ground(o_r) and o_r not in a.rails:
                cand_nets.add(o_r)
        for cn in cand_nets:
            for c_ref in nl.refs_on(cn, ("C", "CP")):
                o_c = nl.other_net(c_ref, cn)
                if o_c and not is_ground(o_c) and _is_sw_target(o_c, e["ic"]):
                    return True
        return False

    straps = [e for e in a.en_nets + a.boot_nets if not bootstrap(e)]
    seen_straps: set[tuple[str, str]] = set()
    for e in straps:
        if (e["ic"], e["pin"]) in seen_straps:
            continue
        seen_straps.add((e["ic"], e["pin"]))
        strap_gnd = [(r, v, o) for r, v, o in e["parts"] if o and is_ground(o)]
        strap_up = [(r, v, o) for r, v, o in e["parts"] if o and o in a.rails]
        hard = [(r, o) for r, v, o in strap_gnd if (parse_value(v) is not None and parse_value(v) <= 1.0)]
        # Precompute total pull-down / pull-up equivalents so resistor-divider straps (e.g. EN UVLO 100k/10k)
        # account for the parallel other-leg path instead of deadlocking healthy dividers.
        pd_pos_vals = [parse_value(v) for _, v, _ in strap_gnd if parse_value(v) is not None and parse_value(v) > 1.0]
        pu_pos_vals = [parse_value(v) for _, v, _ in strap_up if parse_value(v) is not None and parse_value(v) > 1.0]
        r_pd_all = (1.0 / sum(1.0 / v for v in pd_pos_vals)) if pd_pos_vals else None
        r_pu_all = (1.0 / sum(1.0 / v for v in pu_pos_vals)) if pu_pos_vals else None
        if strap_up:
            up_by_rail: dict[str, list[tuple[str, str, float | None]]] = {}
            for r, v, o in strap_up:
                up_by_rail.setdefault(o, []).append((r, v, parse_value(v)))
            for o0, items in up_by_rail.items():
                refs_u = ", ".join(r for r, _, _ in items)
                if any(v is not None and v <= 1.0 for _, _, v in items):
                    add(5, "5D", f"{e['ic']} {e['function']} ({e['net']}) pull-up to {o0}",
                        f"Ω from {e['ic']} pin {e['pin']} to {probe_point(a, o0)} with buttons released",
                        f"<= 5 Ω ({refs_u} 0 Ω strap to {o0}; OL = open strap)",
                        limit={"max_ohms": 5.0}, measure=True, open_ok=False)
                elif all(v is not None and v > 1.0 for _, _, v in items):
                    r_up = 1.0 / sum(1.0 / v for _, _, v in items)
                    r_lo_base = (r_up * r_pd_all) / (r_up + r_pd_all) if r_pd_all else r_up
                    lo_u = min(0.5 * r_lo_base, max(1.0, 0.25 * r_lo_base)) if r_lo_base < 40.0 else max(10.0, 0.25 * r_lo_base)
                    hi_u = max(1.2 * r_up, r_up + 2.0) if r_up <= 10.0 else 1.2 * r_up
                    div_hint = f"; divider parallel pull-down ({_fmt_ohms(r_pd_all)} + rail-to-GND) can lower reading" if r_pd_all else ""
                    add(5, "5D", f"{e['ic']} {e['function']} ({e['net']}) pull-up to {o0}",
                        f"Ω from {e['ic']} pin {e['pin']} to {probe_point(a, o0)} with buttons released",
                        f"≈ {_fmt_ohms(r_up)} ({refs_u} pull-up to {o0}{div_hint}; OL = open pull-up)",
                        limit={"min_ohms": lo_u, "max_ohms": hi_u}, measure=True, open_ok=False)
                else:
                    add(5, "5D", f"{e['ic']} {e['function']} ({e['net']}) pull-up to {o0}",
                        f"Ω from {e['ic']} pin {e['pin']} to {probe_point(a, o0)} with buttons released",
                        f"≈ {', '.join(v for _, v, _ in items)} ({refs_u} pull-up to {o0}; write value in bench_expected; OL = open pull-up)",
                        limit={"min_ohms": 10}, bench=True, open_ok=False)
        if hard:
            hg = hard[0][1]
            add(5, "5D", f"{e['ic']} {e['function']} ({e['net']}) strapped to {hg} by {', '.join(r for r, _ in hard)}",
                f"Ω from {e['ic']} pin {e['pin']} to {gnd_probe_for(hg)}",
                "<= 5 Ω (deliberate 0 Ω strap; OL = open strap)",
                limit={"max_ohms": 5.0}, measure=True, open_ok=False)
            continue
        if strap_gnd:
            pd_by_gnd: dict[str, list[tuple[str, str, float | None]]] = {}
            for r, v, o in strap_gnd:
                pd_by_gnd.setdefault(o, []).append((r, v, parse_value(v)))
            for pd_gnd, items in pd_by_gnd.items():
                refs_pd = ", ".join(r for r, _, _ in items)
                if all(v is not None and v > 1.0 for _, _, v in items):
                    r_pd = 1.0 / sum(1.0 / v for _, _, v in items)
                    r_lo_base = (r_pd * r_pu_all) / (r_pd + r_pu_all) if r_pu_all else r_pd
                    lo_d = min(0.5 * r_lo_base, max(1.0, 0.25 * r_lo_base)) if r_lo_base < 40.0 else max(10.0, 0.25 * r_lo_base)
                    hi_d = max(1.2 * r_pd, r_pd + 2.0) if r_pd <= 10.0 else 1.2 * r_pd
                    div_hint = f"; divider parallel pull-up ({_fmt_ohms(r_pu_all)} + rail-to-GND) can lower reading" if r_pu_all else ""
                    add(5, "5D", f"{e['ic']} {e['function']} ({e['net']}) pull-down to {pd_gnd}",
                        f"Ω from {e['ic']} pin {e['pin']} to {gnd_probe_for(pd_gnd)} with buttons released",
                        f"≈ {_fmt_ohms(r_pd)} ({refs_pd} pull-down to {pd_gnd}{div_hint}; OL = open/missing pull-down; ~0 Ω = stuck short)",
                        limit={"min_ohms": lo_d, "max_ohms": hi_d}, measure=True, open_ok=False)
                else:
                    add(5, "5D", f"{e['ic']} {e['function']} ({e['net']}) pull-down to {pd_gnd}",
                        f"Ω from {e['ic']} pin {e['pin']} to {gnd_probe_for(pd_gnd)} with buttons released",
                        f"≈ {', '.join(v for _, v, _ in items)} ({refs_pd} pull-down; write value in bench_expected; OL = open pull-down)",
                        limit={"min_ohms": 10}, bench=True, open_ok=False)
        else:
            pd_gnd = local_gnd(e["net"], e["ic"])
            exp = "not ~0 Ω (a stuck or bridged button holds the chip in reset/boot)"
            if not (e["switches"] or e["parts"]):
                exp = "> 10 Ω to GND (no pull resistor or switch found in netlist: verify supervisor/MCU drive and boot level)"
            add(5, "5D", f"{e['ic']} {e['function']} ({e['net']}) not stuck",
                f"Ω from {e['ic']} pin {e['pin']} to {gnd_probe_for(pd_gnd)} with buttons released",
                exp, limit={"min_ohms": 10}, measure=True)
    # Rail & USB data diode signatures (DMM diode-mode open-circuit voltage was already verified in Gate 5A before Gate 5B)
    for net in rails:
        rg = rail_gnd(net)
        gp = gnd_probe_for(rg)
        is_neg = _negative(net)
        probes = (f"Diode mode, BLACK on {gp}, RED on {probe_point(a, net)} (negative rail: swapped); also check reverse polarity (RED on {gp}, BLACK on rail) and note if it conducts"
                  if is_neg else
                  f"Diode mode, RED on {gp}, BLACK on {probe_point(a, net)}; also check reverse polarity (RED on rail, BLACK on {gp}) and note if it conducts")
        rev_clamp = (f"RED on {gp}, BLACK on {net}" if is_neg else f"RED on {net}, BLACK on {gp}")
        add(5, "5D", f"Diode signature {net}", probes,
            "typically 0.35-0.70 V; 0.15-0.30 V through a power Schottky; OL is normal upstream of a blocking diode "
            "or FET, or if the meter's test voltage is below the junction drop; a reading that climbs is a capacitor "
            f"charging. Reverse-polarity conduction ({rev_clamp}) indicates a reversed clamp/diode (STOP) unless explained by a known resistive load or power LED on that rail. "
            "A steady 0.00 V (< 0.05 V) = explain in note before power",
            measure=True, limit={"v_min": 0.0, "v_max": 5.5, "v_explain_below": 0.05}, unit="V", open_ok=True)
    for net in a.usb_nets:
        ug = local_gnd(net)
        add(5, "5D", f"Diode signature USB {net}",
            f"Diode mode, RED on {gnd_probe_for(ug)}, BLACK on {probe_point(a, net)}; confirm symmetry between D+ and D- and no reverse-polarity short",
            "ESD/PHY silicon junction drop (~0.35-0.70 V; symmetrical between D+ and D-). Steady 0.00 V (< 0.05 V) = explain in note",
            measure=True, limit={"v_min": 0.0, "v_max": 5.5, "v_explain_below": 0.05}, unit="V", open_ok=True)
    # Gate 5F: mechanical work only after 5A-5D pass
    add(5, "5F", "Connector stakes, flux clean and post-work re-check",
        "Only after 5A-5D pass: confirm |V| < 0.1 V on every rail, solder unstaked connector shell tabs, let soldering iron and board cool, "
        "clean flux with IPA (no ultrasonic wash on MEMS), allow solvent to evaporate completely before power, "
        "and if any soldering/touch-up was done add a [[rework]] entry with fresh 5A-5D readings on every touched circuit",
        "mechanical tabs wetted, board cooled, flux clean and completely dry, [[rework]] added with fresh 5A-5D readings for any soldered circuit (or explicitly state 'no post-5D soldering needed')",
        critical=True)

    # Phase 6 live rails, in this order (steps 1-6 are unpowered pre-power checks gated with Phase 6)
    sources = _find_sources(a, pt, rails, graph, allowed_join)
    has_battery = bool(a.battery or a.battery_bare)
    batt_only = not sources and has_battery

    src_volts = [volts.get(s) for s in sources]
    if sources and all(v is not None and v > 0 for v in src_volts):
        psu_vmax = min(MAX_V, round(max(src_volts) * 1.15, 2))
    elif not sources and not has_battery and rails and all(volts.get(r) is not None for r in rails):
        psu_vmax = min(MAX_V, round(max(abs(volts[r]) for r in rails) * 1.15, 2))
    else:
        psu_vmax = MAX_V
    psu_hint = (
        " (battery-only board: use bench PSU stand-in on the battery connector/pads AFTER completing Phase 8 pre-cell polarity checks, with NO real cell fitted)"
        if batt_only else
        (f" (multi-source board: set PSU to the first input source's own nominal voltage, never higher than that input's rating)"
         if len(sources) > 1 else "")
    )
    add(6, "6", "PSU voltage set and verified with DMM",
        f"With board disconnected, turn PSU on, measure output with DMM, set to the active input's target voltage (write single scalar target in bench_expected), then turn PSU off to 0 V{psu_hint}",
        f"within 2% of scalar bench_expected set point, <= {psu_vmax:g} V DC (a supply left at a higher setting kills the board)",
        critical=True, no_waive=True, pre=True, bench=True, bench_mode="exact_2pct",
        limit={"v_min": 0.1, "v_max": psu_vmax}, open_ok=False)
    add(6, "6", "Current limit set",
        "Set PSU CC limit above expected start-up current and well below short-circuit draw; write single scalar planned limit in bench_expected",
        "limit verified and recorded (A or mA); never raised to clear a fault",
        critical=True, no_waive=True, pre=True, bench=True, bench_mode="exact_10pct",
        limit={"i_min": 0.001, "i_max": 10.0}, open_ok=False)
    add(6, "6", "Over-voltage exposure known",
        "Before first power, for each regulator: what dies if its output runs to maximum? Choose and implement the unpowered safeguard now, and record the plan",
        "unpowered safeguard in place BEFORE power: costly loads cut off (0 Ω link removed while keeping feedback divider, any required minimum load, and output capacitors rated for max fault voltage; "
        "after unloaded rails prove clean, power down to 0 V, reconnect load links, re-run Gates 5A-5D with [[rework]], then re-verify live under current limit) "
        "OR PSU set below lowest abs max (valid ONLY when no boost, buck-boost, SEPIC, flyback, charge pump or inverting converter can exceed input; "
        "re-verify the reduced PSU setpoint unloaded with DMM, confirm regulation starts, then step to nominal and re-verify every rail live); a scope only records, it does not protect",
        critical=True, no_waive=True, pre=True)
    add(6, "6", "Instrument and host grounds", "Check every earth-referenced tool before connecting",
        "confirm with a meter that any scope-clip return pad is system GND (never a negative, switched, shunt or isolated return); "
        "keep USB hosts unplugged throughout Phase 6 until Phase 7 verifies VBUS direction; laptop on battery or through an isolator",
        critical=True, no_waive=True, pre=True)
    add(6, "6", "Stop rule agreed", "Say it out loud before power",
        "cut power at once on CC/foldback/hiccup, a rail out of range or past abs max/min, heat, smoke or smell",
        critical=True, no_waive=True, pre=True)
    add(6, "6", "Leads connected with the output OFF",
        "Turn the PSU output off, wait for 0 V, reconfirm the current limit, verify lead polarity (+ and -) at the board terminals, then connect",
        "0 V before connect, current limit confirmed, lead polarity verified at the board",
        critical=True, no_waive=True, pre=True)
    add(6, "6", "Idle current in reset",
        "Hold reset via jumper/fixture (only after verifying reset polarity and open-drain/resistor drive; never touch onboard buttons under power) or keep MCU unflashed; switch PSU output on",
        "<= idle current budget (write max budget or range in bench_expected); no hot spot on thermal camera or IR thermometer (do not touch parts under power)",
        critical=True, no_waive=True, measure=True, bench=True, bench_mode="max_bound",
        limit={"i_min": 0.0, "i_max": 10.0}, open_ok=False)
    _CHARGER_RE = re.compile(
        r"CHARG|BQ24|BQ25|MCP73|TP405|STC40|LT365|LTC40|MAX155|MAX17|MP26|CN30\d\d|SGM405|XC680|IP530|ETA60|LN205|SY69|RT94",
        re.I,
    )
    batt_pin_ics = {
        n.ref for r in rails if is_battery_rail(r) for n in nl.nets.get(r, [])
        if n.ref in nl.components and re.search(r"\b(?:BAT|VBAT|BATT|CHG)\w*\b", n.pinfunction or "", re.I)
    }
    has_charger = bool(
        any(_CHARGER_RE.search(c.text()) for c in nl.components.values())
        or any(any(is_battery_rail(n) for n in part.outputs) for part in pt.parts.values())
        or any(
            p["ic"] in batt_pin_ics
            or (p["ic"] in nl.components and _CHARGER_RE.search(nl.components[p["ic"]].text()))
            for p in a.programming
        )
    )
    for net in rails:
        v = volts.get(net)
        rg = rail_gnd(net)
        bmode = None
        if is_battery_rail(net):
            if batt_only:
                exp = ("NO REAL CELL FITTED (battery-only board powered via bench PSU stand-in on this path): "
                       "matches nominal bench PSU setting; write expected voltage or range in bench_expected")
                lim = {"v_min": 0.5, "v_max": MAX_V}
                use_bench, bmode = True, "exact_5pct"
            elif has_charger:
                exp = ("NO CELL FITTED: reading depends on the charger, chemistry and cell count. Many pulse this node "
                       "(battery detection, e.g. 0 to charge voltage); others hold it at charge voltage or 0 V (e.g. missing NTC). "
                       "Read the charger datasheet and write the expected value or range (e.g. '0 to 4.2 V') in bench_expected")
                lim = {"v_min": -0.2, "v_max": MAX_V}
                use_bench = True
            else:
                exp = ("NO CELL FITTED (no charger IC detected): expect ≈ 0 V unless a charger/backup path feeds this rail; "
                       "write expected voltage or range in bench_expected")
                lim = {"v_min": -0.2, "v_max": MAX_V}
                use_bench = True
        elif len(sources) > 1 and net in sources and v:
            lo, hi = sorted((v * 0.95, v * 1.05))
            exp = (f"Multi-source input: if powered from {net}, {lo:.2f} to {hi:.2f} V (±5% screen; tighter datasheet limit and lowest abs max/min apply); "
                   "if unpowered alternate source, ≈ 0 V. Write expected value or narrow range in bench_expected")
            lim = {"v_min": min(-0.2, lo), "v_max": max(0.2, hi)}
            use_bench, bmode = True, "exact_5pct"
        elif v and net in a.intermediate:
            lo, hi = sorted((v * 0.95, v * 1.05))
            exp = (f"Isolated/OR-ed/switched node: nominal {lo:.2f} to {hi:.2f} V (allow Schottky drop toward 0 V or 0 V if firmware-switched off in reset); "
                   "write expected voltage or narrow range in bench_expected (must stay inside part abs max/min)")
            if v < 0:
                lim = {"v_min": min(-0.2, lo), "v_max": max(0.2, hi + 0.8)}
            else:
                lim = {"v_min": min(-0.2, lo - 0.8), "v_max": max(0.2, hi)}
            use_bench, bmode = True, "exact_5pct"
        elif v:
            lo, hi = sorted((v * 0.95, v * 1.05))
            exp = (f"{lo:.2f} to {hi:.2f} V (±5% screen; if datasheet tolerance or lowest connected abs max/min is stricter, "
                   "write the stricter bound in optional bench_expected and enforce it)")
            lim = {"v_min": lo, "v_max": hi}
            use_bench, bmode = False, "exact_5pct"
        else:
            exp = "per design: write expected voltage or narrow range in bench_expected first (±5% screen; must stay inside part abs max/min)"
            lim = {"v_min": -MAX_V, "v_max": MAX_V}
            use_bench, bmode = True, "exact_5pct"
        if net in a.intermediate and not (v and not is_battery_rail(net)):
            exp += "; isolated node, check its behaviour per datasheet"
        add(6, "6", f"{net} live",
            f"DC volts (BLACK on {rg}, RED on {probe_point(a, net)} — do NOT swap probes on negative rails in live DC V mode)",
            exp, critical=True, limit=lim, measure=True, bench=use_bench, bench_mode=bmode, open_ok=False)
    seen_ctl = set()
    strap_keys = {(e["ic"], e["pin"]) for e in straps}
    # Measure control pins and ALL in-reset strap levels BEFORE releasing reset.
    for part in pt.parts.values():
        for pin, fn, net in part.controls:
            if (part.ref, pin) in seen_ctl:
                continue
            seen_ctl.add((part.ref, pin))
            pol = "active-low" if active_low(fn) else "active-high"
            add(6, "6", f"{part.ref} {fn} ({net}) level",
                "DC volts at the pin (BLACK on return), with no cell fitted (a cell can hide a start-up loop, netlint NL012; confirm independent startup supply)",
                f"the level the datasheet truth table requires for the intended state ({pol} by name — confirm in datasheet); write in bench_expected",
                critical=True, bench=True, bench_mode="exact_5pct", unit="V", open_ok=False)
            if (part.ref, pin) in strap_keys:
                add(6, "6", f"{part.ref} {fn} ({net}) level (in reset)",
                    "DC volts at the pin while MCU/system is held in reset, with no cell fitted",
                    "reset-state level per Gate 5D and datasheet truth table; write in bench_expected",
                    measure=True, bench=True, bench_mode="exact_5pct", unit="V", open_ok=False)
    seen_in_rst = set(seen_ctl)
    for e in straps:
        if (e["ic"], e["pin"]) not in seen_in_rst:
            seen_in_rst.add((e["ic"], e["pin"]))
            add(6, "6", f"{e['ic']} {e['function']} level (in reset)",
                "DC volts at the pin (BLACK on return) while held in reset, with no cell fitted",
                "boot-time level from Gate 5D and the datasheet; write expected in bench_expected",
                measure=True, bench=True, bench_mode="exact_5pct", unit="V", open_ok=False)
    add(6, "6", "Idle current after reset release (running / blank MCU)",
        "Release RESET and watch PSU current and board temperature (do not touch parts under power)",
        "<= expected post-reset idle current budget (write max budget or range in bench_expected); no hot spot or CC trip",
        critical=True, measure=True, bench=True, bench_mode="max_bound", limit={"i_min": 0.0, "i_max": 10.0}, open_ok=False)
    seen_post_rst: set[tuple[str, str]] = set()
    for e in straps:
        if (e["ic"], e["pin"]) not in seen_post_rst:
            seen_post_rst.add((e["ic"], e["pin"]))
            add(6, "6", f"{e['ic']} {e['function']} level (after reset release)",
                "DC volts at the pin (BLACK on return) after reset release, with no cell fitted",
                "running level from Gate 5D and the datasheet; write expected in bench_expected",
                measure=True, bench=True, bench_mode="exact_5pct", unit="V", open_ok=False)
    if len(sources) > 1:
        # bench sources only: one step per source permutation with full disconnect, unloaded DMM check, second output-off, and polarity check
        for src in sources:
            v_src = volts.get(src)
            src_v_hint = f" (nominal {v_src:g} V, <= {min(MAX_V, round(abs(v_src) * 1.15, 2)):g} V)" if v_src else ""
            others = [s for s in sources if s != src]
            for other in others:
                add(6, "6", f"Source isolation: power {src} only, measure {other}",
                    f"No cell fitted. Turn PSU output OFF (0 V) and DISCONNECT leads from any previous source. With board disconnected, set voltage for {src}{src_v_hint} "
                    f"and verify with DMM, confirm safe current limit, turn PSU output OFF again (0 V), verify polarity at {src}, then connect and power on. "
                    f"Confirm live rails and idle current stay normal on {src}, then measure DC volts ONLY on unpowered {other} contact (never current mode). "
                    "If a 10 MΩ meter reads |V| > 0.2 V from µA diode/FET leakage, parallel a bleed resistor sized with margin for datasheet reverse leakage "
                    "(e.g. 470 Ω for ~200 µA Schottky leakage -> ~0.09 V, or 4.7 kΩ for ~20 µA FET leakage, rated for fault power >= V_src^2 / R and working voltage >= V_src) and re-measure",
                    "|V| <= 0.2 V DC on unpowered contact; STOP if |V| > 0.2 V under bleed load or pulsing. A battery/charger output is not an unpowered input",
                    critical=True, no_waive=True, limit={"v_abs_max": 0.2}, open_ok=False)

    # Phase 7: verify VBUS direction BEFORE connecting USB host / flashing firmware
    has_usb = bool(a.usb_nets or a.cc_nets or vbus_nets)
    if has_usb:
        non_vbus_sources = [s for s in sources if not VBUS_NET.search(short_net(s))]
        if non_vbus_sources:
            vbus_targets = vbus_nets if len(vbus_nets) > 1 else [None]
            for vn in vbus_targets:
                v_lbl = f" ({vn})" if vn else ""
                v_tgt = vn or "USB connector VBUS"
                add(7, "7", f"VBUS direction before a USB host{v_lbl}",
                    f"Board powered from each non-VBUS bench source ({', '.join(non_vbus_sources)}) in turn (never from VBUS itself; verify PSU setpoint, current limit and polarity before connecting): DC volts on {v_tgt} "
                    "(parallel a power- and voltage-rated bleed resistor sized with margin for datasheet leakage if µA leakage is suspected)",
                    f"|V| <= 0.2 V on {v_tgt} (the board does not drive VBUS) before any computer/hub is plugged in; use a USB isolator or sacrificial hub",
                    critical=True, no_waive=True, limit={"v_abs_max": 0.2}, open_ok=False)
        elif has_battery:
            add(7, "7", "VBUS direction before a USB host (USB + battery, no auxiliary DC input)",
                "No non-VBUS bench input exists before Phase 8: confirm in schematic no boost/OTG circuit drives VBUS, turn bench PSU off (0 V) and disconnect it, "
                "then connect host through a USB isolator or sacrificial hub (battery-path VBUS back-feed is tested under power in Phase 8 before any real cell is connected)",
                "schematic confirmed non-host, bench PSU removed, USB isolator/hub used; STOP on overcurrent/heat",
                critical=True, no_waive=True)
        else:
            add(7, "7", "VBUS direction before a USB host (USB-only input)",
                "Sole input is VBUS: confirm in schematic no boost/OTG circuit drives VBUS, turn bench PSU off (0 V) and disconnect it, then connect host through a USB isolator or sacrificial hub",
                "schematic confirmed non-host, bench PSU removed, USB isolator/hub used; STOP on overcurrent/heat",
                critical=True, no_waive=True)
    add(7, "7", "Clock source verified",
        "Scope with 10:1 probe (ground clip on verified system GND only) or firmware clock report; record measured frequency and amplitude in actual",
        "expected frequency and amplitude (list measured Hz/MHz and Vpp in actual); STOP on heat, smoke, or PSU CC trip")
    add(7, "7", "Minimal firmware boots",
        "Flash via isolated/checked interface, read boot log",
        "clean boot, no brownout loop; STOP on repeated brownout, current jump, heat or smoke")
    add(7, "7", "Subsystems one at a time",
        "Disconnect USB host if switching back to current-limited bench PSU (verify PSU voltage unloaded with DMM, confirm current limit, output OFF 0 V, verify polarity, reconnect). "
        "Enable each load from firmware one at a time while watching PSU current; record every per-subsystem current delta in actual/note",
        "each step changes current as expected (list each subsystem delta); STOP on a jump, brownout or heat", critical=True)
    if a.i2c_nets:
        add(7, "7", "I2C bus scan", "Scan every I2C bus and list every responding 7-bit address in actual",
            "every expected address answers on every bus (list addresses found); STOP on bus hang, current jump or heat")
    for net in rails:
        rg = rail_gnd(net)
        v_r = volts.get(net)
        iso_warn = f" (verify {rg} is system GND or use a differential probe; never earth-bond an isolated/negative return)" if (multi_gnd or _negative(net)) else ""
        if v_r and v_r > 0:
            peak_lim = {"v_min": round(0.5 * v_r, 3), "v_max": MAX_V}
        elif v_r and v_r < 0:
            peak_lim = {"v_min": -MAX_V, "v_max": round(0.5 * v_r, 3)}
        else:
            peak_lim = {"v_min": -MAX_V, "v_max": MAX_V}
        add(7, "7", f"{net} start-up monotonicity and peak",
            f"Disconnect any USB host and reconnect current-limited bench PSU (verify voltage unloaded with DMM, confirm current limit, output OFF/0 V, polarity verified). "
            f"Scope DC-coupled, full bandwidth, single trigger on rising/falling edge{iso_warn}; cycle PSU off to 0 V and on",
            "monotonic rise/fall with no restart loop or opposite-polarity excursion (confirm in note); peak stays inside part abs max/min; write abs-max ceiling (e.g. '3.6 V' or '-5.5 V') or range in bench_expected",
            measure=True, bench=True, bench_mode="max_bound", limit=peak_lim, unit="V", open_ok=False, need_note=True)
        add(7, "7", f"{net} ripple",
            f"Scope AC-coupled, 20 MHz BW limit, short ground spring at output capacitor{iso_warn} (measure at idle and with subsystems loaded; record worst-case peak-to-peak)",
            "peak-to-peak ripple >= 0 V and <= datasheet spec; write max ceiling (e.g. '50 mV') or range in bench_expected",
            measure=True, bench=True, bench_mode="max_bound", limit={"v_min": 0.0, "v_max": MAX_V}, unit="V", open_ok=False)

    # Phase 8: harnesses/flex power-removal check + battery bring-up (pre-cell checks gated with Phase 8 via pre=True)
    add(8, "8", "Off-board wiring, harnesses and flex cables (power removed)",
        "Before soldering wires or seating flex cables: turn PSU off, disconnect USB, every source and any cell; verify |V| < 0.1 V on every rail (re-run Gates 5A-5D and add [[rework]] after any wire soldering)",
        "|V| < 0.1 V on every rail before wiring/flex work (note 'no harnesses/flex' if none)",
        critical=True, no_waive=True, pre=True, limit={"v_abs_max": 0.1}, strict=True, open_ok=False)
    cells = list(a.battery) + [{"ref": f"pads of {n}", "net": n, "bare": True} for n in a.battery_bare]
    if cells:
        add(8, "8", "Battery stop rule agreed",
            "Say the battery stop rule out loud before applying bench power to VBAT or connecting any cell",
            "cut upstream supply power at once on over-voltage (> rated charge voltage), over-current, CC trip, abnormal heating, swelling, smoke or smell; "
            "unplug the cell ONLY if cool and safe to reach — NEVER touch or approach a swelling, hissing, smoking or abnormally hot cell (cut upstream power remotely and clear the area)",
            critical=True, no_waive=True, pre=True)
    for idx_b, b in enumerate(cells):
        prev_cell_note = " First shut down any charger input, disconnect any previously connected cell, and confirm |V| < 0.1 V on every rail." if idx_b > 0 else ""
        add(8, "8", f"Inspect cell and protection ({b['ref']})",
            f"Check cell body, tabs, leads and protection circuit (PCM/NTC) before any connection.{prev_cell_note}",
            "no swelling, dents, punctures or pinched tabs; protected cell (or approved protection path) confirmed",
            critical=True, no_waive=True, pre=True)
        add(8, "8", f"Cell matches charger ({b['ref']})",
            ("Verify exact charger part number/variant and record chemistry, cell count, rated charge voltage, programmed charge current and temperature limits"
             if has_charger else
             "Verify cell chemistry, cell count, voltage range and confirm schematic has no unintended charging path into a primary cell"),
            ("all numerical ratings match charger programming (a 4.20 V cell on a 4.35 V/4.4 V charger variant is a fire risk); list values in actual/note"
             if has_charger else
             "cell chemistry/voltage matches board ratings and no charger back-feeds a primary cell; list values in actual"),
            critical=True, no_waive=True, pre=True)
        add(8, "8", f"Cell open-circuit voltage ({b['ref']})",
            "DC volts on the cell off the board (and every individual series cell on multi-cell packs); write the cell datasheet valid OCV range (e.g. '3.0 to 4.20 V', NOT a single scalar) in bench_expected",
            "inside cell datasheet OCV window (reject deeply discharged Li-ion < 2.5-3.0 V AND reject overcharged/wrong-chemistry > cell/charger max voltage)",
            critical=True, no_waive=True, pre=True, measure=True, bench=True, bench_mode="ocv_window",
            limit={"v_min": 0.5, "v_max": MAX_V}, open_ok=False)
        plus_pins = b.get("plus") or []
        minus_pins = b.get("minus") or []
        minus = ", ".join(minus_pins) or "? (no minus pin identified: find it in the schematic first)"
        ambig_pins = (len(plus_pins) != 1 or len(minus_pins) != 1) and not b.get("bare")
        pin_note = " (multiple or unknown candidate pins: record the exact verified schematic + and - pin numbers in note)" if ambig_pins else ""
        if b.get("bare"):
            add(8, "8", f"Cell polarity at {b['net']} bare pads ({b['ref']})",
                "NEVER solder a live cell directly to bare pads. With bench PSU removed, NO cell attached and |V| < 0.1 V on every rail, "
                "trace the actual battery return pad in the schematic (BAT-/PACK- behind any shunt/protection FET, or system GND only if tied directly), "
                "solder an unpowered disconnectable fused connector/pigtail to the + and - pads, re-run Gates 5A-5D (confirming no solder bridge and |V| < 0.1 V), "
                "then meter the cell's mating plug leads (RED on +, BLACK on -) BEFORE mating",
                f"positive signed voltage reading matching cell OCV; + lands on {b['net']} ({probe_point(a, b['net'])}), - on the schematic-verified battery return pad; unpowered fused pigtail soldered and verified before mating",
                critical=True, no_waive=True, pre=True, measure=True, limit={"v_min": 0.5, "v_max": MAX_V}, open_ok=False)
        else:
            add(8, "8", f"Battery lead polarity for {b['net']} ({b['ref']})",
                "DMM (RED on +, BLACK on -) on the cell plug held in mating orientation BEFORE plugging in",
                f"positive signed voltage reading matching cell OCV; + lands on {b['ref']} pin {', '.join(plus_pins) or '?'} ({b['net']}), - on pin {minus}; checked against schematic, not only silkscreen{pin_note}",
                critical=True, no_waive=True, pre=True, measure=True, limit={"v_min": 0.5, "v_max": MAX_V},
                open_ok=False, need_note=ambig_pins)
        add(8, "8", f"Battery path on bench supply first ({b['ref']})",
            f"Unplug USB and every charger input.{prev_cell_note} Set bench PSU to board-specific nominal cell voltage (write in bench_expected) and safe current limit, "
            "verify unloaded with DMM, turn PSU output OFF (0 V), verify lead polarity at the battery connector/pigtail, connect and power on; measure battery-path voltage",
            "boots; protection and gauge behave (record measured VBAT; STOP at once on CC trip, over-voltage, heat, smoke or smell). "
            "Optional reverse-polarity test ONLY if schematic has it and BEFORE attaching any real cell: disconnect earth-referenced tools, PSU off/0 V before reversing, "
            "verify reversed voltage <= protection rating and current <= a few mA, confirm no rail drops below abs min, then return PSU to 0 V and normal polarity",
            critical=True, no_waive=True, measure=True, bench=True, bench_mode="exact_5pct",
            limit={"v_min": 0.5, "v_max": MAX_V}, open_ok=False)
        for src in sources:
            add(8, "8", f"Source isolation from the battery path ({b['ref']} -> {src})",
                f"PSU powered ON at nominal VBAT in normal polarity on the battery path (restore normal powered state if optional reverse-polarity test ran), USB and every charger input unplugged: DC volts "
                f"only on {src} contact (parallel a power- and voltage-rated bleed resistor sized with margin for datasheet leakage if µA leakage is suspected)",
                f"|V| <= 0.2 V on {src}: the battery path does not back-feed the input connector. STOP if |V| > 0.2 V under bleed load",
                critical=True, no_waive=True, limit={"v_abs_max": 0.2}, open_ok=False)
        conn_check = (
            "verify |V| < 0.1 V on every rail, confirm the unpowered fused pigtail polarity and cell plug polarity with DMM once more, then mate the cell through the inline fuse (rated for pack current and DC interrupt rating)"
            if b.get("bare") else
            "verify cell plug polarity with DMM once more, then connect the cell through an inline fuse (rated for pack current and DC interrupt rating)"
        )
        if sources:
            for idx_s, src in enumerate(sources):
                if idx_s == 0:
                    add(8, "8", f"First real cell connected and isolated ({b['ref']} -> {src})",
                        "Confirm PSU battery-path and isolation checks above all PASSED. Turn bench PSU OFF (0 V) and DISCONNECT it completely; "
                        f"keep USB and every charger input unplugged. Work on a fire-safe surface. {conn_check}, then measure DC volts on {src} contact",
                        f"|V| <= 0.2 V on {src} (no back-feed from real cell); STOP on over-voltage, heat, swelling or smell (do NOT touch a failing cell — clear area)",
                        critical=True, no_waive=True, measure=True, limit={"v_abs_max": 0.2}, open_ok=False)
                else:
                    add(8, "8", f"First real cell isolation ({b['ref']} -> {src})",
                        f"Real cell connected as above, USB and every charger input unplugged: measure DC volts only on {src} contact (with power- and voltage-rated bleed resistor if µA leakage suspected)",
                        f"|V| <= 0.2 V on {src} (no back-feed from real cell); STOP if |V| > 0.2 V under bleed load",
                        critical=True, no_waive=True, measure=True, limit={"v_abs_max": 0.2}, open_ok=False)
        else:
            add(8, "8", f"First real cell connected and isolated ({b['ref']})",
                "Confirm PSU battery-path check above PASSED. Turn bench PSU OFF (0 V) and DISCONNECT it completely; keep every external input unplugged. "
                f"Work on a fire-safe surface. {conn_check}; measure VBAT at {probe_point(a, b['net'])} to its return and record it in actual",
                "board powers cleanly from cell (record VBAT matching cell OCV/nominal voltage); STOP on heat, swelling or smell (do NOT touch a failing cell — clear area)",
                critical=True, no_waive=True, measure=True, limit={"v_min": 0.5, "v_max": MAX_V}, open_ok=False)
        if has_charger:
            add(8, "8", f"First charge voltage ({b['ref']})",
                "Set up simultaneous VBAT voltage, charge current, and cell temperature monitoring BEFORE plugging in the charger input. "
                "Verify charger input source polarity and current limit in this step, connect charger input, and watch VBAT, current and cell temperature continuously throughout the attended first charge "
                "(plus per-cell voltages/balancing on multi-cell packs); write cell rated charge voltage ceiling (e.g. '4.20 V') or range (e.g. '3.0 to 4.20 V') in bench_expected",
                "VBAT never exceeds bench_expected ceiling / rated charge voltage; cut upstream supply power at once on over-voltage, heat, swelling or smell "
                "(unplug cell ONLY if cool and safe to reach — NEVER touch a swelling/smoking/hot cell; clear the area)",
                critical=True, no_waive=True, measure=True, bench=True, bench_mode="max_bound",
                limit={"v_min": 0.5, "v_max": MAX_V}, open_ok=False)
            add(8, "8", f"First charge current ({b['ref']})",
                "Measure charge current continuously during attended first charge; write programmed fast-charge ceiling (e.g. '500 mA') or range in bench_expected "
                "(confirm charger datasheet pre-charge threshold and trickle rate for your exact variant, e.g. often ~3.0 V / ~10% on 1S Li-ion; note pre-charge/CC/termination progression in note)",
                "> 0 A and <= programmed charge current (never 0 A and never exceeds bench_expected ceiling); cut upstream supply power at once if current exceeds programmed limit",
                critical=True, no_waive=True, measure=True, bench=True, bench_mode="max_bound",
                limit={"i_min": 0.0, "i_max": 10.0}, strict=True, open_ok=False)
            add(8, "8", f"First charge temperature ({b['ref']})",
                "Verify starting CELL temperature is inside the cell datasheet safe charge window BEFORE connecting charger input, then monitor CELL temperature (not charger IC) with IR thermometer or thermal camera continuously during attended first charge; "
                "record starting/ambient temp, cell rise, and charger IC temp vs datasheet in note (enter narrower datasheet limits in optional bench_expected if tighter than 0–45 °C)",
                "cell 0 °C to 45 °C (and within cell datasheet min/max charge temp, only a few °C above ambient); cut upstream supply power at once if cell exits its safe charge temperature range or heats abnormally "
                "(unplug cell ONLY if cool and safe to reach — NEVER touch a swelling/smoking/hot cell; clear the area)",
                critical=True, no_waive=True, measure=True, limit={"t_min": 0.0, "t_max": 45.0}, open_ok=False, need_note=True)
        else:
            add(8, "8", f"Primary / non-rechargeable cell isolation ({b['ref']})",
                "No charger IC detected: do NOT apply charging power to a primary cell. Measure reverse charging current into the primary cell path when any external supply is connected",
                "0 A charging current into primary cell (<= 100 µA max reverse diode leakage, or stricter datasheet limit in bench_expected); STOP and disconnect external source immediately if charging current flows into the cell",
                critical=True, no_waive=True, measure=True, limit={"i_min": 0.0, "i_max": 1e-4}, open_ok=False)
    # Phase 9
    if cells:
        add(9, "9", "Enclosure dry fit and pre-reconnect cell check",
            "First disconnect charger/bench power and unplug the cell at its disconnectable connector (confirm |V| < 0.1 V on every rail). "
            "Dry-fit board and cell (allow for cell swelling, keep wires off antenna, no stress on glass). "
            "Verify cell plug polarity with DMM and inline fuse BEFORE reconnecting for in-case tests",
            "power removed for dry fit (|V| < 0.1 V), no mechanical stress, cell polarity and inline fuse verified prior to reconnection",
            critical=True, no_waive=True, pre=True)
    else:
        add(9, "9", "Enclosure dry fit",
            "First disconnect bench power (confirm |V| < 0.1 V on every rail). Dry-fit board in enclosure (keep wires off antenna, no stress on glass or connectors)",
            "power removed for dry fit, no mechanical stress", pre=True)
    add(9, "9", "In-case self-test, RF and sleep/leakage current",
        ("After Phase 9 authorization: re-verify cell polarity/inline fuse and reconnect cell (or set current-limited bench PSU unloaded with DMM, confirm current limit, output OFF 0 V, verify polarity, connect). "
         if cells else
         "After Phase 9 authorization: verify current-limited bench PSU voltage unloaded with DMM, confirm current limit, output OFF 0 V, verify lead polarity, then connect. ")
        + "Run full self-test in enclosure, compare RF against open bench, measure sleep/leakage current (record self-test pass and RF comparison in note). "
        "STOP and cut power at once on overcurrent, brownout, abnormal heating, smoke or smell (keep Phase 8 thermal-runaway stop rule active if a cell is fitted)",
        "self-test passes, RF loss acceptable (documented in note), sleep/leakage current <= budget (write expected ceiling or range in bench_expected)",
        measure=True, bench=True, bench_mode="max_bound", limit={"i_min": 0.0, "i_max": 10.0}, open_ok=False, need_note=True)
    add(9, "9", "Sources and cell removed before cleaning, coating or rework",
        "Turn supply off, unplug USB, every source and any cell; confirm |V| < 0.1 V of either sign on every rail",
        "|V| < 0.1 V; no source or cell connected while the board is cleaned, coated or reworked",
        critical=True, no_waive=True, limit={"v_abs_max": 0.1}, strict=True, open_ok=False)
    add(9, "9", "Flux removal, drying and masking before conformal coating",
        "With board unpowered (|V| < 0.1 V): clean flux with IPA (no ultrasonic wash on MEMS), dry completely, mask connectors, switches, test pads and acoustic ports before any conformal coating, "
        "and perform a post-cure visual and electrical sanity check after coating cures",
        "flux removed, board completely dry, keep-out contacts and acoustic ports masked, post-cure inspection clean (or state 'no conformal coating applied')")
    add(9, "9", "First-article log filed and fed back", "Record every measurement, rework and erratum", "log saved with the revision")
    return checks


def _cell(s) -> str:
    t = re.sub(r"<(?=[/!?a-zA-Z])", "&lt;", str(s))
    return t.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", "<br>")


def render_markdown(checks: list[dict], title: str, warnings: list[str] | None = None) -> str:
    out = [f"# Bring-up plan: {_cell(title)}", "",
           "Generated by `pcbkit bringup`. Work top to bottom. **Complete every earlier phase plus any `[PRE]` unpowered "
           "setup checks of Phase N, then run `pcbkit gate bringup-log.toml --phase N --netlist <board.net>` and get a "
           "named person's authorization before applying power or connecting a cell.** `pcbkit gate` exit 0 means the "
           "checklist is complete and consistent, never permission to power.",
           "Critical checks are marked ⚠; unpowered pre-checks gated with their phase are marked `[PRE]`. Record every reading in the TOML log, not just here.", ""]
    for w in warnings or []:
        out += [f"> **WARNING:** {_cell(w)}", ""]
    for ph, name in PHASES.items():
        rows = [c for c in checks if c["phase"] == ph]
        if not rows:
            continue
        out += [f"## Phase {ph}: {name}", "", "| ID | Check | How | Expected | Actual | Result |", "|---|---|---|---|---|---|"]
        for c in rows:
            mark = ("⚠ " if c.get("critical") else "") + ("[PRE] " if c.get("pre") else "")
            out.append(f"| {_cell(c['id'])} | {mark}{_cell(c['item'])} | {_cell(c['how'])} | {_cell(c['expected'])} |  |  |")
        out.append("")
    return "\n".join(out)


def _toml_str(s) -> str:
    """A TOML basic string: escape backslash, quote and every control character."""
    out = []
    for ch in str(s):
        if ch in '"\\':
            out.append("\\" + ch)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append({"\n": "\\n", "\t": "\\t", "\r": "\\r"}.get(ch, f"\\u{ord(ch):04X}"))
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _toml_val(v) -> str:
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, str):
        return _toml_str(v)
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k} = {_toml_val(val)}" for k, val in v.items()) + " }"
    if isinstance(v, list):
        return "[" + ", ".join(_toml_val(x) for x in v) + "]"
    return _toml_str(v)


PLAN_KEYS = ("id", "phase", "gate", "item", "how", "expected", "critical", "measure", "bench", "bench_mode",
             "pre", "no_waive", "unit", "open_ok", "unresolved", "need_note", "strict", "limit", "cross")
RESULTS = ("PASS", "FAIL", "OPEN", "NA")
_TOP_KEYS = frozenset({"board", "check", "extra", "rework"})
_BOARD_KEYS = frozenset({"name", "revision", "serial", "operator", "authorized_by", "plan", "netlist_sha256"})
_BOOL_KEYS = ("critical", "measure", "bench", "pre", "no_waive", "open_ok", "unresolved", "need_note", "strict")
_STR_KEYS = ("gate", "item", "how", "expected", "unit", "bench_mode", "actual", "note", "bench_expected",
             "na_approved_by", "risk_accepted", "low_z_approved_by")
_ROW_KEYS = frozenset(PLAN_KEYS) | frozenset({"actual", "result", "note", "bench_expected", "na_approved_by",
                                              "risk_accepted", "low_z_approved_by"})
_REWORK_KEYS = frozenset({"what", "after_phase", "rechecked", "rechecked_ids", "rechecked_readings"})
_CROSS_KEYS = frozenset({"rail_id", "rt", "rb", "leg", "floating"})
_BENCH_MODES = frozenset({"exact_or_range", "exact_2pct", "exact_5pct", "exact_10pct", "max_bound", "ocv_window", "cross_exact"})


def render_toml(checks: list[dict], title: str, netlist_sha256: str | None = None) -> str:
    out = ["# Bring-up log. Fill [board] identity (revision, serial, operator, and per-phase authorized_by) and per-check",
           "# actual, result (PASS / FAIL / OPEN / NA), note, bench_expected (where present), and na_approved_by.",
           "# Measured checks need one scalar number with its unit (e.g. '4.7 kΩ', '3.31 V', '12 mA'), or OL where allowed.",
           "# Non-measured checks need a concrete description of what was verified in actual.",
           "# NA needs a technical note (and risk_accepted on waivers); waivable critical checks also need na_approved_by = a second person.",
           "# Non-waivable safety checks (no_waive = true: scope, shorts, polarity, feedback dividers, PSU pre-power setup, VBUS direction, cell checks) cannot be marked NA.",
           "# The gate rejects edits to any plan field in [[check]].",
           "# Hand-added checks go in [[extra]] tables (include a limit table so numeric bounds are enforced; set measure = false for visual extras).",
           "# After any rework add a [[rework]] entry with what, after_phase, rechecked = true, rechecked_ids, and fresh rechecked_readings.",
           "", "[board]", f"name = {_toml_str(title)}", 'revision = ""', 'serial = ""', 'operator = ""',
           'authorized_by = ""   # record authorizing human per powered phase, e.g. "Phase 6: Alex; Phase 8: Alex"',
           f"plan = {_toml_str(plan_fingerprint(checks))}   # do not edit: detects accidental plan edits, not tampering"]
    if netlist_sha256:
        out.append(f"netlist_sha256 = {_toml_str(netlist_sha256)}   # canonical electrical netlist digest")
    out.append("")
    for c in checks:
        out.append("[[check]]")
        for k in PLAN_KEYS:
            if k not in c:
                continue
            out.append(f"{k} = {_toml_val(c[k])}")
        if c.get("bench"):
            out.append('bench_expected = ""')
        out += ['actual = ""', 'result = "OPEN"', 'note = ""', ""]
    out += ["# [[extra]]", '# id = "X-01"', "# phase = 5", '# item = "load switch output node to GND"',
            '# expected = "> 1 kΩ"', "# limit = { min_ohms = 1000 }", '# actual = ""', '# result = "OPEN"', "",
            "# [[rework]]", '# what = "cleared bridge on U2 pins 4-5 (was 0.2 Ω on 5A-02)"', "# after_phase = 5",
            '# rechecked_ids = ["5A-01", "5A-02", "5B-01", "5C-01", "5C-02", "5D-01"]',
            '# rechecked_readings = { "5A-01" = "0.01 V", "5A-02" = "2.4 kΩ", "5B-01" = "2.4 kΩ", "5C-01" = "17.1 kΩ", "5C-02" = "18.1 kΩ", "5D-01" = "0.15 Ω" }',
            "# rechecked = true", ""]
    return "\n".join(out)


def plan_fingerprint(checks: list[dict]) -> str:
    """SHA-256 over every plan field of every check, in order. It catches a check that was added, removed,
    re-ordered, re-phased, demoted, or whose expected value or limit was edited. It is not a signature."""
    rows = [json.dumps({k: c.get(k) for k in PLAN_KEYS}, sort_keys=True, ensure_ascii=False, default=str) for c in checks]
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()


def _canonical_netlist_digest(raw) -> str:
    """Canonical SHA-256 over electrical netlist structure (components, values, footprints, libs, fields/MPN, DNP, nets, pins).
    Immune to harmless KiCad header timestamps and CRLF/LF line endings while catching real schematic/BOM edits."""
    comps = [
        [ref, c.value, c.footprint, c.lib, bool(c.dnp), sorted((str(k), str(v)) for k, v in (getattr(c, "fields", None) or {}).items())]
        for ref, c in sorted(raw.components.items())
    ]
    nets = [
        [net, sorted([n.ref, n.pin, n.pinfunction, n.pintype] for n in nodes)]
        for net, nodes in sorted(raw.nets.items())
    ]
    payload = json.dumps({"components": comps, "nets": nets}, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _build_plan(path: str) -> tuple[Analysis, list[dict], str, list[str]]:
    raw = load(path)
    src_hash = _canonical_netlist_digest(raw)
    dnp_refs = sorted(ref for ref, comp in raw.components.items() if comp.dnp)
    raw_rails = list(dict.fromkeys(raw.power_nets()))
    nl = raw.fitted()                   # DNP parts are not on the board
    a = analyze(nl)
    bare_only = [r for r in raw_rails if r not in a.rails]
    return a, plan(a, dnp_refs=dnp_refs, bare_only_rails=bare_only), src_hash, bare_only


def _archive_path(d: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    cand = d / f"bringup-log.{stamp}.toml"
    n = 1
    while cand.exists():
        cand = d / f"bringup-log.{stamp}-{n}.toml"
        n += 1
    return cand


def _log_has_unresolved_issues(data) -> bool:
    if not isinstance(data, dict):
        return False
    checks = data.get("check", [])
    extras = data.get("extra", [])
    reworks = data.get("rework", [])
    rows = (checks if isinstance(checks, list) else []) + (extras if isinstance(extras, list) else [])
    if any(isinstance(x, dict) and str(x.get("result", "")).strip().upper() == "FAIL" for x in rows):
        return True
    if isinstance(reworks, list) and any(isinstance(w, dict) and w.get("rechecked") is not True for w in reworks):
        return True
    return False


def run(path: str, out_dir: str | None = None, title: str | None = None, force: bool = False) -> Report:
    a, checks, src_hash, bare_only = _build_plan(path)
    title = title or Path(path).stem
    r = Report("bringup")
    pt = power_tree(a.nl)
    usable = _usable_rails(a, pt)
    graph = _join_graph(a.nl, set(usable))
    allowed_join = _passive_filter_nodes(a.nl, set(usable))
    rec_sources = _find_sources(a, pt, usable, graph, allowed_join)
    r.summary = {"source": path, "checks": len(checks),
                 "critical": sum(1 for c in checks if c.get("critical")),
                 "rails": ", ".join(usable) or "-", "sources": ", ".join(rec_sources) or "-",
                 "isolated_nodes": ", ".join(a.intermediate) or "-"}
    r.sections["checks"] = checks
    scope_bad = _scope_violations(a, extra_nets=bare_only)
    if scope_bad:
        r.add("BU006", "error", f"{'; '.join(scope_bad)}: this bring-up standard does not cover them",
              hint="High-voltage and mains boards need a qualified person and a different procedure. No plan was written.")
        r.sections["checks"] = []
        r.summary["checks"] = 0
        r.summary["critical"] = 0
        return r
    if not usable:
        r.add("BU001", "error", "no usable power rails recognised: this plan has no rail checks and must not be used",
              hint="Name rails like +3V3, +5V, VBUS, VBAT, or use power symbols so pins carry power types. "
                   "No plan was written.")
    circuit_gnds = [g for g in a.grounds if not is_chassis(g)]
    if not circuit_gnds:
        msg_gnd = ("no circuit ground net recognised (only chassis/earth/shield found): no rail check has a circuit return"
                   if a.grounds else
                   "no ground net recognised (expected GND, AGND, PGND, VSS ...): no rail check has a reference")
        r.add("BU002", "error", msg_gnd,
              hint="Name the circuit return GND (or AGND, PGND ...); chassis/earth/shield alone is not a circuit return. No plan was written.")
    md_warnings: list[str] = []
    if len(a.grounds) > 1 and circuit_gnds:
        def_gnd = circuit_gnds[0]
        msg = (f"several return nets ({', '.join(a.grounds)}); inferred local returns where clear, otherwise {def_gnd}. "
               "Measure any isolated domain against its own return and never bond domains with an earth-referenced scope.")
        r.add("BU004", "warning", f"several return nets ({', '.join(a.grounds)}); default reference is {def_gnd}",
              hint="If any return is isolated (chassis, earth, a second converter side), measure its rails against "
                   "their own return and never bond domains with a grounded scope.")
        md_warnings.append(msg)
    if r.count("error"):
        r.sections["checks"] = []
        r.summary["checks"] = 0
        r.summary["critical"] = 0
        return r                        # BU001/BU002: an unusable plan must not reach the bench or stdout
    if out_dir:
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        log = d / "bringup-log.toml"
        fp = plan_fingerprint(checks)
        md_text = render_markdown(checks, title, warnings=md_warnings)
        toml_text = render_toml(checks, title, netlist_sha256=src_hash)
        if log.exists() and not force:
            try:
                old_data = tomllib.loads(log.read_text(encoding="utf-8"))
                old_board = old_data.get("board", {}) if isinstance(old_data, dict) else {}
                old_checks = old_data.get("check", []) if isinstance(old_data, dict) else []
                old_plan = old_board.get("plan") if isinstance(old_board, dict) else None
                old_src = old_board.get("netlist_sha256") if isinstance(old_board, dict) else None
                old_name = old_board.get("name") if isinstance(old_board, dict) else None
                old_actual_fp = plan_fingerprint(old_checks) if isinstance(old_checks, list) and all(isinstance(x, dict) for x in old_checks) else None
            except (tomllib.TOMLDecodeError, UnicodeDecodeError, AttributeError, TypeError):
                old_plan = old_src = old_name = old_actual_fp = None
            same_plan = (old_plan == fp and old_actual_fp == fp and old_src == src_hash and old_name == title)
            if not same_plan:
                r.add("BU003", "error", f"{log} belongs to a different plan, netlist, or board title (or was edited); "
                      "nothing was written", hint="Use a separate folder per physical board, or pass --force to archive it "
                      "as bringup-log.<time>.toml and start a fresh log, then re-run every gate.")
                return r
            (d / "bringup-plan.md").write_text(md_text, encoding="utf-8")
            r.add("BU003", "info", f"kept the existing {log}: same plan, it may hold bench readings")
            r.summary["written"] = f"{d / 'bringup-plan.md'}"
            return r
        had_fail = False
        if log.exists():
            try:
                old_data = tomllib.loads(log.read_text(encoding="utf-8"))
                had_fail = _log_has_unresolved_issues(old_data)
            except (tomllib.TOMLDecodeError, UnicodeDecodeError, AttributeError, TypeError):
                pass
        tmp_log = d / ".bringup-log.toml.tmp"
        tmp_md = d / ".bringup-plan.md.tmp"
        try:
            tmp_log.write_text(toml_text, encoding="utf-8")
            tmp_md.write_text(md_text, encoding="utf-8")
            if log.exists():
                arch = _archive_path(d)
                log.rename(arch)
                if had_fail:
                    r.add("BU005", "warning", f"archived {arch.name} which contained FAIL check(s) or un-rechecked rework",
                          hint="Never use --force to discard failed bench history; carry every defect and rework forward.")
                else:
                    r.add("BU005", "info", f"archived the old log as {arch.name}")
            tmp_log.replace(log)
            tmp_md.replace(d / "bringup-plan.md")
        except Exception:
            for p_tmp in (tmp_log, tmp_md):
                if p_tmp.exists():
                    p_tmp.unlink(missing_ok=True)
            raise
        r.summary["written"] = f"{d / 'bringup-plan.md'}, {log}"
    return r


def _schema(data) -> tuple[dict, list[dict], list[dict], list[dict]]:
    if not isinstance(data, dict):
        raise ValueError("log root is not a table")
    bad_top = sorted(set(data) - _TOP_KEYS)
    if bad_top:
        raise ValueError(f"unknown top-level key(s) in log: {', '.join(bad_top)}")
    board = data.get("board", {})
    if not isinstance(board, dict):
        raise ValueError("[board] must be a table")
    bad_bk = sorted(set(board) - _BOARD_KEYS)
    if bad_bk:
        raise ValueError(f"[board]: unknown key(s) {', '.join(bad_bk)}")
    for k, v in board.items():
        if not isinstance(v, str):
            raise ValueError(f"[board].{k} must be a string (quote it), got {v!r}")
    out = []
    for key in ("check", "extra", "rework"):
        rows = data.get(key, [])
        if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
            raise ValueError(f"[[{key}]] must be an array of tables")
        out.append(rows)
    seen_ids: set[str] = set()
    extra_set = {id(x) for x in out[1]}
    for c in out[0] + out[1]:
        cid = c.get("id")
        ph = c.get("phase")
        if not isinstance(cid, str) or not cid.strip() or not isinstance(ph, int) or isinstance(ph, bool):
            raise ValueError(f"check {cid!r}: id must be a non-empty string and phase an integer")
        is_extra = id(c) in extra_set
        bad_rk = sorted(set(c) - _ROW_KEYS)
        if bad_rk:
            raise ValueError(f"check {cid}: unknown key(s) {', '.join(bad_rk)}")
        if is_extra and ph not in PHASES:
            raise ValueError(f"extra check {cid}: phase must be 0 to {max(PHASES)}, got {ph}")
        if cid in seen_ids:
            raise ValueError(f"duplicate check id {cid!r}")
        seen_ids.add(cid)
        if not isinstance(c.get("result", "OPEN"), str) or str(c.get("result", "OPEN")).strip().upper() not in RESULTS:
            raise ValueError(f"check {cid}: result must be one of {', '.join(RESULTS)}, got {c.get('result')!r}")
        for k in _STR_KEYS:
            if k in c and not isinstance(c[k], str):
                raise ValueError(f"check {cid}: {k} must be a string (quote it), got {c[k]!r}")
        if "bench_mode" in c and c["bench_mode"] not in _BENCH_MODES:
            raise ValueError(f"check {cid}: unknown bench_mode {c['bench_mode']!r}")
        for k in _BOOL_KEYS:
            if k in c and not isinstance(c[k], bool):
                raise ValueError(f"check {cid}: {k} must be a boolean, got {c[k]!r}")
        if "limit" in c:
            lim = c["limit"]
            if not isinstance(lim, dict):
                raise ValueError(f"check {cid}: limit must be a table of numbers")
            bad_lk = sorted(set(lim) - LIMIT_KEYS)
            if bad_lk:
                raise ValueError(f"check {cid}: unknown limit key(s) {', '.join(bad_lk)}")
            for lk, lv in lim.items():
                if not isinstance(lv, (int, float)) or isinstance(lv, bool) or not math.isfinite(lv):
                    raise ValueError(f"check {cid}: limit.{lk} must be a finite number, got {lv!r}")
            lim_units = {_LIMIT_UNIT[lk] for lk in lim}
            if len(lim_units) > 1:
                raise ValueError(f"check {cid}: limit mixes physical dimensions ({', '.join(sorted(lim_units))})")
            if c.get("unit") and lim_units and c["unit"] != next(iter(lim_units)):
                raise ValueError(f"check {cid}: unit {c['unit']!r} conflicts with limit unit {next(iter(lim_units))!r}")
            for lo_k, hi_k in (("min_ohms", "max_ohms"), ("v_min", "v_max"), ("i_min", "i_max"), ("t_min", "t_max")):
                if lo_k in lim and hi_k in lim and lim[lo_k] > lim[hi_k]:
                    raise ValueError(f"check {cid}: limit.{lo_k} ({lim[lo_k]}) exceeds limit.{hi_k} ({lim[hi_k]})")
            if "v_abs_max" in lim:
                if lim["v_abs_max"] < 0:
                    raise ValueError(f"check {cid}: limit.v_abs_max ({lim['v_abs_max']}) must be non-negative")
                if "v_min" in lim and lim["v_min"] > lim["v_abs_max"]:
                    raise ValueError(f"check {cid}: limit.v_min ({lim['v_min']}) exceeds limit.v_abs_max ({lim['v_abs_max']})")
                if "v_max" in lim and lim["v_max"] < -lim["v_abs_max"]:
                    raise ValueError(f"check {cid}: limit.v_max ({lim['v_max']}) is below -limit.v_abs_max ({-lim['v_abs_max']})")
            if is_extra and c.get("open_ok") is True and any(k in lim for k in ("max_ohms", "v_max", "v_abs_max", "i_max", "t_max")):
                raise ValueError(f"extra check {cid}: open_ok = true cannot override a finite upper limit")
        if "cross" in c:
            if c.get("measure") is False:
                raise ValueError(f"check {cid}: cross cannot be combined with measure = false")
            cr = c["cross"]
            if not isinstance(cr, dict):
                raise ValueError(f"check {cid}: cross must be a table")
            bad_ck = sorted(set(cr) - _CROSS_KEYS)
            if bad_ck:
                raise ValueError(f"check {cid}: unknown cross key(s) {', '.join(bad_ck)}")
            if not isinstance(cr.get("rail_id"), str) or not cr["rail_id"].strip():
                raise ValueError(f"check {cid}: cross.rail_id must be a non-empty string")
            for rk in ("rt", "rb"):
                rv = cr.get(rk)
                if not isinstance(rv, (int, float)) or isinstance(rv, bool) or not math.isfinite(rv) or rv < 1e-3:
                    raise ValueError(f"check {cid}: cross.{rk} must be a finite number >= 1e-3 Ω, got {rv!r}")
            if cr.get("leg") not in ("gnd", "out"):
                raise ValueError(f"check {cid}: cross.leg must be 'gnd' or 'out', got {cr.get('leg')!r}")
            if "floating" in cr and not isinstance(cr["floating"], bool):
                raise ValueError(f"check {cid}: cross.floating must be a boolean")
    for idx_w, w in enumerate(out[2]):
        bad_wk = sorted(set(w) - _REWORK_KEYS)
        if bad_wk:
            raise ValueError(f"rework #{idx_w + 1}: unknown key(s) {', '.join(bad_wk)}")
    return board, out[0], out[1], out[2]


def _canon_person(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


def _second_person_ok(who: str, op: str) -> bool:
    return (not _is_trivial_text(op) and not _is_trivial_text(who)
            and len(_canon_person(who)) >= 2 and _canon_person(who) != _canon_person(op))


def _check_reading_against_limits(c: dict, actual: str, note: str, ids: dict[str, dict] | None = None,
                                  board: dict | None = None) -> tuple[list[str], str | None]:
    """Validate a measured reading against unit, open_ok, limit, bench_expected, and cross rules.
    Returns (list_of_failures, gate09_msg_or_None)."""
    lim = c.get("limit") or {}
    parsed = parse_reading(actual)
    if parsed is None:
        return [f"not a single reading with unit ({actual or 'empty'})"], None
    val, unit = parsed
    # Infer expected physical unit from c['unit'] or limit keys
    lim_units = {_LIMIT_UNIT[k] for k in lim if k in _LIMIT_UNIT}
    expected_unit = c.get("unit") or (next(iter(lim_units)) if len(lim_units) == 1 else None)
    if "open_ok" in c:
        open_ok = bool(c["open_ok"])
    elif "max_ohms" in lim:
        open_ok = False
    elif expected_unit == "ohm" and ("min_ohms" in lim or "explain_below" in lim):
        open_ok = True
    elif expected_unit in ("V", "A", "°C"):
        open_ok = False
    else:
        open_ok = True
    strict = bool(c.get("strict"))

    bad: list[str] = []
    if math.isinf(val):
        if not open_ok:
            bad.append("OL is not valid for this check")
        elif lim.get("min_ohms", 0) >= 1e5 and (_is_trivial_text(note) or _has_negative_pass(note)):
            bad.append("OL on high-resistance check requires meter range (e.g. '>= 2 MΩ auto-range' or megohmmeter) in note without defect language")
        elif "max_ohms" in lim and (_is_trivial_text(note) or _has_negative_pass(note)):
            bad.append("OL on bounded check requires meter range and spec/megohmmeter verification in note without defect language")
        if unit and expected_unit and unit != expected_unit:
            bad.append(f"unit {unit} does not match expected {expected_unit}")
    else:
        if expected_unit and unit != expected_unit:
            bad.append(f"unit {unit} does not match expected {expected_unit}")
        if (expected_unit == "ohm" or unit == "ohm") and val < 0:
            bad.append("negative resistance (board may still be live or charged)")
        if "min_ohms" in lim and (val <= lim["min_ohms"] if strict else val < lim["min_ohms"]):
            # Gates 5A and 5B allow a schematic-verified low-Z load >= 0.5 Ω ONLY with a technical note AND second-person approval.
            low_z_ok = False
            if c.get("gate") in ("5A", "5B") and val >= 0.5 and board is not None:
                approver = str(c.get("low_z_approved_by", "")).strip()
                op = str(board.get("operator", "")).strip()
                if (not _is_trivial_text(note) and not _has_negative_pass(note) and _second_person_ok(approver, op)):
                    low_z_ok = True
            if not low_z_ok:
                bad.append(f"at or below {_fmt_ohms(lim['min_ohms'])}" if strict else f"below {_fmt_ohms(lim['min_ohms'])}")
        if "max_ohms" in lim and (val >= lim["max_ohms"] if strict else val > lim["max_ohms"]):
            bad.append(f"at or above {_fmt_ohms(lim['max_ohms'])}" if strict else f"above {_fmt_ohms(lim['max_ohms'])}")
        if "v_min" in lim and (val <= lim["v_min"] if strict else val < lim["v_min"]):
            bad.append(f"at or below {lim['v_min']:.3g} V" if strict else f"below {lim['v_min']:.3g} V")
        if "v_max" in lim and (val >= lim["v_max"] if strict else val > lim["v_max"]):
            bad.append(f"at or above {lim['v_max']:.3g} V" if strict else f"above {lim['v_max']:.3g} V")
        if "v_abs_max" in lim and (abs(val) >= lim["v_abs_max"] if strict else abs(val) > lim["v_abs_max"]):
            bad.append(f"magnitude at or above {lim['v_abs_max']:.3g} V" if strict else f"magnitude above {lim['v_abs_max']:.3g} V")
        if "i_min" in lim and (val <= lim["i_min"] if strict else val < lim["i_min"]):
            bad.append(f"at or below {lim['i_min']:.3g} A" if strict else f"below {lim['i_min']:.3g} A")
        if "i_max" in lim and (val >= lim["i_max"] if strict else val > lim["i_max"]):
            bad.append(f"at or above {lim['i_max']:.3g} A" if strict else f"above {lim['i_max']:.3g} A")
        if "t_min" in lim and (val <= lim["t_min"] if strict else val < lim["t_min"]):
            bad.append(f"at or below {lim['t_min']:.3g} °C" if strict else f"below {lim['t_min']:.3g} °C")
        if "t_max" in lim and (val >= lim["t_max"] if strict else val > lim["t_max"]):
            bad.append(f"at or above {lim['t_max']:.3g} °C" if strict else f"above {lim['t_max']:.3g} °C")
        if "explain_below" in lim and val < lim["explain_below"] and (_is_trivial_text(note) or _has_negative_pass(note)):
            bad.append(f"below {_fmt_ohms(lim['explain_below'])} with no clean technical explanation in note")
        if "v_explain_below" in lim and abs(val) < lim["v_explain_below"] and (_is_trivial_text(note) or _has_negative_pass(note)):
            bad.append(f"magnitude below {lim['v_explain_below']:.3g} V with no clean technical explanation in note")

    exp_parsed = None
    b_raw = str(c.get("bench_expected", "")).strip()
    bmode = c.get("bench_mode") or ("cross_exact" if c.get("cross") else "exact_or_range")
    if c.get("bench") or b_raw:
        exp_parsed = parse_expected(b_raw)
        if exp_parsed is None:
            if c.get("bench"):
                return bad, "bench_expected is empty or unparseable"
            bad.append(f"optional bench_expected ({b_raw}) is unparseable")
        elif exp_parsed[0] == "range":
            _, lo, hi, eunit = exp_parsed
            if bmode in ("exact_2pct", "exact_10pct", "cross_exact"):
                bad.append(f"bench_expected must be a single scalar value, not a range ({b_raw})")
            elif eunit and unit and unit != eunit:
                bad.append(f"unit {unit} does not match bench_expected unit {eunit}")
            elif expected_unit and eunit and eunit != expected_unit:
                bad.append(f"bench_expected unit {eunit} does not match expected {expected_unit}")
            elif bmode == "ocv_window" and (lo <= 0 or hi > 2.0 * lo):
                bad.append(f"bench_expected OCV range ({b_raw}) must have a positive lower bound and narrow chemistry window (hi <= 2*lo)")
            elif bmode == "exact_5pct" and not (
                (lo > 0 and hi <= 1.25 * lo)
                or (hi < 0 and lo >= 1.25 * hi)
                or (abs(lo) <= 0.25 and abs(hi) <= 0.25)
            ):
                bad.append(f"bench_expected range ({b_raw}) is too wide for a live-rail/pin check (use a scalar target or narrow window)")
            elif math.isinf(val) or not (lo <= val <= hi):
                bad.append(f"outside bench_expected range {b_raw}")
        else:
            _, be, eunit = exp_parsed
            if bmode == "ocv_window":
                bad.append(f"bench_expected for cell OCV must be a low-to-high range (e.g. '3.0 to 4.20 V'), not a scalar ({b_raw})")
            elif eunit and unit and unit != eunit:
                bad.append(f"unit {unit} does not match bench_expected unit {eunit}")
            elif expected_unit and eunit and eunit != expected_unit:
                bad.append(f"bench_expected unit {eunit} does not match expected {expected_unit}")
            elif math.isinf(be):
                if not math.isinf(val):
                    bad.append(f"expected OL ({b_raw})")
            elif bmode == "max_bound":
                # Scalar ceiling: NEVER allow +10% above a rated charge voltage, abs-max peak, ripple or current budget,
                # and treat a 0 ceiling strictly (no approximate-zero leak).
                if math.isinf(val):
                    bad.append(f"OL exceeds bench_expected ceiling {b_raw}")
                elif be == 0:
                    if abs(val) > 1e-12:
                        bad.append(f"exceeds zero bench_expected ceiling {b_raw}")
                elif be > 0 and (val < 0 or val > be):
                    bad.append(f"outside 0 to {b_raw} ceiling")
                elif be < 0 and (val > 0 or val < be):
                    bad.append(f"outside {b_raw} to 0 ceiling")
            elif be == 0:
                ztol = {"ohm": 1.0, "A": 0.005}.get(eunit or expected_unit or "", 0.1)
                if math.isinf(val) or abs(val) > ztol or ((eunit or expected_unit) == "ohm" and val < 0):
                    bad.append(f"not ≈ 0 ({b_raw})")
            else:
                if bmode == "exact_2pct" or (c.get("gate") == "6" and str(c.get("item", "")).startswith("PSU voltage")):
                    tol = 0.02
                elif bmode == "exact_5pct":
                    tol = 0.05
                else:
                    tol = 0.1
                if math.isinf(val) or abs(val - be) > tol * abs(be):
                    bad.append(f"more than {int(tol * 100)}% from bench_expected {b_raw}")

    if c.get("cross") and ids is not None:
        cr = c["cross"]
        rail_row = ids.get(cr.get("rail_id", ""))
        r_out_p = parse_reading(rail_row.get("actual", "")) if rail_row else None
        rt, rb = float(cr["rt"]), float(cr["rb"])
        high_z = max(rt, rb) >= 5e5
        rail_res = str(rail_row.get("result", "")).strip().upper() if rail_row else ""
        if not rail_row or rail_res != "PASS" or r_out_p is None or r_out_p[1] not in ("ohm", None):
            bad.append(f"Gate 5A {cr['rail_id']} reading is missing, not PASS, or unparseable for Gate 5C cross-check")
        else:
            r_out = r_out_p[0]
            ol_ok_hz = (rt + rb) > 2e6 and not _is_trivial_text(note) and not _has_negative_pass(note)
            if math.isinf(r_out) and not ol_ok_hz:
                bad.append(f"Gate 5A {cr['rail_id']} reading (OL) exceeds 1.1*(Rt+Rb) "
                           f"({_fmt_ohms(1.1 * (rt + rb))}): open divider resistor")
            elif not math.isinf(r_out) and r_out > 1.1 * (rt + rb):
                bad.append(f"Gate 5A {cr['rail_id']} reading ({rail_row.get('actual')}) exceeds 1.1*(Rt+Rb) "
                           f"({_fmt_ohms(1.1 * (rt + rb))}): open divider resistor")
            else:
                if r_out <= 0:
                    r_l = 0.0
                elif math.isinf(r_out) or r_out >= 0.98 * (rt + rb):
                    r_l = float("inf")
                else:
                    r_l = 1.0 / (1.0 / r_out - 1.0 / (rt + rb))
                if cr.get("leg") == "gnd":
                    healthy = rb if math.isinf(r_l) else (rb * (rt + r_l)) / (rb + rt + r_l)
                    # If the bottom leg is actually open, the divider contributed zero conductance to Gate 5A R_out,
                    # so true external load is R_out itself and FB->GND reads Rt + R_out.
                    open_fault = float("inf") if math.isinf(r_out) else rt + r_out
                    fault_name = "open bottom (ADJ-to-GND)" if cr.get("floating") else "open bottom"
                else:
                    healthy = rt if math.isinf(r_l) else (rt * (rb + r_l)) / (rt + rb + r_l)
                    # If the top leg is actually open, FB->OUT reads Rb + R_out.
                    open_fault = float("inf") if math.isinf(r_out) else rb + r_out
                    fault_name = "open top"
                # High-Z IC leakage or nonlinear Gate-5A/5C load can ONLY pull readings LOWER than healthy, never higher
                # (a higher reading indicates an open/wrong divider resistor and is NEVER excused by notes).
                hz_low_ok = high_z and not _is_trivial_text(note) and not _has_negative_pass(note)
                nl_low_ok = False
                if not hz_low_ok and board is not None:
                    approver = str(c.get("low_z_approved_by", "")).strip()
                    op = str(board.get("operator", "")).strip()
                    if not _is_trivial_text(note) and not _has_negative_pass(note) and _second_person_ok(approver, op):
                        nl_low_ok = True
                if exp_parsed and exp_parsed[0] == "exact" and not math.isinf(exp_parsed[1]):
                    # Cap both bench_expected and actual directly against healthy at 10% (zero tolerance stacking).
                    be_hi_bad = exp_parsed[1] > 1.10 * healthy
                    be_lo_bad = exp_parsed[1] < 0.90 * healthy and not (hz_low_ok or nl_low_ok)
                    if be_hi_bad or be_lo_bad:
                        bad.append(f"bench_expected ({b_raw}) disagrees with Gate 5A-derived "
                                   f"healthy value ({_fmt_ohms(healthy)})")
                if not math.isinf(val):
                    val_hi_bad = val > 1.10 * healthy
                    val_lo_bad = val < 0.90 * healthy and not (hz_low_ok or nl_low_ok)
                    if val_hi_bad or val_lo_bad:
                        bad.append(f"more than 10% from Gate 5A-derived healthy value ({_fmt_ohms(healthy)})")
                if not math.isinf(open_fault) and abs(open_fault - healthy) <= 0.20 * healthy and (_is_trivial_text(note) or _has_negative_pass(note)):
                    bad.append(f"{fault_name} ({_fmt_ohms(open_fault)}) is within 20% of healthy ({_fmt_ohms(healthy)}): "
                               "inspect both joints under magnification and record it in note")

    return bad, None


def _check_row(r: Report, c: dict, board: dict, extra: bool = False, ids: dict[str, dict] | None = None) -> None:
    res = str(c.get("result", "OPEN")).strip().upper()
    cid = c["id"] + (" (extra)" if extra else "")
    actual = str(c.get("actual", "")).strip()
    note = str(c.get("note", "")).strip()
    if res == "FAIL":
        r.add("GATE01", "error", f"{cid} FAILED: {c.get('item')} (actual {actual or '?'}, expected {c.get('expected')})",
              hint="Hard stop. Fix, add a [[rework]] entry, re-run the affected gates, then mark PASS.")
        return
    if res not in ("PASS", "NA"):
        r.add("GATE02", "error", f"{cid} not done: {c.get('item')}")
        return
    if res == "NA":
        if c.get("no_waive") or c.get("unresolved"):
            r.add("GATE03", "error", f"{cid} is a non-waivable safety check and cannot be marked NA: {c.get('item')}",
                  hint="Scope, shorts, polarity, feedback dividers, PSU pre-power setup, VBUS direction and cell safety checks cannot be waived. Measure or fix.")
            return
        if _is_trivial_text(note):
            r.add("GATE03", "error", f"{cid} marked NA without a real technical note: {c.get('item')}")
        elif "risk_accepted" in c and _is_trivial_text(c["risk_accepted"]):
            r.add("GATE03", "error", f"{cid} marked NA with an empty or placeholder risk_accepted: {c.get('item')}")
        elif c.get("critical"):
            who = str(c.get("na_approved_by", "")).strip()
            op = str(board.get("operator", "")).strip()
            if _is_trivial_text(c.get("risk_accepted", "")):
                r.add("GATE03", "error", f"{cid} is a critical check marked NA without risk_accepted: {c.get('item')}",
                      hint="Record the concrete risk accepted in risk_accepted alongside note and na_approved_by.")
            elif _is_trivial_text(op):
                r.add("GATE03", "error", f"{cid} is a critical check marked NA while [board].operator is empty or a placeholder",
                      hint="Fill [board].operator and set na_approved_by to a second named person.")
            elif not _second_person_ok(who, op):
                r.add("GATE03", "error", f"{cid} is a critical check marked NA without a second person's approval",
                      hint="Set na_approved_by to a named person (not the operator and not a placeholder) who agreed the check does not apply.")
        return
    # PASS
    if c.get("unresolved"):
        r.add("GATE10", "error", f"{cid} is UNRESOLVED in the netlist and cannot pass: {c.get('item')}",
              hint="Fix the missing/floating feedback or CC fault in the schematic/BOM and regenerate the plan.")
        return
    if extra and c.get("measure") is False and not c.get("limit") and not c.get("bench"):
        measured = False
    else:
        measured = bool(c.get("measure") or c.get("limit") or c.get("bench") or extra)
    if measured:
        if parse_reading(actual) is None:
            r.add("GATE04", "error", f"{cid} marked PASS without a valid reading: {c.get('item')} (actual {actual or 'empty'})",
                  hint="Write one number with its unit (e.g. '4.7 kΩ', '3.31 V', '12 mA'), or OL where allowed. Put prose/conditions in note.")
            return
        if extra and not c.get("limit") and not c.get("unit") and not c.get("bench") and not str(c.get("bench_expected", "")).strip():
            r.add("GATE09", "warning", f"{cid} is a measured [[extra]] with no limit, unit, or bench_expected: {c.get('item')}",
                  hint="Add a limit table or bench_expected so numeric bounds and physical dimension are enforced, or set measure = false for visual extras.")
        bad, g09 = _check_reading_against_limits(c, actual, note, ids=ids, board=board)
        if g09:
            r.add("GATE09", "error", f"{cid} marked PASS but {g09}: {c.get('item')}",
                  hint="Work out the expected reading or range (see expected) and write it with its unit before measuring.")
            return
        if c.get("need_note") and (_is_trivial_text(note) or _has_negative_pass(note)):
            bad.append("requires a technical verification note without defect language")
        if bad:
            r.add("GATE10", "error", f"{cid} marked PASS but the reading {actual} is {'; '.join(bad)}: {c.get('item')}",
                  hint="A reading outside its limit is a FAIL. Mark it FAIL and investigate.")
        return
    if _is_trivial_text(actual):
        r.add("GATE04", "error", f"{cid} marked PASS with no meaningful description of what was seen: {c.get('item')}",
              hint="Write what you saw (for example 'all 12 polarity marks match, photo IMG_0412').")
        return
    if _has_negative_pass(actual):
        r.add("GATE04", "error", f"{cid} marked PASS but actual reports a defect or skipped check ({actual}): {c.get('item')}",
              hint="Mark defects as FAIL, investigate and rework before passing.")
        return
    if c.get("need_note") and (_is_trivial_text(note) or _has_negative_pass(note)):
        r.add("GATE10", "error", f"{cid} marked PASS without required verification note: {c.get('item')}")


def _check_phase7_invariants(r: Report, checks: list[dict]) -> None:
    """Enforce Phase 7 intra-phase safety invariant: VBUS direction must PASS before firmware boot / subsystem tests."""
    p7 = [c for c in checks if c.get("phase") == 7]
    if not p7:
        return
    vbus_rows = [c for c in p7 if str(c.get("item", "")).startswith("VBUS direction")]
    unmet_vbus = [c["id"] for c in vbus_rows if str(c.get("result", "OPEN")).strip().upper() != "PASS"]
    if not unmet_vbus:
        return
    for c in p7:
        item = str(c.get("item", ""))
        res = str(c.get("result", "OPEN")).strip().upper()
        if item.startswith(("Minimal firmware boots", "Subsystems one at a time")) and res == "PASS":
            r.add("GATE02", "error",
                  f"{c['id']} marked PASS before VBUS direction check(s) passed ({', '.join(unmet_vbus)})",
                  hint="Verify VBUS direction (Phase 7 step 1) before plugging in a USB host or booting firmware.")


def _check_phase8_invariants(r: Report, checks: list[dict]) -> None:
    """Enforce Phase 8 intra-phase safety invariants across all cells:
    1) Polarity reading matches logged cell OCV for the same cell tag (within max(0.1 V, 3%)).
    2) Real-cell rows cannot PASS while PSU battery-path simulation or PSU source-isolation rows are not PASS.
    3) First-charge rows cannot PASS while PSU battery-path, PSU isolation, OR real-cell isolation rows are not PASS.
    4) On battery-only boards (no external sources), the real-cell VBAT reading agrees with the cell's logged OCV."""
    p8 = [c for c in checks if c.get("phase") == 8]
    if not p8:
        return

    def _cell_tag(item: str) -> str:
        m_cell = re.search(r"\(([^()]+)\)$", item)
        return m_cell.group(1).split(" -> ")[0].strip() if m_cell else ""

    ocv_by_cell: dict[str, tuple[str, float]] = {}
    psu_unmet: dict[str, list[str]] = {}
    cell_unmet: dict[str, list[str]] = {}
    # Pass 1: collect OCV readings and unmet prerequisite rows per cell tag (order-independent).
    for c in p8:
        item = str(c.get("item", ""))
        res = str(c.get("result", "OPEN")).strip().upper()
        tag = _cell_tag(item)
        if item.startswith("Cell open-circuit voltage") and res == "PASS":
            p_v = parse_reading(c.get("actual", ""))
            if p_v and p_v[1] == "V" and math.isfinite(p_v[0]):
                ocv_by_cell[tag] = (c["id"], p_v[0])
        if item.startswith(("Battery path on bench supply first", "Source isolation from the battery path")):
            if res != "PASS":
                psu_unmet.setdefault(tag, []).append(c["id"])
        if item.startswith("First real cell"):
            if res != "PASS":
                cell_unmet.setdefault(tag, []).append(c["id"])

    # Pass 2: validate polarity vs OCV, real-cell VBAT vs OCV, and intra-phase ordering prerequisites.
    for c in p8:
        item = str(c.get("item", ""))
        res = str(c.get("result", "OPEN")).strip().upper()
        if res != "PASS":
            continue
        tag = _cell_tag(item)
        if item.startswith(("Battery lead polarity", "Cell polarity")) and tag in ocv_by_cell:
            p_v = parse_reading(c.get("actual", ""))
            if p_v and p_v[1] == "V" and math.isfinite(p_v[0]):
                ocv_id, ocv_v = ocv_by_cell[tag]
                if abs(p_v[0] - ocv_v) > max(0.1, 0.03 * abs(ocv_v)):
                    r.add("GATE10", "error", f"{c['id']} polarity reading ({c.get('actual')}) disagrees with logged cell OCV {ocv_id} ({ocv_v:.3g} V)",
                          hint="Re-measure the cell plug polarity and OCV on the same cell before connecting.")
        if item.startswith("First real cell"):
            unmet = psu_unmet.get(tag, [])
            if unmet:
                r.add("GATE02", "error", f"{c['id']} marked PASS before prerequisite PSU battery-path/isolation check(s) passed ({', '.join(unmet)})",
                      hint="Complete and PASS the bench-PSU VBAT simulation and isolation checks before connecting any real cell.")
            # On battery-only boards (no " -> " source suffix), verify measured VBAT matches cell OCV (allowing normal load sag).
            if " -> " not in item and tag in ocv_by_cell:
                p_v = parse_reading(c.get("actual", ""))
                if p_v and p_v[1] == "V" and math.isfinite(p_v[0]):
                    ocv_id, ocv_v = ocv_by_cell[tag]
                    if p_v[0] < 0.80 * ocv_v or p_v[0] > 1.05 * ocv_v + 0.05:
                        r.add("GATE10", "error", f"{c['id']} real-cell VBAT ({c.get('actual')}) disagrees with logged cell OCV {ocv_id} ({ocv_v:.3g} V)",
                              hint="Verify the same cell is connected and check for excessive voltage drop or unexpected charging.")
        if item.startswith("First charge"):
            unmet = psu_unmet.get(tag, []) + cell_unmet.get(tag, [])
            if unmet:
                r.add("GATE02", "error", f"{c['id']} marked PASS before prerequisite battery-path/real-cell check(s) passed ({', '.join(unmet)})",
                      hint="Complete and PASS the bench-PSU simulation, source isolation, and real-cell isolation checks before first charging.")


def gate(log_path: str, phase: int, netlist: str | None = None) -> Report:
    if phase not in PHASES and phase != DONE:
        raise ValueError(f"--phase must be 0 to {DONE} ({DONE} = every phase finished), got {phase}")
    r = Report("gate")
    log_p = Path(log_path)
    board, checks, extras, reworks = _schema(tomllib.loads(log_p.read_text(encoding="utf-8")))
    if not checks:
        r.add("GATE06", "error", "the log has no checks",
              hint="Generate the log with `pcbkit bringup NETLIST --out DIR`; never write one by hand.")
    elif board.get("plan") != plan_fingerprint(checks):
        r.add("GATE07", "error", "the plan was edited since it was generated (a check added, removed, re-ordered, "
              "re-phased, demoted, or its expected value or limit changed)",
              hint="Fill in only actual, result, note, bench_expected, na_approved_by, risk_accepted and low_z_approved_by. "
                   "Put hand-added checks in [[extra]]. Regenerate the plan if the design changed.")
    for c in checks:
        if c["phase"] not in PHASES:
            r.add("GATE07", "error", f"{c['id']}: invalid phase {c['phase']} (must be 0 to {max(PHASES)})",
                  hint="Generated checks must be in phases 0 to 9.")
    if netlist:
        a_nl, fresh_checks, src_hash, bare_only_nl = _build_plan(netlist)
        scope_bad = _scope_violations(a_nl, extra_nets=bare_only_nl)
        circuit_gnds_nl = [g for g in a_nl.grounds if not is_chassis(g)]
        if scope_bad or not _usable_rails(a_nl) or not circuit_gnds_nl:
            why = "; ".join(scope_bad) or "no usable rails or circuit ground net recognised"
            r.add("GATE11", "error", f"{netlist} is out of scope or unusable for bring-up ({why})",
                  hint="High-voltage/mains boards or netlists without rails/circuit ground cannot be gated with this standard.")
        else:
            fresh = plan_fingerprint(fresh_checks)
            old_src = board.get("netlist_sha256", "")
            if board.get("plan") != fresh or not old_src or old_src != src_hash:
                r.add("GATE11", "error", f"the log does not match the plan or source digest for {netlist}",
                      hint="The design, netlist_sha256 or pcbkit changed since this log was made. Generate a new log and re-run every gate.")
    else:
        r.add("GATE11", "warning", "--netlist not given: plan integrity was verified only against the log's own fingerprint",
              hint="Pass --netlist board.net so the gate verifies the log matches the current design.")
    # Warn if sibling archived logs in the same directory contain unresolved FAILs or un-rechecked rework (or are unreadable).
    for arch in sorted(log_p.parent.glob("bringup-log.*.toml")):
        if arch.resolve() == log_p.resolve():
            continue
        try:
            if _log_has_unresolved_issues(tomllib.loads(arch.read_text(encoding="utf-8"))):
                r.add("GATE11", "warning", f"archived log {arch.name} in this folder contains unresolved FAIL or rework entries",
                      hint="Confirm every prior bench failure was investigated and carried forward before authorizing power.")
        except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
            r.add("GATE11", "warning", f"archived log {arch.name} in this folder could not be read or parsed",
                  hint="Inspect the corrupted/unreadable archive to confirm no unresolved bench failures were lost.")

    ids = {c["id"]: c for c in checks + extras}

    batt_only_log = any(
        c.get("phase") == 6 and str(c.get("item", "")).startswith("PSU voltage")
        and "battery-only board" in str(c.get("how", ""))
        for c in checks
    )

    def required(c: dict) -> bool:
        if c["phase"] < phase or (c["phase"] == phase and bool(c.get("pre"))):
            return True
        if batt_only_log and phase == 6 and c["phase"] == 8 and bool(c.get("pre")):
            return True
        return False

    for c in checks:
        res_u = str(c.get("result", "")).strip().upper()
        if required(c) or res_u in ("FAIL", "PASS"):
            _check_row(r, c, board, ids=ids)
    for c in extras:
        res_u = str(c.get("result", "")).strip().upper()
        if required(c) or res_u in ("FAIL", "PASS"):
            _check_row(r, c, board, extra=True, ids=ids)
    _check_phase7_invariants(r, checks)
    _check_phase8_invariants(r, checks)

    need = [c["id"] for c in checks if c.get("gate") in ("5A", "5B", "5C") and c.get("critical")]
    # Track the latest rework index that re-measured each check id so multi-rework histories can retain earlier
    # readings without falsifying logs, while the latest rework for each id must match the current [[check]] actual.
    latest_rw_for_id: dict[str, int] = {}
    for idx_w, w in enumerate(reworks):
        rr_w = w.get("rechecked_readings")
        if isinstance(rr_w, dict):
            for rk in rr_w:
                if isinstance(rk, str):
                    latest_rw_for_id[rk] = idx_w
    for idx_w, w in enumerate(reworks):
        what_raw = w.get("what", "")
        what = str(what_raw) if isinstance(what_raw, str) else repr(what_raw)
        if "after_phase" not in w:
            r.add("GATE05", "error", f"rework {what!r}: missing after_phase",
                  hint="Write after_phase = 5 (0..9) recording the phase during/after which the rework occurred.")
            continue
        after = w["after_phase"]
        if not isinstance(after, int) or isinstance(after, bool) or after not in PHASES:
            r.add("GATE05", "error", f"rework {what!r}: after_phase must be an integer phase 0 to {max(PHASES)}, "
                  f"got {after!r}", hint="Write after_phase = 5 (0..9), not a string or out-of-range value.")
            continue
        if w.get("rechecked") is not True:
            r.add("GATE05", "error", f"rework not re-checked: {what or '?'}",
                  hint="Re-run Gates 5A-5D on the touched circuits, record fresh rechecked_readings, list ids in rechecked_ids, set rechecked = true.")
            continue
        got = w.get("rechecked_ids", [])
        if _is_trivial_text(what_raw):
            r.add("GATE05", "error", "rework entry has empty or placeholder 'what' defect description",
                  hint="Describe the defect and repair in 'what'.")
            continue
        if not isinstance(got, list) or not got:
            r.add("GATE05", "error", f"rework {what!r}: rechecked_ids must be a non-empty list of check id strings",
                  hint='Write rechecked_ids = ["5A-01", "5A-02", ...].')
            continue
        if not all(isinstance(x, str) for x in got):
            r.add("GATE05", "error", f"rework {what!r}: every entry in rechecked_ids must be a check id string",
                  hint='Write rechecked_ids = ["5A-01", "5A-02", ...].')
            continue
        req_ids = need if (phase >= 6 or after >= 6) else []
        unknown = [x for x in got if x not in ids]
        missing = [x for x in req_ids if x not in got]
        notpass = [x for x in got if x in ids and str(ids[x].get("result", "")).strip().upper() != "PASS"]
        bad_rr: list[str] = []
        measured_got = [x for x in got if x in ids and bool(ids[x].get("measure") or ids[x].get("limit") or ids[x].get("bench"))]
        if "rechecked_readings" not in w:
            if measured_got:
                bad_rr.append(f"rechecked_readings required for measured rechecked_ids ({', '.join(measured_got[:6])}{' ...' if len(measured_got) > 6 else ''})")
        else:
            rr = w["rechecked_readings"]
            if not isinstance(rr, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in rr.items()):
                bad_rr.append("rechecked_readings must be a table of id = reading strings")
            else:
                # Build merged row map using fresh post-rework readings so Gate 5C cross-checks use the rework's Gate 5A reading.
                rw_ids = dict(ids)
                for rk, rv in rr.items():
                    if rk in rw_ids:
                        rw_ids[rk] = {**rw_ids[rk], "actual": rv, "result": "PASS"}
                for mid in measured_got:
                    if mid not in rr:
                        bad_rr.append(f"missing fresh reading in rechecked_readings for {mid}")
                for rk, rv in rr.items():
                    if rk not in ids:
                        bad_rr.append(f"rechecked_readings unknown id {rk}")
                    elif rk not in got:
                        bad_rr.append(f"rechecked_readings id {rk} not listed in rechecked_ids")
                    else:
                        errs, g09 = _check_reading_against_limits(ids[rk], rv, str(ids[rk].get("note", "")), ids=rw_ids, board=board)
                        if g09:
                            bad_rr.append(f"{rk} ({rv}): {g09}")
                        if errs:
                            bad_rr.append(f"{rk} ({rv}): {'; '.join(errs)}")
                        if latest_rw_for_id.get(rk) == idx_w and str(ids[rk].get("actual", "")).strip() != rv.strip():
                            bad_rr.append(f"{rk} check row actual ({ids[rk].get('actual')}) was not updated to match latest rechecked_readings ({rv})")
        if unknown or missing or notpass or bad_rr:
            r.add("GATE05", "error", f"rework re-check incomplete for {what}: "
                  + "; ".join(x for x in (f"unknown ids {', '.join(unknown)}" if unknown else "",
                                          f"missing 5A/5B/5C ids {', '.join(missing[:8])}{' ...' if len(missing) > 8 else ''}" if missing else "",
                                          f"not PASS {', '.join(notpass)}" if notpass else "",
                                          "; ".join(bad_rr) if bad_rr else "") if x),
                  hint="Every critical 5A, 5B and 5C check plus the touched 5D checks must have fresh post-rework readings in rechecked_readings, updated in [[check]], and PASS.")
    if phase >= 5:
        missing = [k for k in ("revision", "serial") if _is_placeholder(board.get(k, ""))]
        if _is_trivial_text(board.get("operator", "")):
            missing.append("operator")
        if missing:
            r.add("GATE08", "error", f"[board] {', '.join(missing)} empty or placeholder: the log is not tied to a physical board and a person",
                  hint="Write the revision and serial marked on the board (Phase 0) and who measured. One log per board.")
    if phase >= 6 and _is_trivial_text(board.get("authorized_by", "")):
        r.add("GATE08", "warning", "[board].authorized_by is empty: record the named human who authorized each powered phase",
              hint='Write e.g. authorized_by = "Phase 6: Alex; Phase 8: Alex".')
    done = [c for c in checks + extras if required(c)]
    r.summary = {"log": log_path, "board": f"{board.get('name', '?')} rev {board.get('revision') or '?'} serial {board.get('serial') or '?'}",
                 "requested_phase": f"{phase} ({PHASES.get(phase, 'all phases finished')})",
                 "earlier_checks": len(done),
                 "verdict": "CHECKLIST COMPLETE" if not r.count("error") else "STOP",
                 "meaning": "exit 0 = the checklist is complete and consistent; a named person still authorizes power"}
    return r
