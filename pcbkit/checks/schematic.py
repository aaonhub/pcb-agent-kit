"""Top-level KiCad schematic readability and logical-order check (SCH000-SCH008).

Checks hierarchical KiCad schematics (.kicad_sch) against human-readable design practices
("Actually Useful Schematics", Andrew Greenberg; docs/lessons.md Lesson 8):
  - non-overlapping sheet boxes inside page borders and clear of the title block (SCH001, SCH002),
  - real point-to-point wires joining inter-sheet hierarchical pins rather than floating stubs (SCH003, SCH004),
  - consistent sequential sub-sheet pagination and optional --order enforcement (SCH005),
  - left-to-right power flow across power-input -> charger -> regulator stages and power before core (SCH006),
  - guards against cramped auto-packed narrow columns and single-side pin dumps (SCH007),
  - top-level reader aids: rail/reading notes and graphical flow indicators (SCH008).
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re

from ..report import Report
from ..sexp import SexpError, child, children, parse

PAPER_SIZES_MM: dict[str, tuple[float, float]] = {
    "A4": (297.0, 210.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
    "A1": (841.0, 594.0),
    "A0": (1189.0, 841.0),
    "A": (279.4, 215.9),
    "USLetter": (279.4, 215.9),
    "B": (431.8, 279.4),
    "USLedger": (431.8, 279.4),
    "Tabloid": (431.8, 279.4),
    "USLegal": (355.6, 215.9),
}
BORDER_MM = 10.0
TITLE_BLOCK_W_MM = 115.0
TITLE_BLOCK_H_MM = 36.0

_STAGE_POWER_IN = re.compile(r"^(?:power[\s_-]*in|pwr[\s_-]*in|usb[\s_-]*in|dc[\s_-]*in|ac[\s_-]*in|vin|input[\s_-]*power)$", re.I)
_STAGE_CHARGER = re.compile(r"^(?:charger(?:[\s_-]*(?:and|&|\+)[\s_-]*battery)?|charge|battery|batt|bms)$", re.I)
_STAGE_REG = re.compile(r"^(?:reg(?:[\s_-]*\dv\d|\w*)?|regulator(?:s)?|supply(?:[\s_-]*rails?)?|power[\s_-]*rails?|rails|buck|boost|ldo|dcdc)$", re.I)
_STAGE_CORE = re.compile(r"^(?:mcu|cpu|soc|core|controller|processor|esp32\w*|stm32\w*|rp2040|nrf52\w*|fpga)$", re.I)
_READER_AID_TEXT = re.compile(r"\b(?:rail|rails|supply|supplies|how to read|block diagram|overview|power flow)\b", re.I)


def _pt(x: str, y: str) -> tuple[float, float]:
    return (round(float(x), 2), round(float(y), 2))


def _on_ortho_segment(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> bool:
    px, py = p
    ax, ay = a
    bx, by = b
    if abs(ax - bx) <= 0.02 and abs(px - ax) <= 0.02:
        return min(ay, by) - 0.02 <= py <= max(ay, by) + 0.02
    if abs(ay - by) <= 0.02 and abs(py - ay) <= 0.02:
        return min(ax, bx) - 0.02 <= px <= max(ax, bx) + 0.02
    return False


def _paper_size(tree: list) -> tuple[float, float]:
    p = child(tree, "paper")
    if not p or len(p) < 2:
        return PAPER_SIZES_MM["A4"]
    kind = str(p[1])
    if kind == "User" and len(p) >= 4:
        try:
            w, h = float(p[2]), float(p[3])
            if w > 0 and h > 0:
                return (w, h)
        except ValueError:
            return PAPER_SIZES_MM["A4"]
    w, h = PAPER_SIZES_MM.get(kind, PAPER_SIZES_MM["A4"])
    if any(str(tok).lower() == "portrait" for tok in p[2:]):
        w, h = min(w, h), max(w, h)
    return (w, h)


def _pin_side(px: float, py: float, x: float, y: float, w: float, h: float) -> str:
    dists = {
        "L": abs(px - x),
        "R": abs(px - (x + w)),
        "T": abs(py - y),
        "B": abs(py - (y + h)),
    }
    return min(dists, key=dists.get)


def _extract_root(tree: list):
    sheets: list[dict] = []
    for sh in children(tree, "sheet"):
        props = {str(p[1]): str(p[2]) for p in children(sh, "property") if len(p) >= 3}
        at = child(sh, "at")
        sz = child(sh, "size")
        if not at or len(at) < 3 or not sz or len(sz) < 3:
            raise SexpError(f"sheet {props.get('Sheetname', '?')!r} missing (at ...) or (size ...)")
        x, y = float(at[1]), float(at[2])
        w, h = float(sz[1]), float(sz[2])

        page_num: int | None = None
        inst = child(sh, "instances")
        if inst:
            proj = child(inst, "project")
            if proj:
                path_el = child(proj, "path")
                if path_el:
                    pg = child(path_el, "page")
                    if pg and len(pg) >= 2:
                        try:
                            page_num = int(str(pg[1]))
                        except ValueError:
                            page_num = None

        pins: dict[str, tuple[tuple[float, float], str]] = {}
        for p in children(sh, "pin"):
            if len(p) < 2:
                continue
            pat = child(p, "at")
            if not pat or len(pat) < 3:
                continue
            pt = _pt(str(pat[1]), str(pat[2]))
            side = _pin_side(pt[0], pt[1], x, y, w, h)
            pins[str(p[1])] = (pt, side)

        sheets.append({
            "name": props.get("Sheetname", ""),
            "file": props.get("Sheetfile", ""),
            "page": page_num,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "pins": pins,
        })

    wires: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for w_el in children(tree, "wire"):
        pts_el = child(w_el, "pts")
        if not pts_el:
            continue
        xys = list(children(pts_el, "xy"))
        if len(xys) >= 2 and len(xys[0]) >= 3 and len(xys[1]) >= 3:
            wires.append((_pt(str(xys[0][1]), str(xys[0][2])), _pt(str(xys[1][1]), str(xys[1][2]))))

    texts = [str(t[1]) for t in children(tree, "text") if len(t) >= 2 and isinstance(t[1], str)]
    polylines = list(children(tree, "polyline"))
    return sheets, wires, texts, polylines


def _classify_stage(name: str) -> str | None:
    s = name.strip()
    if _STAGE_POWER_IN.match(s):
        return "power-in"
    if _STAGE_CHARGER.match(s):
        return "charger"
    if _STAGE_REG.match(s):
        return "reg"
    if _STAGE_CORE.match(s):
        return "core"
    return None


def run(sch_path: str, expected_order: list[str] | None = None) -> Report:
    """Check top-level KiCad schematic layout, sheet order, inter-sheet wiring, and reader aids."""
    rep = Report("schematic")
    p = Path(sch_path)
    if not p.is_file():
        rep.could_not_run = True
        rep.add("SCH000", "error", f"schematic file not found: {p}")
        return rep

    try:
        raw = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        rep.could_not_run = True
        rep.add("SCH000", "error", f"cannot read schematic {p.name}: {exc}")
        return rep

    try:
        tree = parse(raw)
        if not tree or tree[0] != "kicad_sch":
            raise SexpError("root expression is not (kicad_sch ...)")
        page_w, page_h = _paper_size(tree)
        sheets, wires, texts, polylines = _extract_root(tree)
    except (SexpError, ValueError) as exc:
        rep.could_not_run = True
        rep.add("SCH000", "error", f"malformed KiCad schematic {p.name}: {exc}")
        return rep

    rep.summary = {
        "file": p.name,
        "paper_mm": f"{page_w:.1f} x {page_h:.1f}",
        "sheets": len(sheets),
        "wires": len(wires),
    }

    if not sheets:
        if expected_order:
            rep.add(
                "SCH005", "error",
                f"expected hierarchical sheet order {expected_order}, but {p.name} has no sub-sheets",
                hint="Pass the top-level root .kicad_sch or omit --order for a flat single-sheet schematic.",
            )
        else:
            rep.add("SCH008", "info", "single-sheet schematic (no hierarchical sub-sheets to order)")
        return rep

    # SCH001: Overlapping sheet boxes
    for i, a in enumerate(sheets):
        for b in sheets[i + 1:]:
            if not (a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"]
                    or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"]):
                rep.add(
                    "SCH001", "error",
                    f"sheet boxes {a['name']!r} and {b['name']!r} overlap on Page 1",
                    ref=f"{a['name']},{b['name']}",
                    hint="Separate top-level sheet boxes cleanly on the grid so sheet names and pins remain legible.",
                )

    # SCH002: Printable border & title-block clearance
    tb_x = page_w - BORDER_MM - TITLE_BLOCK_W_MM
    tb_y = page_h - BORDER_MM - TITLE_BLOCK_H_MM
    for s in sheets:
        x0, y0, x1, y1 = s["x"], s["y"], s["x"] + s["w"], s["y"] + s["h"]
        if x0 < BORDER_MM - 0.1 or x1 > page_w - BORDER_MM + 0.1 or y0 < BORDER_MM - 0.1 or y1 > page_h - BORDER_MM + 0.1:
            rep.add(
                "SCH002", "error",
                f"sheet {s['name']!r} ({x0:.1f},{y0:.1f})-({x1:.1f},{y1:.1f}) extends outside page borders",
                ref=s["name"],
                hint=f"Keep all sheet boxes inside ({BORDER_MM:.0f}..{page_w - BORDER_MM:.0f}, "
                     f"{BORDER_MM:.0f}..{page_h - BORDER_MM:.0f}) mm.",
            )
        elif x1 > tb_x and y1 > tb_y:
            rep.add(
                "SCH002", "error",
                f"sheet {s['name']!r} ({x0:.1f},{y0:.1f})-({x1:.1f},{y1:.1f}) overlaps the bottom-right title block",
                ref=s["name"],
                hint="Move the sheet box clear of the title block so schematic metadata stays readable.",
            )

    # SCH003 / SCH004: Real inter-sheet wire connectivity on Page 1 (no floating stub labels, no cross-net shorts)
    net_pins: dict[str, list[tuple[str, tuple[float, float]]]] = defaultdict(list)
    all_nodes: set[tuple[float, float]] = set()
    for s in sheets:
        for pname, (pt, _side) in s["pins"].items():
            net_pins[pname].append((s["name"], pt))
            all_nodes.add(pt)
    for a, b in wires:
        all_nodes.add(a)
        all_nodes.add(b)

    parent: dict[tuple[float, float], tuple[float, float]] = {}

    def find_root(pt: tuple[float, float]) -> tuple[float, float]:
        while parent.get(pt, pt) != pt:
            parent[pt] = parent.get(parent[pt], parent[pt])
            pt = parent[pt]
        return pt

    def union(a: tuple[float, float], b: tuple[float, float]) -> None:
        ra, rb = find_root(a), find_root(b)
        if ra != rb:
            parent[ra] = rb

    for a, b in wires:
        union(a, b)
        for node in all_nodes:
            if node != a and node != b and _on_ortho_segment(node, a, b):
                union(a, node)

    net_roots: dict[str, tuple[float, float]] = {}
    for net, entries in sorted(net_pins.items()):
        if len(entries) < 2:
            continue
        roots = {find_root(pt) for _, pt in entries}
        if len(roots) != 1:
            names = [sn for sn, _ in entries]
            rep.add(
                "SCH003", "error",
                f"inter-sheet net {net!r} across {names} is disconnected on Page 1 ({len(roots)} wire islands)",
                net=net,
                hint="Wire hierarchical sheet pins point-to-point on Page 1 instead of using disconnected stubs and net labels.",
            )
        else:
            r = next(iter(roots))
            for other_net, other_r in net_roots.items():
                if other_r == r:
                    rep.add(
                        "SCH004", "error",
                        f"Page 1 wires short distinct inter-sheet nets {other_net!r} and {net!r}",
                        net=f"{other_net},{net}",
                        hint="Separate the two routes so distinct inter-sheet sheet pins do not share a connected wire path.",
                    )
            net_roots[net] = r

    # SCH005: Sub-sheet pagination and explicit --order check
    pages_present = [s["page"] for s in sheets if s["page"] is not None]
    if pages_present:
        if len(pages_present) != len(sheets):
            missing_pg = [s["name"] for s in sheets if s["page"] is None]
            rep.add(
                "SCH005", "error",
                f"sub-sheet(s) missing page number instances: {missing_pg}",
                hint="Assign sequential page numbers 2..N to every sub-sheet on Page 1.",
            )
        elif sorted(pages_present) != list(range(2, 2 + len(sheets))):
            rep.add(
                "SCH005", "error",
                f"sub-sheet page numbers {pages_present} are not sequential 2..{len(sheets) + 1}",
                hint="Renumber sub-sheets sequentially from page 2 in logical reading order.",
            )

    if expected_order:
        doc_names = [s["name"] for s in sheets]
        if doc_names != expected_order:
            rep.add(
                "SCH005", "error",
                f"sheet declaration order {doc_names} != expected order {expected_order}",
                hint="Emit hierarchical sheets in logical reading order (power -> core -> peripherals -> test).",
            )
        if len(pages_present) == len(sheets):
            by_page = [s["name"] for s in sorted(sheets, key=lambda s: s["page"])]
            if by_page != expected_order:
                rep.add(
                    "SCH005", "error",
                    f"sheet page-number order {by_page} != expected order {expected_order}",
                    hint="Keep page numbers aligned with the expected logical reading order.",
                )

    # SCH006: Power-chain left-to-right spatial flow & power-before-core ordering
    stages: dict[str, dict] = {}
    for s in sheets:
        st = _classify_stage(s["name"])
        if st and st not in stages:
            stages[st] = s

    for left_k, right_k in (("power-in", "charger"), ("charger", "reg"), ("power-in", "reg")):
        if left_k in stages and right_k in stages:
            a, b = stages[left_k], stages[right_k]
            ca, cb = a["x"] + a["w"] / 2.0, b["x"] + b["w"] / 2.0
            if not (a["x"] < b["x"] and ca < cb):
                rep.add(
                    "SCH006", "error",
                    f"power chain does not flow left to right: {a['name']!r} (x={a['x']:.1f}) is not left of {b['name']!r} (x={b['x']:.1f})",
                    ref=f"{a['name']},{b['name']}",
                    hint="Arrange power stages left to right across the top of Page 1 (power input -> charger -> regulators).",
                )

    if "power-in" in stages and "core" in stages:
        pin_s, core_s = stages["power-in"], stages["core"]
        if pin_s["page"] is not None and core_s["page"] is not None and pin_s["page"] > core_s["page"]:
            rep.add(
                "SCH006", "error",
                f"power input sheet {pin_s['name']!r} (page {pin_s['page']}) appears after core sheet {core_s['name']!r} (page {core_s['page']})",
                ref=pin_s["name"],
                hint="Order power input and supply sheets before the MCU/core sheet so energy flow reads front to back.",
            )
        if pin_s["y"] > core_s["y"] + 1.0:
            rep.add(
                "SCH006", "error",
                f"power input sheet {pin_s['name']!r} (y={pin_s['y']:.1f}) sits below core sheet {core_s['name']!r} (y={core_s['y']:.1f})",
                ref=pin_s["name"],
                hint="Place the power input chain along the top row above the MCU and peripheral blocks.",
            )

    # SCH007: Cramped narrow-column shelf-pack or single-side pin dump
    if len(sheets) >= 4:
        usable_w = max(page_w - 2.0 * BORDER_MM, 1.0)
        span_x = max(s["x"] + s["w"] for s in sheets) - min(s["x"] for s in sheets)
        if span_x < 0.40 * usable_w:
            rep.add(
                "SCH007", "warning",
                f"{len(sheets)} top-level sheets are cramped into {span_x:.1f} mm (< 40% of {usable_w:.0f} mm usable page width)",
                hint="Spread blocks across the page as a left-to-right block diagram instead of packing narrow vertical columns.",
            )
        sheets_with_pins = [s for s in sheets if s["pins"]]
        if len(sheets_with_pins) >= 4:
            all_sides = {side for s in sheets_with_pins for (_pt_xy, side) in s["pins"].values()}
            if len(all_sides) == 1:
                only_side = next(iter(all_sides))
                rep.add(
                    "SCH007", "warning",
                    f"all {len(sheets_with_pins)} sheets place every hierarchical pin on side {only_side!r} only",
                    hint="Place sheet pins on the facing edges of connected blocks (inputs left/top, outputs right/bottom).",
                )

    # SCH008: Top-level reader aids on multi-sheet diagrams
    if len(sheets) >= 2:
        joined = "\n".join(texts)
        if not _READER_AID_TEXT.search(joined):
            rep.add(
                "SCH008", "warning",
                "Page 1 has no top-level block-diagram title, reading guide, or supply-rail summary text",
                hint="Add a short block-diagram header, how-to-read note, and min/typ/max supply rail table on Page 1.",
            )
        if not polylines:
            rep.add(
                "SCH008", "warning",
                "Page 1 has no graphical flow lines or power-rail arrows",
                hint="Draw directional arrows between power blocks for global supply rails so energy flow is visible at a glance.",
            )

    return rep
