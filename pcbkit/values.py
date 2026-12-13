"""Parse component values, package sizes and rail voltages from free text."""
from __future__ import annotations

import math
import re

_SI = {
    "p": 1e-12, "P": 1e-12, "n": 1e-9, "N": 1e-9, "u": 1e-6, "U": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3,
    "": 1.0, "r": 1.0, "R": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "meg": 1e6,
}
_PFX = r"(?i:meg)|[pnuUµμmkKMGrR]|[NP](?=[FHfh])"
_UNIT = r"(?i:ohms?|\u03a9|\u2126|\u03c9|hz|[FHVA]|R)"
_NUM = r"(?:\d+(?:\.\d*)?|\.\d+)"
# 4k7, 1R0, 2n2, 4u7F, 3V3 (the letter is the decimal point)
_RKM = re.compile(rf"^(?P<a>\d+)(?P<sep>(?i:meg)|[pnuUµμmkKMGrRvV]|[NP](?=\d+[Ff]))(?P<b>\d+)\s*(?P<unit>{_UNIT})?$")
# 10k, 0.1uF, .1uF, 1meg, 5V, 10kΩ, 100NF, 22PF
_PLAIN = re.compile(rf"^(?P<a>{_NUM})\s*(?P<p>{_PFX})?\s*(?P<unit>{_UNIT})?$")
# R050, R47: prefix-first RKM, the R is the decimal point
_RFIRST = re.compile(r"^[rR](?P<b>\d+)$")
# a leading 0 is never a thousands group: '0,047uF' is the European 0.047 uF
_THOUSANDS = re.compile(r"^[1-9]\d{0,2}(?:,\d{3})+(?=[^\d,]|$)")
# JEDEC / vendor part numbers (1N4001, 2N7002, 2N3904): digit, letter, 3+ digits
_PARTNO = re.compile(r"^\d[A-Za-z]\d{3,}")
_UNIT_CANON = {"ohm": "ohm", "ohms": "ohm", "\u03c9": "ohm", "r": "ohm", "f": "F", "h": "H", "v": "V", "a": "A", "hz": "Hz"}
# unit a component class can carry; 'R' is also the decimal point ('4R7'), so only a trailing R counts as a unit
_CLASS_UNIT = {"R": "ohm", "RN": "ohm", "C": "F", "CP": "F", "L": "H"}
_FERRITE_AT = re.compile(r"@\s*(\d+(?:[.,]\d+)?)\s*([kKMG])?\s*Hz\b", re.IGNORECASE)
# '6.3V', '6.3 V', '6,3V', '6.3VDC', '16WVDC', '250VAC', '2kV', '3V3', '.5V' after the value token
_RATING = re.compile(
    r"(?<![\w.,])(?:((?:\d+(?:[.,]\d+)?|[.,]\d+))\s*(k)?\s*(W?VDC|VAC|V)(?![A-Za-z0-9])|(\d+)V(\d+)(?![A-Za-z0-9]))",
    re.IGNORECASE,
)
# precision RKM with three digits ('4k700', '1R000', '1M000', '4u700F', '2n200F') is a value, not a part number
_PRECISION_RKM = re.compile(r"^(?:\d[kKrRMG]\d{3}(?:\D|$)|\d[pnuUµμ]\d{3}[FH](?:\b|$))")
# tolerance ('1%', '0.1%', '.5%', '1/2%', '±5%'), power ('0.25W', '.25W', '250mW', '1/4W') and current ('2A', '500mA', '1/2A') ratings
_TOL = re.compile(r"(?<![\w./])(?:(\d+)\s*/\s*(\d+)\s*%|((?:\d+(?:[.,]\d+)?|[.,]\d+))\s*%)")
_PWR = re.compile(r"(?<![\w./])(?:(\d+)\s*/\s*(\d+)\s*W\b|((?:\d+(?:[.,]\d+)?|[.,]\d+))\s*(m)?W\b)", re.IGNORECASE)
_CURR = re.compile(r"(?<![\w./])(?:(\d+)\s*/\s*(\d+)\s*A(?![A-Za-z0-9])|((?:\d+(?:[.,]\d+)?|[.,]\d+))\s*(m)?A(?![A-Za-z0-9]))")
_FRAC_LEAD = re.compile(r"^\d+(?:\.\d+)?\s*/\s*\d+(?:\.\d+)?(?:\s*[A-Za-z\u03a9\u2126%]|\b|$)", re.IGNORECASE)
# '4,700k', '10,000k', '4,700kOhm', '1,000uF', '1,000NF', '1,500R', '4,700pF' are ambiguous between European decimal and US thousands (1000x risk)
_AMBIG_COMMA = re.compile(r"^(?:[1-9]\d{0,2},\d{3}(?:[kKMGuUµμmnNrR]|(?i:meg))|[1-9],\d{3}[pP])(?![0-9])")


def _safe_float(s: str) -> float | None:
    try:
        v = float(s)
    except (ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _join_lead(s: str) -> str:
    """Join a leading number to its space-separated prefix/unit: '4.7 kΩ' -> '4.7kΩ', '.1 uF' -> '.1uF', '10u H' -> '10uH'."""
    s = re.sub(
        r"^((?:\d[\d.,]*|\.\d+))\s+(?=(?i:meg|ohms?|hz)\b|[pPnNuUµμmkKMGRr]|[Ω\u03a9\u2126\u03c9FHVAfhva](?![A-Za-z]))",
        r"\1", s,
    )
    s = re.sub(
        r"^((?:\d[\d.,]*|\.\d+)(?:(?i:meg)|[pPnNuUµμmkKMG]))\s+(?=(?i:ohms?|hz)\b|[Ω\u03a9\u2126\u03c9FHVAfhva](?![A-Za-z]))",
        r"\1", s,
    )
    s = re.sub(
        r"^(\d+(?:(?i:meg)|[pPnNuUµμmkKMGRr])\d+)\s+(?=(?i:ohms?|hz)\b|[Ω\u03a9\u2126\u03c9FHVAfhva](?![A-Za-z]))",
        r"\1", s,
    )
    return s


def _tokens(text: str) -> list[str]:
    s = _join_lead(str(text).strip())
    # '10k, 1%', '10uF,16V', '4k7,1%', '10uF(25V)' and '600R@100MHz': split trailing fields while keeping
    # '4,7k' (decimal comma) and '10,000' (thousands) as one token
    s = re.sub(r"(?<=\D),|(?<=[A-Za-z]\d),|(?<=\.\d),|,(?=\s|$)", " ", s)
    return [t for t in re.split(r"[\s/;@()]+", s) if t]


def _finite(v: float) -> float | None:
    return v if math.isfinite(v) else None


def _parse(text: str | None) -> tuple[float | None, str | None]:
    """(value, explicit unit) of the first token; (None, None) when it is not a value."""
    if not text:
        return None, None
    if _FRAC_LEAD.match(str(text).strip()):
        return None, None
    toks = _tokens(text)
    if not toks:
        return None, None
    tok = toks[0]
    if _AMBIG_COMMA.match(tok):
        return None, None
    m = _THOUSANDS.match(tok)
    if m:  # '10,000' and '10,000Ω'
        tok = m.group(0).replace(",", "") + tok[m.end():]
    else:
        tok = tok.replace(",", ".")  # European decimal comma: 4,7k
    if _PARTNO.match(tok) and not _PRECISION_RKM.match(tok):
        return None, None
    m = _RKM.match(tok)
    if m:
        sep = m.group("sep")
        sep = "meg" if sep.lower() == "meg" else sep
        unit = m.group("unit")
        if sep in "vV":
            if unit and _UNIT_CANON.get(unit.lower(), unit) != "V":
                return None, None
            mult, unit = 1.0, "V"
        else:
            mult = _SI[sep]
            if sep in "rR":
                if unit and _UNIT_CANON.get(unit.lower(), unit) != "ohm":
                    return None, None
                unit = "ohm"  # '4R7' is an ohm value
        value = float(f"{m.group('a')}.{m.group('b')}") * mult
    else:
        m = _RFIRST.match(tok)
        if m:
            return _finite(float(f"0.{m.group('b')}")), "ohm"
        m = _PLAIN.match(tok)
        if not m:
            return None, None
        pfx = m.group("p") or ""
        value = float(m.group("a")) * _SI["meg" if pfx.lower() == "meg" else pfx]
        unit = m.group("unit") or ("ohm" if pfx in ("r", "R") else None)  # '10R' is an ohm value
    if unit:
        unit = _UNIT_CANON.get(unit.lower(), unit)
    return _finite(value), unit


def parse_value(text: str | None) -> float | None:
    """Return the numeric value of '10k', '4k7', '100nF', '0.1uF', '5.1 kΩ', '1R0', '3V3', 'R047'. None if unparseable.

    The whole first token must be a value, so '3V9' is not 3.0 and a part number like '1N4001' or
    '2N7002' (digit, letter, 3+ digits) is not a value.
    'M' and 'meg' mean mega, 'm' means milli: '1M' and '1meg' are 1e6, '1m' is 1e-3.
    Prefix-first RKM: 'R47' = 0.47, 'R050' = 0.05. '.1uF' = 1e-7.
    '10,000' is ten thousand (thousands separator); '4,7k' is 4.7 k (European decimal comma).
    Extra tokens ('10uF 6.3V') are ignored here; same_value compares the voltage rating.
    """
    return _parse(text)[0]


def _raw_tail(text: str | None) -> str:
    """Normalized raw text after the leading value token, keeping fractions intact while stripping field delimiters."""
    if not text:
        return ""
    joined = _join_lead(str(text).strip())
    toks = _tokens(joined)
    if len(toks) < 2:
        return ""
    pos = joined.find(toks[0])
    tail = joined[pos + len(toks[0]):] if pos >= 0 else " ".join(toks[1:])
    # Turn delimiter slashes/commas/semicolons between fields into spaces while preserving fractions like '1/4W'
    tail = re.sub(r"^[\s,/;()]+", " ", tail)
    tail = re.sub(r"(?<=[\s,/;()])[/,;]+", " ", tail)
    tail = re.sub(r"(?<=[A-Za-z%]),|,(?=\s|$)", " ", tail)
    return tail


def _rating_with_kind(text: str | None) -> tuple[float | None, str | None]:
    """(voltage rating, 'AC'|'DC'|None) carried by the text after the value.
    VAC is distinct from VDC/V (250 VAC ~ 354 V peak)."""
    if not text:
        return None, None
    toks = _tokens(text)
    m = _RATING.search(" ".join(toks[1:]))
    if not m:
        return None, None
    if m.group(1):
        v = _safe_float(m.group(1).replace(",", "."))
        if v is None:
            return None, None
        val = _finite(v * 1000.0 if m.group(2) else v)
        unit = (m.group(3) or "").upper()
        kind = "AC" if unit == "VAC" else ("DC" if "DC" in unit else None)
        return val, kind
    v = _safe_float(f"{m.group(4)}.{m.group(5)}")
    return (_finite(v), None) if v is not None else (None, None)


def _rating(text: str | None) -> float | None:
    """Voltage rating carried by the text after the value: '10uF 6.3V', '10uF 6.3VDC', '1nF 2kV' -> 6.3, 6.3, 2000."""
    return _rating_with_kind(text)[0]


def _tolerance(text: str | None) -> float | None:
    """Tolerance percentage carried after the value: '10k 1%' -> 1.0, '4k7, .5%' -> 0.5, '10k 1/2%' -> 0.5."""
    tail = _raw_tail(text)
    if not tail:
        return None
    m = _TOL.search(tail)
    if not m:
        return None
    if m.group(1):
        num, den = _safe_float(m.group(1)), _safe_float(m.group(2))
        return _finite(num / den) if num is not None and den else None
    return _safe_float(m.group(3).replace(",", "."))


def _power_rating(text: str | None) -> float | None:
    """Power rating in watts carried after the value: '10k 0.25W' -> 0.25, '10 kΩ 1/4W' -> 0.25, '10k/0.125W' -> 0.125."""
    tail = _raw_tail(text)
    if not tail:
        return None
    m = _PWR.search(tail)
    if not m:
        return None
    if m.group(1):
        den = _safe_float(m.group(2))
        num = _safe_float(m.group(1))
        return _finite(num / den) if num is not None and den else None
    v = _safe_float(m.group(3).replace(",", "."))
    if v is None:
        return None
    return _finite(v * 1e-3 if m.group(4) else v)


def _current_ratings(text: str | None) -> list[float]:
    """All current ratings in amps carried after the value: '10uH 2A' -> [2.0], '10uH 1/2A' -> [0.5]."""
    tail = _raw_tail(text)
    if not tail:
        return []
    out: list[float] = []
    for m in _CURR.finditer(tail):
        if m.group(1):
            num, den = _safe_float(m.group(1)), _safe_float(m.group(2))
            v = _finite(num / den) if num is not None and den else None
        else:
            raw = _safe_float(m.group(3).replace(",", "."))
            v = _finite(raw * 1e-3 if m.group(4) else raw) if raw is not None else None
        if v is not None:
            out.append(v)
    return out


def _current_rating(text: str | None) -> float | None:
    """First current rating in amps carried after the value: '10uH 2A' -> 2.0, '10uH 500mA' -> 0.5."""
    cs = _current_ratings(text)
    return cs[0] if cs else None


_FREQ_SI = {"": 1.0, "K": 1e3, "M": 1e6, "G": 1e9}


def _ferrite_freq(text: str | None) -> float | None:
    """Test frequency in Hz of a ferrite bead impedance string like '600R@100MHz'."""
    if not text:
        return None
    m = _FERRITE_AT.search(str(text))
    if not m:
        return None
    v = _safe_float(m.group(1).replace(",", "."))
    if v is None:
        return None
    pfx = (m.group(2) or "").upper()
    return _finite(v * _FREQ_SI.get(pfx, 1.0))


def same_value(a: str | None, b: str | None, rel: float = 1e-3, cls: str | None = None) -> bool | None:
    """True/False when both parse; None when either side cannot be compared numerically.

    Explicit different units (F vs H, V vs A, ...) are unequal; a missing unit matches any ('10k' == '10kΩ').
    ohm, ohms, Ω, ω and a trailing R are the same unit. With ``cls`` (the designator prefix: R, RN, C, L) a unit that
    the component class cannot carry (H on a capacitor, F on an inductor) makes the values unequal, except ferrite
    bead impedance specs ('600R@100MHz') on an L designator when both sides carry ohm impedance at frequency.
    Voltage (distinguishing VAC from VDC/V), tolerance, power and current ratings ('10uF 6.3V', '10k 1%',
    '10k 0.25W', '10uH 2A') are compared when both sides state them; a missing rating on one side is allowed
    because schematic Value fields routinely omit them.
    """
    (va, ua), (vb, ub) = _parse(a), _parse(b)
    if va is None or vb is None:
        return None
    if ua and ub and ua != ub:
        return False
    want = _CLASS_UNIT.get((cls or "").upper())
    is_ferrite_l = want == "H" and ua == "ohm" and ub == "ohm" and (_ferrite_freq(a) is not None and _ferrite_freq(b) is not None)
    if want and not is_ferrite_l and any(u and u != want for u in (ua, ub)):
        return False
    if not math.isfinite(rel):
        rel = 1e-3
    ta, tb = _tolerance(a), _tolerance(b)
    eff_rel = rel
    if ta is not None and tb is not None:
        if abs(ta - tb) > rel * max(ta, tb):
            return False
        if ta > 0 and tb > 0:
            eff_rel = min(rel, min(ta, tb) / 100.0)
    if va != vb and abs(va - vb) > eff_rel * max(abs(va), abs(vb)):
        return False
    ra, ka = _rating_with_kind(a)
    rb, kb = _rating_with_kind(b)
    if ra is not None and rb is not None:
        if (ka == "AC") != (kb == "AC"):
            return False
        if abs(ra - rb) > rel * max(ra, rb):
            return False
    for getter in (_power_rating, _ferrite_freq):
        xa, xb = getter(a), getter(b)
        if xa is not None and xb is not None and abs(xa - xb) > rel * max(xa, xb):
            return False
    ca, cb = _current_ratings(a), _current_ratings(b)
    if ca and cb:
        for xa, xb in zip(ca, cb):
            if abs(xa - xb) > rel * max(xa, xb):
                return False
    return True


_IMPERIAL = ["01005", "0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512"]
_METRIC_TO_IMPERIAL = {"0402": "01005", "0603": "0201", "1005": "0402", "1608": "0603",
                       "2012": "0805", "3216": "1206", "3225": "1210", "4532": "1812",
                       "5025": "2010", "6332": "2512"}


def chip_size(text: str | None) -> str | None:
    """Return the imperial chip size named in a footprint/package string, e.g. 'R_0402_1005Metric' -> '0402'.

    Recognizes metric suffixes ('1005Metric', '0603 Metric', '0603M') and returns None when a string carries
    conflicting sizes (e.g. 'R_0603_1005Metric' or 'R_0402_0603').
    """
    if not text:
        return None
    t = str(text)
    metric_matches = list(re.finditer(
        r"(?<!\d)(\d{4})\s*Metric(?![A-Za-z0-9])|(?<!\d)(0402|0603|1005|1608|2012|3216|3225|4532|5025|6332)M(?![A-Za-z0-9])",
        t, re.IGNORECASE,
    ))
    metric_imps: set[str] = set()
    rest = t
    for m in reversed(metric_matches):
        code = m.group(1) or m.group(2)
        if code in _METRIC_TO_IMPERIAL:
            metric_imps.add(_METRIC_TO_IMPERIAL[code])
        rest = rest[:m.start()] + " " + rest[m.end():]
    if len(metric_imps) > 1:
        return None
    metric_imp = next(iter(metric_imps), None)
    imps: set[str] = set()
    for size in sorted(_IMPERIAL, key=len, reverse=True):
        if re.search(rf"(?<!\d){size}(?!\d)", rest):
            imps.add(size)
    if len(imps) > 1:
        return None
    imp = next(iter(imps), None)
    if metric_imp and imp and metric_imp != imp:
        return None
    return metric_imp or imp


# USB VBUS is 5 V by the USB specification (default power, before any PD contract). Battery names get no voltage:
# it depends on chemistry, cell count and state of charge, so the design must state it (bench_expected).
_RAIL_NAMED = {"VBUS": 5.0, "USB_VBUS": 5.0, "VUSB": 5.0, "5V": 5.0}
_AC_NET = re.compile(
    r"(?:^|[_/+-])(?:\d+(?:\.\d+)?V_?AC|AC[_-]?(?:IN[_-]?)?\d+(?:\.\d+)?V|VAC[_-]?\d+(?:\.\d+)?V?"
    r"|\d+(?:\.\d+)?V_?RMS|\d+(?:\.\d+)?V_(?:50|60)HZ|(?:MAINS|LINE)[_-]\d+(?:\.\d+)?V)(?:$|[_/-])",
    re.IGNORECASE,
)
_GND = re.compile(r"^(/)?(.*/)?([A-Z]{0,2}GND\w*|\w*_GND(?:_\w+|\d+)?|\w*GND\d*|VSS\w*|[ADP]VSS\w*|0V|EARTH|CHASSIS|SHIELD|\w*_SHIELD)$", re.IGNORECASE)
# a sense line, switched/detect signal, virtual ground, or explicit negative-voltage VSS is not a 0 V return path
_NOT_GND = re.compile(
    r"SENSE|SNS|(?:^|_)V(?:IRTUAL_?)?GND(?:$|[_-]|\d)|(?:^|_)VIRTUAL_GND(?:$|[_-]|\d)"
    r"|_(?:DET|SW|EN|CTRL|FLT|FAULT|STAT|MON|MEAS|TEST|SIG|IND|LED|OK|PG|BTN)\w*$"
    r"|VSS_?(?:NEG|-\d|\d+V)|-\d+V?_?VSS",
    re.IGNORECASE,
)
_POWER = re.compile(
    r"^(/)?(.*/)?([+-]?\d+V\d*(?:[\w-]*\w)?|\d+V\d*|[+-]\d+\w*|[+-]?\d+\.\d+V(?:[\w-]*\w)?|\+?V?BATT?\w*|VUSB\w*|VCELL\w*|VCC\w*|VDD\w*|VBUS\w*|\w*VBUS|VBAT\w*|VPACK\w*|VSYS\w*|VIN\w*"
    r"|VOUT\w*|VREG\w*|VCHG\w*|CHG_IN|VLED\w*|VMOT\w*|PWR\w*|\w+_PWR|V[+-]|\+V\w*|AVDD\w*|DVDD\w*|VDDIO\w*|VPP\w*|P\d+(?:\.\d+)?V\d*(?:_\w+)?"
    r"|B\+|BATT?\+|PACK\+|PACK_?P|PACK\d+|CELL\+|CELL_?P|CELL\d+|\w+[_-][+-]?\d+(?:\.\d+)?V\d*\w*|[AP]VCC\w*|PVDD\w*|VCORE\w*"
    r"|-V\d+(?:\.\d+)?V?\w*|V-\d+(?:\.\d+)?V?\w*|NEG_?(?:-?V?\d+\w*|V\d+P\d+\w*)|VNEG(?:[_-]?)\w*|VEE(?:[_-]?)\w*|(?:\w+_)?NEG_?\d+V\d*\w*"
    r"|VIO\d*|VIO_\w+|(?:\w+_)?V\d+P\d+(?:[AD])?(?:_\w+)?)$",
    re.IGNORECASE,
)


def short_net(name: str) -> str:
    return name.rsplit("/", 1)[-1]


def is_ac_net(name: str) -> bool:
    """True for AC voltage net names such as '24VAC', '120VAC', '230VAC', 'AC_24V' (never a DC rail)."""
    return bool(_AC_NET.search(short_net(name or "")))


def is_ground(name: str) -> bool:
    if _NOT_GND.search(short_net(name or "")):
        return False
    return bool(_GND.match(name or ""))


_CHASSIS = re.compile(r"CHASSIS|EARTH|SHIELD", re.I)


def is_chassis(name: str) -> bool:
    """A chassis, earth or shield ground: a return for ESD and EMI, not for a circuit's decoupling."""
    return is_ground(name) and bool(_CHASSIS.search(short_net(name or "")))


_SIGNALISH = re.compile(
    r"_(ADC|SENSE\w*|ISENSE|ISNS|SNS|DET\w*|ID|EN|ENABLE|NEN|CE|FB|VFB|VSENSE|VOS|COMP|OK|PG|PGOOD|GOOD|DIV|MON"
    r"|STAT\w*|INT|IRQ|ALERT|CTRL|SW|LX|BST|BOOT\d*|SS|ILIM|ISET|PROG|NTC|TS|TEMP|THERM\w*|FLT|FAULT|CHG|CHARG\w*"
    r"|FULL|BTN|KEY|ON|OFF|HOLD|LED|RST|NRST|RESET|PRES\w*|MEAS\w*|LOW|LVL|LEVEL|SDA|SCL|DATA|DQ|HDQ|TX|RX|SCK"
    r"|MISO|MOSI|CS|CLK|PWM|UVLO|OVP|OCP|OTP|SHDN|DIS|WAKE)\d*(?:_(?:N|B|BAR|LOW|HIGH|[A-D]|\d+))?$",
    re.I,
)
# a signal named after the rail it serves: 'EN_3V3', 'FB_5V', 'PG_1V8', 'NRST_1V8', 'SDA_3V3', 'SW_3V3', 'BST_5V'
_SIGNAL_PREFIX = re.compile(
    r"^(FB|VFB|EN|NEN|CE|SHDN|PG|PGOOD|PGD|GOOD|NRST|RST|RESET|BOOT\d*|BST\d*|SW|LX|COMP|SS|ILIM|ISET|PROG"
    r"|SDA|SCL|DATA|ADC|SENSE|SNS|NTC|TS|INT|IRQ|ALERT|CTRL|CHG(?!_IN$)|STAT|FLT|FAULT|UVLO|OVP|BTN|KEY"
    r"|TX|RX|CLK|SCK|MISO|MOSI|CS|PWM|GPIO)_",
    re.I,
)
# voltage-domain-suffixed signal nets: 'I2C_SDA_3V3', 'BUCK_EN_3V3', 'MCU_NRST_1V8', 'BUCK_FB_3V3'
_EMBEDDED_SIG = re.compile(
    r"(?:^|_)(?:SDA|SCL|EN|ENABLE|NEN|CE|SHDN|NRST|RST|RESET|FB|VFB|PG|PGOOD|INT|IRQ|ALERT|BOOT\d*|BST\d*"
    r"|SW|LX|COMP|SS|ILIM|ISET|PROG|ADC|SENSE|SNS|NTC|TS|TEMP|THERM|STAT|FLT|FAULT|CTRL|TX|RX|MOSI|MISO|SCK"
    r"|CLK|CS|PWM|GPIO|BTN|KEY|DET|MON|MEAS|ID|DATA|DQ)_[+-]?\d+(?:\.\d+)?V\d*(?:[AD])?(?:_\w+)?$",
    re.I,
)
# un-underscored power-control signals: 'PWREN', 'PWRKEY', 'PWRBTN', 'PWRGOOD', 'PWROK', 'PWRDN'
_PWR_SIG = re.compile(r"^PWR_?(EN\w*|KEY|BTN|ON|OFF|DN|DOWN|GOOD|OK|CTRL|LED|STAT\w*|FLT|FAULT|DET|MON|RST|HOLD)\d*$", re.I)
# differential analog/amp signal pins: 'VINP', 'VINN', 'VOUTP', 'VOUTN', 'VOUTP_A', 'VINN_A'
_DIFF_SIG = re.compile(r"^V(?:IN|OUT)[PN](?:\d*|_[A-Z0-9]+)$", re.I)
# battery-named nets never get a name-derived nominal voltage (depends on chemistry, cell count and state of charge)
_BATT_VOLTAGE_BLOCK = re.compile(r"^\+?(?:V?BATT?(?:ERY)?|VPACK|PACK|VCELL|CELL|VLIPO|LIPO|VCOIN)(?:$|[_+-]|\d)", re.I)
# range-named voltage labels: 'VIN_9-24V', 'VIN_9_24V', 'VBUS_5-20V', '9-24V'
_VOLT_RANGE = re.compile(r"(?:^|[_+-])\d+(?:\.\d+)?[-_]\d+(?:\.\d+)?V(?:$|[_-])", re.I)
_SW_NOT_RAIL_PREFIX = re.compile(r"^(?:BUCK|BOOST|DCDC|CONV|REG|CH\d*)_", re.I)
# the negative or return lead of a supply is not that supply: 'BAT_N', 'BATN', 'BAT_M', 'BATTERY_N', 'VBAT_NEG', 'BAT-', '5V_RTN'
_NEG_LEAD = re.compile(
    r"(^(?:V?BATT?(?:ERY)?|VPACK|PACK|VCELL|CELL)\d*(?:_?(?:N|NEG(?:ATIVE)?|MINUS)|_M)(?:$|_)"
    r"|_(RTN|RET|RETURN)(?:$|_)|(?<=\w)-$)",
    re.I,
)
# Subsystem power rails whose suffix matches a signal word only when preceded by an explicit supply prefix
_SUBSYS_RAIL = re.compile(
    r"^(?:(?:\+\d[\d.V]*|VBUS|VIN)_(?:CHG|OVP)|(?:\+\d[\d.V]*|VCC|VDD|VBUS)_(?:LED)|"
    r"(?:\+\d[\d.V]*|VCC|VDD|AVDD)_(?:ADC)|(?:VCC|VDD)_INT)$",
    re.I,
)


def _is_neg_lead(sn: str) -> bool:
    s = sn.lstrip("+")
    if s.upper() == "V-":
        return False
    return bool(_NEG_LEAD.search(s))


def looks_like_power(name: str) -> bool:
    if not name or is_ground(name) or is_ac_net(name) or name.lower().startswith("unconnected-") or name.startswith("Net-("):
        return False
    sn = short_net(name)
    if _SIGNAL_PREFIX.match(sn) or _EMBEDDED_SIG.search(sn) or _PWR_SIG.match(sn) or _DIFF_SIG.match(sn) or _is_neg_lead(sn):
        return False
    m = _SIGNALISH.search(sn)
    # '+3V3_SW' or 'VSYS_SW' is a switched rail; 'BUCK_SW' / 'BUCK_3V3_SW' / '3V3_SW_N' are not;
    # '+5V_CHG', 'VDD_ADC', 'VCC_LED', 'VCC_INT' are rails
    if m and not _SUBSYS_RAIL.match(sn):
        if not (sn[m.start():].upper() == "_SW" and not _SW_NOT_RAIL_PREFIX.match(sn)
                and (sn.startswith("+") or rail_voltage(sn[:m.start()]) is not None
                     or re.match(r"^V(SYS|BAT|IN|OUT|CC|DD)", sn, re.I))):
            return False
    return bool(_POWER.match(name))


def rail_voltage(name: str) -> float | None:
    """Nominal voltage implied by a net name: '+3V3' -> 3.3, '+1V8' -> 1.8, '+5V' -> 5, 'VBUS' -> 5.

    A leading minus ('-5V', '-12V'), embedded minus ('AUX_-5V', 'AUX-5V', 'OPAMP_-12V'), 'V-5', a 'NEG' token
    ('NEG5V', 'NEG_V3P3', 'VOUT_NEG_5V', '5V_NEG', '5V-NEG') or 'VEE'/'VNEG' with a magnitude ('VEE_12V',
    'VNEG_5V', 'VEE_-5V', 'VEE-5V') gives a negative voltage. AC nets ('24VAC', '230VAC'), range nets
    ('VIN_9-24V', '12V_24V', '5V_-5V'), battery names ('VBAT', 'BAT+', 'VBAT_3V7'), grounds ('GND', 'GND_5V'),
    signals ('3V3_EN', '3V3_EN_N', 'EN_3V3', 'I2C_SDA_3V3') and return leads ('BAT_N', '5V_RTN') give None.
    VBUS/VUSB/USB_VBUS default to 5.0 V (pre-PD USB default).
    """
    sn = short_net(name or "")
    if not sn or is_ground(name or "") or is_ac_net(name or "") or _SIGNAL_PREFIX.match(sn) or _EMBEDDED_SIG.search(sn) \
            or _PWR_SIG.match(sn) or _DIFF_SIG.match(sn) or _is_neg_lead(sn) or _BATT_VOLTAGE_BLOCK.match(sn):
        return None
    if _VOLT_RANGE.search(sn):
        return None
    # Bipolar label carrying both positive and negative tokens (e.g. '5V_-5V'): ambiguous -> None
    if re.search(r"(?:^|[+_])\d+(?:\.\d+)?V\d*_-V?\d", sn, re.I):
        return None
    n = sn.upper().rstrip("+")  # 'BAT+'
    # A leading '+' ('+5V-2') is explicitly positive; embedded '[A-Z]-<num>V' ('AUX-5V', 'VSS-5V', 'OPAMP-12V')
    # requires the 'V' unit so positive channel suffixes like '+5V-2' are never misread as negative.
    neg = (not n.startswith("+")) and bool(
        re.match(r"^(-|(?:VNEG|VEE|NEG)_?(?=-?V?\d)|V-(?=\d))", n)
        or re.search(r"_-V?\d|(?<=[A-Z])-\d+(?:\.\d+)?V\d*(?:$|[_-])|[_-](?:VNEG|VEE|NEG)(?:[_-]|$)|(?:^|_)V-(?=\d)", n)
    )
    if neg:
        n = re.sub(r"^(-|(?:VNEG|VEE|NEG)_?-?|V-)", "", n)
        n = re.sub(r"[_-](?:VNEG|VEE|NEG)(?:[_-]|$)", "_", n)
        n = re.sub(r"_-", "_", n)
        n = re.sub(r"(?<=[A-Z])-(?=\d+(?:\.\d+)?V\d*(?:$|[_-]))", "_", n)
        n = re.sub(r"(?:^|_)V-(?=\d)", "_", n).strip("_")
        n = re.sub(r"^V(?!\d+P\d)(?=\d)", "", n)  # '-V5' -> '5', '-V12P5' stays 'V12P5'
    v = _rail_magnitude(n)
    if v is None and neg and re.fullmatch(r"\d+(?:\.\d+)?", n):  # 'V-5', 'VEE5'
        v = _safe_float(n)
    if v is None or not math.isfinite(v):
        return None
    return -v if neg and v else v


_VOLT_TOK = re.compile(
    r"(?:^|(?<=[_+-])|(?:(?:^|_)(?:P|A?V(?:CC|DD)|DVDD|PV(?:CC|DD))))"
    r"(?:V(\d+)P(\d+)(?:[AD])?(?=$|[_-])|(\d+\.\d+)V(?:[AD])?(?=$|[_-])|(\d+)V(\d+)?(?:[AD])?(?=$|[_-]))",
    re.IGNORECASE,
)


def _rail_magnitude(n: str) -> float | None:
    if is_ac_net(n):
        return None
    s = _SIGNALISH.search(n)
    if s and not _SUBSYS_RAIL.match(n):
        # '3V3_EN', '3V3_EN_N', 'BAT_NTC', 'PWR_BTN' are signals; '+3V3_SW' is a switched rail (not 'BUCK_3V3_SW' or '3V3_SW_N')
        if n[s.start():].upper() == "_SW" and not _SW_NOT_RAIL_PREFIX.match(n):
            return _rail_magnitude(n[:s.start()])
        return None
    if s and _SUBSYS_RAIL.match(n):
        n = n[:s.start()]
    n = n.lstrip("+")
    # Collect every voltage-like token: a range-named net like '12V_24V' has two distinct magnitudes -> ambiguous (None)
    found: list[float] = []
    for m in _VOLT_TOK.finditer(n):
        if m.group(1) is not None:
            val = _safe_float(f"{m.group(1)}.{m.group(2)}")
        elif m.group(3) is not None:
            val = _safe_float(m.group(3))
        else:
            val = _safe_float(f"{m.group(4)}.{m.group(5) or 0}")
        if val is not None:
            found.append(val)
    if found:
        if len(set(found)) > 1:
            return None
        return found[0]
    for key, v in _RAIL_NAMED.items():
        if n == key or n.startswith(key + "_") or n.endswith("_" + key):
            return v
    return None
