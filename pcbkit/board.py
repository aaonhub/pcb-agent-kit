"""Read footprints and pads from KiCad board (.kicad_pcb) and footprint (.kicad_mod) files.

Works on KiCad 6 to 10 files, and on KiCad 5 ``module`` files for the basics.
Pad coordinates are kept in the footprint's local frame (KiCad +Y points down).
"""
from __future__ import annotations

import fnmatch
import math
from dataclasses import dataclass, field
from pathlib import Path

from . import sexp


def _dnp_value(v: str, native: bool) -> bool:
    """netlist.py's DNP rule (imported lazily: netlist imports this module)."""
    from .netlist import _dnp_value as f
    return f(v, native)


def _dnp_from_value_and_props(value: str, props: dict[str, str]) -> bool:
    """Delegate Value and property/field DNP checks to netlist.py so board and netlist agree."""
    from .netlist import fields_say_dnp, value_says_dnp
    if value_says_dnp(value):
        return True
    if any(k.lower() == "dnp" and _dnp_value(v, native=False) for k, v in props.items()):
        return True
    return fields_say_dnp(props)


def _opt_float(val, name: str) -> float | None:
    """Parse an optional numeric S-expression atom and reject non-finite or list values."""
    if val is None:
        return None
    if not isinstance(val, (str, int, float)) or isinstance(val, bool):
        raise ValueError(f"invalid {name}: expected a number, got {type(val).__name__}")
    try:
        f = float(val)
    except (ValueError, OverflowError) as e:
        raise ValueError(f"invalid {name}: {val!r}") from e
    if not math.isfinite(f):
        raise ValueError(f"non-finite {name}: {val!r}")
    return f


def _poly_area(pts: list[tuple[float, float]]) -> float:
    if len(pts) < 3:
        return 0.0
    s = 0.0
    for i, (x0, y0) in enumerate(pts):
        x1, y1 = pts[(i + 1) % len(pts)]
        s += x0 * y1 - x1 * y0
    return abs(s) * 0.5


def _prim_stroke(prim: list) -> float:
    w = sexp.value(prim, "width")
    if w is None:
        st = sexp.child(prim, "stroke")
        w = sexp.value(st, "width") if st else None
    v = _opt_float(w, "primitive width")
    return max(0.0, v) if v is not None else 0.0


def _prim_filled(prim: list) -> bool:
    fill_node = sexp.child(prim, "fill")
    if fill_node is None or len(fill_node) < 2:
        return True
    if isinstance(fill_node[1], str):
        return fill_node[1].strip().lower() not in ("no", "none", "false", "0")
    t = sexp.value(fill_node, "type")
    if isinstance(t, str):
        return t.strip().lower() not in ("no", "none", "false", "0")
    return True


def _arc_geom(start: tuple[float, float], mid: tuple[float, float],
              end: tuple[float, float]) -> tuple[tuple[float, float], float, float, float] | None:
    """Return ((cx, cy), radius, a0, sweep) for a 3-point arc, or None if collinear."""
    x1, y1 = start
    x2, y2 = mid
    x3, y3 = end
    d = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return None
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a1 = math.atan2(y1 - uy, x1 - ux)
    a2 = math.atan2(y2 - uy, x2 - ux)
    a3 = math.atan2(y3 - uy, x3 - ux)
    # Normalize sweep in [0, 2*pi) passing through a2
    s_ccw = (a3 - a1) % (2.0 * math.pi)
    m_ccw = (a2 - a1) % (2.0 * math.pi)
    if m_ccw <= s_ccw + 1e-9:
        return (ux, uy), r, a1, s_ccw
    return (ux, uy), r, a1, s_ccw - 2.0 * math.pi


def _capsule_poly(p0: tuple[float, float], p1: tuple[float, float], r: float, segs: int = 12) -> list[tuple[float, float]]:
    """Approximate a stroked line segment as a closed polygon for union-area integration."""
    x0, y0 = p0
    x1, y1 = p1
    dx, dy = x1 - x0, y1 - y0
    ang = math.atan2(dy, dx)
    pts: list[tuple[float, float]] = []
    for i in range(segs + 1):
        a = ang - math.pi / 2 + math.pi * i / segs
        pts.append((x1 + r * math.cos(a), y1 + r * math.sin(a)))
    for i in range(segs + 1):
        a = ang + math.pi / 2 + math.pi * i / segs
        pts.append((x0 + r * math.cos(a), y0 + r * math.sin(a)))
    return pts


def _primitive_polys(prim: list) -> list[list[tuple[float, float]]]:
    """Convert a KiCad custom-pad primitive into closed filled polygons for union-area computation."""
    if not prim or not isinstance(prim[0], str):
        return []
    kind = prim[0]
    w = _prim_stroke(prim)
    filled = _prim_filled(prim)
    if kind == "gr_poly":
        pts_node = sexp.child(prim, "pts")
        pts = []
        for xy in sexp.children(pts_node, "xy") if pts_node else []:
            fs = sexp.floats(xy)
            if len(fs) >= 2:
                pts.append((fs[0], fs[1]))
        if len(pts) < 3:
            return []
        out = [pts] if filled else []
        if w > 0:
            for i in range(len(pts)):
                out.append(_capsule_poly(pts[i], pts[(i + 1) % len(pts)], w / 2.0, segs=6))
        return out
    if kind == "gr_rect":
        a = sexp.floats(sexp.child(prim, "start"))
        b = sexp.floats(sexp.child(prim, "end"))
        if len(a) < 2 or len(b) < 2:
            return []
        x0, x1 = min(a[0], b[0]), max(a[0], b[0])
        y0, y1 = min(a[1], b[1]), max(a[1], b[1])
        if filled:
            hw = w / 2.0
            return [[(x0 - hw, y0 - hw), (x1 + hw, y0 - hw), (x1 + hw, y1 + hw), (x0 - hw, y1 + hw)]]
        if w <= 0:
            return []
        corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        return [_capsule_poly(corners[i], corners[(i + 1) % 4], w / 2.0, segs=6) for i in range(4)]
    if kind == "gr_circle":
        c = sexp.floats(sexp.child(prim, "center"))
        e = sexp.floats(sexp.child(prim, "end"))
        if len(c) < 2 or len(e) < 2:
            return []
        r = math.hypot(e[0] - c[0], e[1] - c[1])
        if filled:
            ro = r + w / 2.0
            if ro <= 0:
                return []
            return [[(c[0] + ro * math.cos(2 * math.pi * i / 36), c[1] + ro * math.sin(2 * math.pi * i / 36))
                     for i in range(36)]]
        if w <= 0:
            return []
        # Outlined circle approximated as stroked ring segments
        ring = [(c[0] + r * math.cos(2 * math.pi * i / 36), c[1] + r * math.sin(2 * math.pi * i / 36)) for i in range(36)]
        return [_capsule_poly(ring[i], ring[(i + 1) % 36], w / 2.0, segs=4) for i in range(36)]
    if kind == "gr_line":
        a = sexp.floats(sexp.child(prim, "start"))
        b = sexp.floats(sexp.child(prim, "end"))
        if len(a) >= 2 and len(b) >= 2 and w > 0:
            return [_capsule_poly((a[0], a[1]), (b[0], b[1]), w / 2.0)]
        return []
    if kind == "gr_arc":
        a = sexp.floats(sexp.child(prim, "start"))
        m = sexp.floats(sexp.child(prim, "mid"))
        b = sexp.floats(sexp.child(prim, "end"))
        if len(a) >= 2 and len(m) >= 2 and len(b) >= 2 and w > 0:
            g = _arc_geom((a[0], a[1]), (m[0], m[1]), (b[0], b[1]))
            if not g:
                return [_capsule_poly((a[0], a[1]), (b[0], b[1]), w / 2.0)]
            (cx, cy), r, a0, sweep = g
            steps = max(8, int(abs(sweep) / (math.pi / 18)))
            pts = [(cx + r * math.cos(a0 + sweep * i / steps), cy + r * math.sin(a0 + sweep * i / steps))
                   for i in range(steps + 1)]
            return [_capsule_poly(pts[i], pts[i + 1], w / 2.0, segs=4) for i in range(steps)]
        return []
    if kind in ("gr_curve", "gr_bezier"):
        pts_node = sexp.child(prim, "pts")
        pts = []
        for xy in sexp.children(pts_node, "xy") if pts_node else []:
            fs = sexp.floats(xy)
            if len(fs) >= 2:
                pts.append((fs[0], fs[1]))
        if len(pts) == 4 and w > 0:
            (x0, y0), (x1, y1), (x2, y2), (x3, y3) = pts
            steps = 16
            curve = []
            for i in range(steps + 1):
                t = i / steps
                mt = 1.0 - t
                cx = mt**3 * x0 + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x3
                cy = mt**3 * y0 + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y3
                curve.append((cx, cy))
            return [_capsule_poly(curve[i], curve[i + 1], w / 2.0, segs=4) for i in range(steps)]
        return []
    return []


def _union_area(polys: list[list[tuple[float, float]]], steps: int = 200) -> float:
    """Adaptive scanline union area of a set of simple closed polygons (stdlib only).
    Includes every polygon vertex Y-coordinate so thin horizontal features are never skipped."""
    polys = [p for p in polys if len(p) >= 3]
    if not polys:
        return 0.0
    if len(polys) == 1:
        return _poly_area(polys[0])
    ys = sorted({y for p in polys for _, y in p})
    ymin, ymax = ys[0], ys[-1]
    if ymax <= ymin:
        return 0.0
    max_dy = (ymax - ymin) / max(1, steps)
    grid: list[float] = [ys[0]]
    for y_nxt in ys[1:]:
        span = y_nxt - grid[-1]
        if span <= 1e-12:
            continue
        if span > max_dy:
            n_sub = max(1, int(math.ceil(span / max_dy)))
            for k in range(1, n_sub):
                grid.append(grid[-1] + (y_nxt - grid[-1]) / (n_sub - k + 1))
        grid.append(y_nxt)
    total = 0.0
    for idx in range(len(grid) - 1):
        y0_s, y1_s = grid[idx], grid[idx + 1]
        dy = y1_s - y0_s
        if dy <= 0:
            continue
        y = 0.5 * (y0_s + y1_s)
        intervals: list[tuple[float, float]] = []
        for poly in polys:
            xs: list[float] = []
            n = len(poly)
            for i in range(n):
                x0, y0 = poly[i]
                x1, y1 = poly[(i + 1) % n]
                if (y0 <= y < y1) or (y1 <= y < y0):
                    xs.append(x0 + (y - y0) * (x1 - x0) / (y1 - y0))
            xs.sort()
            for i in range(0, len(xs) - 1, 2):
                if xs[i + 1] > xs[i]:
                    intervals.append((xs[i], xs[i + 1]))
        if not intervals:
            continue
        intervals.sort()
        cur_l, cur_r = intervals[0]
        row = 0.0
        for lo, hi in intervals[1:]:
            if lo <= cur_r:
                if hi > cur_r:
                    cur_r = hi
            else:
                row += cur_r - cur_l
                cur_l, cur_r = lo, hi
        row += cur_r - cur_l
        total += row * dy
    return total


def _primitive_area(prim: list) -> float:
    """Copper area of one KiCad custom-pad primitive (gr_poly, gr_rect, gr_circle, gr_line, gr_arc)."""
    if not prim or not isinstance(prim[0], str):
        return 0.0
    kind = prim[0]
    w = _prim_stroke(prim)
    filled = _prim_filled(prim)
    if kind == "gr_poly":
        pts_node = sexp.child(prim, "pts")
        pts = []
        for xy in sexp.children(pts_node, "xy") if pts_node else []:
            fs = sexp.floats(xy)
            if len(fs) >= 2:
                pts.append((fs[0], fs[1]))
        if len(pts) < 3:
            return 0.0
        if filled and w == 0.0:
            return _poly_area(pts)
        return _union_area(_primitive_polys(prim))
    if kind == "gr_rect":
        a = sexp.floats(sexp.child(prim, "start"))
        b = sexp.floats(sexp.child(prim, "end"))
        if len(a) < 2 or len(b) < 2:
            return 0.0
        dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
        if filled:
            return (dx + w) * (dy + w)
        if w <= 0:
            return 0.0
        outer = (dx + w) * (dy + w)
        inner = max(0.0, dx - w) * max(0.0, dy - w)
        return outer - inner
    if kind == "gr_circle":
        c = sexp.floats(sexp.child(prim, "center"))
        e = sexp.floats(sexp.child(prim, "end"))
        if len(c) >= 2 and len(e) >= 2:
            r = math.hypot(e[0] - c[0], e[1] - c[1])
            ro = r + w / 2.0
            if filled:
                return math.pi * ro * ro
            if w <= 0:
                return 0.0
            ri = max(0.0, r - w / 2.0)
            return math.pi * (ro * ro - ri * ri)
        return 0.0
    if kind == "gr_line":
        a = sexp.floats(sexp.child(prim, "start"))
        b = sexp.floats(sexp.child(prim, "end"))
        if len(a) >= 2 and len(b) >= 2 and w > 0:
            return math.hypot(b[0] - a[0], b[1] - a[1]) * w + math.pi * (w / 2.0) ** 2
        return 0.0
    if kind == "gr_arc":
        a = sexp.floats(sexp.child(prim, "start"))
        m = sexp.floats(sexp.child(prim, "mid"))
        b = sexp.floats(sexp.child(prim, "end"))
        if len(a) >= 2 and len(m) >= 2 and len(b) >= 2 and w > 0:
            g = _arc_geom((a[0], a[1]), (m[0], m[1]), (b[0], b[1]))
            length = g[1] * abs(g[3]) if g else math.hypot(b[0] - a[0], b[1] - a[1])
            return length * w + math.pi * (w / 2.0) ** 2
        return 0.0
    return 0.0


@dataclass
class Pad:
    number: str
    kind: str              # smd, thru_hole, np_thru_hole, connect
    shape: str
    x: float               # local frame, mm
    y: float
    angle: float           # pad angle relative to the footprint, degrees
    w: float
    h: float
    layers: list[str]
    net: str = ""
    pinfunction: str = ""
    pintype: str = ""
    paste_margin: float | None = None
    paste_ratio: float | None = None
    roundrect_rratio: float | None = None
    chamfer_ratio: float | None = None
    chamfers: tuple[str, ...] = ()
    rect_delta: tuple[float, float] | None = None
    primitives: list = field(default_factory=list)
    anchor_shape: str = "rect"

    @property
    def area(self) -> float:
        if self.shape == "circle":
            return math.pi * self.w * self.h / 4
        if self.shape == "oval":
            d = min(self.w, self.h)
            return self.w * self.h - (4 - math.pi) * (d / 2) ** 2
        if self.shape == "roundrect":
            rr = 0.25 if self.roundrect_rratio is None else max(0.0, min(0.5, self.roundrect_rratio))
            r = rr * min(self.w, self.h)
            a = self.w * self.h - (4 - math.pi) * r * r
            valid_ch = {c for c in self.chamfers if c in ("top_left", "top_right", "bottom_left", "bottom_right")}
            if self.chamfer_ratio and valid_ch:
                c = max(0.0, min(0.5, self.chamfer_ratio)) * min(self.w, self.h)
                # chamfer replaces the rounded corner on each listed corner
                a += len(valid_ch) * ((4 - math.pi) * r * r / 4 - 0.5 * c * c)
            return max(0.0, a)
        if self.shape == "custom" and self.primitives:
            polys: list[list[tuple[float, float]]] = []
            for p in self.primitives:
                polys.extend(_primitive_polys(p))
            if self.w > 0 and self.h > 0:
                hw, hh = self.w / 2.0, self.h / 2.0
                if self.anchor_shape == "circle":
                    polys.append([(hw * math.cos(2 * math.pi * i / 36), hh * math.sin(2 * math.pi * i / 36))
                                  for i in range(36)])
                else:
                    polys.append([(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)])
            if polys:
                return _union_area(polys)
        return self.w * self.h


@dataclass
class Footprint:
    ref: str
    value: str
    lib_id: str
    layer: str = "F.Cu"
    x: float = 0.0
    y: float = 0.0
    angle: float = 0.0
    attrs: set[str] = field(default_factory=set)
    props: dict[str, str] = field(default_factory=dict)
    pads: list[Pad] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.lib_id.split(":")[-1]

    @property
    def side(self) -> str:
        return "bottom" if self.layer.startswith("B.") else "top"

    @property
    def dnp(self) -> bool:
        # Same rules as netlist.py: an `(attr dnp)` / `(dnp yes)` flag, a DNP Value ('DNP', 'DNF',
        # 'DO NOT FIT', '10k DNP', ...), or a DNP/DNI/DNF/Fitted property with an explicit value.
        # A property in self.props always has an explicit value string, so an empty `(property "dnp" "")`
        # from a symbol template does not mark the part DNP.
        if "dnp" in self.attrs:
            return True
        return _dnp_from_value_and_props(self.value, self.props)

    @property
    def in_bom(self) -> bool:
        return not self.dnp and "exclude_from_bom" not in self.attrs and "board_only" not in self.attrs and "virtual" not in self.attrs

    @property
    def in_pos(self) -> bool:
        return not self.dnp and "exclude_from_pos_files" not in self.attrs and "board_only" not in self.attrs and "virtual" not in self.attrs

    def prop(self, *names: str) -> str:
        """First non-empty property among ``names`` (case-insensitive)."""
        lower: dict[str, str] = {}
        for k, v in self.props.items():
            kl = k.lower()
            s = (v or "").strip()
            if s and s not in {"~", "-"}:
                lower.setdefault(kl, s)
        for n in names:
            v = lower.get(n.lower(), "")
            if v:
                return v
        return ""

    def pads_by_number(self) -> dict[str, list[Pad]]:
        out: dict[str, list[Pad]] = {}
        for p in self.pads:
            out.setdefault(p.number, []).append(p)
        return out

    def matches(self, pattern: str) -> bool:
        return fnmatch.fnmatchcase(self.name, pattern) or fnmatch.fnmatchcase(self.lib_id, pattern)


@dataclass
class Board:
    path: Path | None
    footprints: list[Footprint]
    nets: list[str]
    paste_margin: float | None = None   # board setup: pad_to_paste_clearance (mm), the default for pads
    paste_ratio: float | None = None    # board setup: pad_to_paste_clearance_ratio

    def by_ref(self) -> dict[str, Footprint]:
        """Reference -> footprint. The FIRST footprint wins on a duplicate; see ``duplicate_refs``."""
        out: dict[str, Footprint] = {}
        for f in self.footprints:
            out.setdefault(f.ref, f)
        return out

    def duplicate_refs(self) -> dict[str, int]:
        """Reference designators used by more than one footprint (empty and ``#`` refs ignored)."""
        count: dict[str, int] = {}
        for f in self.footprints:
            if f.ref and not f.ref.startswith("#"):
                count[f.ref] = count.get(f.ref, 0) + 1
        return {r: n for r, n in count.items() if n > 1}


def _pad(node: list, fp_angle: float, fp_paste_margin: float | None = None,
         fp_paste_ratio: float | None = None, net_by_id: dict[str, str] | None = None) -> Pad:
    if len(node) < 4 or not all(isinstance(node[i], str) for i in (1, 2, 3)):
        raise ValueError("malformed pad header: expected string number, kind and shape")
    at_node = sexp.unique_child(node, "at")
    size_node = sexp.unique_child(node, "size")
    at = sexp.floats(at_node)
    size = sexp.floats(size_node)
    if any(not math.isfinite(x) for x in at + size):
        raise ValueError("non-finite pad coordinates or size")
    if at_node is None or len(at) < 2:
        raise ValueError(f"pad {node[1]!r} is missing (at x y) coordinates")
    if size_node is None or len(size) < 2:
        raise ValueError(f"pad {node[1]!r} is missing (size w h) dimensions")
    if size[0] < 0 or size[1] < 0 or (node[3] != "custom" and (size[0] == 0 or size[1] == 0)):
        raise ValueError(f"pad {node[1]!r} has invalid size ({size[0]}, {size[1]})")
    layers_node = sexp.unique_child(node, "layers")
    layers = [x for x in (layers_node or ["layers"])[1:] if isinstance(x, str)]
    if layers_node is None or not layers:
        raise ValueError(f"pad {node[1]!r} is missing a non-empty (layers ...) list")
    net_node = sexp.unique_child(node, "net")
    net = ""
    if net_node is not None:
        if len(net_node) < 2:
            raise ValueError(f"pad {node[1]!r} has malformed (net ...) entry")
        if len(net_node) >= 3:
            if not isinstance(net_node[1], str) or not isinstance(net_node[2], str):
                raise ValueError(f"pad {node[1]!r} has malformed (net ...) entry")
            nid, nname = net_node[1], net_node[2]
            if nid == "0" and nname != "":
                raise ValueError(f"pad {node[1]!r} uses reserved unconnected net id '0' with non-empty name {nname!r}")
            if net_by_id:
                if nid in net_by_id and net_by_id[nid] != nname:
                    raise ValueError(f"pad {node[1]!r} net ({nid} {nname!r}) conflicts with board net table ({nid} {net_by_id[nid]!r})")
                if nid not in net_by_id and nid != "0":
                    raise ValueError(f"pad {node[1]!r} references unknown net id {nid!r} ({nname!r})")
            net = nname
        else:
            if not isinstance(net_node[1], str):
                raise ValueError(f"pad {node[1]!r} has malformed (net ...) entry")
            raw = net_node[1]
            if net_by_id:
                # KiCad 6-9 board with a net table: resolve numeric net IDs against it; (net 0) is unconnected
                if raw in net_by_id:
                    net = net_by_id[raw]
                elif raw == "0":
                    net = ""
                elif raw.isdigit():
                    raise ValueError(f"pad {node[1]!r} references unknown net id {raw!r}")
                else:
                    net = raw
            else:
                # KiCad 10 board (no net table) or .kicad_mod: keep digit-named nets, except 0 = unconnected
                net = "" if raw == "0" else raw
    angle = (at[2] if len(at) > 2 else 0.0) - fp_angle
    pm = _opt_float(sexp.value(node, "solder_paste_margin"), "solder_paste_margin")
    pr_raw = sexp.value(node, "solder_paste_margin_ratio")
    if pr_raw is None:
        pr_raw = sexp.value(node, "solder_paste_ratio")
    pr = _opt_float(pr_raw, "solder_paste_margin_ratio")
    rr = _opt_float(sexp.value(node, "roundrect_rratio"), "roundrect_rratio")
    cr = _opt_float(sexp.value(node, "chamfer_ratio"), "chamfer_ratio")
    ch_node = sexp.child(node, "chamfer")
    chamfers = tuple(x for x in ch_node[1:] if isinstance(x, str)) if ch_node else ()
    rd = sexp.floats(sexp.child(node, "rect_delta"))
    rect_delta = (rd[0], rd[1]) if len(rd) >= 2 else None
    prim_node = sexp.child(node, "primitives")
    primitives = [x for x in prim_node[1:] if isinstance(x, list)] if prim_node else []
    opt_node = sexp.child(node, "options")
    anchor_raw = (sexp.value(opt_node, "anchor", "rect") or "rect").strip().lower() if opt_node else "rect"
    anchor_shape = "circle" if anchor_raw == "circle" else "rect"
    return Pad(
        number=node[1],
        kind=node[2],
        shape=node[3],
        x=at[0],
        y=at[1],
        angle=angle % 360,
        w=size[0],
        h=size[1],
        layers=layers,
        net=net,
        pinfunction=sexp.value(node, "pinfunction", "") or "",
        pintype=sexp.value(node, "pintype", "") or "",
        # A pad without its own paste setting inherits the footprint-level one.
        paste_margin=pm if pm is not None else fp_paste_margin,
        paste_ratio=pr if pr is not None else fp_paste_ratio,
        roundrect_rratio=rr,
        chamfer_ratio=cr,
        chamfers=chamfers,
        rect_delta=rect_delta,
        primitives=primitives,
        anchor_shape=anchor_shape,
    )


def footprint_from_node(node: list, in_board: bool = True, net_by_id: dict[str, str] | None = None) -> Footprint:
    lib_id = node[1] if len(node) > 1 and isinstance(node[1], str) else ""
    at_node = sexp.unique_child(node, "at")
    at = sexp.floats(at_node)
    if any(not math.isfinite(x) for x in at):
        raise ValueError("non-finite footprint coordinates")
    if in_board and (at_node is None or len(at) < 2):
        raise ValueError(f"footprint {lib_id!r} is missing (at x y) coordinates")
    angle = at[2] if len(at) > 2 else 0.0
    attrs: set[str] = set()
    props: dict[str, str] = {}
    for p in sexp.children(node, "property"):
        if len(p) >= 3 and isinstance(p[1], str) and isinstance(p[2], str):
            # Fail closed on DNP: if any duplicate property marks DNP, keep it even if a later duplicate differs
            if _dnp_from_value_and_props("", {p[1]: p[2]}):
                attrs.add("dnp")
            # Do not let a later blank duplicate overwrite an earlier populated value
            if p[1] not in props or p[2].strip():
                props[p[1]] = p[2]
        elif len(p) == 2 and isinstance(p[1], str) and p[1].lower() == "dnp":
            attrs.add("dnp")
    for t in sexp.children(node, "fp_text"):  # KiCad 5-7 reference/value
        if len(t) >= 3 and t[1] in ("reference", "value"):
            if not isinstance(t[2], str):
                raise ValueError(f"malformed fp_text {t[1]} in footprint {lib_id!r}: expected string")
            props.setdefault(t[1].capitalize(), t[2])
    for a in sexp.children(node, "attr"):
        attrs.update(x for x in a[1:] if isinstance(x, str))
    dnp_vals: set[bool] = set()
    for dnp_node in sexp.children(node, "dnp"):
        is_dnp = len(dnp_node) < 2 or _dnp_value(str(dnp_node[1]), native=True)
        dnp_vals.add(is_dnp)
        if is_dnp:
            attrs.add("dnp")  # bare (dnp) is set; (dnp yes) is set; (dnp no) is not
    if len(dnp_vals) > 1:
        raise ValueError(f"footprint {lib_id!r} has contradictory (dnp ...) flags")
    layer_val = sexp.value(node, "layer")
    if in_board:
        if not isinstance(layer_val, str) or not layer_val:
            raise ValueError(f"footprint {lib_id!r} is missing (layer ...)")
        if not layer_val.startswith(("F.", "B.")):
            raise ValueError(f"footprint {lib_id!r} has invalid placement layer {layer_val!r} (expected F.* or B.*)")
    layer = layer_val if isinstance(layer_val, str) and layer_val else "F.Cu"
    fpm = _opt_float(sexp.value(node, "solder_paste_margin"), "solder_paste_margin")
    fpr_raw = sexp.value(node, "solder_paste_margin_ratio")
    if fpr_raw is None:
        fpr_raw = sexp.value(node, "solder_paste_ratio")
    fpr = _opt_float(fpr_raw, "solder_paste_margin_ratio")
    pads = [_pad(p, angle if in_board else 0.0, fpm, fpr, net_by_id=net_by_id) for p in sexp.children(node, "pad")]
    props_ci = {k.lower(): v for k, v in props.items() if v.strip()}
    return Footprint(
        ref=props.get("Reference") or props_ci.get("reference", ""),
        value=props.get("Value") or props_ci.get("value", ""),
        lib_id=lib_id,
        layer=layer,
        x=at[0] if len(at) >= 1 else 0.0,
        y=at[1] if len(at) >= 2 else 0.0,
        angle=angle % 360,
        attrs=attrs,
        props=props,
        pads=pads,
    )


def load_board(path: str | Path) -> Board:
    path = Path(path)
    root = sexp.parse(path.read_text(encoding="utf-8"))
    if not root or root[0] != "kicad_pcb":
        raise ValueError(f"{path} is not a .kicad_pcb file (root is {root[0] if root else 'empty'!r})")
    net_by_id: dict[str, str] = {}
    id_by_name: dict[str, str] = {}
    nets: list[str] = []
    for n in sexp.children(root, "net"):
        if len(n) < 3 or not isinstance(n[1], str) or not isinstance(n[2], str):
            raise ValueError(f"{path}: malformed board (net ...) entry")
        if n[1] == "0" and n[2] != "":
            raise ValueError(f"{path}: reserved unconnected net id '0' has non-empty name {n[2]!r}")
        if n[1] in net_by_id:
            raise ValueError(f"{path}: duplicate net id {n[1]!r} ({net_by_id[n[1]]!r} vs {n[2]!r})")
        if n[2] and n[2] in id_by_name:
            raise ValueError(f"{path}: duplicate net name {n[2]!r} under distinct ids {id_by_name[n[2]]!r} and {n[1]!r}")
        net_by_id[n[1]] = n[2]
        if n[2]:
            id_by_name[n[2]] = n[1]
            nets.append(n[2])
    fps = [footprint_from_node(n, net_by_id=net_by_id) for n in root[1:]
           if isinstance(n, list) and n and n[0] in ("footprint", "module")]
    if not net_by_id:  # KiCad 10 drops the board-level net table: collect pad nets instead
        nets = sorted({p.net for f in fps for p in f.pads if p.net})
    setup = sexp.child(root, "setup")
    pm = _opt_float(sexp.value(setup, "pad_to_paste_clearance") if setup else None, "pad_to_paste_clearance")
    pr = _opt_float(sexp.value(setup, "pad_to_paste_clearance_ratio") if setup else None, "pad_to_paste_clearance_ratio")
    return Board(path=path, footprints=fps, nets=nets, paste_margin=pm, paste_ratio=pr)


def load_footprint_file(path: str | Path) -> Footprint:
    path = Path(path)
    root = sexp.parse(path.read_text(encoding="utf-8"))
    if not root or root[0] not in ("footprint", "module"):
        raise ValueError(f"{path} is not a .kicad_mod footprint")
    return footprint_from_node(root, in_board=False)


def rotate(x: float, y: float, deg: float) -> tuple[float, float]:
    """Rotate a local point the way KiCad does (+Y down, positive angle = counter-clockwise on screen)."""
    r = math.radians(deg)
    return (x * math.cos(r) + y * math.sin(r), -x * math.sin(r) + y * math.cos(r))
