"""Footprint checks.

1. Pin specs (``pinspec.toml``): compare real pads to a land pattern transcribed from the datasheet.
   It names the failure when the pads match the drawing mirrored or rotated. That catches
   footprints drawn from a bottom-view drawing, which pass ERC, DRC and netlist checks.
2. Generic lint (no spec needed): broken flips, missing mask/paste openings, full-paste exposed pads,
   duplicate pad numbers on different nets.

Pin spec format (TOML):

    [[part]]
    name = "OV-7604-C7 32.768 kHz oscillator"
    refs = ["X1"]                     # and/or: footprint = "*OV-7604*" (glob on the footprint name)
    source = "Micro Crystal OV-7604-C7 datasheet v4.5 p.1 TOP VIEW"
    view = "top"                      # how YOU drew the pads: "top", "bottom_flip_x" or "bottom_flip_y"
    tolerance_mm = 0.05               # optional, default 0.05 (libraries round to 0.01 or 0.025)
    pads = [
      { number = "1", x = -1.35, y = 0.60, w = 1.0, h = 0.8, function = "CLKOUT", net = "XTAL32_P" },
      ...
    ]

With both `refs` and `footprint`, a part must satisfy both. A pad's `function` is compared with the board
pad's pinfunction (FP004) when both exist.

Coordinates are millimetres in KiCad's footprint frame (+X right, +Y down), as seen from the view you name.
"""
from __future__ import annotations

import math
import re
import statistics
import tomllib
from pathlib import Path

from ..board import Board, Footprint, Pad, load_board, load_footprint_file
from ..report import Report

class _LibReadError(ValueError):
    """Raised when a --lib .kicad_mod file cannot be read or parsed."""


DEFAULT_TOLERANCE_MM = 0.05
VIEWS = ("top", "bottom", "bottom_flip_x", "bottom_flip_y")

TRANSFORMS = {
    "mirrored left-right (X negated)": lambda x, y: (-x, y),
    "mirrored top-bottom (Y negated)": lambda x, y: (x, -y),
    "rotated 180°": lambda x, y: (-x, -y),
    "rotated 90°": lambda x, y: (y, -x),
    "rotated 270°": lambda x, y: (-y, x),
}


PART_KEYS = {"name", "refs", "footprint", "source", "view", "tolerance_mm", "pads"}
PAD_KEYS = {"number", "x", "y", "w", "h", "function", "net"}


def _num(v) -> bool:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:
        return False


def validate_spec(data: dict) -> list[str]:
    """Schema problems of a parsed pinspec, as readable lines. Empty list = valid."""
    errs: list[str] = []
    parts = data.get("part")
    if not isinstance(parts, list) or not parts:
        other = sorted(k for k in data if k != "part")
        return ["no [[part]] entries" + (f" (found other keys: {', '.join(other)}; is it spelled [[part]]?)" if other else "")]
    # A misspelled second table ([[parts]]) next to a valid [[part]] would silently drop parts from the check.
    for k in sorted(k for k in data if k != "part"):
        errs.append(f"unknown top-level key {k!r} (every part goes in [[part]])")
    for i, p in enumerate(parts, 1):
        w = f"part #{i} ({p.get('name')!r})" if isinstance(p, dict) else f"part #{i}"
        if not isinstance(p, dict):
            errs.append(f"{w} is not a table")
            continue
        for k in sorted(set(p) - PART_KEYS):
            errs.append(f"{w}: unknown key {k!r}")
        if not isinstance(p.get("source"), str) or not p["source"].strip():
            errs.append(f"{w} needs a source (datasheet, revision, page, view)")
        if p.get("view", "top") not in VIEWS:
            errs.append(f"{w}: view must be one of {', '.join(VIEWS)}")
        tol = p.get("tolerance_mm", DEFAULT_TOLERANCE_MM)
        if not _num(tol) or tol <= 0:
            errs.append(f"{w}: tolerance_mm must be a finite positive number")
        refs, glob = p.get("refs"), p.get("footprint")
        if refs is not None and not (isinstance(refs, list) and refs and all(isinstance(r, str) and r.strip() for r in refs)):
            errs.append(f"{w}: refs must be a non-empty list of strings, e.g. refs = [\"U1\"]")
        if glob is not None and not (isinstance(glob, str) and glob.strip()):
            errs.append(f"{w}: footprint must be a non-empty glob string")
        if refs is None and glob is None:
            errs.append(f"{w} needs refs and/or footprint")
        pads = p.get("pads")
        if not isinstance(pads, list) or not pads:
            errs.append(f"{w} has no pads")
            continue
        for j, q in enumerate(pads, 1):
            pw = f"{w} pad #{j}"
            if not isinstance(q, dict):
                errs.append(f"{pw} is not a table")
                continue
            for k in sorted(set(q) - PAD_KEYS):
                errs.append(f"{pw}: unknown key {k!r}")
            n = q.get("number")
            if not ((isinstance(n, str) and n.strip()) or (isinstance(n, int) and not isinstance(n, bool))):
                errs.append(f"{pw}: missing or invalid number")
            for k in ("x", "y"):
                if not _num(q.get(k)):
                    errs.append(f"{pw} ({n}): {k} must be a finite number (not a string)")
            if ("w" in q) != ("h" in q):
                errs.append(f"{pw} ({n}): give both w and h, or neither")
            for k in ("w", "h"):
                if k in q and (not _num(q[k]) or q[k] <= 0):
                    errs.append(f"{pw} ({n}): {k} must be a finite positive number")
            for k in ("function", "net"):
                if k in q and not isinstance(q[k], str):
                    errs.append(f"{pw} ({n}): {k} must be a string")
        # The tolerance must stay below half the closest pad Chebyshev spacing (matching uses per-axis abs <= tol),
        # and capped at 1.0 mm so single-pad or coarse specs cannot silently accept large offsets.
        xy = [(str(q.get("number")), (q["x"], q["y"])) for q in pads
              if isinstance(q, dict) and _num(q.get("x")) and _num(q.get("y"))]
        gaps = [max(abs(a[0] - b[0]), abs(a[1] - b[1])) for i, (na, a) in enumerate(xy)
                for nb, b in xy[i + 1:] if na != nb]
        if _num(tol) and tol > 0:
            if tol > 1.0:
                errs.append(f"{w}: tolerance_mm {tol:g} exceeds 1.0 mm maximum")
            elif gaps and tol >= min(gaps) / 2:
                errs.append(f"{w}: tolerance_mm {tol:g} is not below half the closest pad spacing ({min(gaps):g} mm), "
                            "so a mirrored or rotated land pattern could match")
    return errs


def load_spec(path: str | Path) -> list[dict]:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    errs = validate_spec(data)
    if errs:
        raise ValueError("invalid pin spec: " + "; ".join(errs[:10]) + (" ..." if len(errs) > 10 else ""))
    parts = data["part"]
    for p in parts:
        p.setdefault("view", "top")
    return parts


def _expected(spec: dict, fp: Footprint) -> list[dict]:
    """Spec pads converted to the footprint's stored local frame."""
    pads = []
    for p in spec["pads"]:
        q = dict(p)
        q["number"] = str(q["number"])
        # A bottom-view drawing is the top view mirrored. Datasheets fold it left-right ("bottom_flip_x")
        # or top-bottom ("bottom_flip_y"). Bare "bottom" is ambiguous and keeps its old meaning, flip_x.
        if spec["view"] in ("bottom", "bottom_flip_x"):
            q["x"] = -float(q["x"])
        elif spec["view"] == "bottom_flip_y":
            q["y"] = -float(q["y"])
        if fp.side == "bottom":
            # KiCad stores a flipped footprint's pads in its own frame with Y negated
            # (mirror X, then the 180° that the flip adds to the orientation). Checked against pcbnew 9.
            q["y"] = -float(q["y"])
        pads.append(q)
    return pads


def _close(a: float, b: float, tol: float) -> bool:
    return abs(a - b) <= tol


def _size_ok(pad: Pad, w: float, h: float, tol: float) -> bool:
    # A circular pad is rotationally invariant; non-circular pads turned by a non-right angle fail closed.
    if pad.shape == "circle" and abs(pad.w - pad.h) <= 1e-6:
        return _close(pad.w, w, tol) and _close(pad.h, h, tol)
    if not _ortho(pad):
        return False
    a = pad.angle % 180
    if _close(a, 90, 1):
        pw, ph = pad.h, pad.w
    else:
        pw, ph = pad.w, pad.h
    return _close(pw, w, tol) and _close(ph, h, tol)


def _centroid(points: list[tuple[float, float]]) -> tuple[float, float]:
    return (sum(x for x, _ in points) / len(points), sum(y for _, y in points) / len(points))


def _assign(n_left: int, n_right: int, ok) -> dict[int, int] | None:
    """One-to-one assignment left -> right where ok(l, r); None unless every left item gets its own right item.

    Augmenting paths are searched with an explicit stack, so a large group of interchangeable pads cannot
    exceed Python's recursion limit.
    """
    owner: dict[int, int] = {}
    for start in range(n_left):
        seen: set[int] = set()
        stack = [(start, iter(range(n_right)))]
        path: list[tuple[int, int]] = []     # path[k] = (left of stack[k], right it takes)
        found = False
        while stack and not found:
            l, it = stack[-1]
            for r in it:
                if r in seen or not ok(l, r):
                    continue
                seen.add(r)
                path.append((l, r))
                if r in owner:
                    stack.append((owner[r], iter(range(n_right))))
                else:
                    found = True
                break
            else:
                stack.pop()
                if path:
                    path.pop()
        if not found:
            return None
        for l, r in path:
            owner[r] = l
    return {l: r for r, l in owner.items()}


def _copper(p: Pad) -> bool:
    return any(l.endswith(".Cu") for l in p.layers)


def _surface_copper(p: Pad) -> bool:
    return any(l in ("F.Cu", "B.Cu", "F&B.Cu") for l in p.layers)


def _land(p: Pad) -> bool:
    """A pad of the electrical land pattern: numbered, plated and carrying solderable copper (not paste-only or inner-only SMD)."""
    if not p.number or p.kind == "np_thru_hole":
        return False
    if p.kind == "smd":
        return _surface_copper(p)
    return _copper(p)


def _match_positions(pads: list[Pad], expected: list[dict], tol: float, tf=None, about_centroid=False,
                     same_number=False) -> dict[int, int] | None:
    """One-to-one map expected index -> pad index by position (and number when ``same_number``).

    None unless every expected pad gets its own pad. ``about_centroid`` applies ``tf`` around the centroid of
    the expected pads and puts the result on the centroid of the actual pads. It finds a transform when the
    footprint origin is not at the pad-set centre.
    """
    # Unnumbered, non-plated and copper-less pads are not part of the land pattern, and must not move the centroid.
    if not all(_land(p) for p in pads):
        keep = [i for i, p in enumerate(pads) if _land(p)]
        m = _match_positions([pads[i] for i in keep], expected, tol, tf, about_centroid, same_number)
        return None if m is None else {i: keep[j] for i, j in m.items()}
    if about_centroid:
        if not expected or not pads:
            return None
        ce = _centroid([(float(e["x"]), float(e["y"])) for e in expected])
        ca = _centroid([(p.x, p.y) for p in pads])
    target = []
    for e in expected:
        if about_centroid:
            dx, dy = tf(e["x"] - ce[0], e["y"] - ce[1]) if tf else (e["x"] - ce[0], e["y"] - ce[1])
            target.append((ca[0] + dx, ca[1] + dy))
        else:
            target.append(tf(e["x"], e["y"]) if tf else (e["x"], e["y"]))
    return _assign(len(expected), len(pads), lambda i, j: _close(pads[j].x, target[i][0], tol)
                   and _close(pads[j].y, target[i][1], tol)
                   and (not same_number or pads[j].number == expected[i]["number"]))


GENERIC_FUNCTIONS = {"gpio", "io", "nc", "vdd", "gnd", "vcc", "an", "pwm", "adc", "dac", "vss", "vin", "vout",
                     "dnc", "i/o", "uart", "spi", "i2c", "tx", "rx"}

# Alternatives: "a, b", "a / b", "a/b", and "a//b" (b active low). "I/O" is one generic name, not "I" and "O".
_SPLIT = re.compile(r"\s*,\s*|\s+/\s+|(?<=[^\s/])/(?=\S)")
_IO = re.compile(r"(?i)(?<![^\s/,])I/O(?![^\s/,])")


def _fn_token(t: str) -> tuple[str, bool]:
    """(name, active_low) of one pin-function token. Active-low spellings: /X ~X !X ~{X} {X} X# nX X_N.

    Suffix ``_B`` (e.g. ``EN_B``, ``OUT_B``) is preserved as a channel/variant name rather than treated as active-low,
    so active-high channel-B pins never falsely match active-low ``/EN`` or ``~{OUT}``.
    """
    t = t.strip()
    low = False
    m = re.fullmatch(r"~?\{(.+)\}", t)
    if m:
        t, low = m.group(1), True
    for pre in ("/", "~", "!"):
        if t.startswith(pre) and len(t) > 1:
            t, low = t[1:], True
    if t.endswith("#") and len(t) > 1:
        t, low = t[:-1], True
    # Check prefix "n" BEFORE "_N" so "nEN_B" becomes ("en_b", True) and "nA" becomes ("a", True) while "NA" stays ("na", False).
    m = re.fullmatch(r"n([A-Z][A-Z0-9_]*)", t)
    if m:
        t, low = m.group(1), True
    m = re.fullmatch(r"(.+?)_[Nn]", t)
    if m:
        t, low = m.group(1), True
    return t.casefold(), low


def _function_ok(spec_fn: str, board_fn: str) -> bool:
    """Names match case-insensitively, or share one of their ',' or '/' separated alternatives.

    Active-low notation is kept: /EN, EN#, nEN, ~EN, EN_N and {EN} (overline) match each other but not EN.
    EN_N and EN_B also match each other's other spellings, but not each other (OUT_N is a differential
    negative, OUT_B often a channel B).
    """
    def toks(t: str) -> list[tuple[str, bool, str]]:
        out = []
        for x in _SPLIT.split(_IO.sub("IO", t)):
            if x.strip():
                m = re.search(r"_([NnBb])\}?$", x.strip())
                out.append(_fn_token(x) + (m.group(1).upper() if m else "",))
        return out
    a, b = toks(spec_fn), toks(board_fn)
    specific = lambda ts: any(t[0] not in GENERIC_FUNCTIONS for t in ts)
    for ta in a:
        for tb in b:
            if ta[:2] != tb[:2] or (ta[2] and tb[2] and ta[2] != tb[2]):
                continue
            # A generic token (GPIO, VDD, NC...) alone does not identify a pin: "PA0/GPIO" is not "GPIO/PA1".
            # It counts only when one side names nothing more specific ("VDD" against "PA0/VDD").
            if ta[0] not in GENERIC_FUNCTIONS or not specific(a) or not specific(b):
                return True
    return False


def _holes_invariant(fp: Footprint, tf, tol: float) -> bool:
    """True when the footprint's holes (non-plated, or plated without a number: pegs, mounting holes) map
    one-to-one onto holes of the same kind, shape, rotated extent and slot orientation under ``tf``."""
    holes = [p for p in fp.pads if p.kind == "np_thru_hole" or (p.kind == "thru_hole" and not p.number)]
    if not holes:
        return True
    mapped = [tf(h.x, h.y) for h in holes]
    exts = [_extent(h) for h in holes]

    def ok(i: int, j: int) -> bool:
        hi, hj = holes[i], holes[j]
        if hi.kind != hj.kind or hi.shape != hj.shape:
            return False
        if not (_close(hj.x, mapped[i][0], tol) and _close(hj.y, mapped[i][1], tol)):
            return False
        # Non-circular holes/slots must keep the same dimensions and 180°-compatible orientation angle.
        if hi.shape != "circle" or abs(hi.w - hi.h) > 1e-6:
            da = abs((hj.angle - hi.angle) % 180)
            if min(da, 180 - da) > 1.0:
                return False
            return _close(hj.w, hi.w, tol) and _close(hj.h, hi.h, tol)
        return _close(exts[j][0], exts[i][0], tol) and _close(exts[j][1], exts[i][1], tol)

    return _assign(len(holes), len(holes), ok) is not None


def _net_ok(pad_net: str, want: str, ambiguous: set[str], shared_unconnected: set[str] = frozenset(),
            board_nets: set[str] = frozenset()) -> bool:
    """Spec net ``want`` against the board net. "" means the pad must be unconnected (not shared by another pad).
    A name with a "/" is a full hierarchical path (``/EN`` also matches a bare global ``EN`` when no literal ``/EN``
    net exists on the board, so global nets remain specifiable even when a subsheet ``/power/EN`` also exists).
    A bare name matches an exact bare net or the last segment of a rooted hierarchical subsheet path (``/power/EN``
    for ``EN``), never a single-slash root/active-low net like ``/RESET`` or non-hierarchical ``A/B/EN``,
    and never when two board nets end in that name (then the spec must give the full path)."""
    if want == "":
        return pad_net == "" or (pad_net.startswith("unconnected-") and pad_net not in shared_unconnected)
    if "/" not in want:
        if want in ambiguous:
            return False
        if pad_net == want:
            return True
        return (pad_net.startswith("/") and pad_net.count("/") >= 2 and "//" not in pad_net
                and pad_net.rsplit("/", 1)[-1] == want)
    if pad_net == want:
        return True
    if want.startswith("/"):
        # Allow explicit root "/EN" to target bare global net "EN" when no literal "/EN" exists on the board.
        if want.count("/") == 1 and want not in board_nets and pad_net == want[1:]:
            return True
        return False
    # Slash-containing relative path like "power/EN": match "/power/EN" only if "power/EN" is not itself a board net.
    if want not in board_nets:
        return pad_net == "/" + want.lstrip("/")
    return False


def check_part(fp: Footprint, spec: dict, report: Report, where: str, check_nets: bool,
               ambiguous_nets: set[str] = frozenset(), shared_unconnected: set[str] = frozenset(),
               board_nets: set[str] = frozenset()) -> None:
    """``ambiguous_nets``: bare net names that end more than one hierarchical board net."""
    report.parts_compared = getattr(report, "parts_compared", 0) + 1
    tol = float(spec.get("tolerance_mm", DEFAULT_TOLERANCE_MM))
    expected = _expected(spec, fp)
    pads = [p for p in fp.pads if _land(p)]
    label = f"{spec.get('name', fp.name)} ({spec['source']})"
    problems: list[tuple[str, str]] = []   # (kind, text); kind: number, pos, size, net
    fn_problems = []
    unverified: list[str] = []
    exp_nums = {e["number"] for e in expected}
    act_nums = {p.number for p in pads}
    if exp_nums != act_nums:
        missing, extra = sorted(exp_nums - act_nums), sorted(act_nums - exp_nums)
        problems.append(("number", f"pad numbers differ (missing {missing or '-'}, unexpected {extra or '-'})"))
    for num in sorted(exp_nums & act_nums):
        n_e = sum(1 for e in expected if e["number"] == num)
        n_a = sum(1 for p in pads if p.number == num)
        if n_e != n_a:
            problems.append(("number", f"pad number {num} appears {n_a} time(s) on the board, drawing has {n_e}"))
    size_ok = lambda e, p: "w" not in e or _size_ok(p, float(e["w"]), float(e["h"]), tol)
    net_ok = lambda e, p: not (check_nets and "net" in e) or _net_ok(p.net, e["net"], ambiguous_nets, shared_unconnected, board_nets)
    xy = lambda v: ", ".join(v) if len(v) > 1 else v[0]
    for num in sorted(exp_nums & act_nums):
        es = [e for e in expected if e["number"] == num]
        cs = [p for p in pads if p.number == num]
        if len(es) != len(cs):
            continue  # multiplicity already reported; per-attribute matching would be noise
        pos = lambda i, j: _close(cs[j].x, es[i]["x"], tol) and _close(cs[j].y, es[i]["y"], tol)
        size = lambda i, j: size_ok(es[i], cs[j])
        net = lambda i, j: net_ok(es[i], cs[j])
        fn_compat = lambda i, j: (not es[i].get("function") or not cs[j].pinfunction
                                  or _function_ok(str(es[i]["function"]), cs[j].pinfunction))
        # Each attribute is matched one-to-one on its own (so every problem is named), then all together
        # (so two attributes cannot be satisfied by two different pads that share a number).
        results = {}
        for kind, rel in (("pos", pos), ("size", size), ("net", net)):
            results[kind] = _assign(len(es), len(cs), rel) is not None
        # Split pads: name every board pad and every drawing value, never just the first (which may not carry w/net).
        if not results["pos"]:
            at = [f"({c.x:g}, {c.y:g})" for c in cs]
            want_at = ["({:g}, {:g})".format(e["x"], e["y"]) for e in es]
            problems.append(("pos", f"pad {num} at {xy(at)} should be at {xy(want_at)}"))
        if not results["size"]:
            got = [
                f"{_extent(c)[0]:g} x {_extent(c)[1]:g} mm" if _ortho(c)
                else f"{c.w:g} x {c.h:g} mm at {c.angle:g}°"
                for c in cs
            ]
            want_wh = ["{:g} x {:g} mm".format(e["w"], e["h"]) for e in es if "w" in e]
            problems.append(("size", f"pad {num} is {xy(got)}, drawing says {xy(want_wh)}"))
        if not results["net"]:
            nets = sorted({p.net for p in cs})
            want = sorted({e["net"] for e in es if "net" in e})
            fn = ", ".join(sorted({e["function"] for e in es if e.get("function")}))
            amb = [w for w in want if w in ambiguous_nets]
            problems.append(("net", f"pad {num}{f' ({fn})' if fn else ''} is on net {nets}, expected "
                                    f"{xy(want) if want != [''] else 'no net (unconnected)'}"
                                    + (f" (several board nets end in {amb}: give the full hierarchical name)" if amb else "")))
        full_map = _assign(len(es), len(cs), lambda i, j: pos(i, j) and size(i, j) and net(i, j) and fn_compat(i, j))
        if full_map is None:
            full_map = _assign(len(es), len(cs), lambda i, j: pos(i, j) and size(i, j) and net(i, j))
        if all(results.values()) and full_map is None:
            problems.append(("pos", f"pad {num}: position, size and net are each met, but by different pads "
                                    f"(split pads must match one-to-one)"))
        pos_map = full_map if full_map is not None else (_assign(len(es), len(cs), lambda i, j: pos(i, j) and fn_compat(i, j))
                                                         or _assign(len(es), len(cs), pos))
        if pos_map is not None:
            for i, j in pos_map.items():
                if es[i].get("function"):
                    if not cs[j].pinfunction:
                        unverified.append(num)
                    elif not _function_ok(str(es[i]["function"]), cs[j].pinfunction):
                        fn_problems.append(
                            f"pad {num} at ({cs[j].x:g}, {cs[j].y:g}) has pin function {cs[j].pinfunction!r}, "
                            f"drawing says {es[i]['function']!r}")
        else:
            req = [e for e in es if e.get("function")]
            if req:
                have = [p for p in cs if p.pinfunction]
                if len(have) < len(req):
                    unverified.append(num)
                    if have and _assign(len(have), len(req),
                                        lambda a, b: _function_ok(str(req[b]["function"]), have[a].pinfunction)) is None:
                        fn_problems.append(
                            f"pad {num} has pin functions {sorted(p.pinfunction for p in have)}, "
                            f"drawing says {[e['function'] for e in req]}")
                elif _assign(len(req), len(have),
                             lambda a, b: _function_ok(str(req[a]["function"]), have[b].pinfunction)) is None:
                    fn_problems.append(
                        f"pad {num} has pin functions {sorted(p.pinfunction for p in have)}, "
                        f"drawing says {[e['function'] for e in req]}")
    texts = [t for _, t in problems]
    if fn_problems:
        report.add("FP004", "error", f"pin function differs from {label}: " + "; ".join(fn_problems[:6])
                   + (" ..." if len(fn_problems) > 6 else ""), ref=where,
                   hint="The schematic symbol pin names and the datasheet disagree on which pin is which. "
                        "Compare the symbol with the datasheet pinout.",
                   data={"problems": fn_problems})
    unverified = sorted(set(unverified))
    if unverified:
        # Always reported (even alongside FP004 or FP002), so unverified pins are never silently hidden.
        report.add("FP006", "warning" if check_nets else "info",
                   f"{'geometry matches' if not problems else 'geometry does not match'} {label}, and pin function "
                   f"was not verified: board pads {unverified[:8]} have no pinfunction", ref=where,
                   hint="Libraries and schematics before KiCad 7 carry no pin names, so the spec's function "
                        "column could not be compared. Check the symbol pin names against the datasheet by hand.")
    if not problems:
        if not unverified and not fn_problems:
            report.add("FP001", "info", f"matches {label}", ref=where)
        return
    # Diagnose: same geometry, wrong orientation or numbering? Only run when pad positions actually failed.
    diagnosis = ""
    severity = "error"
    rot_offset_deg: int | None = None
    kinds = {k for k, _ in problems}
    if "pos" in kinds:
        for centroid in (False, True):
            for name, tf in TRANSFORMS.items():
                m = _match_positions(pads, expected, tol, tf, centroid, same_number=True)
                if m is not None:
                    where_tf = " (around the pad centroid: the footprint origin is not at the pad-set centre)" if centroid else ""
                    if "mirrored" in name:
                        also_180 = _match_positions(pads, expected, tol, TRANSFORMS["rotated 180°"], centroid, same_number=True) is not None
                        diagnosis = (f"the pads match the drawing {name}{where_tf}. "
                                     + ("Because the pads lie on an axis of symmetry, this also matches a 180° rotation; "
                                        "verify polarity/pin 1 against the datasheet TOP view."
                                        if also_180 else
                                        "This is the classic bottom-view transcription error: redraw from the TOP "
                                        "(component-side) view, or check whether the datasheet's bottom view folds "
                                        "left-right or top-bottom."))
                    elif name == "rotated 180°":
                        pairs_ok = all(
                            size_ok(expected[i], pads[j])
                            and net_ok(expected[i], pads[j])
                            and (not expected[i].get("function") or not pads[j].pinfunction
                                 or _function_ok(str(expected[i]["function"]), pads[j].pinfunction))
                            for i, j in m.items()
                        )
                        all_smd = all(p.kind == "smd" for p in pads)
                        cx, cy = _centroid([(p.x, p.y) for p in pads])
                        ce = _centroid([(float(e["x"]), float(e["y"])) for e in expected])
                        if centroid:
                            about = lambda x, y, tf=tf: tuple(c + d for c, d in zip((cx, cy), tf(x - cx, y - cy)))
                        else:
                            about = tf
                        # A 180° CPL rotation rotates about the footprint origin (0, 0). Only allow the warning
                        # downgrade when the match holds in the origin frame (centroid=False) AND both actual and
                        # expected pad centroids (and their combined offset) lie within tol of (0, 0).
                        origin_centered = (
                            (not centroid)
                            and abs(cx) <= tol and abs(cy) <= tol
                            and abs(ce[0]) <= tol and abs(ce[1]) <= tol
                            and abs(cx + ce[0]) <= tol and abs(cy + ce[1]) <= tol
                        )
                        holes_ok = _holes_invariant(fp, about, tol)
                        can_warn = kinds == {"pos"} and not fn_problems and pairs_ok and holes_ok and origin_centered and all_smd
                        diagnosis = (f"the pads match the drawing {name}{where_tf}. This is a rotation, not a mirror. "
                                     "Pad coordinates are footprint-local, so the board placement rotation does not "
                                     "explain it: the footprint itself is drawn rotated against the datasheet.")
                        if can_warn:
                            diagnosis += (" Verify pin 1 on the part and fix the footprint, or document the 180° CPL "
                                          "rotation offset in the release sheet.")
                            severity = "warning"
                            rot_offset_deg = 180
                        else:
                            if not origin_centered:
                                diagnosis += (" The pad centroid is offset from the footprint origin (0, 0), so rotating "
                                              "180° in the CPL would shift the pins off the lands: fix the footprint.")
                            if not all_smd:
                                diagnosis += (" Through-hole parts are oriented by silkscreen/body rather than CPL "
                                              "rotation: fix the footprint.")
                            if not holes_ok:
                                diagnosis += (" The footprint's unnumbered or non-plated holes (locating pegs, mounting "
                                              "holes) are not symmetric under this rotation, so the part may not fit "
                                              "rotated: check the pegs against the datasheet.")
                            if origin_centered and all_smd and holes_ok:
                                diagnosis += " Fix the footprint (other pad invariants failed)."
                    else:
                        diagnosis = (f"the pads match the drawing {name}{where_tf}. "
                                     "Check the pin-1 corner against the datasheet.")
                    break
            if diagnosis:
                break
    if not diagnosis and "pos" in kinds:
        direct = _match_positions(pads, expected, tol)
        if direct is not None and any(expected[i]["number"] != pads[j].number for i, j in direct.items()):
            diagnosis = ("the pad positions match the drawing but the NUMBERS are permuted: "
                         + ", ".join(f"drawing pin {expected[i]['number']} sits where pad {pads[j].number} is"
                                     for i, j in direct.items() if expected[i]["number"] != pads[j].number))
    if not diagnosis:
        # Looser test: does the pin ORDER (which quadrant each numbered pad sits in) match a transform?
        # Never a warning: a quadrant match says nothing about offsets or sizes.
        def sign(v):
            return 0 if abs(v) < 1e-6 else (1 if v > 0 else -1)
        actual = {p.number: (sign(p.x), sign(p.y)) for p in pads}
        direct_order = all(actual.get(e["number"]) == (sign(e["x"]), sign(e["y"])) for e in expected)
        if not direct_order:
            for name, tf in TRANSFORMS.items():
                if all(actual.get(e["number"]) == tuple(map(sign, tf(e["x"], e["y"]))) for e in expected):
                    diagnosis = (f"the pin order matches the drawing {name} (pad sizes/offsets differ too). "
                                 + ("Typical of a land pattern transcribed from the bottom view: "
                                    "redraw from the TOP (component-side) view." if "mirrored" in name
                                    else "Check the pin-1 corner against the datasheet."))
                    break
    extra_data = {"problems": texts, "diagnosis": diagnosis}
    if rot_offset_deg is not None:
        extra_data["rotation_offset_deg"] = rot_offset_deg
    report.add(
        "FP002", severity,
        f"does not match {label}: " + "; ".join(texts[:6]) + (" ..." if len(texts) > 6 else ""),
        ref=where,
        hint=diagnosis or "Re-derive pin 1 and every pad from the datasheet land pattern and fix the footprint.",
        data=extra_data,
    )


def _spec_applies(fp: Footprint, spec: dict) -> bool:
    """`refs` and `footprint` both given: the footprint must satisfy both."""
    refs, glob = spec.get("refs"), spec.get("footprint")
    if not refs and not glob:
        return False
    return (not refs or fp.ref in refs) and (not glob or fp.matches(glob))


def check_specs(spec_path: str | Path, board: Board | None = None, libs: list[Path] = (), report: Report | None = None) -> Report:
    report = report or Report("footprint")
    parts = load_spec(spec_path)
    ambiguous: set[str] = set()
    shared_unconnected: set[str] = set()
    board_nets: set[str] = set()
    if board is not None:
        board_nets = set(board.nets) | {p.net for f in board.footprints for p in f.pads if p.net}
        tail_counts: dict[str, int] = {}
        for n in board_nets:
            t = n.rsplit("/", 1)[-1]
            tail_counts[t] = tail_counts.get(t, 0) + 1
        ambiguous = {t for t, cnt in tail_counts.items() if cnt > 1}
        net_counts: dict[str, int] = {}
        for f in board.footprints:
            for p in f.pads:
                if p.net and p.net.startswith("unconnected-"):
                    net_counts[p.net] = net_counts.get(p.net, 0) + 1
        shared_unconnected = {n for n, cnt in net_counts.items() if cnt > 1}
    compared_refs: set[str] = set()
    lib_matched_paths: set[Path] = set()
    # A spec entry that compares nothing is an error, not a warning: the part it names was never checked.
    # Board and library matches are counted apart, so a library hit cannot stand in for a missing board part.
    for spec in parts:
        found = lib_found = False
        if spec["view"] == "bottom":
            report.add("FP005", "error",
                       f"pin spec {spec.get('name')!r} uses view = \"bottom\", which does not say how the drawing is folded",
                       hint='Pick "bottom_flip_x" (mirrored left-right) or "bottom_flip_y" (mirrored top-bottom). '
                            'Plain "bottom" fails closed as an error (compared provisionally as bottom_flip_x).')
        refs = spec.get("refs") or []
        glob = spec.get("footprint")
        if board is not None:
            for fp in board.footprints:
                if _spec_applies(fp, spec):
                    found = True
                    compared_refs.add(fp.ref)
                    check_part(fp, spec, report, f"{fp.ref} ({fp.name})", check_nets=True,
                               ambiguous_nets=ambiguous, shared_unconnected=shared_unconnected,
                               board_nets=board_nets)
            by_ref = board.by_ref()
            for r in refs:
                if r not in by_ref:
                    report.add("FP003", "error", f"pin spec {spec.get('name')!r}: ref {r} is not on the board, "
                               "so it was not checked", ref=r, hint="Check the ref in the pin spec.")
                elif glob and not by_ref[r].matches(glob):
                    report.add("FP003", "error",
                               f"pin spec {spec.get('name')!r}: ref {r} uses footprint {by_ref[r].name!r}, "
                               f"which does not match {glob!r}, so it was not checked", ref=r,
                               hint="Check refs and the footprint glob in the pin spec. Both must match; a "
                                    "different footprint on this ref may itself be the fault.")
        for lib in libs:
            lib_p = Path(lib)
            try:
                mods = sorted(lib_p.rglob("*.kicad_mod")) if lib_p.is_dir() else [lib_p]
            except OSError as e:
                raise _LibReadError(f"cannot read library path {lib}: {e}") from e
            for mod in mods:
                try:
                    fp = load_footprint_file(mod)
                except (OSError, ValueError) as e:
                    raise _LibReadError(f"cannot read library footprint {mod}: {e}") from e
                if glob and fp.matches(glob):
                    lib_found = True
                    lib_matched_paths.add(lib_p)
                    check_part(fp, spec, report, f"library {mod.name}", check_nets=False)
        if board is not None and not found and not refs:
            report.add("FP003", "error", f"pin spec {spec.get('name')!r} matched no footprint on the board"
                       + (" (only library footprints)" if lib_found else ""),
                       hint="Check the footprint glob in the pin spec.")
        elif board is None and not lib_found:
            report.add("FP003", "error", f"pin spec {spec.get('name')!r} matched no library footprint",
                       hint="Check the footprint glob in the pin spec (refs are not used without --pcb).")
    for lib in libs:
        lib_p = Path(lib)
        if lib_p not in lib_matched_paths:
            report.add("FP003", "error", f"supplied library {lib_p} matched no footprint in the pin spec",
                       hint="Check the library path and add footprint = \"...\" globs in the pin spec to compare library files.")
    report.compared_refs = compared_refs
    return report


def _is_mech(p: Pad) -> bool:
    return p.kind in ("np_thru_hole",) or p.number in ("", "MP", "SH", "SHIELD") or p.number.upper().startswith("MP")


def _has(layers: list[str], layer: str) -> bool:
    """True if ``layers`` has ``layer`` or its wildcard form (``*.Mask`` for ``F.Mask``)."""
    return layer in layers or "*." + layer.split(".", 1)[1] in layers


def _extent(p: Pad) -> tuple[float, float]:
    return (p.h, p.w) if abs(p.angle % 180 - 90) <= 1 else (p.w, p.h)


def _ortho(p: Pad) -> bool:
    return min(p.angle % 90, 90 - p.angle % 90) <= 1


def _paste_rect(p: Pad, board: Board | None) -> tuple[float, float, float, float]:
    """Paste aperture rectangle (x0, y0, x1, y1) of a pad. KiCad applies the ratio per edge (1 + 2 * ratio).

    Pad setting, else footprint setting (already inherited by the pad), else the board setup default.
    """
    w, h = _extent(p)
    r = p.paste_ratio if p.paste_ratio is not None else (board.paste_ratio if board and board.paste_ratio is not None else 0.0)
    m = p.paste_margin if p.paste_margin is not None else (board.paste_margin if board and board.paste_margin is not None else 0.0)
    pw, ph = max(0.0, w * (1 + 2 * r) + 2 * m), max(0.0, h * (1 + 2 * r) + 2 * m)
    return (p.x - pw / 2, p.y - ph / 2, p.x + pw / 2, p.y + ph / 2)


def _union_area(rects: list[tuple[float, float, float, float]]) -> float:
    """Exact area of a union of axis-aligned rectangles (coordinate compression)."""
    xs = sorted({x for r in rects for x in (r[0], r[2])})
    ys = sorted({y for r in rects for y in (r[1], r[3])})
    total = 0.0
    for x0, x1 in zip(xs, xs[1:]):
        for y0, y1 in zip(ys, ys[1:]):
            if any(r[0] <= x0 and x1 <= r[2] and r[1] <= y0 and y1 <= r[3] for r in rects):
                total += (x1 - x0) * (y1 - y0)
    return total


def _clip(r, c):
    x0, y0, x1, y1 = max(r[0], c[0]), max(r[1], c[1]), min(r[2], c[2]), min(r[3], c[3])
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def _overlaps(a, b) -> bool:
    return _clip(a, b) is not None


def _area(r) -> float:
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _paste_bbox(p: Pad, board: Board | None) -> tuple[float, float, float, float]:
    """Conservative axis-aligned bounding box of a pad's paste opening, accounting for arbitrary pad rotation."""
    r = _paste_rect(p, board)
    if _ortho(p):
        return r
    pw, ph = r[2] - r[0], r[3] - r[1]
    rad = math.radians(p.angle)
    bw = abs(pw * math.cos(rad)) + abs(ph * math.sin(rad))
    bh = abs(pw * math.sin(rad)) + abs(ph * math.cos(rad))
    return (p.x - bw / 2, p.y - bh / 2, p.x + bw / 2, p.y + bh / 2)


def _pad_bbox(p: Pad) -> tuple[float, float, float, float]:
    """Axis-aligned bounding box of a pad's copper geometry, accounting for arbitrary rotation."""
    if _ortho(p):
        w, h = _extent(p)
        return (p.x - w / 2, p.y - h / 2, p.x + w / 2, p.y + h / 2)
    rad = math.radians(p.angle)
    bw = abs(p.w * math.cos(rad)) + abs(p.h * math.sin(rad))
    bh = abs(p.w * math.sin(rad)) + abs(p.h * math.cos(rad))
    return (p.x - bw / 2, p.y - bh / 2, p.x + bw / 2, p.y + bh / 2)


def _aperture_hits_pad(p: Pad, ap: Pad, board: Board | None) -> bool:
    """True when paste aperture ``ap`` actually overlaps pad ``p`` (exact for circular apertures against orthogonal pads)."""
    pr = _pad_bbox(p)
    ab = _paste_bbox(ap, board)
    if not _overlaps(pr, ab):
        return False
    if ap.shape == "circle" and _ortho(p):
        ar = _paste_rect(ap, board)
        rad = min(ar[2] - ar[0], ar[3] - ar[1]) / 2.0
        dx = max(pr[0] - ap.x, 0.0, ap.x - pr[2])
        dy = max(pr[1] - ap.y, 0.0, ap.y - pr[3])
        return dx * dx + dy * dy < rad * rad - 1e-12
    return True


def _paste_coverage(ep: Pad, apertures: list[Pad], board: Board | None, paste: str) -> tuple[float | None, str]:
    """(coverage percent of the exposed pad, "") or (None, why it cannot be verified).

    Rectangles and roundrects are clipped to the exposed pad and unioned, so overlapping apertures count once.
    Circles and ovals count their own area (a circle is pi r^2) when they sit fully inside the exposed pad and
    overlap no other aperture. Unrecognized shapes (trapezoid, chamfered_rect, custom) or rotated shapes return
    unverified. Zero paste on any exposed pad shape reports 0%.
    """
    pasted = ([ep] if _has(ep.layers, paste) else []) + apertures
    if not pasted:
        return 0.0, ""
    if ep.shape not in ("rect", "roundrect") or not _ortho(ep):
        return None, f"exposed pad {ep.number or 'unnumbered'} is a {ep.shape if ep.shape not in ('rect', 'roundrect') else 'rotated'} pad"
    ew, eh = _extent(ep)
    er = (ep.x - ew / 2, ep.y - eh / 2, ep.x + ew / 2, ep.y + eh / 2)
    rects, rounds = [], []
    unverified_reason = ""
    for p in pasted:
        if p.shape not in ("rect", "roundrect", "circle", "oval") or not _ortho(p):
            unverified_reason = unverified_reason or f"an aperture is a {p.shape if p.shape not in ('rect', 'roundrect', 'circle', 'oval') else 'rotated'} shape"
            continue
        r = _paste_rect(p, board)
        if p.shape in ("circle", "oval"):
            if r[2] - r[0] <= 0 or r[3] - r[1] <= 0:
                continue
            c = _clip(r, er)
            if c is None:
                continue
            if c != (r[0], r[1], r[2], r[3]):
                unverified_reason = unverified_reason or "a round aperture crosses the exposed pad edge"
                continue
            bw, bh = r[2] - r[0], r[3] - r[1]
            area = math.pi * bw * bh / 4   # ellipse; a circle is pi r^2
            if p.shape == "oval" and abs(bw - bh) > 1e-6:
                d = min(bw, bh)
                area = bw * bh - (4 - math.pi) * (d / 2) ** 2
            rounds.append((r, area))
        elif p.shape == "roundrect" and p.roundrect_rratio is not None and p.roundrect_rratio > 0:
            c = _clip(r, er)
            if c is None:
                continue
            if c == (r[0], r[1], r[2], r[3]):
                bw, bh = r[2] - r[0], r[3] - r[1]
                rr = max(0.0, min(0.5, p.roundrect_rratio))
                rad = rr * min(bw, bh)
                area = bw * bh - (4 - math.pi) * rad * rad
                rounds.append((r, area))
            else:
                rects.append(c)
        else:
            c = _clip(r, er)
            if c:
                rects.append(c)
    if rects and _union_area(rects) >= ew * eh - 1e-9:
        return 100.0, ""   # rectangles already cover the whole pad; an extra aperture on top changes nothing
    if unverified_reason:
        return None, unverified_reason
    for i, (r, _) in enumerate(rounds):
        if any(_overlaps(r, o) for o in rects) or any(_overlaps(r, o[0]) for o in rounds[i + 1:]):
            return None, "a round aperture overlaps another aperture"
    area = _union_area(rects) + sum(a for _, a in rounds)
    return 100 * area / (ew * eh), ""


def lint_board(board: Board, report: Report | None = None) -> Report:
    report = report or Report("footprint")
    for ref, n in sorted(board.duplicate_refs().items()):
        report.add("FP007", "error", f"reference {ref} is used by {n} footprints", ref=ref,
                   hint="Duplicate designators make every ref-based check, BOM and CPL ambiguous. Re-annotate the board.")
    for fp in board.footprints:
        if not fp.ref or fp.ref.startswith("#") or "board_only" in fp.attrs:
            continue
        where = f"{fp.ref} ({fp.name})"
        front = fp.side == "top"
        cu, mask, paste = ("F.Cu", "F.Mask", "F.Paste") if front else ("B.Cu", "B.Mask", "B.Paste")
        wrong = ("B." if front else "F.")
        smd = [p for p in fp.pads if p.kind == "smd"]
        # Broken flip: SMD pads with opposite-side Cu/Mask/Paste, wildcard *.Cu, or inner-only copper.
        bad_side = [p.number or "unnumbered" for p in smd if any(
            (l.startswith(wrong) and l.endswith(("Cu", "Mask", "Paste"))) or l == "*.Cu"
            for l in p.layers
        ) or (any(l.startswith("In") and l.endswith(".Cu") for l in p.layers) and not _surface_copper(p))]
        if bad_side:
            report.add("FP010", "error", f"footprint on {fp.layer} has SMD pads on the other side's, inner-only, or wildcard layers: {bad_side[:8]}",
                       ref=where, hint="Flip the footprint with KiCad (F key) instead of editing layers; SMD pads must use own-side surface layers.")
        no_cu_smd = [p.number for p in smd if p.number and (_has(p.layers, mask) or _has(p.layers, paste)) and not _has(p.layers, cu)]
        if no_cu_smd:
            report.add("FP010", "warning", f"numbered SMD pads have mask/paste but no {cu} copper layer: {no_cu_smd[:8]}",
                       ref=where, hint=f"Restore {cu} on these pads or remove the stray numbered pad.")
        no_mask_smd = [p.number or "unnumbered" for p in smd
                       if _has(p.layers, cu) and not _has(p.layers, mask)
                       and (p.number or not p.number.upper().startswith(("MP", "SH")))]
        no_mask_tht = [p.number or "unnumbered" for p in fp.pads
                       if p.kind == "thru_hole" and _copper(p) and not _has(p.layers, "F.Mask") and not _has(p.layers, "B.Mask")]
        no_mask = no_mask_smd + no_mask_tht
        if no_mask:
            report.add("FP011", "warning", f"pads without a solder-mask opening: {no_mask[:8]}", ref=where,
                       hint="Pads without a mask opening get covered by solder mask and cannot be soldered.")
        # Separate paste-only apertures with positive opening area; check overlap per pad (both custom and window-paned pads).
        paste_only_aps = [
            ap for ap in fp.pads
            if _has(ap.layers, paste) and not _copper(ap) and (ap.shape == "custom" or _area(_paste_rect(ap, board)) > 0)
        ]
        paste_pads = [p for p in smd if _has(p.layers, cu) and p.number]

        def _covered_by_aperture(p: Pad) -> bool:
            return any(_aperture_hits_pad(p, ap, board) for ap in paste_only_aps)

        # A paste layer whose margin or ratio shrinks the opening to nothing is no paste (unless separate apertures cover it).
        collapsed = [p.number for p in paste_pads if _has(p.layers, paste) and p.shape != "custom"
                     and _area(_paste_rect(p, board)) <= 0 and not _covered_by_aperture(p)]

        no_paste = [p.number for p in paste_pads if not _has(p.layers, paste) and not _covered_by_aperture(p)]
        if collapsed and fp.in_pos:
            report.add("FP012", "warning", f"paste margin or ratio shrinks the paste opening of pads {collapsed[:8]} "
                       "to nothing", ref=where,
                       hint="Check pad, footprint and board paste settings (solder_paste_margin, _ratio).")
        if no_paste and fp.in_pos:
            testpoint = fp.name.lower().startswith(("testpoint", "tp_", "fiducial")) or fp.ref.startswith(("TP", "FID"))
            if len(no_paste) == len(paste_pads) and testpoint:
                pass  # a test point / fiducial has no paste by design
            elif len(no_paste) == len(paste_pads):
                report.add("FP012", "warning", f"no SMD pad has a paste layer: {no_paste[:8]}", ref=where,
                           hint="Fine for a test-point or hand-soldered part. Otherwise the stencil has no apertures "
                                "and nothing will be soldered.")
            else:
                report.add("FP012", "warning", f"SMD pads without paste: {no_paste[:8]} (confirm if intentional, e.g. test pads)",
                           ref=where, hint="Confirm these pads are intentionally unpasted, or enable the paste layer / add stencil apertures.")
        # Duplicate pad numbers on different nets.
        for num, pads in fp.pads_by_number().items():
            nets = {p.net for p in pads if p.net}
            if num and len(nets) > 1:
                report.add("FP013", "error", f"pad number {num} appears on different nets {sorted(nets)}", ref=where)
            elif num and nets and any(_copper(p) and not p.net for p in pads):
                report.add("FP013", "warning", f"pad number {num} is on net {sorted(nets)[0]} but a same-number copper "
                           "pad has no net", ref=where,
                           hint="Update the PCB from the schematic; a split pad left without a net is not connected.")
        # Exposed pad paste coverage: too much floats the part, none leaves the thermal/ground joint unmade.
        elec = [p for p in smd if not _is_mech(p) and _has(p.layers, cu)]
        cu_non_mech = [p for p in smd if _has(p.layers, cu) and not p.number.upper().startswith(("MP", "SH"))]
        if len(cu_non_mech) >= 3 and elec:  # includes 2-lead + 1 unnumbered thermal pad packages
            med = statistics.median(p.area for p in elec)
            big = [p for p in cu_non_mech if p.area >= 6 * med and p.area > 1.0]
            for ep in big:
                # Paste apertures over this exposed pad (centre may be outside), judged by the paste opening
                # after margin and ratio (including rotated bounding boxes), with or without copper (multi-tile pads).
                er = _pad_bbox(ep)
                apertures = [p for p in fp.pads if p is not ep and _has(p.layers, paste)
                             and (p.shape == "custom" or _area(_paste_rect(p, board)) > 0)
                             and _overlaps(_paste_bbox(p, board), er)]
                pct, why = _paste_coverage(ep, apertures, board, paste)
                ep_label = ep.number or "unnumbered"
                if pct is None:
                    report.add("FP014", "warning", f"exposed pad {ep_label}: paste coverage not verified ({why})",
                               ref=where, hint="Check the paste coverage (typical target 50-65%; warning thresholds <20% or >80%) in the fab preview.")
                elif pct < 20:
                    report.add("FP014", "warning",
                               f"exposed pad {ep_label} ({ep.w:g} x {ep.h:g} mm) gets ~{pct:.0f}% paste",
                               ref=where, hint="An exposed pad is often the part's ground and heat path. Add paste "
                                               "(typical target 50-65%; warning below 20%) unless the datasheet says to leave it unsoldered.",
                               data={"coverage_pct": round(pct)})
                elif pct > 80:
                    report.add("FP014", "warning",
                               f"exposed pad {ep_label} ({ep.w:g} x {ep.h:g} mm) gets ~{pct:.0f}% paste",
                               ref=where, hint="Aim for 50-65% coverage (warning above 80%; use window-pane apertures or a negative paste "
                                               "ratio) so the part does not float and voids can escape.",
                               data={"coverage_pct": round(pct)})
    return report


_SPEC_COVERAGE_PREFIX = {
    "U", "IC", "Q", "D", "DZ", "ZD", "LED", "J", "P", "CN", "X", "Y", "BT", "K", "M", "MK", "TVS", "ESD",
    "CP", "RN", "RP", "RA", "T", "TR", "SW", "PS", "MOD", "BZ", "LS", "SPK", "REG", "RV",
}


def run(board_path: str | None, spec: str | None, libs: list[str], stencil_mm: float = 0.12) -> Report:
    """``stencil_mm`` is the stencil foil thickness the paste area-ratio rule (FP015) assumes."""
    report = Report("footprint")

    def fail(msg: str, hint: str = "") -> Report:
        report.could_not_run = True
        report.add("FP000", "error", msg, hint=hint)
        return report

    if libs and not spec:
        return fail("--lib needs --spec: libraries are compared with a pin spec, so nothing was checked",
                    "Add --spec pinspec.toml (templates/pinspec.toml).")
    if not board_path and not spec:
        return fail("nothing to check: give --pcb and/or --spec")
    if spec and not board_path and not libs:
        return fail("a pin spec has nothing to compare with: add --pcb or --lib",
                    "Add --pcb board.kicad_pcb or --lib footprints.pretty.")
    try:
        board = load_board(board_path) if board_path else None
    except (OSError, ValueError) as e:
        return fail(f"cannot read board {board_path}: {e}")
    if stencil_mm is not None and (not _num(stencil_mm) or stencil_mm <= 0):
        return fail(f"invalid --stencil-mm {stencil_mm!r}: must be a positive finite number in mm")
    if board is not None:
        lint_board(board, report)
        from .knowledge import lint_layout      # FP015-FP019: rules from the knowledge base (docs/knowledge.md)
        try:
            lint_layout(board, report, stencil_mm)
        except (OSError, ValueError) as e:
            report.could_not_run = True
            report.add("FP000", "error", f"layout rules FP015-FP019 skipped: cannot read zones and tracks: {e}",
                       hint="Fix the unreadable board geometry so layout checks can run.")
    if spec:
        try:
            check_specs(spec, board, [Path(l) for l in libs], report)
        except _LibReadError as e:
            return fail(str(e), "Fix or remove the unreadable --lib path; no complete comparison ran.")
        except (OSError, ValueError, tomllib.TOMLDecodeError) as e:
            return fail(f"cannot use pin spec {spec}: {e}",
                        "Fix the pin spec (see templates/pinspec.toml); no part was checked.")
        if not getattr(report, "parts_compared", 0):
            return fail(f"pin spec {spec} compared no footprint: nothing matched on the board or in the libraries",
                        "Check refs and footprint globs in the spec; see the FP003 findings.")
    compared = getattr(report, "compared_refs", set())
    unspec = []
    if board is not None:
        for fp in board.footprints:
            if not fp.ref or fp.ref.startswith("#") or fp.dnp or "board_only" in fp.attrs or fp.ref in compared:
                continue
            pref = re.match(r"^[A-Za-z]+", fp.ref)
            if pref and pref.group(0).upper() in _SPEC_COVERAGE_PREFIX:
                unspec.append(fp.ref)
        unspec = sorted(set(unspec))
    report.summary.update({
        "board": board_path or "-",
        "footprints": len(board.footprints) if board else 0,
        "parts_compared": getattr(report, "parts_compared", 0),
        "pin_spec": spec or "- (add one: templates/pinspec.toml)",
        **({"unspec_ic_polarized": ", ".join(unspec[:12]) + (f" (+{len(unspec) - 12} more)" if len(unspec) > 12 else "")} if unspec else {}),
    })
    return report
