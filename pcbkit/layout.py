"""Copper and outline geometry from a .kicad_pcb: zones, tracks, vias, the board edge and pad zone settings.

``board.py`` reads footprints and pads. This module reads what the layout rules in ``checks/knowledge.py``
need on top of that. It parses the same file again, so it never changes what ``board.py`` returns.
Coordinates are board millimetres (KiCad +Y down).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import sexp
from .board import Board, Footprint, Pad, rotate

# KiCad's ZONE_CONNECTION enum (pcbnew/zone_settings.h, S19) as written in (zone_connect N) on a pad or footprint:
# 0 = NONE, 1 = THERMAL, 2 = FULL (solid), 3 = THT_THERMAL ("Thermal reliefs for PTH": thermal for THT, solid for SMD).
# -1 = INHERIT (KiCad unset/inherited marker).
_ZC = {0: "none", 1: "thermal", 2: "solid", 3: "tht_thermal"}
_CONNECT_MODES = {"": "thermal", "thermal_reliefs": "thermal", "yes": "solid", "no": "none", "thru_hole_only": "tht_thermal"}
_INT_RE = re.compile(r"^-?\d+$")
_IN_CU_RE = re.compile(r"^In(\d+)\.Cu$")
_ARC_MAX_ERR_MM = 0.01
_ARC_MAX_STEPS = 4096
_BEZIER_MAX_STEPS = 1024


@dataclass
class Zone:
    net: str
    layers: list[str]
    connect: str                  # zone default for pads: thermal | solid | none | tht_thermal
    outline: list[tuple[float, float]]
    polygons: list[list[tuple[float, float]]] = field(default_factory=list)
    filled: dict[str, list[list[tuple[float, float]]]] = field(default_factory=dict)
    has_filled: bool = False
    priority: int = 0

    def __post_init__(self) -> None:
        if not self.polygons and self.outline:
            self.polygons = [self.outline]


@dataclass
class Keepout:
    layers: list[str]
    polygons: list[list[tuple[float, float]]]


@dataclass
class Track:
    net: str
    layer: str
    width: float
    start: tuple[float, float]
    end: tuple[float, float]
    mid: tuple[float, float] | None = None


@dataclass
class Via:
    net: str
    x: float
    y: float
    size: float
    layers: tuple[str, ...] = ("F.Cu", "B.Cu")
    drill: float = 0.0


@dataclass
class Layout:
    zones: list[Zone] = field(default_factory=list)
    keepouts: list[Keepout] = field(default_factory=list)
    tracks: list[Track] = field(default_factory=list)
    vias: list[Via] = field(default_factory=list)
    edges: list[tuple[tuple[float, float], tuple[float, float]]] = field(default_factory=list)  # Edge.Cuts segments
    circles: list[tuple[float, float, float]] = field(default_factory=list)                    # Edge.Cuts circles
    # (footprint index, pad index) -> pad zone_connect; footprint index -> footprint zone_connect
    pad_zc: dict[tuple[int, int], str] = field(default_factory=dict)
    fp_zc: dict[int, str] = field(default_factory=dict)
    # footprint indexes (legacy) and exact (footprint index, pad index) pairs with KiCad fiducial pad properties
    fiducials: set[int] = field(default_factory=set)
    local_fiducials: set[int] = field(default_factory=set)
    fiducial_pads: set[tuple[int, int]] = field(default_factory=set)
    local_fiducial_pads: set[tuple[int, int]] = field(default_factory=set)
    # Explicit solder_mask_margin per (fp_idx, pad_idx) when specified on pad, footprint, or board setup
    pad_mask_margin: dict[tuple[int, int], float] = field(default_factory=dict)
    # Concrete copper layers declared in board (layers ...) table (e.g. ['F.Cu', 'In1.Cu', 'In2.Cu', 'B.Cu'])
    board_cu_layers: list[str] = field(default_factory=list)
    # Identity metadata for verifying index alignment against Board.footprints / pads
    fp_meta: dict[int, tuple[str, float, float]] = field(default_factory=dict)
    pad_meta: dict[tuple[int, int], tuple[str, float, float]] = field(default_factory=dict)
    # Non-fatal geometry parsing diagnostics (unsupported Edge.Cuts items, unknown zone connect modes, etc.)
    warnings: list[str] = field(default_factory=list)
    _loops_cache: tuple[list[list[tuple[float, float]]], bool] | None = field(default=None, init=False, repr=False)

    @property
    def has_outline(self) -> bool:
        return bool(self.edges or self.circles)

    def _outline_loops(self) -> tuple[list[list[tuple[float, float]]], bool]:
        """Chain Edge.Cuts segments into closed non-degenerate loops. Returns (closed_loops, all_edges_closed)."""
        if self._loops_cache is not None:
            return self._loops_cache
        segs = [(a, b) for a, b in self.edges if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-9]
        used = [False] * len(segs)
        raw_loops: list[list[tuple[float, float]]] = []
        exact_tol = 1e-4
        join_tol = 1e-3
        all_closed = True
        for i in range(len(segs)):
            if used[i]:
                continue
            used[i] = True
            poly = [segs[i][0], segs[i][1]]
            while True:
                cur = poly[-1]
                close_d = math.hypot(cur[0] - poly[0][0], cur[1] - poly[0][1])
                can_close = len(poly) >= 4 and abs(_poly_signed_area(poly[:-1])) > 1e-6
                if can_close and close_d <= exact_tol:
                    poly.pop()
                    raw_loops.append(poly)
                    break
                nxt_idx = None
                nxt_pt = None
                best_d = join_tol
                for j in range(len(segs)):
                    if used[j]:
                        continue
                    a, b = segs[j]
                    da = math.hypot(a[0] - cur[0], a[1] - cur[1])
                    db = math.hypot(b[0] - cur[0], b[1] - cur[1])
                    if da <= best_d:
                        best_d, nxt_idx, nxt_pt = da, j, b
                    if db <= best_d:
                        best_d, nxt_idx, nxt_pt = db, j, a
                if nxt_idx is not None and (not can_close or best_d < close_d):
                    used[nxt_idx] = True
                    poly.append(nxt_pt)
                    continue
                if can_close and close_d <= join_tol:
                    poly.pop()
                    raw_loops.append(poly)
                    break
                all_closed = False
                break
        # Deduplicate geometrically coincident closed loops so duplicate drawings do not invert even-odd parity
        loops: list[list[tuple[float, float]]] = []
        seen_keys: set[frozenset[tuple[int, int]]] = set()
        dup_found = False
        for poly in raw_loops:
            key = frozenset((round(x * 1e4), round(y * 1e4)) for x, y in poly)
            if key in seen_keys:
                dup_found = True
                continue
            seen_keys.add(key)
            loops.append(poly)
        if dup_found:
            msg = "duplicate coincident closed Edge.Cuts outline loop ignored"
            if msg not in self.warnings:
                self.warnings.append(msg)
        self._loops_cache = (loops, all_closed)
        return self._loops_cache

    @property
    def outline_closed(self) -> bool:
        if not self.has_outline:
            return False
        loops, all_closed = self._outline_loops()
        return (bool(loops) and all_closed) or (bool(self.circles) and not self.edges)

    def _outer_contours(self) -> tuple[list[list[tuple[float, float]]], list[tuple[float, float, float]]]:
        """Partition closed outline loops and circles into exterior boundaries (excluding interior cutouts)."""
        loops, _ = self._outline_loops()
        # Deduplicate circles too
        uniq_circles: list[tuple[float, float, float]] = []
        seen_c: set[tuple[int, int, int]] = set()
        for cx, cy, r in self.circles:
            ck = (round(cx * 1e4), round(cy * 1e4), round(r * 1e4))
            if ck not in seen_c:
                seen_c.add(ck)
                uniq_circles.append((cx, cy, r))

        def _depth(px: float, py: float, skip_loop: int = -1, skip_circ: int = -1) -> int:
            d = 0
            for idx, poly in enumerate(loops):
                if idx != skip_loop and point_in_polygon(px, py, poly):
                    d += 1
            for idx, (cx, cy, r) in enumerate(uniq_circles):
                if idx != skip_circ and math.hypot(px - cx, py - cy) <= r:
                    d += 1
            return d

        outer_loops = [poly for idx, poly in enumerate(loops) if _depth(poly[0][0], poly[0][1], skip_loop=idx) % 2 == 0]
        outer_circles = [c for idx, c in enumerate(uniq_circles) if _depth(c[0], c[1], skip_circ=idx) % 2 == 0]
        return outer_loops, outer_circles

    def contains_point(self, x: float, y: float) -> bool | None:
        """True if (x, y) is inside a fully closed board outline (respecting interior cutouts via even-odd parity),
        False if outside, or None when the outline is missing or unclosed."""
        if not self.outline_closed:
            return None
        loops, _ = self._outline_loops()
        if not loops and not self.circles:
            return None
        inside = False
        for poly in loops:
            if point_in_polygon(x, y, poly):
                inside = not inside
        seen_c: set[tuple[int, int, int]] = set()
        for cx, cy, r in self.circles:
            ck = (round(cx * 1e4), round(cy * 1e4), round(r * 1e4))
            if ck in seen_c:
                continue
            seen_c.add(ck)
            if math.hypot(x - cx, y - cy) <= r:
                inside = not inside
        return inside

    def edge_distance(self, x: float, y: float, outer_only: bool = False) -> float | None:
        """Unsigned distance from a point to the nearest Edge.Cuts item, or None with no outline.

        When ``outer_only`` is True and the outline is closed, measures only to exterior board boundaries
        (excluding interior cutouts and mounting-hole circles).
        """
        if not self.has_outline:
            return None
        if outer_only and self.outline_closed:
            outer_loops, outer_circles = self._outer_contours()
            d = [_seg_dist(x, y, a, b) for poly in outer_loops for a, b in zip(poly, poly[1:] + poly[:1])]
            d += [abs(math.hypot(x - cx, y - cy) - r) for cx, cy, r in outer_circles]
            if d:
                return min(d)
        d = [_seg_dist(x, y, a, b) for a, b in self.edges]
        d += [abs(math.hypot(x - cx, y - cy) - r) for cx, cy, r in self.circles]
        return min(d) if d else None

    def bbox(self) -> tuple[float, float, float, float] | None:
        pts = [p for s in self.edges for p in s] + [(cx + dx * r, cy + dy * r) for cx, cy, r in self.circles
                                                    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))]
        if not pts:
            return None
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)


def _poly_signed_area(poly: list[tuple[float, float]]) -> float:
    if len(poly) < 3:
        return 0.0
    s = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def _seg_dist(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _xy(node) -> tuple[float, float] | None:
    f = sexp.floats(node)
    if len(f) < 2 or not (math.isfinite(f[0]) and math.isfinite(f[1])):
        return None
    return (f[0], f[1])


def _chord_count(r: float, sweep: float, max_err: float = _ARC_MAX_ERR_MM) -> int:
    """Chord count so radial sagitta error r*(1 - cos(sweep/(2n))) <= max_err (capped at _ARC_MAX_STEPS)."""
    min_chords = max(2, math.ceil(abs(sweep) / (math.pi / 2)))
    if r <= max_err or abs(sweep) < 1e-12:
        return min_chords
    cos_val = max(-1.0, min(1.0, 1.0 - max_err / r))
    half_step = math.acos(cos_val)
    if half_step <= 1e-9:
        return _ARC_MAX_STEPS
    return max(min_chords, min(_ARC_MAX_STEPS, math.ceil(abs(sweep) / (2 * half_step))))


def _arc_points(s, m, e, n: int | None = None, max_err: float = _ARC_MAX_ERR_MM) -> list[tuple[float, float]]:
    """Points along the circle through start, mid and end (KiCad 6+ arcs). Collinear points give a line.

    When ``n`` is None, chooses the chord count adaptively for radial sagitta error <= ``max_err`` mm
    (bounded at ``_ARC_MAX_STEPS`` chords).
    """
    (x1, y1), (x2, y2), (x3, y3) = s, m, e
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-12:
        return [s, e]
    ux = ((x1 ** 2 + y1 ** 2) * (y2 - y3) + (x2 ** 2 + y2 ** 2) * (y3 - y1) + (x3 ** 2 + y3 ** 2) * (y1 - y2)) / d
    uy = ((x1 ** 2 + y1 ** 2) * (x3 - x2) + (x2 ** 2 + y2 ** 2) * (x1 - x3) + (x3 ** 2 + y3 ** 2) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a1, a2, a3 = (math.atan2(y - uy, x - ux) for x, y in (s, m, e))

    def ccw(a, b):   # angle from a to b going counter-clockwise in math coords, in [0, 2pi)
        return (b - a) % (2 * math.pi)
    sweep = ccw(a1, a3)
    if ccw(a1, a2) > sweep:          # the mid point is on the other way round
        sweep -= 2 * math.pi
    steps = n if n is not None else _chord_count(r, sweep, max_err)
    return [(ux + r * math.cos(a1 + sweep * i / steps), uy + r * math.sin(a1 + sweep * i / steps))
            for i in range(steps + 1)]


def _arc_from_center(center: tuple[float, float], start: tuple[float, float], angle_deg: float,
                     max_err: float = _ARC_MAX_ERR_MM) -> list[tuple[float, float]]:
    """Points along a KiCad 5 arc defined by center, arc-start point and sweep angle (degrees)."""
    cx, cy = center
    r = math.hypot(start[0] - cx, start[1] - cy)
    if r < 1e-12 or abs(angle_deg) < 1e-12:
        return [start]
    a1 = math.atan2(start[1] - cy, start[0] - cx)
    sweep = math.radians(angle_deg)
    steps = _chord_count(r, sweep, max_err)
    return [(cx + r * math.cos(a1 + sweep * i / steps), cy + r * math.sin(a1 + sweep * i / steps))
            for i in range(steps + 1)]


def _bezier_points(p0, p1, p2, p3, max_err: float = _ARC_MAX_ERR_MM) -> list[tuple[float, float]]:
    """Sample a cubic Bezier curve (KiCad gr_curve / fp_curve) within ``max_err`` flatness (capped at ``_BEZIER_MAX_STEPS``)."""
    # Upper bound on curve deviation from chord (Wang's theorem / second-difference bound)
    d1 = math.hypot(p0[0] - 2 * p1[0] + p2[0], p0[1] - 2 * p1[1] + p2[1])
    d2 = math.hypot(p1[0] - 2 * p2[0] + p3[0], p1[1] - 2 * p2[1] + p3[1])
    flat = max(d1, d2)
    steps = max(12, min(_BEZIER_MAX_STEPS, math.ceil(math.sqrt(max(flat, 1e-9) / max(max_err, 1e-6)))))
    pts = []
    for i in range(steps + 1):
        t = i / steps
        u = 1.0 - t
        x = u**3 * p0[0] + 3 * u**2 * t * p1[0] + 3 * u * t**2 * p2[0] + t**3 * p3[0]
        y = u**3 * p0[1] + 3 * u**2 * t * p1[1] + 3 * u * t**2 * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def _pts_polygon(pts_node: list | None, tf=None) -> tuple[list[tuple[float, float]], list[str]]:
    """Extract ordered polygon vertices from a KiCad ``(pts ...)`` node, expanding ``(arc ...)`` segments."""
    if not pts_node:
        return [], []
    out: list[tuple[float, float]] = []
    warns: list[str] = []

    def add_pt(pt: tuple[float, float]) -> None:
        p = tf(*pt) if tf else pt
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > 1e-9:
            out.append(p)

    for item in pts_node[1:]:
        if not (isinstance(item, list) and item and isinstance(item[0], str)):
            continue
        if item[0] == "xy":
            pt = _xy(item)
            if pt:
                add_pt(pt)
            else:
                warns.append("malformed (xy ...) vertex inside (pts ...)")
        elif item[0] == "arc":
            s = _xy(sexp.child(item, "start"))
            m = _xy(sexp.child(item, "mid"))
            e = _xy(sexp.child(item, "end"))
            if s and m and e:
                for pt in _arc_points(s, m, e):
                    add_pt(pt)
            else:
                warns.append("malformed (arc ...) inside (pts ...)")
        else:
            warns.append(f"unsupported ({item[0]} ...) segment inside (pts ...)")
    return out, warns


def _net_name(node: list, table: dict[str, str]) -> str:
    """(net 3) -> the board net table name; (net 3 "GND") or (net "GND") (KiCad 10) -> the name.

    When the board has no top-level net table (KiCad 10 name-only format), single-token numeric net names
    such as ``(net "12")`` are preserved; only ``0`` is unconnected. Malformed nested lists raise ValueError.
    """
    n = sexp.child(node, "net")
    if not n or len(n) < 2:
        return ""
    if len(n) >= 3:
        if not isinstance(n[1], str) or not isinstance(n[2], str):
            raise ValueError(f"malformed (net ...) node: expected string id and name, got {type(n[1]).__name__}, {type(n[2]).__name__}")
        if table and n[1] in table and table[n[1]] != n[2]:
            raise ValueError(f"net ({n[1]} {n[2]!r}) conflicts with board net table ({n[1]} {table[n[1]]!r})")
        return n[2]
    raw = n[1]
    if not isinstance(raw, str):
        raise ValueError(f"malformed (net ...) node: expected scalar net id/name, got {type(raw).__name__}")
    if table:
        if raw in table:
            return table[raw]
        if raw == "0":
            return ""
        return "" if raw.isdigit() else raw
    return "" if raw == "0" else raw


def _parse_zc(val: str | None, where: str, warnings: list[str] | None = None) -> str | None:
    if val is None:
        return None
    if not _INT_RE.match(val):
        raise ValueError(f"malformed zone_connect {val!r} on {where}")
    iv = int(val)
    if iv == -1:
        return None
    if iv not in _ZC:
        if warnings is not None:
            warnings.append(f"unrecognized zone_connect {val!r} on {where}; inheriting default")
        return None
    return _ZC[iv]


def _parse_edge_item(g: list, lay: Layout, tf=None) -> None:
    """Parse one Edge.Cuts graphic (top-level ``gr_*`` or footprint-level ``fp_*``)."""
    kind = g[0]
    base = kind[3:] if kind.startswith(("gr_", "fp_")) else kind
    map_pt = (lambda pt: tf(*pt)) if tf else (lambda pt: pt)
    s, e = _xy(sexp.child(g, "start")), _xy(sexp.child(g, "end"))
    if base == "line":
        if s and e:
            lay.edges.append((map_pt(s), map_pt(e)))
        else:
            lay.warnings.append(f"Edge.Cuts {kind} is missing start/end coordinates and was skipped")
    elif base == "rect":
        if s and e:
            c = [map_pt(p) for p in (s, (e[0], s[1]), e, (s[0], e[1]))]
            lay.edges += list(zip(c, c[1:] + c[:1]))
        else:
            lay.warnings.append(f"Edge.Cuts {kind} is missing start/end coordinates and was skipped")
    elif base == "arc":
        if not (s and e):
            lay.warnings.append(f"Edge.Cuts {kind} is missing start/end coordinates and was skipped")
            return
        m = _xy(sexp.child(g, "mid"))
        if m:
            pts = [map_pt(p) for p in _arc_points(s, m, e)]
            lay.edges += list(zip(pts, pts[1:]))
        else:
            ang = sexp.floats(sexp.child(g, "angle"))
            if ang:
                # KiCad 5 arc: start = center, end = arc start point, angle = sweep degrees
                pts = [map_pt(p) for p in _arc_from_center(s, e, ang[0])]
                lay.edges += list(zip(pts, pts[1:]))
            else:
                lay.warnings.append(f"Edge.Cuts {kind} has no mid point or angle and was skipped")
    elif base == "circle":
        c = _xy(sexp.child(g, "center"))
        if c and e:
            mc = map_pt(c)
            me = map_pt(e)
            r = math.hypot(me[0] - mc[0], me[1] - mc[1])
            if r > 1e-9:
                lay.circles.append((mc[0], mc[1], r))
            else:
                lay.warnings.append(f"Edge.Cuts {kind} has zero radius and was skipped")
        else:
            lay.warnings.append(f"Edge.Cuts {kind} is missing center/end coordinates and was skipped")
    elif base == "poly":
        pts, warns = _pts_polygon(sexp.child(g, "pts"), tf=tf)
        lay.warnings.extend(f"Edge.Cuts {kind}: {w}" for w in warns)
        if len(pts) >= 3:
            lay.edges += list(zip(pts, pts[1:] + pts[:1]))
        else:
            lay.warnings.append(f"Edge.Cuts {kind} has fewer than 3 valid vertices ({len(pts)}) and was skipped")
    elif base == "curve":
        pts_node = sexp.child(g, "pts")
        ctrl = [p for p in (_xy(x) for x in sexp.children(pts_node or [], "xy")) if p]
        if len(ctrl) == 4:
            pts = [map_pt(p) for p in _bezier_points(*ctrl)]
            lay.edges += list(zip(pts, pts[1:]))
        else:
            lay.warnings.append(f"Edge.Cuts {kind} expected 4 Bezier control points, found {len(ctrl)}")
    else:
        lay.warnings.append(f"unsupported Edge.Cuts graphic {kind!r} ignored")


def _parse_zone(z: list, table: dict[str, str], lay: Layout, tf=None, scope: str = "") -> None:
    """Parse one top-level or footprint-embedded ``(zone ...)`` node (copper zone or keepout rule area)."""
    layers = [x for x in (sexp.child(z, "layers") or [])[1:] if isinstance(x, str)]
    if not layers and sexp.value(z, "layer"):
        layers = [sexp.value(z, "layer")]
    prefix = f"{scope} " if scope else ""
    keep = sexp.child(z, "keepout")
    if keep is not None:
        if sexp.value(keep, "copperpour", "") == "not_allowed":
            kpolys = []
            for poly in sexp.children(z, "polygon"):
                pts, warns = _pts_polygon(sexp.child(poly, "pts"), tf=tf)
                lay.warnings.extend(f"{prefix}keepout zone: {w}" for w in warns)
                if len(pts) >= 3:
                    kpolys.append(pts)
                else:
                    lay.warnings.append(f"{prefix}keepout zone polygon has fewer than 3 vertices and was skipped")
            if kpolys:
                lay.keepouts.append(Keepout(layers, kpolys))
        return
    net = sexp.value(z, "net_name", "") or _net_name(z, table)
    if not net:
        return
    cp = sexp.child(z, "connect_pads")
    mode = cp[1] if cp and len(cp) > 1 and isinstance(cp[1], str) else ""
    if mode not in _CONNECT_MODES:
        lay.warnings.append(f"{prefix}zone {net!r} uses unrecognized connect_pads mode {mode!r}; treated as thermal")
    connect = _CONNECT_MODES.get(mode, "thermal")
    prio_raw = sexp.value(z, "priority")
    if prio_raw is not None and not _INT_RE.match(prio_raw):
        lay.warnings.append(f"{prefix}zone {net!r} has malformed priority {prio_raw!r}; treated as 0")
        priority = 0
    else:
        priority = int(prio_raw) if prio_raw else 0
    outlines: list[list[tuple[float, float]]] = []
    for poly in sexp.children(z, "polygon"):
        pts, warns = _pts_polygon(sexp.child(poly, "pts"), tf=tf)
        lay.warnings.extend(f"{prefix}zone {net!r}: {w}" for w in warns)
        if len(pts) >= 3:
            outlines.append(pts)
        else:
            lay.warnings.append(f"{prefix}zone {net!r} outline polygon has fewer than 3 vertices and was skipped")
    filled: dict[str, list[list[tuple[float, float]]]] = {}
    for fp_node in sexp.children(z, "filled_polygon"):
        flayer = sexp.value(fp_node, "layer", "") or (layers[0] if len(layers) == 1 else "")
        pts, warns = _pts_polygon(sexp.child(fp_node, "pts"), tf=tf)
        lay.warnings.extend(f"{prefix}zone {net!r} filled_polygon: {w}" for w in warns)
        if not flayer:
            lay.warnings.append(f"{prefix}zone {net!r} filled_polygon has no layer on a multi-layer zone and was skipped")
        elif len(pts) < 3:
            lay.warnings.append(f"{prefix}zone {net!r} filled_polygon has fewer than 3 vertices and was skipped")
        else:
            filled.setdefault(flayer, []).append(pts)
    has_filled = bool(filled)
    if outlines or has_filled:
        lay.zones.append(Zone(net, layers, connect, outlines[0] if outlines else [],
                              polygons=outlines, filled=filled, has_filled=has_filled, priority=priority))


def _opt_margin(node: list | None, key: str) -> float | None:
    if node is None:
        return None
    raw = sexp.value(node, key)
    if raw is None:
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def load_layout(path: str | Path) -> Layout:
    root = sexp.parse(Path(path).read_text(encoding="utf-8"))
    if not isinstance(root, list) or not root or root[0] != "kicad_pcb":
        raise ValueError(f"{path} is not a .kicad_pcb file (root is {root[0] if isinstance(root, list) and root else 'invalid'!r})")
    table: dict[str, str] = {}
    for n in sexp.children(root, "net"):
        if len(n) >= 3:
            if not isinstance(n[1], str) or not isinstance(n[2], str):
                raise ValueError("malformed top-level (net ...) entry: net id and name must be strings")
            if n[1] in table:
                raise ValueError(f"duplicate top-level net id {n[1]!r} ({table[n[1]]!r} vs {n[2]!r})")
            table[n[1]] = n[2]
    lay = Layout()
    layers_node = sexp.child(root, "layers")
    if layers_node:
        for item in layers_node[1:]:
            if isinstance(item, list) and len(item) >= 2 and isinstance(item[1], str) and item[1].endswith(".Cu"):
                if item[1] not in lay.board_cu_layers:
                    lay.board_cu_layers.append(item[1])
    setup = sexp.child(root, "setup")
    board_mask_margin = _opt_margin(setup, "pad_to_mask_clearance")
    for z in sexp.children(root, "zone"):
        _parse_zone(z, table, lay)
    for kind in ("segment", "arc"):
        for t in sexp.children(root, kind):
            s, e = _xy(sexp.child(t, "start")), _xy(sexp.child(t, "end"))
            m = _xy(sexp.child(t, "mid")) if kind == "arc" else None
            w = sexp.floats(sexp.child(t, "width"))
            if kind == "arc" and m is None:
                lay.warnings.append("copper (arc ...) track is missing (mid ...) coordinates and was skipped")
                continue
            if s and e and w and math.isfinite(w[0]):
                lay.tracks.append(Track(_net_name(t, table), sexp.value(t, "layer", ""), w[0], s, e, mid=m))
    for v in sexp.children(root, "via"):
        at = _xy(sexp.child(v, "at"))
        size = sexp.floats(sexp.child(v, "size"))
        drill = sexp.floats(sexp.child(v, "drill"))
        vlayers = tuple(x for x in (sexp.child(v, "layers") or [])[1:] if isinstance(x, str))
        if not vlayers:
            lay.warnings.append("via is missing (layers ...); assuming through-via (F.Cu, B.Cu)")
            vlayers = ("F.Cu", "B.Cu")
        if at:
            lay.vias.append(Via(_net_name(v, table), at[0], at[1], size[0] if size and math.isfinite(size[0]) else 0.0,
                                layers=vlayers, drill=drill[0] if drill and math.isfinite(drill[0]) else 0.0))
    for g in root[1:]:
        if not (isinstance(g, list) and g and isinstance(g[0], str) and g[0].startswith("gr_")):
            continue
        if sexp.value(g, "layer") != "Edge.Cuts":
            continue
        _parse_edge_item(g, lay)
    fps = [n for n in root[1:] if isinstance(n, list) and n and n[0] in ("footprint", "module")]
    for i, node in enumerate(fps):
        at = sexp.floats(sexp.child(node, "at"))
        fp_x = at[0] if at else 0.0
        fp_y = at[1] if len(at) > 1 else 0.0
        fp_ang = at[2] if len(at) > 2 else 0.0
        ref = ""
        for pr in sexp.children(node, "property"):
            if len(pr) >= 3 and pr[1] == "Reference" and isinstance(pr[2], str):
                ref = pr[2]
                break
        if not ref:
            for ft in sexp.children(node, "fp_text"):
                if len(ft) >= 3 and ft[1] == "reference" and isinstance(ft[2], str):
                    ref = ft[2]
                    break
        lay.fp_meta[i] = (ref, fp_x, fp_y)
        zc = _parse_zc(sexp.value(node, "zone_connect"), f"footprint {ref or i}", lay.warnings)
        if zc is not None:
            lay.fp_zc[i] = zc
        fp_mask_margin = _opt_margin(node, "solder_mask_margin")
        for j, p in enumerate(sexp.children(node, "pad")):
            pnum = str(p[1]) if len(p) > 1 and isinstance(p[1], str) else ""
            pat = sexp.floats(sexp.child(p, "at"))
            px = pat[0] if pat else 0.0
            py = pat[1] if len(pat) > 1 else 0.0
            lay.pad_meta[(i, j)] = (pnum, px, py)
            zc = _parse_zc(sexp.value(p, "zone_connect"), f"footprint {ref or i} pad {pnum or j}", lay.warnings)
            if zc is not None:
                lay.pad_zc[(i, j)] = zc
            pmm = _opt_margin(p, "solder_mask_margin")
            eff_mm = pmm if pmm is not None else (fp_mask_margin if fp_mask_margin is not None else board_mask_margin)
            if eff_mm is not None:
                lay.pad_mask_margin[(i, j)] = eff_mm
            prop = sexp.value(p, "property")
            if prop == "pad_prop_fiducial_glob":
                lay.fiducials.add(i)
                lay.fiducial_pads.add((i, j))
            elif prop == "pad_prop_fiducial_loc":
                lay.local_fiducials.add(i)
                lay.local_fiducial_pads.add((i, j))
        # Footprint-embedded Edge.Cuts graphics and zones (keepouts + copper pours)
        def _fp_tf(lx: float, ly: float, fx=fp_x, fy=fp_y, fa=fp_ang) -> tuple[float, float]:
            dx, dy = rotate(lx, ly, fa)
            return fx + dx, fy + dy
        for z in sexp.children(node, "zone"):
            _parse_zone(z, table, lay, tf=_fp_tf, scope=f"footprint {ref or i}")
        for g in node[1:]:
            if not (isinstance(g, list) and g and isinstance(g[0], str) and g[0].startswith("fp_")):
                continue
            if sexp.value(g, "layer") != "Edge.Cuts":
                continue
            if g[0] == "fp_text":
                lay.warnings.append(f"footprint {ref or i}: unsupported Edge.Cuts graphic 'fp_text' ignored")
                continue
            _parse_edge_item(g, lay, tf=_fp_tf)
    return lay


def pad_center(fp: Footprint, p: Pad) -> tuple[float, float]:
    """Board-frame centre of ``p``. KiCad stores flipped bottom-side pad coordinates already mirrored in the
    footprint's local frame, so rotating by ``fp.angle`` gives exact board coordinates on both sides."""
    dx, dy = rotate(p.x, p.y, fp.angle)
    return fp.x + dx, fp.y + dy


def trapezoid_corners(w: float, h: float, rect_delta: tuple[float, float]) -> list[tuple[float, float]]:
    """KiCad PAD::BuildPadPolygon trapezoid corners in local pad coords.

    ``rect_delta = (dx, dy)``: ``dx`` varies pad height along X (at x=-w/2 height is h+dx, at x=+w/2 height is h-dx),
    and ``dy`` varies pad width along Y (at y=-h/2 width is w+dy, at y=+h/2 width is w-dy).
    """
    dx, dy = w / 2.0, h / 2.0
    ddx = max(-dy, min(dy, rect_delta[0] / 2.0))
    ddy = max(-dx, min(dx, rect_delta[1] / 2.0))
    return [
        (-dx - ddy, -dy - ddx),
        (-dx + ddy, +dy + ddx),
        (+dx - ddy, +dy - ddx),
        (+dx + ddy, -dy + ddx),
    ]


def _prim_stroke(prim: list) -> float:
    w = sexp.value(prim, "width")
    if w is None:
        st = sexp.child(prim, "stroke")
        w = sexp.value(st, "width") if st else None
    if w is None:
        return 0.0
    try:
        v = float(w)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return max(0.0, v) if math.isfinite(v) else 0.0


def _prim_filled(prim: list) -> bool:
    fill = sexp.value(prim, "fill")
    if fill is None:
        return True
    return str(fill).strip().lower() not in ("no", "none", "false", "0")


def _rect_dist(lx: float, ly: float, x0: float, y0: float, x1: float, y1: float) -> float:
    """Euclidean distance from (lx, ly) to the filled axis-aligned rectangle [x0, x1] x [y0, y1]."""
    dx = max(0.0, x0 - lx, lx - x1)
    dy = max(0.0, y0 - ly, ly - y1)
    return math.hypot(dx, dy)


def _pad_local_bbox(p: Pad) -> tuple[float, float, float, float]:
    """Conservative local-frame bounding box (xmin, ymin, xmax, ymax) of pad ``p`` including trapezoid/custom extents."""
    hw, hh = p.w / 2.0, p.h / 2.0
    x0, y0, x1, y1 = -hw, -hh, hw, hh
    if p.shape == "trapezoid" and p.rect_delta:
        verts = trapezoid_corners(p.w, p.h, p.rect_delta)
        xs = [vx for vx, _ in verts]
        ys = [vy for _, vy in verts]
        return min(xs), min(ys), max(xs), max(ys)
    if p.shape == "custom" and p.primitives:
        for prim in p.primitives:
            if not (isinstance(prim, list) and prim and isinstance(prim[0], str)):
                continue
            sw = _prim_stroke(prim) / 2.0
            kind = prim[0]
            if kind in ("gr_rect", "gr_line"):
                a, b = _xy(sexp.child(prim, "start")), _xy(sexp.child(prim, "end"))
                if a and b:
                    x0 = min(x0, a[0] - sw, b[0] - sw)
                    x1 = max(x1, a[0] + sw, b[0] + sw)
                    y0 = min(y0, a[1] - sw, b[1] - sw)
                    y1 = max(y1, a[1] + sw, b[1] + sw)
            elif kind == "gr_circle":
                c, e = _xy(sexp.child(prim, "center")), _xy(sexp.child(prim, "end"))
                if c and e:
                    r = math.hypot(e[0] - c[0], e[1] - c[1]) + sw
                    x0, x1 = min(x0, c[0] - r), max(x1, c[0] + r)
                    y0, y1 = min(y0, c[1] - r), max(y1, c[1] + r)
            elif kind == "gr_poly":
                pts, _ = _pts_polygon(sexp.child(prim, "pts"))
                for px, py in pts:
                    x0, x1 = min(x0, px - sw), max(x1, px + sw)
                    y0, y1 = min(y0, py - sw), max(y1, py + sw)
            elif kind == "gr_arc":
                a, m, b = _xy(sexp.child(prim, "start")), _xy(sexp.child(prim, "mid")), _xy(sexp.child(prim, "end"))
                if a and m and b:
                    for px, py in _arc_points(a, m, b):
                        x0, x1 = min(x0, px - sw), max(x1, px + sw)
                        y0, y1 = min(y0, py - sw), max(y1, py + sw)
            elif kind == "gr_curve":
                pts_node = sexp.child(prim, "pts")
                ctrl = [pt for pt in (_xy(x) for x in sexp.children(pts_node or [], "xy")) if pt]
                if len(ctrl) == 4:
                    for px, py in _bezier_points(*ctrl):
                        x0, x1 = min(x0, px - sw), max(x1, px + sw)
                        y0, y1 = min(y0, py - sw), max(y1, py + sw)
    return x0, y0, x1, y1


def _in_local_pad(p: Pad, lx: float, ly: float, slack: float) -> bool:
    hw, hh = p.w / 2.0, p.h / 2.0
    if p.shape == "circle":
        rx, ry = hw + slack, hh + slack
        if rx <= 0 or ry <= 0:
            return False
        return (lx / rx) ** 2 + (ly / ry) ** 2 <= 1.0 + 1e-12
    if p.shape == "oval":
        if hw >= hh:
            r = hh
            spine = max(0.0, hw - r)
            dx = max(0.0, abs(lx) - spine)
            return math.hypot(dx, ly) <= r + slack
        r = hw
        spine = max(0.0, hh - r)
        dy = max(0.0, abs(ly) - spine)
        return math.hypot(lx, dy) <= r + slack
    if p.shape == "roundrect":
        rr = 0.25 if p.roundrect_rratio is None else max(0.0, min(0.5, p.roundrect_rratio))
        r = rr * min(p.w, p.h)
        if _rect_dist(lx, ly, -hw, -hh, hw, hh) > slack + 1e-12:
            return False
        # Chamfered corners (when specified) replace the rounded corner on those specific corners
        if p.chamfer_ratio and p.chamfers:
            c = max(0.0, min(0.5, p.chamfer_ratio)) * min(p.w, p.h)
            corner = ("top_" if ly < 0 else "bottom_") + ("left" if lx < 0 else "right")
            if corner in p.chamfers:
                # Distance to chamfered corner polygon: clip along 45-degree chamfer line
                if abs(lx) > hw - c and abs(ly) > hh - c:
                    return (abs(lx) - (hw - c)) + (abs(ly) - (hh - c)) <= c + slack * math.sqrt(2)
                return _rect_dist(lx, ly, -hw, -hh, hw, hh) <= slack
        dx = max(0.0, abs(lx) - (hw - r))
        dy = max(0.0, abs(ly) - (hh - r))
        return math.hypot(dx, dy) <= r + slack
    if p.shape == "trapezoid" and p.rect_delta:
        verts = trapezoid_corners(p.w, p.h, p.rect_delta)
        if point_in_polygon(lx, ly, verts):
            return True
        return any(_seg_dist(lx, ly, u, v) <= slack for u, v in zip(verts, verts[1:] + verts[:1]))
    if p.shape == "custom" and p.primitives:
        if hw > 0 and hh > 0 and _rect_dist(lx, ly, -hw, -hh, hw, hh) <= slack:
            return True
        for prim in p.primitives:
            if not (isinstance(prim, list) and prim and isinstance(prim[0], str)):
                continue
            kind = prim[0]
            sw = _prim_stroke(prim) / 2.0
            filled = _prim_filled(prim)
            tol = sw + slack
            if kind == "gr_rect":
                a, b = _xy(sexp.child(prim, "start")), _xy(sexp.child(prim, "end"))
                if a and b:
                    rx0, rx1 = min(a[0], b[0]), max(a[0], b[0])
                    ry0, ry1 = min(a[1], b[1]), max(a[1], b[1])
                    if filled:
                        if _rect_dist(lx, ly, rx0, ry0, rx1, ry1) <= tol:
                            return True
                    elif sw > 0 or slack > 0:
                        edges = [((rx0, ry0), (rx1, ry0)), ((rx1, ry0), (rx1, ry1)),
                                 ((rx1, ry1), (rx0, ry1)), ((rx0, ry1), (rx0, ry0))]
                        if any(_seg_dist(lx, ly, u, v) <= tol for u, v in edges):
                            return True
            elif kind == "gr_circle":
                c, e = _xy(sexp.child(prim, "center")), _xy(sexp.child(prim, "end"))
                if c and e:
                    r = math.hypot(e[0] - c[0], e[1] - c[1])
                    d = math.hypot(lx - c[0], ly - c[1])
                    if filled:
                        if d <= r + tol:
                            return True
                    elif sw > 0 or slack > 0:
                        if abs(d - r) <= tol:
                            return True
            elif kind == "gr_poly":
                pts, _ = _pts_polygon(sexp.child(prim, "pts"))
                if len(pts) >= 3:
                    if filled and point_in_polygon(lx, ly, pts):
                        return True
                    if (filled or sw > 0) and any(_seg_dist(lx, ly, u, v) <= tol for u, v in zip(pts, pts[1:] + pts[:1])):
                        return True
            elif kind == "gr_line":
                a, b = _xy(sexp.child(prim, "start")), _xy(sexp.child(prim, "end"))
                if a and b and sw > 0 and _seg_dist(lx, ly, a, b) <= tol:
                    return True
            elif kind == "gr_arc":
                a, m, b = _xy(sexp.child(prim, "start")), _xy(sexp.child(prim, "mid")), _xy(sexp.child(prim, "end"))
                if a and m and b and sw > 0:
                    apts = _arc_points(a, m, b)
                    if any(_seg_dist(lx, ly, u, v) <= tol for u, v in zip(apts, apts[1:])):
                        return True
            elif kind == "gr_curve":
                pts_node = sexp.child(prim, "pts")
                ctrl = [pt for pt in (_xy(x) for x in sexp.children(pts_node or [], "xy")) if pt]
                if len(ctrl) == 4 and sw > 0:
                    bpts = _bezier_points(*ctrl)
                    if any(_seg_dist(lx, ly, u, v) <= tol for u, v in zip(bpts, bpts[1:])):
                        return True
        return False
    return _rect_dist(lx, ly, -hw, -hh, hw, hh) <= slack


def in_pad(fp: Footprint, p: Pad, x: float, y: float, slack: float = 1e-6) -> bool:
    """True when the board point (x, y) lies inside the pad's copper shape.

    Contract: ``board.py`` stores ``Pad.angle`` relative to the footprint (``pad_abs - fp.angle``), so the
    pad's board-frame angle is ``p.angle + fp.angle``.
    """
    cx, cy = pad_center(fp, p)
    lx, ly = rotate(x - cx, y - cy, -(p.angle + fp.angle))
    return _in_local_pad(p, lx, ly, slack)


def _clip_seg_bbox(a: tuple[float, float], b: tuple[float, float],
                   x0: float, y0: float, x1: float, y1: float) -> tuple[float, float] | None:
    """Liang-Barsky clip of segment a->b to [x0, x1] x [y0, y1]; returns (t_min, t_max) in [0, 1] or None."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    t0, t1 = 0.0, 1.0
    for p_val, q_val in ((-dx, a[0] - x0), (dx, x1 - a[0]), (-dy, a[1] - y0), (dy, y1 - a[1])):
        if abs(p_val) < 1e-15:
            if q_val < 0:
                return None
        else:
            r = q_val / p_val
            if p_val < 0:
                if r > t1:
                    return None
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return None
                if r < t1:
                    t1 = r
    return (t0, t1) if t0 <= t1 else None


def track_pad_exits(fp: Footprint, p: Pad, t: Track, slack: float = 0.01) -> list[tuple[float, float]]:
    """Return local-frame exit points/directions where track ``t`` leaves pad ``p`` (0, 1, or 2 exits).

    Checks copper layer compatibility, ignores wholly-internal segments that never exit the pad, handles arcs
    whose endpoints lie inside the pad but whose body exits and re-enters, and densely samples the clipped
    segment overlap against the full pad bounding box (including trapezoid and custom pad extents).
    """
    pl = copper_layers(p)
    if t.layer and pl and "*" not in pl and t.layer not in pl:
        return []
    pts = _arc_points(t.start, t.mid, t.end) if t.mid else [t.start, t.end]
    cx, cy = pad_center(fp, p)
    ang = -(p.angle + fp.angle)
    lpts = [rotate(px - cx, py - cy, ang) for px, py in pts]
    pad_slack = max(0.0, t.width / 2.0) + slack
    bx0, by0, bx1, by1 = _pad_local_bbox(p)
    ix0, iy0, ix1, iy1 = bx0 - pad_slack, by0 - pad_slack, bx1 + pad_slack, by1 + pad_slack

    start_strict = _in_local_pad(p, lpts[0][0], lpts[0][1], slack)
    end_strict = _in_local_pad(p, lpts[-1][0], lpts[-1][1], slack)

    # Wholly internal vs arc exiting and re-entering
    if start_strict and end_strict:
        exits_mid = [pt for pt in lpts[1:-1] if not _in_local_pad(p, pt[0], pt[1], slack)]
        if not exits_mid:
            return []  # wholly internal segment: no exiting thermal path
        return [exits_mid[0], exits_mid[-1]]

    if start_strict != end_strict:
        # One endpoint inside pad, one outside: exits on one side toward the outside endpoint
        outside_pt = lpts[-1] if start_strict else lpts[0]
        return [outside_pt]

    # Neither endpoint is strictly inside the pad; check overlap along the polyline clipped to pad bbox
    start_touches = _in_local_pad(p, lpts[0][0], lpts[0][1], pad_slack)
    end_touches = _in_local_pad(p, lpts[-1][0], lpts[-1][1], pad_slack)
    copper_hit: tuple[float, float] | None = None
    center_enters = False
    for a, b in zip(lpts, lpts[1:]):
        clipped = _clip_seg_bbox(a, b, ix0, iy0, ix1, iy1)
        if clipped is None:
            continue
        ct0, ct1 = clipped
        dx, dy = b[0] - a[0], b[1] - a[1]
        L2 = dx * dx + dy * dy
        t_closest = 0.0 if L2 == 0 else max(ct0, min(ct1, (-a[0] * dx - a[1] * dy) / L2))
        n_samp = 32
        ts = [t_closest] + [ct0 + (ct1 - ct0) * k / n_samp for k in range(n_samp + 1)]
        for tk in ts:
            px, py = a[0] + tk * dx, a[1] + tk * dy
            if _in_local_pad(p, px, py, pad_slack):
                if copper_hit is None:
                    copper_hit = (px, py)
                if _in_local_pad(p, px, py, slack):
                    center_enters = True
                    break
        if center_enters:
            break
    if copper_hit is None:
        return []
    # Single-ended trace whose endpoint stops just outside the pad (touching via width/2), or a trace merely grazing
    # one edge without its centerline entering the pad, contributes one thermal path; a centerline passing through
    # with both endpoints outside contributes two exits.
    if start_touches or end_touches or not center_enters:
        out_pt = lpts[-1] if start_touches and not end_touches else (lpts[0] if end_touches and not start_touches else copper_hit)
        return [out_pt]
    return [lpts[0], lpts[-1]]


def track_touches_pad(fp: Footprint, p: Pad, t: Track, slack: float = 0.01) -> tuple[bool, bool]:
    """(touches, passes_through) for a track segment or arc exiting pad ``p``.

    ``passes_through`` is True when the track's centerline crosses through the pad with both endpoints outside
    (so copper leaves the pad on two sides, doubling its thermal path). Wholly internal segments return (False, False).
    """
    exits = track_pad_exits(fp, p, t, slack=slack)
    if not exits:
        return False, False
    return True, len(exits) >= 2


def point_in_polygon(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _point_in_polygons(x: float, y: float, polys: list[list[tuple[float, float]]], even_odd: bool = True) -> bool:
    if not polys:
        return False
    if even_odd:
        inside = False
        for poly in polys:
            if point_in_polygon(x, y, poly):
                inside = not inside
        return inside
    return any(point_in_polygon(x, y, poly) for poly in polys)


def _expand_cu_layers(layers) -> set[str]:
    """Expand KiCad copper layer tokens: '*.Cu' -> {'*'}, 'F&B.Cu' -> {'F.Cu', 'B.Cu'}, other '*.Cu' kept."""
    out: set[str] = set()
    for l in layers:
        if l == "*.Cu":
            out.add("*")
        elif l == "F&B.Cu":
            out.update(("F.Cu", "B.Cu"))
        elif l.endswith(".Cu"):
            out.add(l)
    return out


def copper_layers(p: Pad) -> set[str]:
    """Copper layers of a pad. '*.Cu' stands for every copper layer ('*'); 'F&B.Cu' is outer layers only."""
    return _expand_cu_layers(p.layers)


def _layers_meet(pad_layers: set[str], zone_layers: list[str]) -> bool:
    if not pad_layers:
        return False
    zl = _expand_cu_layers(zone_layers)
    if not zl:
        return False
    if "*" in pad_layers or "*" in zl:
        return True
    return bool(pad_layers & zl)


def _layer_rank(layer: str) -> int | None:
    if layer == "F.Cu":
        return 0
    if layer == "B.Cu":
        return 999
    m = _IN_CU_RE.match(layer)
    return int(m.group(1)) if m else None


def via_touches_layer(v: Via, layer: str) -> bool:
    """True when via ``v``'s layer span reaches copper ``layer`` (handles through, blind and buried vias)."""
    if not layer.endswith(".Cu"):
        return False
    if "*.Cu" in v.layers or layer in v.layers:
        return True
    ranks = [r for l in v.layers if (r := _layer_rank(l)) is not None]
    target = _layer_rank(layer)
    if len(ranks) >= 2 and target is not None:
        return min(ranks) <= target <= max(ranks)
    return False


def via_touches_pad(v: Via, fp: Footprint, p: Pad) -> bool:
    """True when via ``v`` reaches one of pad ``p``'s copper layers and its annular copper overlaps the pad."""
    pl = copper_layers(p)
    if not pl:
        return False
    if "*" not in pl and not any(via_touches_layer(v, l) for l in pl):
        return False
    # Subtract drilled opening: if the entire pad bounding box lies strictly inside v.drill/2, annular copper misses it
    if v.drill > 0:
        cx, cy = pad_center(fp, p)
        lx, ly = rotate(v.x - cx, v.y - cy, -(p.angle + fp.angle))
        bx0, by0, bx1, by1 = _pad_local_bbox(p)
        farthest = max(math.hypot(lx - x, ly - y) for x in (bx0, bx1) for y in (by0, by1))
        if farthest < v.drill / 2.0 - 1e-6:
            return False
    # Check annular-ring overlap (via copper radius minus 0.01 mm boundary slack so adjacent clearances don't false-fire)
    slack = max(0.0, (v.size / 2.0) - 0.01) if v.size > 0 else 1e-6
    return in_pad(fp, p, v.x, v.y, slack=slack)


def via_drill_in_pad(v: Via, fp: Footprint, p: Pad) -> bool:
    """True when via ``v``'s drill hole (or center if drill == 0) intersects pad ``p`` on a shared copper layer."""
    if not via_touches_pad(v, fp, p):
        return False
    slack = max(0.0, (v.drill / 2.0) - 0.01) if v.drill > 0 else 1e-6
    return in_pad(fp, p, v.x, v.y, slack=slack)


def _pad_sample_points(fp: Footprint, p: Pad) -> list[tuple[float, float]]:
    """Board-frame points covering the pad's center, interior and near-edge boundary (0.985 inset)."""
    cx, cy = pad_center(fp, p)
    ang = p.angle + fp.angle
    local: list[tuple[float, float]] = [(0.0, 0.0)]
    if p.shape == "circle":
        rx, ry = p.w * 0.49, p.h * 0.49
        if rx > 1e-6 and ry > 1e-6:
            for k in range(8):
                a = math.pi * k / 4.0
                local.append((rx * math.cos(a), ry * math.sin(a)))
    elif p.shape == "trapezoid" and p.rect_delta:
        verts = trapezoid_corners(p.w, p.h, p.rect_delta)
        for vx, vy in verts:
            local.append((vx * 0.98, vy * 0.98))
        for u, v in zip(verts, verts[1:] + verts[:1]):
            local.append(((u[0] + v[0]) * 0.49, (u[1] + v[1]) * 0.49))
    else:
        bx0, by0, bx1, by1 = _pad_local_bbox(p)
        hw, hh = (bx1 - bx0) / 2.0, (by1 - by0) / 2.0
        mx, my = (bx0 + bx1) / 2.0, (by0 + by1) / 2.0
        if hw > 1e-6 or hh > 1e-6:
            for fx in (-0.98, -0.5, 0.0, 0.5, 0.98):
                for fy in (-0.98, -0.5, 0.0, 0.5, 0.98):
                    if fx == 0.0 and fy == 0.0:
                        continue
                    lx, ly = mx + fx * hw, my + fy * hh
                    if _in_local_pad(p, lx, ly, 1e-6):
                        local.append((lx, ly))
    pts = []
    for lx, ly in local:
        dx, dy = rotate(lx, ly, ang)
        pts.append((cx + dx, cy + dy))
    return pts


def _pad_halo_points(fp: Footprint, p: Pad, offset_mm: float = 0.55) -> list[tuple[float, float]]:
    """Points just outside pad ``p``'s thermal-relief clearance moat to detect filled thermal-relief zones."""
    cx, cy = pad_center(fp, p)
    ang = p.angle + fp.angle
    bx0, by0, bx1, by1 = _pad_local_bbox(p)
    rx = (bx1 - bx0) / 2.0 + offset_mm
    ry = (by1 - by0) / 2.0 + offset_mm
    mx, my = (bx0 + bx1) / 2.0, (by0 + by1) / 2.0
    out = []
    for k in range(8):
        a = math.pi * k / 4.0
        lx, ly = mx + rx * math.cos(a), my + ry * math.sin(a)
        dx, dy = rotate(lx, ly, ang)
        out.append((cx + dx, cy + dy))
    return out


def _resolve_fp_pad_idx(lay: Layout, fp: Footprint, p: Pad, fi: int, pi: int) -> tuple[int | None, int | None]:
    """Verify (fi, pi) matches the parsed layout metadata; match by ref/position and pad (number, x, y) if reordered."""
    if not lay.fp_meta:
        return fi, pi
    meta = lay.fp_meta.get(fi)
    if meta and meta[0] == fp.ref and math.hypot(meta[1] - fp.x, meta[2] - fp.y) < 1e-3:
        rfi = fi
    else:
        rfi = next((k for k, v in lay.fp_meta.items()
                    if v[0] == fp.ref and math.hypot(v[1] - fp.x, v[2] - fp.y) < 1e-3), None)
    if rfi is None:
        return None, None
    pmeta = lay.pad_meta.get((rfi, pi))
    if pmeta and pmeta[0] == p.number and math.hypot(pmeta[1] - p.x, pmeta[2] - p.y) < 1e-3:
        return rfi, pi
    # Exact match on number + local coordinates first (disambiguates repeated/split pad numbers)
    rpi = next((j for (k, j), pm in lay.pad_meta.items()
                if k == rfi and pm[0] == p.number and math.hypot(pm[1] - p.x, pm[2] - p.y) < 1e-3), None)
    if rpi is None:
        rpi = next((j for (k, j), pm in lay.pad_meta.items() if k == rfi and pm[0] == p.number), None)
    return rfi, rpi


def resolve_fiducial_pad(lay: Layout, fp: Footprint, p: Pad, fi: int, pi: int) -> str | None:
    """Return 'global', 'local', or None for pad ``(fi, pi)`` using identity-verified layout pad properties."""
    rfi, rpi = _resolve_fp_pad_idx(lay, fp, p, fi, pi)
    if rfi is None or rpi is None:
        return None
    if (rfi, rpi) in lay.fiducial_pads:
        return "global"
    if (rfi, rpi) in lay.local_fiducial_pads:
        return "local"
    return None


def resolve_pad_mask_margin(lay: Layout, fp: Footprint, p: Pad, fi: int, pi: int) -> float | None:
    """Return explicit solder_mask_margin (mm) for pad ``(fi, pi)`` if present on pad, footprint, or board setup."""
    rfi, rpi = _resolve_fp_pad_idx(lay, fp, p, fi, pi)
    if rfi is None or rpi is None:
        return None
    return lay.pad_mask_margin.get((rfi, rpi))


def _zone_covers_point(z: Zone, lay: Layout, layer: str, x: float, y: float,
                       keepouts: list[Keepout]) -> bool:
    """True when zone ``z`` covers board point ``(x, y)`` on ``layer`` (filled copper when present, else outline - keepouts)."""
    zl = _expand_cu_layers(z.layers)
    if "*" not in zl and layer not in zl:
        return False
    if z.has_filled:
        fpolys = z.filled.get(layer, [])
        return bool(fpolys) and _point_in_polygons(x, y, fpolys, even_odd=True)
    if not z.polygons:
        return False
    if not _point_in_polygons(x, y, z.polygons, even_odd=True):
        return False
    return not any(_point_in_polygons(x, y, k.polygons, even_odd=True) for k in keepouts)


def _zone_covers_on_layer(z: Zone, lay: Layout, layer: str, pts: list[tuple[float, float]]) -> bool:
    """True when zone ``z`` has copper on ``layer`` overlapping any sample point in ``pts``."""
    keepouts = [k for k in lay.keepouts if _layers_meet({layer}, k.layers)]
    return any(_zone_covers_point(z, lay, layer, x, y, keepouts) for x, y in pts)


def zone_connection(lay: Layout, board: Board, fi: int, pi: int) -> str | None:
    """How a pad joins a same-net zone it overlaps: 'solid', 'thermal' or 'none'. None when the pad
    overlaps no zone of its own net on any of its copper layers.

    Priority order: pad setting, then footprint setting, then highest-priority zone at each sample point on
    each matching copper layer (including competing foreign-net zones). KiCad's ``thru_hole_only``
    (``ZONE_CONNECTION::THT_THERMAL``) applies thermal relief to through-hole pads and solid connection to SMD pads.
    """
    fp = board.footprints[fi]
    p = fp.pads[pi]
    if not p.net:
        return None
    pl = copper_layers(p)
    if not pl:
        return None
    pts = _pad_sample_points(fp, p)
    same_net = [z for z in lay.zones if z.net == p.net and _layers_meet(pl, z.layers)]
    if not same_net:
        return None
    # Collect all concrete copper layers to evaluate (never drop outer or inner layers on wildcard *.Cu pads)
    if "*" in pl:
        layer_set: set[str] = set(lay.board_cu_layers)
        for z in lay.zones:
            zl = _expand_cu_layers(z.layers)
            layer_set.update(l for l in zl if l != "*")
            layer_set.update(z.filled.keys())
            if "*" in zl:
                layer_set.update(("F.Cu", "B.Cu"))
        for k in lay.keepouts:
            kl = _expand_cu_layers(k.layers)
            layer_set.update(l for l in kl if l != "*")
        eval_layers = sorted(layer_set or {"F.Cu", "B.Cu"})
    else:
        eval_layers = sorted(pl)
    rfi, rpi = _resolve_fp_pad_idx(lay, fp, p, fi, pi)
    override = (lay.pad_zc.get((rfi, rpi)) if rfi is not None and rpi is not None else None) or (
        lay.fp_zc.get(rfi) if rfi is not None else None)
    tht = p.kind == "thru_hole"

    def _eff_mode(z: Zone) -> str:
        m = override or z.connect
        if m == "tht_thermal":
            return "thermal" if tht else "solid"
        return m

    modes: list[str] = []
    halo_pts: list[tuple[float, float]] | None = None
    for layer in eval_layers:
        keepouts = [k for k in lay.keepouts if _layers_meet({layer}, k.layers)]
        cand_zones = [z for z in lay.zones if _layers_meet({layer}, z.layers)]
        if not cand_zones:
            continue
        # Per-sample-point priority resolution across all nets so higher-priority foreign pours displace
        # unfilled same-net pours, and a high-priority thermal zone on one edge never hides a solid zone elsewhere.
        layer_hit_same = False
        for x, y in pts:
            covering = [z for z in cand_zones if _zone_covers_point(z, lay, layer, x, y, keepouts)]
            if not covering:
                continue
            top_prio = max(z.priority for z in covering)
            winners = [z for z in covering if z.priority == top_prio]
            for z in winners:
                if z.net == p.net:
                    layer_hit_same = True
                    modes.append(_eff_mode(z))
        # On refilled zones, a thermal-relief pad sits inside its fill knockout (spokes may pass between sample points):
        # detect filled thermal relief when pad sits inside the zone outline and surrounding halo hits filled copper.
        if not layer_hit_same:
            for z in same_net:
                if not z.has_filled or not z.filled.get(layer) or not z.polygons:
                    continue
                em = _eff_mode(z)
                if em not in ("thermal", "none"):
                    continue
                if any(_point_in_polygons(x, y, z.polygons, even_odd=True)
                       and not any(_point_in_polygons(x, y, k.polygons, even_odd=True) for k in keepouts)
                       for x, y in pts):
                    if halo_pts is None:
                        halo_pts = _pad_halo_points(fp, p)
                    fpolys = z.filled[layer]
                    if any(_point_in_polygons(hx, hy, fpolys, even_odd=True) for hx, hy in halo_pts):
                        modes.append(em)
    if not modes:
        return None
    return "solid" if "solid" in modes else "thermal" if "thermal" in modes else "none"
