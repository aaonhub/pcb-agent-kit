"""BOM / CPL (pick-and-place) / board consistency for factory or hand assembly.

Reads JLCPCB-style BOM and CPL CSVs, KiCad position CSVs and most generic layouts
(column names are matched loosely). Compares them with the board so that:

* the set of fitted parts is identical in the BOM, the CPL and the board,
* DNP parts are absent from both assembly files,
* values, chip sizes, sides and positions agree,
* every polarized part's rotation lands on a review list (library zero angles differ between tools).

Check ids:

* BOM001 designator listed twice in the BOM; BOM002 BOM and board sets differ (or BOM is empty); BOM003 DNP part in the BOM;
  BOM004 no supplier code or MPN; BOM005 value differs from the board (error; warning on blank cell or unparseable text-only diff);
  BOM006 package differs (error on chip size; warning on blank cell or non-chip text mismatch);
  BOM007 one supplier code or MPN used for different values, sizes, part classes, or conflicting MPNs; BOM008 quantity differs from the
  designator count; BOM009 supplier code or MPN differs from (or drops) the board's own field.
* BOM010 (warning) quantity is blank or not a non-negative whole number.
* BOM011 (error) unannotated or malformed designator ('REF**', 'U?', no letter prefix, no number) in the BOM or on the board. Board-only footprints in neither file are skipped.
* BOM012 (error) the same designator on two board footprints.
* CPL001 designator placed twice; CPL002 BOM and CPL sets differ (parts intentionally excluded from BOM or pos on the board are respected); CPL003 DNP or unknown part in the CPL;
  CPL004 position far from the board (error for passives, critical/polarized parts, >4-pad parts, or >1 mm; warning for pad-centre match on critical parts or other parts within 1 mm);
  CPL005 wrong side; CPL006 rotation not a multiple of 90 degrees away from the board, or a quarter turn on a symmetric two-pad part;
  CPL007 polarized/asymmetric parts to check in the vendor's preview.
* CPL008 (error) unannotated or malformed designator in the CPL.
* CPL009 (warning) a CPL column is missing, or a value in it cannot be parsed, so a check was skipped.
* CPL010 (warning) unknown layer text (not top/bottom/T/B/F.Cu/B.Cu/TopLayer/BottomLayer).
* CPL011 (warning) the inferred CPL-to-board transform has a global offset (> max(pos_tol, 0.01 mm)) or top/bottom sides use inconsistent transforms.
* CPL012 (warning) bottom-side rotations: the convention differs between tools, check them in the preview.
* BOM013 / CPL013 (error) file not readable (could not run, exit 2): missing file, not valid UTF-8,
  malformed CSV, a row wider than the header, duplicate/conflicting alias columns, incompatible header unit, no designator column. BOM013 also
  covers a board file that cannot be read.
* BOM014 (warning) the BOM has no value / package column, or no board file was given to compare against. BOM015 (error) part excluded from the BOM is in the BOM.
* BOM016 (error) invalid position tolerance, or neither a BOM nor a CPL given (could not run).
* CPL014 (error) part excluded from position files is in the CPL. CPL015 (error) fitted part has no placement.
* CPL016 (warning) position not fully verified (no board, under 3 points on a side, collinear/symmetric fit, or large tolerance).
* CPL017 (error) the bottom-side rotation convention is not the same for every part.
* CPL018 (warning) the CPL's own value or package text differs from the board or BOM (a stale placement file).

Value comparison: R, RN, RP, RA, C, CP, L and FB values compare numerically (units and voltage rating included);
every other part compares normalized text (case-insensitive, whitespace collapsed), because
1N5817 and 1N5819 or 78L05 and 78L33 are different parts.
"""
from __future__ import annotations

import csv
import io
import math
import re
import statistics
from pathlib import Path

from ..board import Board, load_board, rotate
from ..report import Report
from ..values import chip_size, same_value

COLS = {
    "ref": ["designator", "designators", "reference", "references", "ref", "refs", "refdes", "part designator"],
    "value": ["comment", "value", "val", "values"],
    "footprint": ["footprint", "package", "pattern", "case"],
    "lcsc": ["lcsc part #", "lcsc part", "lcsc", "jlcpcb part #", "jlcpcb part", "lcsc#", "supplier part", "lcsc part number"],
    "mpn": ["mpn", "manufacturer part number", "manufacturer_part_number", "part number", "mfr part #", "mfr. part #"],
    "qty": ["quantity", "qty"],
    "x": ["mid x", "posx", "pos x", "center-x(mm)", "x", "center x", "ref x"],
    "y": ["mid y", "posy", "pos y", "center-y(mm)", "y", "center y", "ref y"],
    "layer": ["layer", "side", "tb"],
    "rot": ["rotation", "rot", "angle"],
}

# Prefixes that are checklist items in the placement preview. FB (ferrite bead) is symmetric and not listed.
# Switches (SW, S, BTN) are listed only when the footprint is asymmetric (see _ASYMMETRIC_SWITCH).
# RN/RP/RA are resistor arrays (pin 1 matters); an L with more than two pads is a coupled inductor / common-mode choke.
POLARIZED_PREFIX = {"D", "DZ", "ZD", "LED", "Q", "U", "IC", "J", "P", "X", "Y", "BT", "CN", "K", "M", "MK",
                    "TVS", "ESD", "BZ", "LS", "SPK", "RN", "RP", "RA", "CP"}
POLARIZED_FOOTPRINT = re.compile(r"CP_|Elec|Tantal|_Pol|Polar|LED|Diode|SOD|SOT|SMA|SMB|SMC|QFN|QFP|DFN|SOIC|SSOP|TSSOP|BGA|USB|JST|Crystal|Oscillator", re.I)
_POLARIZED_CAP = re.compile(
    r"CP_|Elec|Tant|Alum|Niobium|Supercap|EDLC|_Pol|Polar|POSCAP|OS-?CON|Polymer|Radial|"
    r"EIA-\d{4}|Case[-_]?[A-E](?![A-Za-z])|CAP[-_]SMD_L\d|CAP_D\d|"
    r"(?<!\d)(?:3216-18|3528|6032-28|7343)(?!\d|Metric)",
    re.I,
)
_ASYMMETRIC_SWITCH = re.compile(r"SPDT|SP3T|DPDT|Slide|Rotary|Toggle|Encoder|Joystick|DIP|Tactile.*(Right|Angle)", re.I)
_SYMMETRIC_PREFIX = ("R", "L", "F", "FB", "TP", "JP", "H", "MH", "FID", "NT")
_NUMERIC_PREFIX = {"R", "RN", "RP", "RA", "C", "CP", "L", "FB"}
# Two-pad parts known to be symmetric (besides _SYMMETRIC_PREFIX, C and switches): any other prefix is listed.
_KNOWN_PREFIX = {"RV", "VR", "NTC", "PTC", "TH", "FL", "XL"}
# Part classes for BOM007: distinct prefixes stay distinct so e.g. L vs FB, C vs CP, D vs F never share a code.
_CODE_CLASS = {"R": "R", "RN": "RN", "RP": "RN", "RA": "RN", "C": "C", "CP": "CP", "L": "L", "FB": "FB"}
# Two-pad parts that a quarter turn puts across their pads (CPL006): symmetric passives and two-pad diodes (drawn horizontally at 0°).
_TWO_PAD_QUARTER = {"R", "C", "L", "FB", "F", "PTC", "NTC", "RV", "VR", "TH", "FL", "XL", "JP", "NT", "D", "LED", "TVS", "ESD"}
_NO_CODE = {"", "~", "-", "--", "?", "N/A", "NA", "TBD", "NONE", "NULL"}
# Parts whose placement error is never a "deliberate centroid correction": ICs, connectors, crystals, transistors, polarized/active parts.
_CRITICAL_PREFIX = {"U", "IC", "J", "P", "CN", "X", "Y", "Q", "K", "RN", "RP", "RA",
                    "D", "DZ", "ZD", "LED", "TVS", "ESD", "CP", "F", "SW", "S", "BTN",
                    "BT", "MK", "M", "BZ", "LS", "SPK", "T", "TR", "PS", "MOD", "REG", "NTC", "PTC", "XTAL", "MIC"}
_FIDUCIAL_PREFIX = {"FID", "FD", "MH", "H", "MP", "TP"}
_FIDUCIAL_FP = re.compile(r"fiducial|tooling|mounting|testpoint|tp_", re.I)
_CRITICAL_OFFSET = 1.0  # mm: beyond this any non-passive is wrong, whatever the centroid convention
_CENTROID_SLACK = 1.0  # mm: a pad-centre alternative is silently accepted only for small parts whose centre is this close
_MAX_LISTED = 30


def _code(text: str | None) -> str:
    """A supplier / manufacturer part code, or '' for the usual placeholders ('~', '-', 'N/A', 'TBD')."""
    t = (text or "").strip()
    return "" if t.upper() in _NO_CODE else t


def _norm_text(text: str | None) -> str:
    return " ".join(str(text or "").lower().split())


def _unannotated(ref: str) -> bool:
    """Reject 'U?', 'REF**', bare numbers ('0402'), '#PWR01', unsplit lists ('R1, R2'), or unexpanded ranges."""
    return not bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*\d[A-Za-z0-9_]*", ref or ""))


def _norm_header(h: str) -> str:
    """'Mid_X' / 'Mid X (mm)' / 'LCSC_Part' / 'Qty.' -> 'mid x' / 'mid x' / 'lcsc part' / 'qty'."""
    h = h.replace("\ufeff", "").strip().lower()
    h = re.sub(r"\s*\((?:mm|mils?|in|inch(?:es)?|deg|degrees?|°)\)\s*$", "", h)
    h = re.sub(r"[_\-]+", " ", h)
    return " ".join(h.split()).rstrip(".").strip()


def _find_col(header: list[str], kind: str) -> int | None:
    norm = [_norm_header(h) for h in header]
    aliases = set(COLS[kind])
    matches = [i for i, n in enumerate(norm) if n in aliases]
    if len(matches) > 1 and kind in ("x", "y"):
        # EasyEDA / Altium CPL files include both Mid X/Y and Ref X/Y: prefer body-centre Mid/Center/Pos over Ref.
        non_ref = [i for i in matches if norm[i] != f"ref {kind}"]
        if len(non_ref) == 1:
            return non_ref[0]
    if len(matches) > 1:
        names = [header[i] for i in matches]
        raise TableError(f"multiple {kind} columns {names} in header {header}; keep one and re-export", "csv")
    return matches[0] if matches else None


def _header_unit(header: list[str], col: int | None, kind: str = "len") -> float:
    """Scale to mm for unit-less cells under a header such as 'Mid X (mil)' or 'PosX (in)'.
    Rejects incompatible units such as 'Mid X (deg)' or 'Rotation (mm)'."""
    if col is None:
        return 1.0
    raw = header[col].strip().lower()
    m = re.search(r"\((mm|mils?|in|inch(?:es)?|deg|degrees?|°)\)\s*$", raw)
    if not m:
        return 1.0
    unit = m.group(1)
    is_angle = unit in ("deg", "degree", "degrees", "°")
    if kind == "len" and is_angle:
        raise TableError(f"column {header[col]!r} specifies an angle unit for a position column", "csv")
    if kind == "rot" and not is_angle:
        raise TableError(f"column {header[col]!r} specifies a length unit for a rotation column", "csv")
    return {"mil": 0.0254, "mils": 0.0254, "in": 25.4, "inch": 25.4, "inches": 25.4}.get(unit, 1.0)


class TableError(Exception):
    """A BOM/CPL file that cannot be decoded (``kind='encoding'``) or parsed as CSV (``kind='csv'``)."""

    def __init__(self, message: str, kind: str):
        super().__init__(message)
        self.kind = kind


def _read_table_with_lines(path: str | Path) -> tuple[list[str], list[tuple[int, list[str]]]]:
    try:
        raw = Path(path).read_bytes()
    except OSError as e:
        raise TableError(f"{path}: cannot be read ({e.strerror or e})", "csv") from e
    try:
        text = raw.decode("utf-8-sig")  # strict: a replaced character could hide a changed value
    except UnicodeDecodeError as e:
        raise TableError(f"{path}: not valid UTF-8 (byte {e.start}); re-export the file as UTF-8", "encoding") from e
    sample = text[:4096]
    try:  # only the delimiter is guessed: a guessed quote character turns apostrophes or inch marks into quotes
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        delimiter = ","
    numbered: list[tuple[int, list[str]]] = []
    try:
        reader = csv.reader(io.StringIO(text), delimiter=delimiter, quotechar='"', doublequote=True, strict=True)
        while True:
            start_line = reader.line_num + 1
            try:
                r = next(reader)
            except StopIteration:
                break
            if any(c.strip() for c in r):
                numbered.append((start_line, r))
    except csv.Error as e:
        raise TableError(f"{path}: cannot be read as CSV ({e})", "csv") from e
    if not numbered:
        return [], []
    header = numbered[0][1]
    data_rows = numbered[1:]
    for line_no, r in data_rows:
        if len(r) > len(header):
            raise TableError(f"{path}: data row at line {line_no} has {len(r)} cells but the header has {len(header)} "
                             "(an unquoted comma shifts every later column); quote the field and re-export", "csv")
    return header, data_rows


def read_table(path: str | Path) -> tuple[list[str], list[list[str]]]:
    header, numbered = _read_table_with_lines(path)
    return header, [r for _, r in numbered]


def expand_refs(text: str) -> list[str]:
    """'R1, R2 R5-R7' -> ['R1','R2','R5','R6','R7']."""
    out = []
    max_total = 20000
    for tok in re.split(r"[,\s;]+", text.strip()):
        if not tok:
            continue
        m = re.match(r"^([A-Za-z_]+)(\d{1,9})[-\u2013](?:\1)?(\d{1,9})$", tok)
        if m and int(m.group(3)) >= int(m.group(2)) and int(m.group(3)) - int(m.group(2)) < 5000:
            span = int(m.group(3)) - int(m.group(2)) + 1
            if len(out) + span > max_total:
                out.append(tok)
                continue
            width = len(m.group(2)) if m.group(2).startswith("0") else 0  # R001-R003 keeps its zero padding
            out += [f"{m.group(1)}{i:0{width}d}" for i in range(int(m.group(2)), int(m.group(3)) + 1)]
        else:
            out.append(tok)
    return out


def _prefix(ref: str) -> str:
    m = re.match(r"^[A-Za-z_]+", ref)
    return m.group(0).upper() if m else ""


def _base_prefix(ref: str) -> str:
    p = _prefix(ref)
    return p.split("_", 1)[0] if "_" in p else p


def is_polarized(ref: str, footprint: str, value: str = "", npads: int | None = None,
                 pad_names: set[str] | None = None, extra: str = "") -> bool:
    """True for parts whose orientation must be checked in the placement preview (a manual checklist).

    Fails closed for unknown prefixes and any part with more than two physical electrical copper pads (coupled
    inductors, 4-pad tactile switches numbered 1,1,2,2, 3-pad jumpers, modules, optocouplers). Generic ``C``-prefixed
    two-pad capacitors with generic package names and numeric pads ``1``/``2`` are checked by polarized-capacitor
    keywords in footprint, value, and BOM metadata (see docs/checks.md Known limitations for unmarked tantalum/elec
    capacitors). Without a board (``npads is None``), switches and jumpers are listed conservatively.
    """
    p = _prefix(ref)
    bp = _base_prefix(ref)
    if npads is not None and npads > 2:
        return True
    if pad_names and ({x.strip().upper() for x in pad_names} & {"+", "-", "A", "K", "ANODE", "CATHODE"}):
        return True
    if p in ("SW", "S", "BTN") or bp in ("SW", "S", "BTN"):
        if npads is None:
            if re.search(r"(?<![A-Za-z0-9])(?:1P1T|2[-_]?pin)(?![A-Za-z0-9])", footprint or "", re.I):
                return bool(_ASYMMETRIC_SWITCH.search(footprint or "")) or bool(POLARIZED_FOOTPRINT.search(footprint or ""))
            return True
        return bool(_ASYMMETRIC_SWITCH.search(footprint or "")) or bool(POLARIZED_FOOTPRINT.search(footprint or ""))
    if (p == "JP" or bp == "JP") and npads is None:
        return True
    if p in _SYMMETRIC_PREFIX or bp in _SYMMETRIC_PREFIX:
        return False
    if p == "C" or bp == "C":
        return bool(_POLARIZED_CAP.search(f"{footprint or ''} {value or ''} {extra or ''}"))
    return (p in POLARIZED_PREFIX or bp in POLARIZED_PREFIX
            or (p not in _KNOWN_PREFIX and bp not in _KNOWN_PREFIX)
            or bool(POLARIZED_FOOTPRINT.search(footprint or "")))


def load_bom(path: str | Path, report: Report) -> dict[str, dict]:
    header, rows = _read_table_with_lines(path)
    ci = {k: _find_col(header, k) for k in ("ref", "value", "footprint", "lcsc", "mpn", "qty")}
    if ci["ref"] is None:
        raise TableError(f"{path}: no designator column in header {header}", "csv")
    for k, label in (("value", "value"), ("footprint", "package / footprint")):
        if ci[k] is None:
            report.add("BOM014", "warning", f"the BOM has no {label} column, so the {label} comparison was skipped",
                       hint=f"Header found: {header}")
    parts: dict[str, dict] = {}
    for n, r in rows:
        get = lambda k: (r[ci[k]].strip() if ci[k] is not None and ci[k] < len(r) else "")
        refs = expand_refs(get("ref"))
        qty = get("qty")
        if not refs:
            report.add("BOM011", "error", f"line {n}: empty designator field",
                       hint="A BOM row without designators cannot be matched to the board.")
        if ci["qty"] is not None and refs:
            if not qty:
                report.add("BOM010", "warning", f"line {n}: quantity is blank",
                           hint="The quantity cannot be checked against the designator count.")
            elif not re.fullmatch(r"\+?\d{1,9}(?:\.0*)?", qty):  # exact grammar: 1.00000000000000001 is not 1
                report.add("BOM010", "warning", f"line {n}: quantity {qty!r} is not a non-negative whole number",
                           hint="The quantity cannot be checked against the designator count.")
            elif int(qty.split(".")[0]) != len(refs):
                report.add("BOM008", "error", f"line {n}: quantity {qty} but {len(refs)} designators",
                           hint="Quantity must equal the designator count for one board.")
        for ref in refs:
            if _unannotated(ref):
                report.add("BOM011", "error", f"line {n}: unannotated designator {ref!r}", ref=ref,
                           hint="Annotate the schematic and re-export.")
            if ref in parts:
                report.add("BOM001", "error", f"designator listed twice in the BOM (lines {parts[ref]['line']} and {n})",
                           ref=ref)
            parts[ref] = {"value": get("value"), "footprint": get("footprint"), "lcsc": _code(get("lcsc")),
                          "mpn": _code(get("mpn")), "line": n,
                          "has_value": ci["value"] is not None, "has_footprint": ci["footprint"] is not None,
                          "has_lcsc": ci["lcsc"] is not None, "has_mpn": ci["mpn"] is not None}
    return parts


_LAYERS = {
    "top": "top", "t": "top", "f": "top", "f.cu": "top", "fcu": "top", "toplayer": "top", "front": "top",
    "bottom": "bottom", "bot": "bottom", "b": "bottom", "b.cu": "bottom", "bcu": "bottom",
    "bottomlayer": "bottom", "back": "bottom",
}
_CPL_NUM = re.compile(
    r"^\s*([+-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?|[.,]\d+))\s*(mm|mils?|in|inch(?:es)?|deg|degrees?|°)?\s*$",
    re.IGNORECASE,
)


_AMBIGUOUS_COMMA = re.compile(r"^[+-]?[1-9]\d{0,2},\d{3}$")  # '1,250': ambiguous; '0,125': unambiguous decimal comma


def _decimal_mark(cells: list[str], kind: str = "len") -> str | None:
    """'.' or ',' when the file's other dimensionally valid numbers settle the decimal mark, else None."""
    dot = comma = False
    for t in cells:
        m = _CPL_NUM.match(t or "")
        if not m:
            continue
        unit = (m.group(2) or "").lower()
        if kind == "rot" and unit not in ("", "deg", "degree", "degrees", "°"):
            continue
        if kind == "len" and unit not in ("", "mm", "mil", "mils", "in", "inch", "inches"):
            continue
        num = m.group(1)
        if "." in num or num.count(",") > 1:
            dot = True
        elif "," in num and not _AMBIGUOUS_COMMA.match(num):
            comma = True
    return "." if dot and not comma else "," if comma and not dot else None


def _cpl_number(text: str, kind: str, scale: float = 1.0, decimal: str | None = ",") -> float | None:
    """Number with an optional unit. kind 'len': mm (default), mil, in. kind 'rot': deg, degrees, °.

    ``scale`` converts a unit-less length (from a header such as 'Mid X (mil)'). ``decimal`` is the file's decimal
    mark for the ambiguous '1,250' form; None means the file does not settle it, so the value is not read."""
    m = _CPL_NUM.match(text or "")
    if not m:
        return None
    num, unit = m.group(1), (m.group(2) or "").lower()
    if _AMBIGUOUS_COMMA.match(num):
        if decimal is None:
            return None
        num = num.replace(",", "") if decimal == "." else num.replace(",", ".")
    # '1,250.00' and '1,250,000' have thousands separators; '25,40' has a decimal comma
    num = num.replace(",", "") if "." in num or num.count(",") > 1 else num.replace(",", ".")
    try:
        v = float(num)
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    if kind == "rot":
        return v if unit in ("", "deg", "degree", "degrees", "°") else None
    scale = {"": scale, "mm": 1.0, "mil": 0.0254, "mils": 0.0254, "in": 25.4, "inch": 25.4, "inches": 25.4}.get(unit)
    if scale is None:
        return None
    v *= scale
    if not math.isfinite(v) or abs(v) > 1e12:
        return None
    return v


def load_cpl(path: str | Path, report: Report) -> dict[str, dict]:
    header, rows = _read_table_with_lines(path)
    ci = {k: _find_col(header, k) for k in ("ref", "value", "footprint", "x", "y", "layer", "rot")}
    if ci["ref"] is None:
        raise TableError(f"{path}: no designator column in header {header}", "csv")
    scale = {k: _header_unit(header, ci[k], "len") for k in ("x", "y")}
    _header_unit(header, ci["rot"], "rot")
    # Infer decimal mark for coordinates and rotations independently using dimensionally valid cells only.
    xy_cells = [r[ci[k]] for _, r in rows for k in ("x", "y") if ci[k] is not None and ci[k] < len(r)]
    rot_cells = [r[ci["rot"]] for _, r in rows if ci["rot"] is not None and ci["rot"] < len(r)]
    decimal_xy = _decimal_mark(xy_cells, "len")
    decimal_rot = _decimal_mark(rot_cells, "rot")
    for k, label in (("x", "x position"), ("y", "y position"), ("layer", "layer / side"), ("rot", "rotation")):
        if ci[k] is None:
            report.add("CPL009", "warning", f"the CPL has no {label} column, so the checks that use it were skipped",
                       hint=f"Header found: {header}")
    out: dict[str, dict] = {}
    for n, r in rows:
        get = lambda k: (r[ci[k]].strip() if ci[k] is not None and ci[k] < len(r) else "")
        ref = get("ref")
        if not ref:
            report.add("CPL008", "error", f"line {n}: empty designator field in the CPL",
                       hint="A placement without a designator cannot be matched to the board.")
            continue
        if _unannotated(ref):
            report.add("CPL008", "error", f"line {n}: unannotated designator {ref!r} in the CPL", ref=ref)

        def num(k, kind):
            if ci[k] is None:
                return None
            dec = decimal_rot if kind == "rot" else decimal_xy
            raw_cell = get(k)
            v = _cpl_number(raw_cell, kind, scale.get(k, 1.0), dec)
            if v is None:
                m_cell = _CPL_NUM.match(raw_cell)
                amb_num = bool(m_cell and _AMBIGUOUS_COMMA.match(m_cell.group(1)))
                why = (" (the comma could be a decimal or a thousands separator)"
                       if dec is None and amb_num else "")
                report.add("CPL009", "warning", f"line {n}: cannot read {k} {raw_cell!r}{why}; checks that use it are skipped "
                           "for this part", ref=ref)
            return v

        side = ""
        if ci["layer"] is not None:
            raw = get("layer")
            side = _LAYERS.get(re.sub(r"[\s_\-]", "", raw.lower()), "")
            if not side:
                report.add("CPL010", "warning", f"line {n}: unknown layer {raw!r}; side check skipped for this part", ref=ref,
                           hint="Use top, bottom, T, B, F.Cu, B.Cu, TopLayer or BottomLayer.")
        if ref in out:
            report.add("CPL001", "error", f"designator placed twice in the CPL (lines {out[ref]['line']} and {n})", ref=ref)
        out[ref] = {"x": num("x", "len"), "y": num("y", "len"), "rot": num("rot", "rot"), "side": side,
                    "has_layer": ci["layer"] is not None,
                    "value": get("value"), "footprint": get("footprint"), "line": n}
    return out


def _fit(pairs, signs_x=(1,), signs_y=(1, -1), tol: float = 0.15, alternatives: list | None = None):
    """Find (sx, sy, dx, dy, ambiguous) with x' = sx*x + dx, y' = sy*y + dy.

    CPL files often flip Y and use another origin. The best sign choice is the one that places the most points within
    ``tol`` (then the smallest median residual), so one gross outlier cannot flip the mirror sign. ``ambiguous`` is
    True when another sign choice maps the board points onto the same set of places, only assigned to other
    designators: then a swapped placement cannot be told from a mirrored file. Those other transforms are appended to
    ``alternatives`` (best first) so the caller can still check each part against every one of them.
    """
    cands = []
    for sx in signs_x:
        for sy in signs_y:
            dx = statistics.median([cx - sx * bx for bx, by, cx, cy in pairs])
            dy = statistics.median([cy - sy * by for bx, by, cx, cy in pairs])
            res = [math.hypot(cx - (sx * bx + dx), cy - (sy * by + dy)) for bx, by, cx, cy in pairs]
            cands.append(((sum(r > tol for r in res), statistics.median(res)), sx, sy, dx, dy))
    cands.sort(key=lambda c: c[0])
    alts = [alt for alt in cands[1:] if _same_points(_predict(pairs, cands[0]), _predict(pairs, alt), tol)]
    if alternatives is not None:
        alternatives += [c[1:] for c in [cands[0], *alts]]
    return (*cands[0][1:], bool(alts))


def _predict(pairs, cand) -> list[tuple[float, float]]:
    _, sx, sy, dx, dy = cand
    return [(sx * bx + dx, sy * by + dy) for bx, by, _, _ in pairs]


def _same_points(p: list[tuple[float, float]], q: list[tuple[float, float]], tol: float) -> bool:
    """True when there is a one-to-one pairing between p and q within ``tol``: the two fits predict the same
    multiset of places, only assigned to different designators, so a swap could mimic a mirror."""
    if len(p) != len(q):
        return False
    cell = max(2 * tol, 1e-3)
    grid: dict[tuple[int, int], list[int]] = {}
    try:
        for idx, (x, y) in enumerate(p):
            grid.setdefault((round(x / cell), round(y / cell)), []).append(idx)
    except OverflowError:
        return False
    # Bipartite matching (one-to-one) using grid neighbors so two points of q cannot claim the same point of p.
    owner: dict[int, int] = {}
    for qi, (x, y) in enumerate(q):
        try:
            gx, gy = round(x / cell), round(y / cell)
        except OverflowError:
            return False
        nbrs = [pi for i in (-1, 0, 1) for j in (-1, 0, 1)
                for pi in grid.get((gx + i, gy + j), ())
                if math.hypot(x - p[pi][0], y - p[pi][1]) <= tol]
        if not nbrs:
            return False
        # Iterative augmenting path search
        seen: set[int] = set()
        stack: list[tuple[int, list[int], int]] = [(qi, nbrs, 0)]
        path: list[tuple[int, int]] = []
        found = False
        while stack and not found:
            l, cand_list, pos = stack[-1]
            if pos >= len(cand_list):
                stack.pop()
                if path:
                    path.pop()
                continue
            stack[-1] = (l, cand_list, pos + 1)
            pi = cand_list[pos]
            if pi in seen:
                continue
            seen.add(pi)
            path.append((l, pi))
            if pi in owner:
                prev_q = owner[pi]
                px0, py0 = q[prev_q]
                pgx, pgy = round(px0 / cell), round(py0 / cell)
                pnbrs = [pj for i in (-1, 0, 1) for j in (-1, 0, 1)
                         for pj in grid.get((pgx + i, pgy + j), ())
                         if math.hypot(px0 - p[pj][0], py0 - p[pj][1]) <= tol]
                stack.append((prev_q, pnbrs, 0))
            else:
                found = True
        if not found:
            return False
        for l, pi in path:
            owner[pi] = l
    return True


def _best_offset(pairs: list[tuple[float, float, float, float]]):
    """Top side: (sign_y, dx, dy) mapping board coords -> CPL coords (X is never mirrored on top)."""
    _, sy, dx, dy, _ = _fit(pairs)
    return sy, dx, dy


def _fmt_transform(sx, sy, dx, dy) -> str:
    return f"x' = {'-' if sx < 0 else ''}x {dx:+.3f}, y' = {'-' if sy < 0 else ''}y {dy:+.3f} (mm)"


_SI_MAG_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([mM])(ohm|Ω|R|H|F|V|A|W|Hz|\d+)?(?:\b|$)(.*)$", re.IGNORECASE)


def _norm_si_magnitude(s: str) -> str | None:
    """Normalize an SI-prefixed magnitude while preserving the exact case of the 'm'/'M' prefix."""
    m = _SI_MAG_RE.match(" ".join(s.strip().split()))
    if not m:
        return None
    # Preserve m vs M prefix case, normalize unit case and drop number-unit spacing ('16MHz' == '16 MHz' == '16MHZ').
    num, prefix, unit, rest = m.group(1), m.group(2), (m.group(3) or "").lower(), (m.group(4) or "").strip().lower()
    if prefix not in ("m", "M"):
        return None
    return f"{num}{prefix}{unit}" + (f" {rest}" if rest else "")


def _values_equal(ref_a: str, a: str, ref_b: str, b: str) -> bool:
    """Numeric comparison for R, RN, RP, RA, C, CP, L, FB; case-sensitive for SI m/M magnitudes; normalized text otherwise."""
    if _prefix(ref_a) in _NUMERIC_PREFIX and _prefix(ref_b) in _NUMERIC_PREFIX:
        r = same_value(a, b, cls=_prefix(ref_a))
        if r is not None:
            return r
        # unparseable as a number: keep the case ('1M000' is not '1m000' when one of them failed to parse)
        return " ".join(str(a or "").split()) == " ".join(str(b or "").split())
    sa, sb = _norm_si_magnitude(str(a or "")), _norm_si_magnitude(str(b or ""))
    if sa is not None and sb is not None:
        return sa == sb
    return _norm_text(a) == _norm_text(b)


def _rotation_conventions(rot: float, board_angle: float, side: str) -> tuple[bool, bool]:
    """(direct, mirrored): which conventions explain the CPL rotation as a multiple of 90 degrees from the board's.

    Only the bottom side may be mirrored (tools disagree on whether a bottom part's angle is negated)."""
    direct = not round((rot - board_angle) % 360, 1) % 90
    mirrored = side == "bottom" and not round((rot + board_angle) % 360, 1) % 90
    return direct, mirrored


def _natural(ref: str) -> list:
    """Natural sort key without int(): a 5000-digit designator must not hit the int-string length limit."""
    return [(len(t.lstrip("0")), t.lstrip("0"), t) if i % 2 else t for i, t in enumerate(re.split(r"(\d+)", ref))]


def _listed(refs: list[str]) -> str:
    shown = ", ".join(refs[:_MAX_LISTED])
    return shown + (f" ... (+{len(refs) - _MAX_LISTED} more, see the JSON report)" if len(refs) > _MAX_LISTED else "")


def _load(loader, path, report: Report, rule: str):
    """Load a BOM/CPL table; an unreadable file becomes a finding, never a traceback."""
    try:
        return loader(path, report)
    except TableError as e:
        err = e
    except (OSError, ValueError) as e:  # anything a loader did not classify: the check could not run
        err = TableError(f"{path}: cannot be read ({e})", "csv")
    report.add(rule, "error", str(err), hint="The check could not run on this file.")
    report.could_not_run = True
    return None


def _text_equal(ref: str, a: str, b: str) -> bool:
    """Text comparison: case-insensitive for part numbers, case-preserving for R/C/L values ('1M' is not '1m')."""
    if _prefix(ref) in _NUMERIC_PREFIX:
        return " ".join(a.split()) == " ".join(b.split())
    return _norm_text(a) == _norm_text(b)


def _package_matches(text: str, lib_id: str) -> bool:
    """Package text vs the board footprint name: equal, or the name starts with a specific package token and '_'
    ('SOIC-8' matches 'SOIC-8_3.9x4.9mm_P1.27mm'; bare 'USB' or 'LED' does not match; 'SOT-23' does not match 'SOT-23-5')."""
    a = " ".join(text.lower().split()).split(":")[-1]
    b = lib_id.lower().split(":")[-1]
    if a == b:
        return True
    # Require a digit or hyphen in prefix ``a`` so generic category prefixes ('USB', 'LED', 'SW', 'Crystal') never pass.
    return bool(re.search(r"[\d\-]", a)) and b.startswith(a + "_")


def _half_turn_ok(rot: float, board_angle: float, side: str, bottom_conv: str | None = None) -> bool:
    """True when the CPL rotation is a multiple of 180 degrees from the board's (bound to bottom_conv when established)."""
    if side == "bottom" and bottom_conv == "direct":
        return not round((rot - board_angle) % 360, 1) % 180
    if side == "bottom" and bottom_conv == "mirrored":
        return not round((rot + board_angle) % 360, 1) % 180
    return (not round((rot - board_angle) % 360, 1) % 180
            or (side == "bottom" and not round((rot + board_angle) % 360, 1) % 180))


def _elec_pads(f) -> list:
    """Numbered electrical copper pads (excluding unnumbered NPTH holes and paste-only apertures)."""
    elec = [p for p in f.pads if p.number and p.kind != "np_thru_hole"
            and (any(l.endswith(".Cu") for l in p.layers) or not p.layers)]
    return elec


def _pad_centre(f) -> tuple[float, float] | None:
    """Board position of the centre of the footprint's electrical pad bounding box."""
    pads = _elec_pads(f)
    if not pads:
        return None
    xs = [rotate(p.x, p.y, f.angle) for p in pads]
    return (f.x + (min(x for x, _ in xs) + max(x for x, _ in xs)) / 2,
            f.y + (min(y for _, y in xs) + max(y for _, y in xs)) / 2)


def run(board_path: str | None, bom_path: str | None, cpl_path: str | None, pos_tol: float = 0.15,
        expected_rot_offsets: dict[str, float] | None = None) -> Report:
    report = Report("bom")
    tol_ok = isinstance(pos_tol, (int, float)) and not isinstance(pos_tol, bool)
    tol_f = 0.0
    if tol_ok:
        try:
            tol_f = float(pos_tol)
            tol_ok = math.isfinite(tol_f) and tol_f >= 0
        except OverflowError:
            tol_ok = False
    if not tol_ok:
        try:
            tol_txt = repr(pos_tol)
        except ValueError:
            tol_txt = f"<{type(pos_tol).__name__} out of range>"
        report.add("BOM016", "error", f"invalid position tolerance {tol_txt}: it must be a finite number >= 0 (mm)")
        report.could_not_run = True
        return report
    pos_tol = tol_f
    clean_rot_offsets: dict[str, float] = {}
    if expected_rot_offsets:
        for k, v in expected_rot_offsets.items():
            ok = isinstance(v, (int, float)) and not isinstance(v, bool)
            vf = 0.0
            if ok:
                try:
                    vf = float(v)
                    ok = math.isfinite(vf)
                except OverflowError:
                    ok = False
            if not ok:
                report.add("BOM016", "error", f"invalid expected rotation offset for {k!r}: must be a finite number (degrees)")
                report.could_not_run = True
                return report
            clean_rot_offsets[k] = vf
    if not bom_path and not cpl_path:
        report.add("BOM016", "error", "nothing to compare: give a BOM and/or a CPL file")
        report.could_not_run = True
        return report
    board: Board | None = None
    if board_path:
        try:
            board = load_board(board_path)
        except (OSError, ValueError) as e:  # missing file, not UTF-8, not a .kicad_pcb, malformed S-expression
            report.add("BOM013", "error", f"cannot read board {board_path}: {e}", hint="The check could not run.")
            report.could_not_run = True
            return report
    bom = _load(load_bom, bom_path, report, "BOM013") if bom_path else None
    cpl = _load(load_cpl, cpl_path, report, "CPL013") if cpl_path else None
    fps = {}
    if board:
        for f in board.footprints:
            has_real_pads = any(p.kind in ("smd", "thru_hole", "connect") for p in f.pads)
            if f.ref.startswith("#"):
                if (f.in_bom or f.in_pos) and has_real_pads:
                    report.add("BOM011", "error", f"fitted footprint {f.name} at ({f.x:g}, {f.y:g}) uses virtual '#' reference {f.ref!r}",
                               ref=f.ref, hint="Use a real annotated designator or exclude the footprint from BOM/position files.")
                continue
            if not f.ref:  # an empty reference on a real part cannot be matched to either file
                if (f.in_bom or f.in_pos) and has_real_pads:
                    report.add("BOM011", "error", f"footprint {f.name} at ({f.x:g}, {f.y:g}) has an empty reference",
                               hint="Annotate the schematic and update the PCB.")
                continue
            if _unannotated(f.ref) and not f.in_bom and not f.in_pos:
                continue    # a logo or graphic that is in neither file: nothing to build, nothing to annotate
            if _unannotated(f.ref):
                report.add("BOM011", "error", f"unannotated designator {f.ref!r} on the board", ref=f.ref,
                           hint="Annotate the schematic and update the PCB.")
            elif f.ref in fps:
                report.add("BOM012", "error", "designator used by two footprints on the board", ref=f.ref)
            fps.setdefault(f.ref, f)
    # Explicitly subtract DNP so fitted sets remain sound regardless of loader flags.
    dnp = {r for r, f in fps.items() if f.dnp}
    fitted_bom = {r for r, f in fps.items() if f.in_bom and r not in dnp}
    fitted_pos = {r for r, f in fps.items() if f.in_pos and r not in dnp and f.pads and any(p.kind in ("smd", "thru_hole", "connect") for p in f.pads)}
    no_bom = {r for r, f in fps.items() if not f.dnp and not f.in_bom}  # exclude_from_bom / board-only
    no_pos = {r for r, f in fps.items() if not f.dnp and not f.in_pos}  # exclude_from_pos_files / board-only

    if bom is not None:
        if not bom:
            report.add("BOM002", "error", "BOM has no component rows",
                       hint="Export a populated BOM or verify the CSV is not header-only.")
        if not board:
            report.add("BOM014", "warning", "no board file was given, so BOM completeness, values, packages and part-number "
                       "fields were not compared with the board", hint="Run again with --pcb.")
        else:
            for ref in sorted(set(bom) - set(fps)):
                report.add("BOM002", "error", "in the BOM but not on the board", ref=ref)
            for ref in sorted(fitted_bom - set(bom)):
                report.add("BOM002", "error", "fitted on the board but missing from the BOM", ref=ref,
                           hint="Mark it DNP / exclude_from_bom on purpose, or add it to the BOM.")
            for ref in sorted(set(bom) & dnp):
                report.add("BOM003", "error", "marked DNP on the board but present in the BOM (it would be assembled)",
                           ref=ref)
            for ref in sorted(set(bom) & no_bom):
                report.add("BOM015", "error", "excluded from the BOM on the board (exclude_from_bom / board-only) but present in the BOM",
                           ref=ref, hint="Remove it from the BOM, or clear the exclusion on the board.")
        by_code: dict[str, dict[str, list]] = {"supplier part": {}, "MPN": {}}
        code_display: dict[tuple[str, str], str] = {}
        for ref, row in bom.items():
            f = fps.get(ref)
            if not row["lcsc"] and not row["mpn"] and ref not in dnp:
                report.add("BOM004", "warning", "no supplier part number (LCSC) or MPN", ref=ref)
            eff_val = row["value"] or (f.value if f else "")
            eff_fp = row["footprint"] or (f.lib_id if f else "")
            if row["lcsc"]:
                ck = _norm_text(row["lcsc"])
                code_display.setdefault(("supplier part", ck), row["lcsc"])
                by_code["supplier part"].setdefault(ck, []).append(
                    (ref, eff_val, chip_size(eff_fp), _norm_text(eff_fp), _norm_text(row["mpn"])))
            if row["mpn"]:
                mk = _norm_text(row["mpn"])
                code_display.setdefault(("MPN", mk), row["mpn"])
                by_code["MPN"].setdefault(mk, []).append(
                    (ref, eff_val, chip_size(eff_fp), _norm_text(eff_fp), _norm_text(row["lcsc"])))
            if not f:
                if not board:
                    if row["has_value"] and not row["value"]:
                        report.add("BOM005", "warning", "the BOM value cell is empty", ref=ref,
                                   hint="Fill in the value so the BOM line can be checked.")
                    if row["has_footprint"] and not row["footprint"]:
                        report.add("BOM006", "warning", "the BOM package cell is empty", ref=ref,
                                   hint="Fill in the package so the BOM line can be checked.")
            else:
                if row["has_value"] and not row["value"] and f.value:
                    report.add("BOM005", "warning", f"the BOM value cell is empty, so the value was not compared with the board ({f.value!r})",
                               ref=ref, hint="Fill in the value so the BOM line can be checked.")
                elif row["has_value"] and not row["value"] and not f.value:
                    report.add("BOM005", "warning", "both the BOM value cell and board value field are empty, so the value was not verified",
                               ref=ref, hint="Populate the component value on the board and in the BOM.")
                elif row["value"] and not f.value:
                    report.add("BOM005", "warning", f"the board value field is empty, so BOM value {row['value']!r} was not compared with the board",
                               ref=ref, hint="Populate the value on the board and regenerate the BOM.")
                elif row["value"] and f.value:
                    if _prefix(ref) in _NUMERIC_PREFIX:
                        same = same_value(row["value"], f.value, cls=_prefix(ref))
                        if same is False:
                            report.add("BOM005", "error", f"value differs: BOM {row['value']!r} vs board {f.value!r}", ref=ref)
                        elif same is None and not _text_equal(ref, row["value"], f.value):
                            report.add("BOM005", "warning", f"value text differs: BOM {row['value']!r} vs board {f.value!r}", ref=ref)
                    elif not _values_equal(ref, row["value"], ref, f.value):
                        report.add("BOM005", "error", f"value differs: BOM {row['value']!r} vs board {f.value!r}", ref=ref,
                                   hint="Compared as text: this part number or value is not a resistor, capacitor or inductor.")
                bs, fs = chip_size(row["footprint"]), chip_size(f.lib_id)
                if bs and fs:
                    if bs != fs:
                        report.add("BOM006", "error", f"package differs: BOM {row['footprint']!r} ({bs}) vs board {f.name} ({fs})",
                                   ref=ref, hint="A same-value part in the wrong size will not fit the pads.")
                elif row["has_footprint"] and not row["footprint"]:
                    report.add("BOM006", "warning", f"the BOM package cell is empty, so the package was not compared with the board ({f.name})",
                               ref=ref, hint="Fill in the package so the BOM line can be checked.")
                elif row["footprint"] and not _package_matches(row["footprint"], f.lib_id):
                    report.add("BOM006", "warning", f"package not verified: BOM {row['footprint']!r} does not match the board footprint {f.name}",
                               ref=ref, hint="No chip size could be read from both, and the text differs. Check the part's package "
                                             "against the land pattern, or write the footprint name in the BOM.")
                lp = _code(f.prop("LCSC", "LCSC Part", "LCSC Part #", "LCSC#", "LCSC Part Number",
                                  "JLCPCB Part", "JLCPCB Part #", "Supplier Part", "JLC"))
                if lp and row["lcsc"] and _norm_text(lp) != _norm_text(row["lcsc"]):
                    report.add("BOM009", "error", f"LCSC differs: BOM {row['lcsc']} vs board field {lp}", ref=ref)
                elif lp and not row["lcsc"] and ref not in dnp and (row.get("has_lcsc") or not row["mpn"]):
                    report.add("BOM009", "error", f"board specifies LCSC {lp} but the BOM omits it", ref=ref,
                               hint="Keep the board's locked supplier part number in the BOM, or update the board field.")
                mp = _code(f.prop("MPN", "Manufacturer Part Number", "Manufacturer_Part_Number", "MFR Part #", "Mfr. Part #",
                                  "Part Number"))
                if mp and row["mpn"] and _norm_text(mp) != _norm_text(row["mpn"]):
                    report.add("BOM009", "error", f"MPN differs: BOM {row['mpn']} vs board field {mp}", ref=ref)
                elif mp and not row["mpn"] and ref not in dnp and (row.get("has_mpn") or not row["lcsc"]):
                    report.add("BOM009", "error", f"board specifies MPN {mp} but the BOM omits it", ref=ref,
                               hint="Keep the board's locked MPN in the BOM, or update the board field.")
        for kind, codes in by_code.items():
            for code_key, items in codes.items():
                code = code_display[(kind, code_key)]
                # every pair of distinct known values in the group, so the row order cannot hide a conflict
                vals: dict[str, str] = {}
                for r, v, _, _, _ in items:
                    if v:
                        vals.setdefault(" ".join(v.split()), r)
                vl = list(vals.items())
                differs = any(not _values_equal(ra, va, rb, vb)
                              for i, (va, ra) in enumerate(vl) for vb, rb in vl[i + 1:])
                sizes = {sz for _, _, sz, _, _ in items if sz}
                non_chip_pkgs = {fp_txt for _, _, sz, fp_txt, _ in items if not sz and fp_txt}
                classes = sorted({_CODE_CLASS.get(_prefix(r), _prefix(r) or "OTHER") for r, _, _, _, _ in items})
                cross_ids = sorted({cid for _, _, _, _, cid in items if cid})
                cross_conflict = kind == "supplier part" and len(cross_ids) > 1
                non_chip_conflict = (
                    len(non_chip_pkgs) > 1
                    and any(not (_package_matches(a, b) or _package_matches(b, a))
                            for i, a in enumerate(sorted(non_chip_pkgs))
                            for b in sorted(non_chip_pkgs)[i + 1:])
                )
                pkg_conflict = len(sizes) > 1 or (bool(sizes) and bool(non_chip_pkgs)) or non_chip_conflict
                if differs or pkg_conflict or len(classes) > 1 or cross_conflict:
                    shown = sorted({(v, sz or fp_txt) for _, v, sz, fp_txt, _ in items}, key=str)
                    extra = []
                    if len(classes) > 1:
                        extra.append(f"part classes {classes} ({', '.join(sorted(r for r, _, _, _, _ in items))})")
                    if cross_conflict:
                        extra.append(f"conflicting MPNs {cross_ids}")
                    report.add("BOM007", "error", f"{kind} {code} is used for different values/packages {sorted(map(str, shown))}"
                               + (f" and {'; '.join(extra)}" if extra else ""),
                               hint="Usually a copy-paste error in the part-code column.")

    if cpl is not None:
        if pos_tol > 1.0:
            report.add("CPL016", "warning", f"large position tolerance ({pos_tol:g} mm) may hide placement errors",
                       hint="Use the default 0.15 mm tolerance (or confirm why a larger tolerance is needed).")
        if bom is not None:
            fitted = set(bom) - dnp
            for ref in sorted(fitted - set(cpl)):
                if not fps or ref in fitted_pos:
                    report.add("CPL002", "error", "in the BOM but has no placement in the CPL", ref=ref)
            for ref in sorted(set(cpl) - set(bom)):
                if ref in no_bom and ref not in no_pos:
                    f = fps.get(ref)
                    is_fid = (
                        f is not None
                        and (_base_prefix(ref) in _FIDUCIAL_PREFIX or bool(_FIDUCIAL_FP.search(f.lib_id)) or len(_elec_pads(f)) <= 1)
                    )
                    if is_fid:
                        continue  # fiducial / tooling marker kept out of BOM on purpose
                    report.add("CPL002", "warning", "placed in the CPL but excluded from the BOM on the board (exclude_from_bom)",
                               ref=ref, hint="Confirm this multi-pad component is intentionally excluded from the BOM (e.g. mechanical/tooling), "
                                             "not accidentally marked exclude_from_bom.")
                    continue
                report.add("CPL002", "error", "placed in the CPL but not in the BOM", ref=ref)
        if not board:
            report.add("CPL016", "warning", "position not verified: no board file was given, so positions, sides and rotations "
                       "were not compared with the board", hint="Run again with --pcb.")
            # Even without a board, compare populated CPL metadata against BOM metadata when both are provided.
            if bom is not None:
                for r, c in cpl.items():
                    brow = bom.get(r)
                    if not brow:
                        continue
                    if c["value"] and brow["value"] and not _values_equal(r, c["value"], r, brow["value"]):
                        report.add("CPL018", "warning", f"CPL value {c['value']!r} differs from the BOM value {brow['value']!r}",
                                   ref=r, hint="The placement file may be stale: regenerate BOM and CPL together.")
                    cs, bs = chip_size(c["footprint"]), chip_size(brow["footprint"])
                    if c["footprint"] and brow["footprint"] and (
                            (cs and bs and cs != bs) or (not (cs and bs) and not _package_matches(c["footprint"], brow["footprint"])
                                                         and not _package_matches(brow["footprint"], c["footprint"]))):
                        report.add("CPL018", "warning", f"CPL package {c['footprint']!r} differs from the BOM package {brow['footprint']!r}",
                                   ref=r, hint="The placement file may be stale: regenerate BOM and CPL together.")
        else:
            for ref in sorted(set(cpl) & dnp):
                report.add("CPL003", "error", "marked DNP on the board but present in the CPL (it would be placed)", ref=ref)
            for ref in sorted(set(cpl) - set(fps)):
                report.add("CPL003", "error", "placed in the CPL but not on the board", ref=ref)
            for ref in sorted(set(cpl) & no_pos):
                report.add("CPL014", "error", "excluded from the position files on the board (exclude_from_pos_files / board-only) but present in the CPL",
                           ref=ref, hint="Remove it from the CPL, or clear the exclusion on the board.")
            for ref in sorted((fitted_pos & fitted_bom) - set(cpl)):  # a part kept out of the BOM (test point) needs no placement
                if bom is None or ref not in bom:  # with a BOM, CPL002 already reports it
                    report.add("CPL015", "error", "fitted on the board but has no placement in the CPL", ref=ref,
                               hint="Mark it DNP / exclude_from_pos_files on purpose, or regenerate the CPL.")
            # only rows that should be placed, with a known matching side (when Layer exists), take part in the fit
            groups: dict[str, list] = {"top": [], "bottom": []}
            grefs: dict[str, list] = {"top": [], "bottom": []}
            for r, c in cpl.items():
                f = fps.get(r)
                side_ok = (c["side"] == f.side) if (f and c.get("has_layer")) else (bool(f) and (not c["side"] or c["side"] == f.side))
                if f and r not in dnp and r not in no_pos and c["x"] is not None and c["y"] is not None and side_ok:
                    groups[f.side].append((f.x, f.y, c["x"], c["y"]))
                    grefs[f.side].append(r)
            transforms: dict[str, list] = {}   # side -> candidate transforms, best first
            for side in ("top", "bottom"):
                pts = groups[side]
                if not pts:
                    continue
                if len(pts) < 3:
                    report.add("CPL016", "warning", f"position not verified: {len(pts)} point(s) on the {side} side",
                               hint="At least 3 placements per side are needed to fit the CPL-to-board transform. "
                                    "Check the positions in the vendor's preview.")
                    if len(pts) == 2:  # the distance between two parts does not depend on the transform
                        (r1, r2), (b1, b2) = grefs[side], pts
                        refs1 = [(fps[r1].x, fps[r1].y)] + ([_pad_centre(fps[r1])] if fps[r1].pads else [])
                        refs2 = [(fps[r2].x, fps[r2].y)] + ([_pad_centre(fps[r2])] if fps[r2].pads else [])
                        dcpl = math.hypot(b1[2] - b2[2], b1[3] - b2[3])
                        gap = min(abs(math.hypot(p[0] - q[0], p[1] - q[1]) - dcpl) for p in refs1 for q in refs2)
                        if gap > 2 * pos_tol:
                            report.add("CPL004", "error",
                                       f"{r1} and {r2} are {dcpl:.2f} mm apart in the CPL but "
                                       f"{math.hypot(fps[r1].x - fps[r2].x, fps[r1].y - fps[r2].y):.2f} mm on the board",
                                       ref=f"{r1}, {r2}", hint="Regenerate the CPL from this exact board revision.")
                    continue
                # KiCad's "negate bottom X" option mirrors X on the bottom side; X is never mirrored on top
                cands: list = []
                _, _, _, _, ambiguous = _fit(pts, signs_x=(1,) if side == "top" else (1, -1), tol=pos_tol, alternatives=cands)
                if ambiguous:
                    report.add("CPL016", "warning",
                               f"position not fully verified: the {len(pts)} points on the {side} side are collinear or symmetric, "
                               "so another mirror choice maps the board onto the same set of places and a swapped placement cannot be "
                               "told from a mirrored file",
                               hint="Each part is checked against the single best-fitting transform (partial swaps or outliers are CPL004). "
                                    "Check which part sits where in the vendor's preview.")
                transforms[side] = cands
            if transforms:
                parts_txt = [(sd, _fmt_transform(*transforms[sd][0]) + (" [ambiguous]" if len(transforms[sd]) > 1 else ""))
                             for sd in ("top", "bottom") if sd in transforms]
                report.summary["cpl_transform"] = parts_txt[0][1] if len(parts_txt) == 1 else \
                    "; ".join(f"{sd}: {t}" for sd, t in parts_txt)
                for sd in ("top", "bottom"):
                    if sd not in transforms:
                        continue
                    cands_sd = transforms[sd]
                    sx, sy, dx, dy = cands_sd[0]
                    # Warn if the selected transform carries a global shift > max(pos_tol, 0.01) or mirrors bottom X.
                    shifted = math.hypot(dx, dy) > max(pos_tol, 0.01)
                    mirrored_x = sd == "bottom" and sx < 0
                    if shifted:
                        mirror_note = " (bottom X is negated / mirrored)" if mirrored_x else ""
                        report.add("CPL011", "warning",
                                   f"the {sd} side of the CPL is offset from the board by {dx:+.2f}, {dy:+.2f} mm as a whole{mirror_note}",
                                   hint="Expected only when the CPL uses a drill/auxiliary origin (or mirrored bottom X). If not, the whole file is "
                                        "shifted: regenerate it. The per-part position check cannot see a global shift.")
                    elif mirrored_x:
                        report.add("CPL011", "warning",
                                   "the bottom side of the CPL uses negated / mirrored X coordinates (x' = -x)",
                                   hint="Confirm in the vendor's placement preview that negated bottom X matches the assembler's convention.")
                # Cross-check top vs bottom coordinate conventions when both sides have fitted transforms.
                if "top" in transforms and "bottom" in transforms:
                    _, tsy, tdx, tdy = transforms["top"][0]
                    bsx, bsy, bdx, bdy = transforms["bottom"][0]
                    if tsy != bsy:
                        report.add("CPL011", "warning",
                                   f"top and bottom CPL sides use opposite Y-axis signs (top y'={'-' if tsy < 0 else ''}y, bottom y'={'-' if bsy < 0 else ''}y)",
                                   hint="Verify that top and bottom placements come from the same export convention in the vendor preview.")
                    elif bsx == 1 and math.hypot(tdx - bdx, tdy - bdy) > max(2 * pos_tol, 0.5):
                        report.add("CPL011", "warning",
                                   f"top and bottom CPL sides have different origin offsets (top {tdx:+.2f},{tdy:+.2f} vs bottom {bdx:+.2f},{bdy:+.2f} mm)",
                                   hint="Verify that top and bottom placements share the same origin in the vendor preview.")
                    elif bsx == -1 and abs(tdy - bdy) > max(2 * pos_tol, 0.5):
                        report.add("CPL011", "warning",
                                   f"top and bottom CPL sides have different Y origin offsets (top dy={tdy:+.2f} vs bottom dy={bdy:+.2f} mm)",
                                   hint="Verify that top and bottom placements share the same Y origin in the vendor preview.")
            for r, c in cpl.items():
                f = fps.get(r)
                if not f or c["x"] is None or c["y"] is None or f.side not in transforms:
                    continue
                pc = _pad_centre(f)
                # Enforce ONE consistent best-fitting transform per side so partial swaps cannot cherry-pick different mirrors!
                sx, sy, dx, dy = transforms[f.side][0]
                d = math.hypot(c["x"] - (sx * f.x + dx), c["y"] - (sy * f.y + dy))
                dc = math.hypot(c["x"] - (sx * pc[0] + dx), c["y"] - (sy * pc[1] + dy)) if pc else math.inf
                if d <= pos_tol:
                    continue
                elec_c = _elec_pads(f)
                pnames_c = ({p.number for p in elec_c} | {p.pinfunction for p in elec_c if p.pinfunction}) if elec_c else None
                bp_c = _base_prefix(r)
                critical = (
                    _prefix(r) in _CRITICAL_PREFIX
                    or bp_c in _CRITICAL_PREFIX
                    or len(elec_c) > 4
                    or is_polarized(r, f.lib_id, f.value, len(elec_c), pnames_c)
                )
                if dc <= pos_tol:  # assemblers often want the body/pad centre instead of the footprint origin
                    # accepted silently only for small parts whose centre is near the origin
                    if critical or math.hypot(pc[0] - f.x, pc[1] - f.y) > _CENTROID_SLACK:
                        report.add("CPL004", "warning",
                                   f"placement matches the pad centre, not the footprint origin ({d:.2f} mm away)",
                                   ref=r, hint="Confirm in the vendor's placement preview that this centroid correction is intended.")
                    continue
                d = min(d, dc)
                # off both the origin and the pad centre: no centroid convention explains it
                passive = bp_c in ("R", "C", "L", "FB")
                err = passive or critical or d > _CRITICAL_OFFSET
                report.add("CPL004", "error" if err else "warning",
                           f"placement is {d:.2f} mm away from the board position (and from the pad centre)", ref=r,
                           hint=("Regenerate the CPL from this exact board revision. A deliberate body-centre correction on "
                                 "this part needs a written decision." if err else
                                 "If this is a deliberate centroid correction, confirm it in the vendor's "
                                 "placement preview; otherwise regenerate the CPL."))
        review = []
        bottom_total = 0
        bottom_valid_mod90 = 0
        votes: dict[str, list[str]] = {"direct": [], "mirrored": []}
        rot_entries = []
        for r, c in sorted(cpl.items(), key=lambda kv: _natural(kv[0])):
            f = fps.get(r)
            if board and not f:
                continue
            side = f.side if f else c["side"]
            wrong_side = bool(f and c["side"] and c["side"] != f.side)
            if wrong_side:
                report.add("CPL005", "error", f"CPL side {c['side']} but board side {f.side}", ref=r)
            bottom_total += side == "bottom"  # every bottom placement, readable rotation or not
            elec = _elec_pads(f) if f else []
            npads = len(elec) if f else None
            pad_names = ({p.number for p in elec} | {p.pinfunction for p in elec if p.pinfunction}) if f else None
            rot_entries.append((r, c, f, wrong_side, npads, pad_names))
            if f and c["rot"] is not None and r not in dnp and not wrong_side:
                delta = (c["rot"] - f.angle) % 360
                req_off = clean_rot_offsets.get(r, 0.0) % 360
                direct, mirrored = _rotation_conventions(c["rot"], (f.angle + req_off) % 360 if req_off else f.angle, f.side)
                if not (direct or mirrored):
                    report.add("CPL006", "error", f"rotation {c['rot']:g}° vs board {f.angle:g}° (delta {delta:g}° is not a multiple of 90°)",
                               ref=r)
                else:
                    if f.side == "bottom":
                        bottom_valid_mod90 += 1
                    # Only valid, placed, same-side, non-DNP bottom rows vote on the bottom convention.
                    if f.side == "bottom" and r not in no_pos:
                        if direct != mirrored:
                            votes["direct" if direct else "mirrored"].append(r)
                        elif direct and mirrored and _base_prefix(r) in _TWO_PAD_QUARTER and npads == 2 and not req_off:
                            # Odd multiples of 45° (e.g. 45°, 135°): direct ({45,225}) and mirrored ({135,315}) half-turn
                            # sets are disjoint, so two-pad parts at 45° distinguish the bottom convention!
                            ht_d = not round((c["rot"] - f.angle) % 360, 1) % 180
                            ht_m = not round((c["rot"] + f.angle) % 360, 1) % 180
                            if ht_d != ht_m:
                                votes["direct" if ht_d else "mirrored"].append(r)
        nd, nm = len(votes["direct"]), len(votes["mirrored"])
        bottom_conv = ("direct" if nd > nm else "mirrored") if (nd != nm and (nd or nm)) else None
        if nd and nm:
            if nd == nm:  # one of the two groups is certainly wrong; which one is unknown
                report.add("CPL017", "error",
                           f"the bottom-side rotation convention is mixed ({nd} parts follow the board angle, {nm} the mirrored angle) "
                           "and neither is the majority, so one group is rotated wrongly",
                           hint="Regenerate the CPL with one convention, then check the bottom parts in the vendor's preview: "
                                + _listed(votes["direct"] + votes["mirrored"]))
            else:
                major, minor = ("direct", "mirrored") if nd > nm else ("mirrored", "direct")
                for r in votes[minor]:
                    report.add("CPL017", "error",
                               f"bottom rotation follows the {minor} convention but {len(votes[major])} other bottom parts follow the {major} one",
                               ref=r, hint="One tool convention per file: regenerate the CPL, or check this part in the vendor's preview.")
        # Second pass: two-pad quarter-turn check (bound to established bottom_conv), FP002 compensation, and CPL007 review list.
        comp_bottom_votes: dict[str, list[str]] = {"direct": [], "mirrored": []}
        for r, c, f, wrong_side, npads, pad_names in rot_entries:
            if r in dnp:
                continue
            if f and c["rot"] is not None:
                raw_delta = (c["rot"] + f.angle) % 360 if (f.side == "bottom" and bottom_conv == "mirrored") else (c["rot"] - f.angle) % 360
                delta = round(raw_delta, 1) % 360
            else:
                delta = None
            req = clean_rot_offsets.get(r, 0.0) % 360
            if f and not wrong_side:
                if c["rot"] is None:
                    if req:
                        report.add(
                            "CPL006", "error",
                            f"rotation is missing/unreadable and cannot verify the required {req:g}° "
                            "footprint library rotation compensation reported by FP002",
                            ref=r,
                            hint=f"Fix the unreadable CPL rotation or fix the library footprint so the {req:g}° compensation is verified.",
                        )
                else:
                    direct, mirrored = _rotation_conventions(c["rot"], (f.angle + req) % 360 if req else f.angle, f.side)
                    if (direct or mirrored) and _base_prefix(r) in _TWO_PAD_QUARTER and npads == 2:
                        eff_angle = (f.angle + req) % 360 if req else f.angle
                        if not _half_turn_ok(c["rot"], eff_angle, f.side, bottom_conv if f.side == "bottom" else None):
                            report.add("CPL006", "error",
                                       f"rotation {c['rot']:g}° vs board {f.angle:g}°: a quarter turn puts this two-pad part across its pads",
                                       ref=r, hint="Chip parts are drawn horizontally at 0° in KiCad and in assembler libraries. "
                                                   "Regenerate the CPL; a deliberate vendor correction needs a written decision.")
                    if req:
                        def _ang_close(a: float, b: float) -> bool:
                            diff = abs((a - b) % 360)
                            return min(diff, 360 - diff) <= 1.0
                        d_direct = (c["rot"] - f.angle) % 360
                        d_mir = (c["rot"] + f.angle) % 360
                        mir_req = (-req) % 360
                        if f.side == "bottom":
                            if bottom_conv == "direct":
                                matched = _ang_close(d_direct, req)
                            elif bottom_conv == "mirrored":
                                matched = _ang_close(d_mir, mir_req)
                            else:
                                m_dir = _ang_close(d_direct, req)
                                m_mir = _ang_close(d_mir, mir_req)
                                # Fail closed if an unchanged angle (e.g. 90° -> 90°) would only pass by guessing mirrored.
                                if m_mir and not m_dir and _ang_close(d_direct, 0.0):
                                    matched = False
                                else:
                                    matched = m_dir or m_mir
                                    if m_dir != m_mir:
                                        comp_bottom_votes["direct" if m_dir else "mirrored"].append(r)
                        else:
                            matched = _ang_close(d_direct, req)
                        if not matched:
                            report.add(
                                "CPL006", "error",
                                f"rotation {c['rot']:g}° vs board {f.angle:g}° does not compensate the {req:g}° "
                                "footprint library rotation reported by FP002",
                                ref=r,
                                hint=f"Either fix the library footprint (preferred) or apply the {req:g}° compensation "
                                     "in the CPL and confirm pin 1 in the vendor placement preview.",
                            )
            brow = bom.get(r) if bom is not None else None
            extra_meta = " ".join(x for x in (
                c["footprint"] if f else "",
                c["value"] if f else "",
                brow["footprint"] if brow else "",
                brow["value"] if brow else "",
                brow["mpn"] if brow else "",
            ) if x)
            if is_polarized(r, f.lib_id if f else c["footprint"], f.value if f else c["value"], npads, pad_names, extra=extra_meta):
                review.append({"ref": r, "footprint": f.name if f else c["footprint"], "board_rot": f.angle if f else None,
                               "cpl_rot": c["rot"], "delta": delta})
        if comp_bottom_votes["direct"] and comp_bottom_votes["mirrored"]:
            report.add("CPL017", "error",
                       "bottom-side FP002 rotation compensations require conflicting direct and mirrored conventions "
                       f"({comp_bottom_votes['direct']} vs {comp_bottom_votes['mirrored']})",
                       hint="Use one bottom-side rotation convention across the entire CPL and confirm in the vendor preview.")
        if bottom_total:
            if nd or nm:
                conv_note = ("Only checked that the correction is a multiple of 90° (mirrored or not) and that one convention is used "
                             "throughout.")
            elif board and bottom_valid_mod90 == bottom_total:
                conv_note = ("All bottom parts sit at multiples of 90° (or non-distinguishing 45°), where direct and mirrored conventions "
                             "cannot be distinguished.")
            else:
                conv_note = ("Bottom-side rotation convention could not be inferred (missing board, unreadable, or non-90° rotations).")
            report.add("CPL012", "warning",
                       f"{bottom_total} bottom-side parts: the rotation convention for the bottom side differs between tools",
                       hint=f"{conv_note} Check bottom-side rotations in the vendor's placement preview.")
        if review:
            unreadable = [x["ref"] for x in review if x["cpl_rot"] is None]
            if board:
                changed = [x for x in review if x["delta"] is not None and x["delta"]]
                note = f"({len(changed)} carry a rotation correction)"
            else:
                note = "(no board: rotations not compared)"
            report.add("CPL007", "warning",
                       f"{len(review)} polarized/asymmetric parts need a rotation check in the assembler's preview "
                       f"{note}: {_listed([x['ref'] for x in review])}"
                       + (f"; rotation unreadable for {_listed(unreadable)}" if unreadable else ""),
                       hint="Open the vendor's placement preview and check pin 1 / cathode of every listed part "
                            "against its marking drawing. Library zero angles differ between tools.",
                       data={"parts": review})
            report.sections["rotation_review"] = review
        if board:
            for r, c in cpl.items():
                f = fps.get(r)
                if not f or r in dnp:
                    continue
                if c["value"] and f.value and not _values_equal(r, c["value"], r, f.value):
                    report.add("CPL018", "warning", f"CPL value {c['value']!r} differs from the board value {f.value!r}", ref=r,
                               hint="The placement file may be stale: regenerate it from this board revision.")
                cs, fs = chip_size(c["footprint"]), chip_size(f.lib_id)
                if c["footprint"] and ((cs and fs and cs != fs) or (not (cs and fs) and not _package_matches(c["footprint"], f.lib_id))):
                    report.add("CPL018", "warning", f"CPL package {c['footprint']!r} differs from the board footprint {f.name}", ref=r,
                               hint="The placement file may be stale: regenerate it from this board revision.")

    report.summary.update({
        "board": board_path or "-", "bom": bom_path or "-", "cpl": cpl_path or "-",
        "pos_tol_mm": pos_tol,
        "board_fitted": len(fitted_bom) if board else "-", "board_dnp": sorted(dnp) if board else "-",
        "bom_refs": len(bom) if bom is not None else "-", "cpl_refs": len(cpl) if cpl is not None else "-",
    })
    return report
