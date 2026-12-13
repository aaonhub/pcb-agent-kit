"""Netlist analysis shared by ``netlint`` and ``bringup``: rails, isolated power nodes,
feedback dividers, programming resistors, buses, straps, connectors and test points."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .netlist import _INTERNAL_CAP_PIN, Netlist
from .values import _parse, _SIGNAL_PREFIX, _SIGNALISH, is_chassis, is_ground, looks_like_power, rail_voltage, short_net

FB_PIN = re.compile(r"^(V?FB\d?|ADJ|VADJ|FB[A-Z]?|VSENSE|VOS|VFB\w*)$", re.I)
PROG_PIN = re.compile(r"^(ISET\d?|ILIM\d?|IPRE\w*|ITERM|ITRM|TMR|TIMER|TS|NTC|THERM|TEMP|THM|PROG\d?|RPROG|RSET|RILIM|IREF|ICHG|IIN\w*|CHG_?SET)$", re.I)
SAFETY_PROG = re.compile(r"^(TMR|TIMER|TS|NTC|THERM|TEMP|THM)$", re.I)
_CHARGER_ONLY_PROG = re.compile(r"^(ISET\d?|IPRE\w*|ITERM|ITRM|PROG\d?|RPROG|ICHG|CHG_?SET)$", re.I)
EN_PIN = re.compile(
    r"^(EN(?:_?[A-D\d]+|_?(?:IN|ON|MAIN))?|CE\d*|ENABLE(?:_?[A-D\d]+|_?IN)?|CHG_?EN\w*|BAT_?EN\d*|SHDN\w*"
    r"|CHIP_EN|CHIP_PU|NRST|~?RST\w*|RESET\w*|~?\{?RESET\}?|XRES|MCLR\w*|NRESET|RUN|ON|ON[/_]?OFF\w*|INH\w*"
    r"|(?:LDO|BUCK|DCDC|REG|PWR|SW|CH|VOUT|SYS|MAIN|AUX)\d*_?(?:EN|CE|SHDN|ON)\d*)$",
    re.I,
)
RESET_PIN = re.compile(r"^(NRST\w*|NRESET\w*|~?RST\w*|RESET\w*|~?\{?RESET\}?|XRES\w*|MCLR\w*)$", re.I)
BOOT_PIN = re.compile(r"^(BOOT\d+|BOOTSEL|GPIO0|IO0|GPIO2|IO2|GPIO9|IO9|GPIO12|IO12|STRAP\w*)$", re.I)
USB_NET = re.compile(r"(^|[_/])(USB_?)?(D[PM]|D[+-]|D_[PN]|DATA[+-])$|(^|[_/])USB_?DN$|^DN$", re.I)
_DISP_DP = re.compile(r"(^|[_/])(SEG|DISP|LCD|LED|DIG|7SEG)\w*_DP$", re.I)
_NON_USB_PART = re.compile(r"7SEG|DISPLAY|LCD|TEMP|TMP\d|LM75|MAX318|ADS\d|ADT7", re.I)
USB_PIN = re.compile(r"^(USB_?)?(D[PM]|D[+-]|DN|D_[PN])\d?$", re.I)
CC_NET = re.compile(r"(^|[_/])CC_?[12]$", re.I)
I2C_NET = re.compile(r"(^|[_/])(I2C\d?_?)?(SDA|SCL)\d*($|_)", re.I)
I2C_PIN = re.compile(r"^(I2C\d?_?)?(SDA|SCL)\d?$", re.I)
# Positive battery nets: bare B+ is allowed (never MOTOR_B+), never LOAD_CELL/SOLAR_CELL/FUEL_CELL
_NON_BATT_CELL = re.compile(r"(?:^|[_/])(?:LOAD|SOLAR|FUEL|PHOTO|PV)_CELL", re.I)
BATT_NET = re.compile(
    r"(?:^B\+$|(?:^|[_/+])(VBAT\w*|BATT?\w*|VPACK\w*|VCELL\w*|VLIPO\w*|LIPO\w*|VCOIN\w*|PACK_?(?:P|POS)|CELL_?(?:P|POS)|PACK|CELL)\+?$)",
    re.I,
)
# the negative lead is never "the battery rail"
BATT_NEG = re.compile(
    r"(-|_N|_M|NEG\w*|MINUS|[_-](RTN|RET|RETURN)|(?:^|[_/])(?:V?BATT?|VPACK|PACK|VCELL|CELL|VLIPO|LIPO|VCOIN|COIN)\d*N)$",
    re.I,
)
# a battery's own negative lead on a connector: BAT-, -BAT, BAT_N, BATN, VPACKN, VCELLN, VLIPON, VCOINN, VBAT_RTN, PACK-, CELL_NEG, B-
# (works on both bare and hierarchical names like /Power/B- and /Power/-BAT; never RS485_B-, MOTOR_B-, LOAD_CELL-)
BATT_MINUS = re.compile(
    r"(?:(?:^|/)-(?:V?BATT?|VPACK|PACK|VCELL|CELL|VLIPO|LIPO|VCOIN|COIN)\d*$|(?:^|/)B-$|"
    r"(?:^|[_/])(?:V?BATT?|VPACK|PACK|VCELL|CELL|VLIPO|LIPO|VCOIN|COIN)\d*(?:-|_?N|_M|_?NEG\w*|_?MINUS|[_-](?:RTN|RET|RETURN))$)",
    re.I,
)
# BAT_STAT, BAT_LOW, VBAT_ADC, VBAT_FB, BAT_DATA, BAT_DQ, BAT_TH, VBAT_SW, VBAT_OUT, BAT_GATE are signals/derived rails.
# Treating one as the battery connector rail would tell the operator to put a bench supply on a logic/feedback pin.
BATT_SIG = re.compile(
    r"(^|[_-])(STAT\w*|LOW|OK|ADC|SENSE\w*|I?SNS|VSNS|ISENSE|DET\w*|MON|EN|ENABLE|FLT|FAULT|PG|PGOOD|GOOD|INT|"
    r"IRQ|ALERT|TEMP|NTC|TS|TH|THM|T|ID|LVL|LEVEL|DIV|MEAS\w*|IN_?DET|CHG|CHARG\w*|FULL|CTRL|SCL|SDA|PRES\w*|RTN|"
    r"RET|THERM\w*|BTN|LED|ON|OFF|UVLO|OVP|SHDN|DIS|WAKE|PWM|CLK|RST|FB|VFB|VSENSE|VOS|COMP|DATA|DQ|HDQ|SWI|"
    r"TX|RX|IO|GPIO|DRV|FET|GATE|CSP|SRP|SW|SWITCH|SYS|OUT|REGULATED|LOAD)\d*(?:[_-][^/]*)?$",
    re.I,
)
# unseparated charger signal pin/net names: BATSNS, VBATSNS, BATDRV, BATFET, BATDET, BATEN, BATGATE, ...
_BAT_SIG_PIN = re.compile(
    r"^V?BATT?(?:SNS|VSNS|SENSE|DRV|FET|GATE|CSP|SRP|DET|MON|EN|OK|TEMP|NTC|TS|ID|THM|STAT|FLT|CHG|FB|COMP|DATA|DQ|SW)\d*$",
    re.I,
)


def is_battery_rail(net: str) -> bool:
    """The battery's positive rail: VBAT, BAT+, VPACK, PACK_P, CELL_P... but not its negative lead
    (BAT_N, VPACKN, VLIPON, VCOINN, -BAT, BAT_RET), not a load/solar cell, and not a signal or switched/derived rail
    (BAT_TEMP, VBAT_FB, BATSNS, BATDRV, BATFET, BAT_DATA, VBAT_SW, VBAT_OUT)."""
    sn = short_net(net)    # a sheet name (/USB_CHG_PWR/VBAT) says nothing about the net
    return bool(
        BATT_NET.search(sn)
        and not _NON_BATT_CELL.search(sn)
        and not BATT_NEG.search(sn)
        and not BATT_MINUS.search(sn)
        and not BATT_SIG.search(sn)
        and not _BAT_SIG_PIN.match(sn)
        and not is_ground(net)
    )


# where a cell can land: connectors, battery holders (BT, BAT, B) and wire pads (W)
BATT_CONN = ("J", "BT", "CN", "P", "BAT", "B", "W")
BOOTSTRAP_PIN = re.compile(r"^(BST\d?|BST_[A-Z0-9]+|BTST\w*|HB\d?|BOOT\d?|CBOOT\w*|BS\d?|VB|VBST|BOOST|CB|C[+-]|CAP[+-]?|"
                           r"CFLY\w*|C1[+-]|C2[+-])$", re.I)
BULK_TVS = re.compile(r"SMAJ|SMBJ|SMCJ|SMF\d|P6KE|1\.5KE|P4SMA|SMDJ|5\.0SMDJ", re.I)
ESD_TEXT = re.compile(r"ESD|TVS|USBLC|PRTR|SRV05|TPD\d|PESD|RCLAMP|SP05|IP42|CDSOT|ESDA|TPD2E|SMF\d|SMAJ|SMBJ", re.I)
VARISTOR_TEXT = re.compile(r"VARISTOR|MLV|MOV|MLC|ESD|TVS|EZJZ|AVR|VC0[2468]|V\d+MLA|CG0[2468]|PESD", re.I)
BIDIR_DIODE = re.compile(r"(SMAJ|SMBJ|SMCJ|SMDJ|SMF|P6KE|P4KE|1\.5KE|P4SMA|P6SMB|SMLJ|5\.0SMDJ)\d+(\.\d+)?CA?\b"
                         r"|\d(\.\d+)?CA\b|BIDIR|(?<![\w-])BI(?![\w-])|_BI\b|PESD\w*BA\b|ESD\d+B", re.I)
LED_TEXT = re.compile(r"(?<![a-z])LEDs?(?![a-z])", re.I)
POT_TEXT = re.compile(r"POT|TRIM", re.I)
CHARGER_TEXT = re.compile(r"CHARG|TP405|MCP73|BQ24|BQ25|LTC40|CN30|CN37|IP23|ETA60|MAX17|MAX77", re.I)


@dataclass
class Divider:
    ic: str
    pin: str
    net: str
    top: list[tuple[str, str, str]] = field(default_factory=list)      # (ref, value, other net)
    bottom: list[tuple[str, str]] = field(default_factory=list)        # (ref, value)
    tied: bool = False      # FB sits on a recognized rail or output-like pin (ownership verified by netlint)
    # series chains: first ref (the one on FB) -> every ref in the leg, FB side first (VOUT-R1-MID-R2-FB)
    chains: dict[str, list[str]] = field(default_factory=dict)
    floating: bool = False  # LM317-style: ADJ pin, no pin on circuit ground; Vref sits between OUT and ADJ
    led: bool = False       # an LED string on the FB node: a current-mode LED driver, not a voltage divider
    open: list[tuple[str, str, str]] = field(default_factory=list)     # resistors whose far end goes nowhere / high-Z
    extra_ics: list[tuple[str, str]] = field(default_factory=list)     # additional (ic, pin) FB pins sharing this net
    bottom_nets: dict[str, str] = field(default_factory=dict)          # bottom ref -> ground return net name
    truncated: bool = False                                            # True if a series chain hit the traversal limit
    has_array: bool = False                                            # True if an unresolved resistor array sits on FB

    def refs(self) -> list[str]:
        """Every resistor in the divider, chains included."""
        return [x for r, *_ in self.top + self.bottom for x in self.chains.get(r, [r])]

    def _leg(self, ohms, ref):
        vals = [ohms(x) for x in self.chains.get(ref, [ref])]
        return None if any(v is None or v < 0 for v in vals) else sum(vals)

    def fb_to_gnd_range(self, ohms) -> tuple[float, float] | None:
        """Nominal cold reading FB->GND lies between Rb||Rt and Rb (the rail side adds unknown load resistance R_L).
        Note: omits resistor tolerance margins, and an open bottom leg reads Rt + R_L which sits inside [Rb||Rt, Rb]
        whenever Rt + R_L <= Rb (e.g. low-voltage rails with Rt <= Rb or floating regulators above 2*Vref), so
        FB->GND alone cannot prove bottom-leg continuity. Returns None if tied, extra ICs share FB, a resistor array
        sits on FB, or any leg is open, truncated, non-positive, or splits across distinct ground domains or top nets."""
        if self.tied or self.open or self.truncated or self.has_array or self.extra_ics:
            return None
        if len({t[2] for t in self.top}) > 1:
            return None          # top resistors go to different nets (a DAC, a tracking rail): no simple equivalent
        bnets = {self.bottom_nets[r] for r, _ in self.bottom if r in self.bottom_nets}
        if len(bnets) > 1 or any(is_chassis(g) for g in bnets):
            return None          # bottom resistors return to distinct or chassis grounds: cannot parallel
        rb = [self._leg(ohms, r) for r, _ in self.bottom]
        rt = [self._leg(ohms, r) for r, _, _ in self.top]
        if not rb or any(x is None or x <= 0 for x in rb):
            return None
        if not rt or any(x is None or x <= 0 for x in rt):
            return None          # unknown, zero or negative values: caller must say UNRESOLVED, never guess
        rb_eq = 1 / sum(1 / x for x in rb)
        rt_eq = 1 / sum(1 / x for x in rt)
        return (rb_eq * rt_eq / (rb_eq + rt_eq), rb_eq)

    def top_bottom(self, ohms) -> tuple[float, float] | None:
        """(Rt, Rb) equivalents. FB->output reads Rt || (Rb + R_L), where R_L is the external rail load
        (1 / (1/R_out - 1/(Rt + Rb)) when R_out < Rt + Rb, or infinity when lightly loaded); an open top
        resistor reads Rb + R_L instead. Note: reconstructing R_L from Gate 5A R_out on the same board under
        test inflates R_L when Rtop is open, creating a blind spot whenever Rtop >= 10 * Rbottom."""
        if self.fb_to_gnd_range(ohms) is None:
            return None
        rt = 1 / sum(1 / self._leg(ohms, x) for x, _, _ in self.top)
        rb = 1 / sum(1 / self._leg(ohms, x) for x, _ in self.bottom)
        return rt, rb


@dataclass
class Analysis:
    nl: Netlist
    grounds: list[str]
    rails: list[str]                       # power nets including isolated intermediate nodes
    intermediate: dict[str, str]           # node -> how it was found
    dividers: list[Divider]
    programming: list[dict]
    usb_nets: list[str]
    cc_nets: list[str]
    i2c_nets: list[str]
    en_nets: list[dict]
    boot_nets: list[dict]
    battery: list[dict]
    test_points: dict[str, list[str]]      # net -> TP refs
    esd_parts: list[str]
    has_pintypes: bool
    fb_grounded: list[dict] = field(default_factory=list)   # FB pins on a ground net (no divider is built)
    arrays: dict[str, list[str]] = field(default_factory=dict)  # net -> resistor arrays (RN) on it, not resolved
    battery_bare: list[str] = field(default_factory=list)   # battery nets with no battery connector/holder/wire pad (per net)

    def voltage(self, net: str) -> float | None:
        return rail_voltage(net)


def _two_pin(nl: Netlist, ref: str) -> tuple[str, str] | None:
    pins = nl.pins_of(ref)
    nets = list(dict.fromkeys(pins.values()))
    return (nets[0], nets[1]) if len(pins) == 2 and len(nets) == 2 else None


def cathode_evidence(nl: Netlist, ref: str) -> tuple[str | None, bool]:
    """(cathode-side net, known). Known when a pin is unambiguously named K/C/KA/CATHODE, or A/ANODE on a two-net
    part, or pads are numbered K/A; contradictory labels (including conflicting pinfunction vs K/A pad number)
    return (None, False); named non-K/A functions return (None, False); otherwise KiCad's Device:D convention
    (pin 1 = K) is assumed and ``known`` is False."""
    pin_entries: dict[str, list[tuple[str, str]]] = {}
    for net, nodes in nl.nets.items():
        for n in nodes:
            if n.ref == ref:
                pin_entries.setdefault(n.pin, []).append((net, (n.pinfunction or "").upper()))
    all_entries = [e for lst in pin_entries.values() for e in lst]
    nets = {net for net, _ in all_entries}
    fns_all = {fn for _, fn in all_entries if fn}
    # 2-pin phototransistor (C = Collector, E = Emitter) is not a diode cathode
    is_ce_pair = "C" in fns_all and "E" in fns_all and not ({"K", "A", "ANODE", "CATHODE"} & fns_all)
    k_names = ("K", "CATHODE", "KA") if is_ce_pair else ("K", "C", "CATHODE", "KA")
    k_nets = {net for net, fn in all_entries if fn in k_names}
    a_nets = {net for net, fn in all_entries if fn in ("A", "ANODE")}
    fn_conflict = len(k_nets) > 1 or len(a_nets) > 1 or bool(k_nets & a_nets)
    fn_k: str | None = None
    if not fn_conflict:
        if k_nets:
            fn_k = next(iter(k_nets))
        elif a_nets and len(nets) == 2:
            a_net = next(iter(a_nets))
            fn_k = next(x for x in nets if x != a_net)
    # pads numbered K and A (many diode footprints) say it as plainly as a pin name
    kp_nets = {net for p, lst in pin_entries.items() if p.upper() == "K" for net, _ in lst}
    ap_nets = {net for p, lst in pin_entries.items() if p.upper() == "A" for net, _ in lst}
    pad_conflict = len(kp_nets) > 1 or len(ap_nets) > 1 or bool(kp_nets & ap_nets)
    pad_k: str | None = None
    if not pad_conflict:
        if kp_nets:
            pad_k = next(iter(kp_nets))
        elif ap_nets and len(nets) == 2:
            a_net = next(iter(ap_nets))
            pad_k = next(x for x in nets if x != a_net)
    if fn_conflict or pad_conflict or (fn_k and pad_k and fn_k != pad_k):
        return None, False
    if fn_k:
        return fn_k, True
    if pad_k:
        return pad_k, True
    # Named pins that are neither K nor A (A1/A2 of a bidirectional TVS, vendor names): the numbering
    # convention does not apply, so the cathode is unknown.
    if any(fn and fn != "~" and not fn.isdigit() for _, fn in all_entries):
        return None, False
    p1 = {net for net, _ in pin_entries.get("1", ())}
    return (next(iter(p1)) if len(p1) == 1 else None), False


def _cathode_net(nl: Netlist, ref: str) -> str | None:
    """Cathode-side net of a diode: pin named K (or the other pin of one named A), else pin 1 (KiCad Device:D)."""
    return cathode_evidence(nl, ref)[0]


_SHIELD_PIN_FN = re.compile(r"^(SHIELD|CASE|CHASSIS|SHELL|FRAME|GUARD|MTG|MOUNT)\d*$", re.I)
_FEEDTHROUGH_TEXT = re.compile(r"NFM|FEED.?THRU|FEEDTHROUGH|3.?TERM|EMI|FILT|C_Feedthrough", re.I)


def caps_to_ground(nl: Netlist, net: str, allowed_grounds: set[str] | None = None) -> list[str]:
    """Capacitors (C, CP) from ``net`` to a circuit ground (optionally restricted to ``allowed_grounds``).
    A three-terminal feedthrough capacitor counts when its ground pin is on circuit ground (not a case-shielded
    signal cap). A capacitor array (four pins or more) does not count: which pins pair up is not in the netlist.
    A capacitor to CHASSIS, EARTH or SHIELD is EMI filtering, not decoupling, and does not count."""
    out = []
    if is_ground(net):
        return out

    def gnd(x):
        if not (is_ground(x) and not is_chassis(x)):
            return False
        return allowed_grounds is None or x in allowed_grounds

    for ref in nl.refs_on(net, ("C", "CP")):
        nets = nl.nets_of(ref)
        pins = nl.pins_of(ref)
        n_pins = len(pins)
        if n_pins == 2:
            other = nl.other_net(ref, net)
            if other and other != net and gnd(other):
                out.append(ref)
        elif n_pins == 3 and any(gnd(x) for x in nets):
            # Exclude case-shielded AC coupling caps (ground pin named SHIELD/CASE/CHASSIS), mixed-ground ambiguity,
            # and non-feedthrough 3-pin caps bridging two distinct nets without affirmative feedthrough identification
            gnd_nets_here = [x for x in nets if is_ground(x) and not is_chassis(x)]
            if allowed_grounds is not None and not all(x in allowed_grounds for x in gnd_nets_here):
                continue
            gnd_fns = [n.pinfunction for g in nets if gnd(g) for n in nl.nets.get(g, []) if n.ref == ref]
            non_empty_gnd_fns = [fn for fn in gnd_fns if fn]
            if non_empty_gnd_fns and all(_SHIELD_PIN_FN.match(fn) for fn in non_empty_gnd_fns):
                continue
            comp = nl.components.get(ref)
            non_gnd = [x for x in nets if not is_ground(x)]
            if (comp and _FEEDTHROUGH_TEXT.search(comp.ident())) or len(non_gnd) == 1:
                out.append(ref)
    return out


def resistor_arrays(nl: Netlist, net: str) -> list[str]:
    """Resistor arrays (more than two pins) on ``net``. The netlist does not say which pins form one element,
    so ``resistors`` leaves them out; a rule that needs them reports them for a check by hand."""
    return [ref for ref in nl.refs_on(net, ("R", "RN", "RA", "RP")) if len(nl.pins_of(ref)) > 2]


def resistors(nl: Netlist, net: str) -> list[tuple[str, str, str | None]]:
    """(ref, value, other net) for every two-terminal resistor on ``net``. Multi-pin arrays are left out
    (see ``resistor_arrays``): guessing their element pairs gives wrong answers."""
    out = []
    for ref in nl.refs_on(net, ("R", "RT", "TH", "NTC", "RN")):
        if len(nl.pins_of(ref)) != 2:
            continue
        out.append((ref, nl.components[ref].value if ref in nl.components else "", nl.other_net(ref, net)))
    return out


def is_bulk_tvs(nl: Netlist, ref: str) -> bool:
    """A power TVS (SMAJ, SMBJ, P6KE ...) is a two-terminal part. A multi-line array such as SMF05C is a
    signal ESD part, even though its name starts the same way."""
    c = nl.components.get(ref)
    return bool(c and BULK_TVS.search(c.ident()) and len(nl.pins_of(ref)) == 2)


def _series_leg(nl: Netlist, fb_net: str, ref: str, stop: set[str]) -> tuple[list[str], str | None, bool]:
    """Follow a resistor away from the FB node through nodes whose only DC-conducting parts are two series
    resistors (VOUT-R1-MID-R2-FB, stepping past midpoint test points or feedforward capacitors). Returns the
    refs in order, the far net, and whether traversal hit the chain limit."""
    chain, here = [ref], fb_net
    net = nl.other_net(ref, here)
    limit = 50
    while net and not is_ground(net) and net not in stop:
        if len(chain) >= limit:
            return chain, None, True
        nodes = nl.nets.get(net, [])
        # Test points, mounting holes, fiducials and capacitors draw no DC current, so step past them
        dc_refs = {n.ref for n in nodes if n.ref != chain[-1]
                   and (n.ref not in nl.components or nl.components[n.ref].prefix not in ("TP", "H", "MH", "FID", "C", "CP"))}
        if len(dc_refs) != 1:
            break
        nxt = next(iter(dc_refs))
        c = nl.components.get(nxt)
        if not c or c.prefix not in ("R", "RT", "TH", "NTC", "RN") or len(nl.pins_of(nxt)) != 2 or nxt in chain:
            break
        chain.append(nxt)
        net = nl.other_net(nxt, net)
    return chain, net, False


def _real_partners(nl: Netlist, net: str, exclude_ref: str) -> list[str]:
    """Non-mechanical, non-test-point component refs on ``net`` other than ``exclude_ref``."""
    return [n.ref for n in nl.nets.get(net, []) if n.ref != exclude_ref
            and (n.ref not in nl.components or nl.components[n.ref].prefix not in ("TP", "H", "MH", "FID"))]


_COMP_PIN = re.compile(r"^(COMP\d*|ITH|VC|SS|CSS|SOFT_?START)$", re.I)
_IC_GND_PIN = re.compile(r"^([ADPST]?GND\d*|VSS\d*|[ADP]VSS\d*|EP|PAD|THERMAL|RTN|COM)$", re.I)
_IC_GND_EXPLICIT = re.compile(r"^([ADPST]?GND\d*|VSS\d*|[ADP]VSS\d*)$", re.I)
_NC_PIN_FN = re.compile(r"^(NC|N\.C\.?|DNC)(\d+|_\w*)?$", re.I)
_UPSTREAM_INPUT_NET = re.compile(r"^(?:V?IN\d*|DC_?IN|CHG_?IN|EXT_?PWR|ADAPT\w*|VBUS|VUSB)$", re.I)


def _diode_forward_pair(a: str, b: str, cathode: str) -> bool:
    """True when power propagates from ``a`` to ``b`` across a unidirectional diode with ``cathode`` on one side.
    Positive rails conduct A->K (never uphill from a lower positive voltage to a higher positive voltage, and never
    from a numbered regulated rail back into an unnumbered upstream VIN/DC_IN/VBUS discharge diode);
    negative rails conduct K->A (cathode toward the more-negative source; never A->K into a negative cathode)."""
    va, vb = rail_voltage(a), rail_voltage(b)
    if va is not None and va < 0:
        if b == cathode:
            return False
        return vb is None or (vb <= 0 and vb >= va)
    if b != cathode:
        return False
    # Unknown/non-negative anode feeding a known negative cathode: negative rail powers K->A, not A->K
    if vb is not None and vb < 0 and (va is None or va > vb):
        return False
    if va is not None and vb is not None and va >= 0 and vb > va:
        return False
    # Reverse-protection / LDO discharge diode (e.g. anode +3V3 -> cathode VIN/DC_IN/VBUS) never powers VIN from +3V3
    if va is not None and va > 0 and vb is None and _UPSTREAM_INPUT_NET.match(short_net(b)) and not _UPSTREAM_INPUT_NET.match(short_net(a)):
        return False
    return True


def analyze(nl: Netlist) -> Analysis:
    nl = nl.fitted()
    grounds = nl.ground_nets()
    rails = list(dict.fromkeys(nl.power_nets()))
    switch = set(nl.switch_nets())        # not rails, but the inductor on one leads to a rail
    pt_init = power_tree(nl)
    for part in pt_init.parts.values():
        for onet in part.outputs:
            if onet not in rails and not is_ground(onet) and onet not in switch and not onet.lower().startswith("unconnected-"):
                rails.append(onet)
    intermediate: dict[str, str] = {}
    has_pintypes = any(n.pintype == "power_in" for nodes in nl.nets.values() for n in nodes)

    def is_fb(fn: str) -> bool:
        return bool(fn) and any(FB_PIN.match(t) for t in _pin_tokens(fn))

    # Isolated intermediate power nodes: the far side of a two-pin series diode, fuse, ferrite, inductor or
    # <= 1 Ω link from a rail (stepping through unloaded midpoints like VBUS -> F1 -> MID -> D1 -> CHG_IN),
    # promoted when that node carries bulk capacitance or feeds power_in pins. Load-switch ICs and MOSFETs
    # are tracked separately in power_tree().
    powered = set(rails) | switch
    powered_via: dict[str, str] = {}
    changed = True
    while changed:
        changed = False
        for ref, comp in nl.components.items():
            zero_ohm = comp.prefix == "R" and comp.ohms is not None and comp.ohms <= 1.0
            if (comp.prefix not in ("D", "F", "FB", "L") and not zero_ohm) \
                    or LED_TEXT.search(comp.ident()):
                continue
            pair = _two_pin(nl, ref)
            if not pair:
                continue
            if comp.prefix == "D":
                if BIDIR_DIODE.search(comp.ident()):
                    continue
                cathode, known = cathode_evidence(nl, ref)
                if cathode not in pair or not known:
                    continue        # unknown or bidirectional diode: never invent a one-way power path
            else:
                cathode = None
            for a, b in (pair, pair[::-1]):
                if a in powered and b in rails and b not in intermediate and comp.prefix == "D" and _diode_forward_pair(a, b, cathode):
                    intermediate[b] = f"joined to {a} through {ref} ({comp.value}): probe it separately"
                if comp.prefix == "D" and not _diode_forward_pair(a, b, cathode):
                    continue        # reverse-blocked or uphill diode: does not power b from a
                if a in powered and not is_ground(b) and b not in switch:
                    # A <= 1 ohm resistor onto an FB/ADJ or control-only node (e.g. shorted 0R top FB resistor with C_ADJ,
                    # or a 0R EN strap with a filter cap) must never promote that control/feedback net into rails.
                    feeds_power = any(n.pintype in ("power_in", "power_out") for n in nl.nets.get(b, []))
                    has_fb_or_ctl = any(
                        is_fb(n.pinfunction)
                        or any(
                            EN_PIN.match(t) or PROG_PIN.match(t) or BOOT_PIN.match(t) or I2C_PIN.match(t)
                            for t in _pin_tokens(n.pinfunction or "")
                        )
                        for n in nl.nets.get(b, [])
                        if n.pintype not in ("power_in", "power_out")
                    )
                    if zero_ohm and has_fb_or_ctl and not feeds_power:
                        continue
                    if b not in powered:
                        powered.add(b)
                        powered_via[b] = f"behind {ref} ({comp.value}) from {a}"
                        changed = True
                    if b not in rails:
                        if caps_to_ground(nl, b) or feeds_power:
                            rails.append(b)
                            intermediate[b] = powered_via.get(b, f"behind {ref} ({comp.value}) from {a}")
                            changed = True

    def _ic_has_circuit_ground(ic_ref: str) -> bool:
        if not ic_ref:
            return False
        for g in nl.nets_of(ic_ref):
            if is_ground(g) and not is_chassis(g):
                for x in nl.nets.get(g, []):
                    if x.ref != ic_ref or is_fb(x.pinfunction) or x.pintype == "no_connect":
                        continue
                    fn = (x.pinfunction or "").strip()
                    toks = _pin_tokens(fn)
                    if any(_NC_PIN_FN.match(t) for t in toks):
                        continue
                    if x.pintype == "power_in" or any(_IC_GND_PIN.match(t) for t in toks):
                        return True
                    # Unnamed / generic numeric pin on circuit ground (not an enable/control/prog pin)
                    if not fn or fn == "~" or fn.isdigit():
                        return True
        for nname in nl.nets_of(ic_ref):
            for x in nl.nets.get(nname, []):
                if x.ref == ic_ref and not is_fb(x.pinfunction):
                    # On non-ground nets (e.g. inverting buck-boost with IC GND on -VOUT), only explicit GND/VSS
                    # pin functions count (never EP/PAD/THERMAL/TAB, which on SOT-223 LM317/AMS1117 sits on VOUT).
                    if any(_IC_GND_EXPLICIT.match(t) for t in _pin_tokens(x.pinfunction or "")):
                        return True
        return False

    dividers, fb_grounded = [], []
    for net, nodes in nl.nets.items():
        fb_nodes = [n for n in nodes if is_fb(n.pinfunction)]
        if is_ground(net):
            # FB on GND: never sweep every pull-down on the board into a "divider". An ADJ/VADJ pin on circuit GND
            # (never CHASSIS) is a fixed-output or ~1.25 V setting of an LM317/AMS1117-style part, so it is not
            # reported here. A part with another pin on circuit ground (a ground-referenced LDO with an ADJ pin) IS reported.
            for n in fb_nodes:
                is_adj = any(re.match(r"^V?ADJ$", t, re.I) for t in _pin_tokens(n.pinfunction or ""))
                if not is_adj or is_chassis(net) or _ic_has_circuit_ground(n.ref):
                    fb_grounded.append({"ic": n.ref, "pin": n.pin, "function": n.pinfunction, "net": net})
            continue
        if not fb_nodes and not re.search(r"(^|[_/])V?FB\d?($|_)", net, re.I):
            continue
        rs = resistors(nl, net)
        if not rs and not fb_nodes:
            continue
        d = Divider(ic=fb_nodes[0].ref if fb_nodes else "", pin=fb_nodes[0].pin if fb_nodes else "", net=net,
                    extra_ics=[(n.ref, n.pin) for n in fb_nodes[1:]], has_array=bool(resistor_arrays(nl, net)))
        if fb_nodes and any(re.match(r"^V?ADJ$", t, re.I) for t in _pin_tokens(fb_nodes[0].pinfunction or "")):
            d.floating = not _ic_has_circuit_ground(d.ic)
        out_pin = any(n.pintype == "power_out" or any(PWR_OUT_PIN.match(t) for t in _pin_tokens(n.pinfunction or ""))
                      for n in nodes if not is_fb(n.pinfunction or ""))
        if net in rails or out_pin:
            # FB/VOS/VSENSE tied straight to a rail or output pin (netlint verifies ownership and floating topology)
            d.tied = True
            dividers.append(d)
            continue
        for ref, val, other in rs:
            chain, far, trunc = _series_leg(nl, net, ref, set(rails))
            if trunc:
                d.truncated = True
                continue
            if len(chain) > 1:
                d.chains[ref] = chain
                val = " + ".join([val] + [f"{x} {nl.components[x].value}" for x in chain[1:]])
                other = far
            last_ref = chain[-1]
            # Check if both pins of a single resistor sit on the FB net itself (shorted to FB)
            if other is None and len(chain) == 1 and nl.nets_of(ref) == {net}:
                d.open.append((ref, val, net))
            elif other and is_ground(other):
                d.bottom.append((ref, val))
                d.bottom_nets[ref] = other
            elif not other or other == net or other.lower().startswith("unconnected-") \
                    or not _real_partners(nl, other, last_ref):
                d.open.append((ref, val, other or "?"))     # goes nowhere: not a top leg, FB sees no output
            else:
                # Series RC feedforward/compensation branch (FB - R_ff - MID - C_ff - VOUT/GND) is open at DC.
                # If the far node is a rail-named net whose ONLY other part is a capacitor, it is an electrically open rail!
                partners = _real_partners(nl, other, last_ref)
                if partners and all(p in nl.components and nl.components[p].prefix in ("C", "CP") for p in partners):
                    if other in rails:
                        d.open.append((ref, val, other))
                    continue
                if other not in rails:
                    dc_nodes = [
                        n for n in nl.nets.get(other, [])
                        if n.ref != last_ref
                        and (n.ref not in nl.components or nl.components[n.ref].prefix not in ("TP", "H", "MH", "FID", "C", "CP"))
                    ]
                    if not dc_nodes:
                        d.open.append((ref, val, other))
                        continue
                    if all(any(_COMP_PIN.match(t) for t in _pin_tokens(n.pinfunction or "")) for n in dc_nodes):
                        continue
                    if all(n.pintype == "input" for n in dc_nodes):
                        d.open.append((ref, val, other))
                        continue
                d.top.append((ref, val, other))
        has_led = any(nl.components[x].prefix == "LED"
                      or (nl.components[x].prefix == "D" and LED_TEXT.search(nl.components[x].ident()))
                      for x in nl.refs_on(net) if x in nl.components)
        d.led = has_led and not d.top
        dividers.append(d)

    programming = []
    charger_refs: set[str] = set()
    for ref, comp in nl.components.items():
        if CHARGER_TEXT.search(comp.ident()):
            charger_refs.add(ref)
            continue
        p_fns = [t for nname in nl.nets_of(ref) for x in nl.nets.get(nname, []) if x.ref == ref for t in _pin_tokens(x.pinfunction or "")]
        if any(BAT_PIN.match(t) and not BATT_SIG.search(t) and not _BAT_SIG_PIN.match(t) for t in p_fns) \
                or any(_CHARGER_ONLY_PROG.match(t) for t in p_fns):
            charger_refs.add(ref)
    for net, nodes in nl.nets.items():
        for n in nodes:
            comp_n = nl.components.get(n.ref)
            if comp_n and comp_n.prefix in ("J", "CN", "CON", "P", "TP", "H", "MH", "FID", "BT", "BAT", "SW", "S", "BTN"):
                continue
            # a combined name ('TS/NTC', 'PROG/EN', '~{ISET}') is checked name by name
            names = [x for x in re.split(r"/", re.sub(r"[~{}]", "", n.pinfunction or "")) if x]
            kind = next((x.upper() for x in names if PROG_PIN.match(x)), None)
            if kind:
                if kind in ("TEMP", "THM") and (n.pintype in ("output", "power_out") or n.ref not in charger_refs):
                    continue
                programming.append({"ic": n.ref, "pin": n.pin, "function": n.pinfunction, "net": net,
                                    "grounded": is_ground(net), "parts": resistors(nl, net), "kind": kind,
                                    "safety": any(SAFETY_PROG.match(x) for x in names)})

    def pin_nets(rx: re.Pattern) -> list[dict]:
        out = []
        for net, nodes in nl.nets.items():
            if is_ground(net) or net in rails:
                continue
            for n in nodes:
                if n.pinfunction and _match_pin_token(n.pinfunction, rx) is not None:
                    out.append({"ic": n.ref, "pin": n.pin, "function": n.pinfunction, "net": net,
                                "parts": resistors(nl, net), "caps": caps_to_ground(nl, net),
                                "switches": nl.refs_on(net, ("SW", "S", "BTN"))})
        return out

    usb = [
        n for n, nodes in nl.nets.items()
        if (not _DISP_DP.search(n) and USB_NET.search(n))
        or any(
            USB_PIN.match(t)
            and not (x.ref in nl.components and _NON_USB_PART.search(nl.components[x.ref].ident()))
            for x in nodes for t in _pin_tokens(x.pinfunction or "")
        )
    ]
    cc = [n for n, nodes in nl.nets.items()
          if CC_NET.search(n) or any(re.match(r"^(?:[AB]5_)?CC_?[12]$", t, re.I) for x in nodes for t in _pin_tokens(x.pinfunction or ""))]
    i2c = [n for n, nodes in nl.nets.items()
           if not is_ground(n) and n not in rails and not n.lower().startswith("unconnected-")
           and (I2C_NET.search(n) or any(I2C_PIN.match(t) for x in nodes for t in _pin_tokens(x.pinfunction or "")))]

    _MECH_PAD = re.compile(r"^(?:MP|SH|MH|MTG|SHIELD|SHELL|CASE|TAB|FRAME|S)\d*$", re.I)
    _HOLDER_NON_POS_FN = re.compile(
        r"^(?:-|NEG|MINUS|B-|GND\w*|VSS\w*|NTC|TS|TH|THM|TEMP|THERM\w*|ID|T|SHIELD|SHELL|CASE|MP\d*|NC\d*|DNC)$",
        re.I,
    )

    def _is_mech_pad(ref_c: str, pin_num: str, pin_net: str) -> bool:
        if _MECH_PAD.match(pin_num or ""):
            return True
        for x in nl.nets.get(pin_net, []):
            if x.ref == ref_c and x.pin == pin_num and x.pinfunction and _SHIELD_PIN_FN.match(x.pinfunction):
                return True
        return False

    def _batt_minus_pins(ref_c: str, pins_r: dict[str, str]) -> list[str]:
        # Prefer explicit BATT_MINUS pins over circuit GND when both exist on a protected pack connector,
        # and never treat mechanical mounting/shield pads (MP, SH, ...) as electrical battery return contacts.
        explicit_m = sorted(
            p for p, n in pins_r.items()
            if BATT_MINUS.search(short_net(n)) and not _NON_BATT_CELL.search(short_net(n))
            and not _is_mech_pad(ref_c, p, n)
        )
        if explicit_m:
            return explicit_m
        return sorted(
            p for p, n in pins_r.items()
            if is_ground(n) and not is_chassis(n) and not _is_mech_pad(ref_c, p, n)
        )

    battery, battery_nets = [], []
    seen_batt_refs: set[tuple[str, str]] = set()
    for net in nl.nets:
        if is_battery_rail(net):
            # Stepper motor A+/A-/B+/B- header protection: bare 'B+' on a connector that also carries 'A+'/'A-' is a motor coil
            is_bare_b_plus = short_net(net).upper() == "B+"
            conns_for_net = []
            for r in nl.refs_on(net, BATT_CONN):
                pins_r = nl.pins_of(r)
                if is_bare_b_plus:
                    s_nets = {short_net(n).upper() for n in pins_r.values()}
                    if "A+" in s_nets or "A-" in s_nets:
                        continue
                conns_for_net.append((r, pins_r))
            if is_bare_b_plus and not conns_for_net and any(
                "A+" in {short_net(n).upper() for n in nl.pins_of(r).values()}
                for r in nl.refs_on(net, BATT_CONN)
            ):
                continue
            battery_nets.append(net)
            for r, pins_r in conns_for_net:
                plus = sorted(p for p, n in pins_r.items() if n == net and not _is_mech_pad(r, p, n))
                minus = _batt_minus_pins(r, pins_r)
                val = nl.components[r].value if r in nl.components else ""
                battery.append({"ref": r, "net": net, "pins": pins_r, "value": val, "plus": plus, "minus": minus})
                seen_batt_refs.add((r, net))
    # Dedicated cell holders (BT, BAT) on nets not matched by is_battery_rail (e.g. +4V2, VRTC, Net-(BT1-Pad1))
    for r, comp in nl.components.items():
        if comp.prefix not in ("BT", "BAT"):
            continue
        if any(sr == r for sr, _ in seen_batt_refs):
            continue
        pins_r = nl.pins_of(r)
        pin_fns = {
            x.pin: (x.pinfunction or "").strip()
            for nname in set(pins_r.values())
            for x in nl.nets.get(nname, [])
            if x.ref == r
        }
        cand_pos: list[tuple[str, str]] = []
        for p, n in pins_r.items():
            if not n or is_ground(n) or n.lower().startswith("unconnected-") or _is_mech_pad(r, p, n):
                continue
            sn = short_net(n)
            if BATT_MINUS.search(sn) or BATT_NEG.search(sn) or BATT_SIG.search(sn) or _BAT_SIG_PIN.match(sn):
                continue
            if _SIGNAL_PREFIX.match(sn) or _SIGNALISH.search(sn):
                continue
            if pin_fns.get(p) and _HOLDER_NON_POS_FN.match(pin_fns[p]):
                continue
            cand_pos.append((p, n))
        # Prefer explicit '+'/POS or named power nets over anonymous Net-(BT1-Pad2) return leads to protection FETs
        explicit_pos = {
            n for p, n in cand_pos
            if not n.startswith("Net-(") or pin_fns.get(p, "").upper() in ("+", "POS", "PLUS", "B+", "BAT+", "VBAT")
        }
        if explicit_pos:
            pos_nets = sorted(explicit_pos)
        else:
            # All remaining nets are anonymous Net-(...): pick only pin 1 (if present) rather than both pads
            p1_net = next((n for p, n in cand_pos if p == "1"), None)
            pos_nets = [p1_net] if p1_net else sorted({n for _, n in cand_pos})
        minus = _batt_minus_pins(r, pins_r)
        for pnet in pos_nets:
            plus = sorted(p for p, n in pins_r.items() if n == pnet and not _is_mech_pad(r, p, n))
            battery.append({"ref": r, "net": pnet, "pins": pins_r, "value": comp.value, "plus": plus, "minus": minus})
            seen_batt_refs.add((r, pnet))

    tps: dict[str, list[str]] = {}
    for ref, comp in nl.components.items():
        if comp.prefix == "TP":
            for net in nl.nets_of(ref):
                tps.setdefault(net, []).append(ref)

    def _is_varistor(r: str, c) -> bool:
        if c.prefix != "RV" or len(nl.pins_of(r)) != 2 or POT_TEXT.search(c.ident()):
            return False
        if VARISTOR_TEXT.search(c.ident()):
            return True
        # Require affirmative varistor evidence (explicit voltage rating like '5.5V' or '18V');
        # an unidentified 2-pin RV valued 'UNKNOWN', 'R_Variable', '10k', etc. is NOT confirmed ESD protection.
        val = (c.value or "").strip()
        if not val or val in ("?", "~", "-"):
            return False
        v, unit = _parse(val)
        return v is not None and unit == "V"

    esd = [r for r, c in nl.components.items()
           if (c.prefix in ("D", "TVS", "ESD") and (ESD_TEXT.search(c.ident()) or BULK_TVS.search(c.ident())))
           or (c.prefix in ("U", "IC") and ESD_TEXT.search(c.ident()))
           or _is_varistor(r, c)]
    arrays = {}
    for net in nl.nets:
        found = resistor_arrays(nl, net)
        if found:
            arrays[net] = found
    # a battery net with no connector, holder or wire pad on it (a cell soldered to test pads): the polarity
    # checks still apply, so the caller lists these nets instead of silently skipping them
    bare = [n for n in battery_nets if not any(b["net"] == n for b in battery)]
    return Analysis(nl, grounds, rails, intermediate, dividers, programming, usb, cc, i2c,
                    pin_nets(EN_PIN), pin_nets(BOOT_PIN), battery, tps, esd, has_pintypes, fb_grounded, arrays, bare)


def probe_point(a: Analysis, net: str) -> str:
    """Where to put the meter probe for a net: a test point (with pad number if multi-pin), else a reachable pad
    (a capacitor, a connector or mounting hole, a two-pin passive), and only then an IC pad."""
    nl = a.nl
    if net in a.test_points:
        pts = []
        for tp in a.test_points[net]:
            pins = nl.pins_of(tp)
            if len(set(pins.values())) > 1:
                pad = next((p for p, n in pins.items() if n == net), "?")
                pts.append(f"{tp} pad {pad}")
            else:
                pts.append(tp)
        return ", ".join(pts)
    for prefixes in (("C",), ("J", "H", "MH", "CN", "P"), ("R", "L", "FB", "D")):
        refs = nl.refs_on(net, prefixes)
        if refs:
            pins = nl.pins_of(refs[0])
            pad = next((p for p, n in pins.items() if n == net), "?")
            return f"{refs[0]} pad {pad}"
    nodes = nl.nets.get(net, [])
    return f"{nodes[0].ref} pad {nodes[0].pin} (check it is reachable)" if nodes else "?"


# ---------------------------------------------------------------- power tree and enable dependencies
# Most real symbols mark every pin "passive", so power roles come from pin names, with pin types as a fallback.
PWR_IN_PIN = re.compile(r"^(V?IN\d?|VI\d?|PVIN\d?|AVIN|VBUS|VAC|AC|USB|VCC\w*|VDD\w*|VSUP|VS|VPWR|SUPPLY|CHG_?IN|DC_?IN|BAT\w*|VBAT\w*)$", re.I)
# A converter, charger or switch takes power on one of these. A part whose only supply pins are VDD/VCC (MCU, sensor,
# op-amp) is a load, not a power part, unless a pin is typed power_out.
STRONG_IN_PIN = re.compile(r"^(V?IN\d?|VI\d?|PVIN\d?|AVIN|VBUS|VAC|AC|USB|VSUP|VS|VPWR|SUPPLY|CHG_?IN|DC_?IN)$", re.I)
BARE_IN_PIN = re.compile(r"^IN\d?$", re.I)
PWR_OUT_PIN = re.compile(
    r"^(V?OUT(?:_?[A-D\d]\w*|\w*)|VO(?:_?[A-D\d])?|SYS|VSYS|PMID|SW(?:_?[A-D\d])?|LX(?:_?[A-D\d])?|L[12]|PH\d?"
    r"|BUCK\w*|VREG\w*|REGN|INTVCC|LDO\w*|BAT\w*|VBAT\w*)$",
    re.I,
)
BARE_OUT_PIN = re.compile(r"^OUT\d?$", re.I)
BAT_PIN = re.compile(r"^V?BAT", re.I)
# Inputs that choose whether, or how, a power part runs. Outputs such as PG, CHG or STAT are left out on purpose.
SHDN_PIN = re.compile(
    r"^(?:SHDN\w*|SD|SYSOFF|OFF|INH\w*|(?:LDO|BUCK|DCDC|REG|PWR|SW|CH|VOUT|SYS|MAIN|AUX)\d*_?SHDN\d*)$",
    re.I,
)  # asserted = off
MODE_PIN = re.compile(r"^(EN\d+|MODE\d?|SEL\d?|PSEL|ISEL|ILIM_?SEL|IN_?SEL|USB_?SEL|PS_?SYNC)$", re.I)  # low = a mode
# regulator-specific output names: with an enable pin or a regulator part name they make a power part on their own
# (a passive-typed CMOS LDO: VDD, VOUT, CE, VSS)
STRONG_OUT_PIN = re.compile(
    r"^(VOUT(?:_?[A-D\d])?|VO(?:_?[A-D\d])?|SW(?:_?[A-D\d])?|LX(?:_?[A-D\d])?|BUCK_?[A-D\d]+|LDO_?[A-D\d]+|"
    r"VSYS|VREG|VREG_?OUT\d?|REGN|INTVCC)$",
    re.I,
)
_OUT_NON_PWR = re.compile(
    r"_(?:SENSE|SNS|PG|PGOOD|OK|EN|ENABLE|FB|VFB|MON|DET|STAT|FLT|FAULT|INT|IRQ|COMP|SS|ILIM|ISET|SYNC|MODE|SEL|CTRL)\d*$",
    re.I,
)
REG_TEXT = re.compile(r"LDO|REGULAT|BUCK|BOOST|DC-?DC|CONVERTER|CHARGER|LOAD.?SW|\bPMIC\b", re.I)
CTRL_PIN = re.compile(
    r"^(EN\w*|ENABLE\w*|CE\d*|CHG_?EN\w*|BAT_?EN\d*|SHDN\w*|SD|ON|ON[/_]?OFF\w*|OFF|SYSOFF|PSEL|ISEL|ILIM_?SEL|IN_?SEL|"
    r"USB_?SEL|MODE\d?|PS_?SYNC|CTRL\d?|SEL\d?|PROG_?EN|RUN|UVLO|ACOK_?IN|INH\w*"
    r"|(?:LDO|BUCK|DCDC|REG|PWR|SW|CH|VOUT|SYS|MAIN|AUX)\d*_?(?:EN|CE|SHDN|ON)\d*)$",
    re.I,
)
# Exact bases that allow a bare trailing 'N' (no underscore) to mark active-low: 'RSTN' -> 'RST', 'SHDNN' -> 'SHDN'.
# Does not strip 'N' from 'EN_IN', 'EN_ON', 'EN_MAIN', 'ENABLE_IN', or 'CEN'.
_BARE_LOW_BASE = re.compile(r"^(EN\d*|ENABLE|SHDN|SD|RST|RESET|DIS|INH|RUN|ON_?OFF)$", re.I)
_ACT_LOW_B_BASE = re.compile(r"^(RST|RESET|SHDN|SD|CE|CS|OE|IRQ|INT|FLT|PG|WP|HOLD|INH)$", re.I)
_ACT_LOW_PREFIX_NAME = re.compile(r"^(NRST\w*|NRESET\w*|XRES\w*|MCLR\w*|NEN\d*|NCE\d*|NSHDN\w*)$", re.I)


def _low_base(s: str) -> str | None:
    """'CE_N' -> 'CE', 'RSTN' -> 'RST': the name without a trailing _N (for any control/reset pin), _B (for reset/
    shutdown/enable bar pins), or bare N (for exact bases like RSTN, SHDNN). 'EN_IN', 'EN_ON', 'EN_MAIN', 'CEN',
    'SHDN', 'RUN' and 'ON' stay as they are."""
    m = re.match(r"^(.+)_N$", s, re.I)
    if m and (CTRL_PIN.match(m.group(1)) or EN_PIN.match(m.group(1))):
        return m.group(1)
    m = re.match(r"^(.+)_B$", s, re.I)
    if m and _ACT_LOW_B_BASE.match(m.group(1)):
        return m.group(1)
    m = re.match(r"^(.+)N$", s, re.I)
    if m and _BARE_LOW_BASE.match(m.group(1)):
        return m.group(1)
    return None


def _clean_single_tok(tok: str) -> str:
    s = (tok or "").replace("~", "").replace("{", "").replace("}", "").strip().rstrip("#*").lstrip("/!")
    if re.match(r"^n[A-Z]{2,}", s) or re.match(r"^N(?:EN\d*|CE\d*|SHDN\w*)$", s):
        s = s[1:]
    return _low_base(s) or s


def _raw_slash_tokens(fn: str) -> list[str]:
    """Split a KiCad multiplexed pin function into raw slash-separated tokens, preserving ON/OFF, PS/SYNC,
    and a leading active-low '/' on the first token (e.g. '/EN/UVLO' -> ['/EN', 'UVLO'])."""
    s = (fn or "").strip()
    if not s:
        return []
    bare = s.replace("~", "").replace("{", "").replace("}", "").lstrip("/!")
    if re.match(r"^ON/OFF", bare, re.I) or re.match(r"^PS/SYNC$", bare, re.I):
        return [s]
    if s.startswith("/") and "/" not in s[1:]:
        return [s]
    lead_slash = s.startswith("/")
    parts = [p.strip() for p in s.lstrip("/").split("/") if p.strip()]
    if lead_slash and parts:
        parts[0] = "/" + parts[0]
    return parts or [s]


def _pin_tokens(fn: str) -> list[str]:
    """All normalized function names carried by a KiCad pin (e.g. 'PC6/~{RESET}' -> ['PC6', 'RESET'])."""
    raw = _raw_slash_tokens(fn)
    if not raw:
        return []
    out = []
    for tok in raw:
        bare = tok.replace("~", "").replace("{", "").replace("}", "").strip().rstrip("#*").lstrip("/!")
        if re.match(r"^ON/OFF", bare, re.I):
            out.append("ON_" + bare[3:])
        elif re.match(r"^PS/SYNC$", bare, re.I):
            out.append("PS_SYNC")
        else:
            c = _clean_single_tok(tok)
            if c and c not in out:
                out.append(c)
            if bare and bare not in out:
                out.append(bare)
    return out


def _match_pin_token(fn: str, rx: re.Pattern) -> str | None:
    """Return the first raw slash-token of ``fn`` whose raw or normalized name matches ``rx`` (else None)."""
    for tok in _raw_slash_tokens(fn):
        bare = tok.replace("~", "").replace("{", "").replace("}", "").strip().rstrip("#*").lstrip("/!")
        norm = _pin_name(tok)
        if rx.match(bare) or rx.match(norm or "-"):
            return tok
    return None


def _pin_name(fn: str) -> str:
    """'~{CE}' -> 'CE', 'nSHDN' -> 'SHDN', 'EN/UVLO' -> 'EN', '/CE' -> 'CE', 'CE_N' -> 'CE', 'ON/~{OFF}' -> 'ON_OFF'."""
    s = (fn or "").replace("~", "").replace("{", "").replace("}", "").strip().rstrip("#*").lstrip("/!")
    if re.match(r"^ON/OFF", s, re.I):
        s = "ON_" + s[3:]                    # ON/OFF is one name
    if re.match(r"^PS/SYNC$", s, re.I):
        s = "PS_SYNC"                        # PS/SYNC is one name, not PS
    s = s.split("/")[0] if "/" in s else s
    if re.match(r"^n[A-Z]{2,}", s) or re.match(r"^N(?:EN\d*|CE\d*|SHDN\w*)$", s):
        s = s[1:]
    return _low_base(s) or s


def active_low(fn: str) -> bool:
    """'~{CE}', '/CE', '!CE', 'nSHDN', 'EN_N', 'CE_N', 'RSTN', 'RESET#', 'NRST', 'NRESET', 'MCLR', 'XRES',
    'RST_B' are active-low. Only the first slash-separated name counts: 'ON/~{OFF}' and 'EN/~{DIS}' are
    active-high, '~{ON}/OFF' is active-low."""
    s = (fn or "").strip()
    if s[:1] in ("/", "!"):
        return True
    tok = s.split("/")[0].strip()
    if "~" in tok or re.match(r"^n[A-Z]{2,}", tok):
        return True
    bare = tok.replace("{", "").replace("}", "")
    if _ACT_LOW_PREFIX_NAME.match(bare):
        return True
    return bool(re.search(r"(_N|#|\*)$", bare, re.I)) or _low_base(bare) is not None


def cold_start_effect(fn: str, is_channel: bool = False) -> str:
    """What a control pin does when it reads 0 V at a cold start: 'off', 'on' or 'mode'.

    When ``is_channel`` is True (e.g. EN1/EN2 on a multi-channel regulator with VOUT1/VOUT2), numbered EN pins
    act as channel enables ('off' when low, or 'on' if active-low) rather than a charger mode pin.
    """
    matched = _match_pin_token(fn, CTRL_PIN) or fn
    name = _pin_name(matched)
    if MODE_PIN.match(name) and not (is_channel and re.match(r"^EN\d+$", name, re.I)):
        return "mode"
    if SHDN_PIN.match(name):
        return "off" if active_low(matched) else "on"
    return "on" if active_low(matched) else "off"


def channel_tag(pin_fn: str) -> str | None:
    """Extract a prefix-preserving channel tag from a pin name: 'BUCK1'/'EN_BUCK1'/'BUCK1_EN' -> 'BUCK1',
    'LDO1'/'EN_LDO1'/'LDO1_EN' -> 'LDO1', 'EN2'/'SW2'/'VOUT2' -> '2', 'ENB'/'SWB'/'VOUTB' -> 'B'.
    Returns None for non-channel pins or buck-boost L1/L2 inductor pins."""
    pname = _pin_name(pin_fn or "").upper()
    if not pname or re.match(r"^L[12]$", pname):
        return None
    mt = re.match(
        r"^(?:(?:EN|ENABLE|CE|SHDN|ON|V?FB|ADJ|VADJ|VSENSE|VOS)_?)?(BUCK|LDO|DCDC|CH)_?(\d+|[A-D])"
        r"(?:_(?:EN|CE|SHDN|ON|OUT|SW|V?FB|ADJ|VADJ|VSENSE|VOS))?$",
        pname,
    )
    if mt:
        return f"{mt.group(1)}{mt.group(2)}"
    m = re.search(r"(?<!\d)(\d+)$", pname)
    if m:
        return m.group(1)
    ml = re.match(r"^(?:EN|ENABLE|CE|SHDN|ON|V?OUT|VO|SW|LX|V?FB|ADJ|VADJ|VSENSE|VOS)_?([A-D])$", pname)
    if ml:
        return ml.group(1)
    return None


@dataclass
class PowerPart:
    ref: str
    inputs: set[str]
    outputs: set[str]
    controls: list[tuple[str, str, str]]   # (pin, function, net)
    supply: set[str] = field(default_factory=set)   # the inputs it takes power from (VIN, VBUS, BAT in), not VDD/VCC bias
    out_pins: dict[str, set[str]] = field(default_factory=dict)   # output net -> pin names on it

    def channel_outputs(self, fn: str) -> set[str] | None:
        """For a multi-channel part, the outputs of the control pin's own channel: EN2 -> VOUT2/SW2/LX2,
        EN_BUCK1 -> BUCK1 (distinct from LDO1), or lettered channels ENB -> VOUTB/SWB. None when the pin
        has no channel tag or no output carries it."""
        matched = _match_pin_token(fn, CTRL_PIN) or fn
        tag = channel_tag(matched)
        if not tag:
            return None
        has_unnumbered_vout = any(
            re.match(r"^(?:V?OUT|VO|V?SYS)$", x, re.I) for names in self.out_pins.values() for x in names
        )
        tagged: list[tuple[str, str]] = []
        for net, names in self.out_pins.items():
            for x in names:
                if has_unnumbered_vout and re.match(r"^(?:SW|LX)[12]$", x, re.I):
                    continue
                ot = channel_tag(x)
                if ot:
                    tagged.append((net, ot))
        if len({t for _, t in tagged}) < 2:
            return None
        exact = {net for net, t in tagged if t == tag}
        if exact:
            return exact
        if re.fullmatch(r"\d+|[A-D]", tag):
            by_suf = {t for _, t in tagged if re.search(rf"(?<!\d){re.escape(tag)}$", t)}
            if len(by_suf) == 1:
                only = next(iter(by_suf))
                return {net for net, t in tagged if t == only}
        return None

    def __post_init__(self):
        self.supply = self.supply or set(self.inputs)


@dataclass
class PowerTree:
    parts: dict[str, PowerPart]
    links: dict[str, list[tuple[str, str]]]   # net -> [(next net, how)] through passives (L, FB, F, <=1R, diodes)
    filters: dict[str, set[str]] = field(default_factory=dict)   # net -> nets joined by R<=100Ω, FB, F, or FL
    inductors: dict[str, set[str]] = field(default_factory=dict)  # net -> nets joined by L
    rev_diodes: dict[str, set[str]] = field(default_factory=dict)  # cathode -> {anode} for incoming supply diodes

    def own_input(self, ref: str) -> set[str]:
        """The part's supply nets, plus nets feeding them through RC filter resistors (<= 100 Ω), ferrites, fuses,
        or incoming supply diodes. Never folds the part's own outputs (including direct post-inductor outputs)
        into own_input."""
        part = self.parts[ref]
        sw_nets = {
            n for n, names in part.out_pins.items()
            if names and all(re.match(r"^(?:V?SW|LX|PH(?:ASE)?|LL)\w*$", x, re.I) for x in names)
        }
        protected_outs = set(part.outputs)
        for sw_n in sw_nets:
            for l_far in self.inductors.get(sw_n, ()):
                if l_far not in part.supply and not is_ground(l_far) and not _UPSTREAM_INPUT_NET.match(short_net(l_far)):
                    protected_outs.add(l_far)
        out = set(part.supply)
        queue = list(out)
        while queue:
            cur = queue.pop()
            for n2 in self.filters.get(cur, set()) | self.rev_diodes.get(cur, set()):
                if n2 not in out and n2 not in protected_outs and not is_ground(n2):
                    out.add(n2)
                    queue.append(n2)
        return out

    def downstream(self, ref: str, through_parts: bool = True, start: set[str] | None = None) -> dict[str, list[str]]:
        """Nets fed by ``ref`` (or by the ``start`` subset of its outputs), each with the path that feeds it."""
        part = self.parts[ref]
        start = part.outputs if start is None else start
        # never walk back into the part's own supply input (a boost's SW -> L -> VIN, also when VIN sits behind
        # an RC filter, ferrite, fuse or diode). A bias pin (VDD, VCC) fed by the part's own output is still
        # downstream: an enable tied to that rail is a real loop.
        own_in = self.own_input(ref)
        # Main DC output pins (excluding internal bias LDOs like VREG/VREG5/REGN/INTVCC) and their channel tags
        dc_out_nets: dict[str, set[str]] = {}
        for onet, names in part.out_pins.items():
            dc_names = {
                x for x in names
                if re.match(r"^(?:V?OUT\w*|VO\w*|SYS|VSYS|PMID)$", x, re.I) and not _INT_LDO_PIN.match(x)
            }
            if dc_names:
                dc_out_nets[onet] = dc_names
        dc_out_volts = [v for onet in dc_out_nets if (v := rail_voltage(onet)) is not None and v > 0]
        sw_nets = {
            n for n, names in part.out_pins.items()
            if names and all(re.match(r"^(?:V?SW|LX|PH(?:ASE)?|LL)\w*$", x, re.I) for x in names)
        }
        seen: dict[str, list[str]] = {n: [f"{ref} -> {n}"] for n in start}
        queue = list(start)
        while queue:
            net = queue.pop(0)
            nxt = list(self.links.get(net, []))
            if through_parts:
                for p in self.parts.values():
                    if p.ref != ref and net in p.supply:
                        nxt += [(o, p.ref) for o in p.outputs]
            for n2, how in nxt:
                if net in sw_nets and n2 in self.inductors.get(net, ()) and n2 not in part.outputs:
                    # Block boost input-inductor backtracking (SW -> L -> upstream source/battery/lower-V input),
                    # WITHOUT blocking a buck's output inductor (SW -> L -> +3V3 / BUCK_OUT) even when the IC
                    # also has an internal VREG bias pin or separate LDO channel!
                    v2 = rail_voltage(n2)
                    is_upstream_src = (
                        n2 in part.inputs
                        or _UPSTREAM_INPUT_NET.match(short_net(n2))
                        or (is_battery_rail(n2) and not any("BAT" in names for names in part.out_pins.values()))
                    )
                    if is_upstream_src:
                        continue
                    # If THIS channel (or a single-channel boost) already has a higher-voltage DC VOUT pin,
                    # an inductor to a lower-voltage power net is the boost's input inductor.
                    sw_tags = {channel_tag(x) for x in part.out_pins.get(net, ()) if channel_tag(x)}
                    same_ch_dc = bool(dc_out_nets) and (
                        not sw_tags
                        or any(channel_tag(x) in sw_tags for names in dc_out_nets.values() for x in names)
                    )
                    if same_ch_dc and v2 is not None and dc_out_volts and v2 < max(dc_out_volts) - 0.1:
                        continue
                if n2 not in seen and n2 not in own_in and not is_ground(n2):
                    seen[n2] = seen[net] + [f"{how} -> {n2}"]
                    queue.append(n2)
        return seen

    def producers(self, net: str) -> list[str]:
        return [r for r in self.parts if net in self.downstream(r, through_parts=False)]


_PMOS_TEXT = re.compile(r"PMOS|P-?CH|P_?CH|P-?MOS|PFET|AO3401|AO3407|SI2301|SI2305|SI2323|SI4435|IRF7404|BSS84|DMP\d|FDN340|IRLML64|Q_PMOS", re.I)
_NMOS_TEXT = re.compile(r"NMOS|N-?CH|N_?CH|N-?MOS|NFET|AO3400|AO3402|SI2302|SI4410|IRF540|IRLZ\d|2N7002|BSS138|DMN\d|IRLML25|Q_NMOS", re.I)
_UPSTREAM_TIER1 = re.compile(r"(?:^|_)(?:VBUS|VUSB|VIN|VBAT|BAT|CHG_?IN|DC_?IN|EXT_?PWR|ADAPT)", re.I)
_UPSTREAM_TIER2 = re.compile(r"(?:^|_)(?:VSYS|SYS)", re.I)
_INT_LDO_PIN = re.compile(r"^(?:REGN|INTVCC|VREF|VL|VREG\d*)$", re.I)


def power_tree(nl: Netlist) -> PowerTree:
    nl = nl.fitted()
    parts: dict[str, PowerPart] = {}
    by_ref: dict[str, list] = {}
    for net, nodes in nl.nets.items():
        for n in nodes:
            by_ref.setdefault(n.ref, []).append((n, net))
    for ref, pins in by_ref.items():
        comp = nl.components.get(ref)
        if not comp or comp.prefix not in ("U", "IC", "PS", "VR", "Q") or ref.startswith("#"):
            continue
        # Discrete high-side load-switch MOSFET (Q with G/D/S on non-ground rails; supports dual G1/D1/S1 packages)
        if comp.prefix == "Q":
            ch_g: dict[str, list[tuple[str, str, str]]] = {}
            ch_d: dict[str, list[str]] = {}
            ch_s: dict[str, list[str]] = {}
            for n, net in pins:
                if net.lower().startswith("unconnected-"):
                    continue
                pn = _pin_name(n.pinfunction or "").upper()
                if m := re.match(r"^(?:G|GATE)(\d*)$", pn):
                    ch_g.setdefault(m.group(1), []).append((n.pin, n.pinfunction or "G", net))
                elif m := re.match(r"^(?:D|DRAIN)(\d*)$", pn):
                    ch_d.setdefault(m.group(1), []).append(net)
                elif m := re.match(r"^(?:S|SOURCE)(\d*)$", pn):
                    ch_s.setdefault(m.group(1), []).append(net)
            is_nmos = bool(_NMOS_TEXT.search(comp.ident()) and not _PMOS_TEXT.search(comp.ident()))
            q_ins: set[str] = set()
            q_outs: set[str] = set()
            q_ctls: list[tuple[str, str, str]] = []
            q_out_pins: dict[str, set[str]] = {}
            for ch in sorted(set(ch_g) & set(ch_d) & set(ch_s)):
                gs, ds, ss = ch_g[ch], list(dict.fromkeys(ch_d[ch])), list(dict.fromkeys(ch_s[ch]))
                if len({g[2] for g in gs}) != 1 or len(ds) != 1 or len(ss) != 1:
                    continue  # ambiguous multi-unit Q sharing unnumbered G/D/S: do not fabricate a chimera switch
                gate, drain, source = gs[0], ds[0], ss[0]
                if drain == source or is_ground(drain) or is_ground(source):
                    continue
                if not (looks_like_power(drain) or looks_like_power(source)):
                    continue

                def _tier(nname: str) -> int:
                    sn_q = short_net(nname)
                    if _UPSTREAM_TIER1.search(sn_q):
                        return 2
                    if _UPSTREAM_TIER2.search(sn_q):
                        return 1
                    return 0

                def _is_power_load(nname: str) -> bool:
                    if looks_like_power(nname):
                        return True
                    if caps_to_ground(nl, nname):
                        return True
                    return any(x.pintype in ("power_in", "power_out") for x in nl.nets.get(nname, []))

                d_conn = bool(nl.refs_on(drain, ("J", "CN", "P", "BT", "BAT")))
                s_conn = bool(nl.refs_on(source, ("J", "CN", "P", "BT", "BAT")))
                d_sw = drain.upper().endswith("_SW") or (not looks_like_power(drain) and not d_conn)
                s_sw = source.upper().endswith("_SW") or (not looks_like_power(source) and not s_conn)
                dt, st = _tier(drain), _tier(source)
                if d_conn and not s_conn and _is_power_load(source) and not looks_like_power(drain):
                    q_in, q_out = drain, source  # reverse-polarity PMOS: connector on drain, protected rail on source
                elif s_conn and not d_conn and _is_power_load(drain) and not looks_like_power(source):
                    q_in, q_out = source, drain
                elif d_sw and not s_sw:
                    q_in, q_out = source, drain
                elif s_sw and not d_sw:
                    q_in, q_out = drain, source
                elif dt > st:
                    q_in, q_out = drain, source
                elif st > dt:
                    q_in, q_out = source, drain
                else:
                    q_in, q_out = source, drain
                # Only treat as a board power switch when q_out feeds a power rail, power_in load, or bulk cap
                if not _is_power_load(q_out):
                    continue
                g_fn = gate[1] if is_nmos else f"~{{{gate[1]}}}"
                q_ctls.append((gate[0], g_fn, gate[2]))
                q_ins.add(q_in)
                q_outs.add(q_out)
                q_out_pins.setdefault(q_out, set()).add(f"OUT{ch}" if ch else "OUT")
            if q_ins and q_outs:
                parts[ref] = PowerPart(ref, q_ins, q_outs, q_ctls, set(q_ins), q_out_pins)
            continue

        ins, outs, bats, bat_po, ctrls, strong, sup = set(), set(), set(), set(), [], False, set()
        out_pins: dict[str, set[str]] = {}
        strong_out = False
        is_reg_part = bool(REG_TEXT.search(comp.ident()) or CHARGER_TEXT.search(comp.ident()) or comp.prefix in ("PS", "VR"))
        has_chg_prog = any(
            any(_CHARGER_ONLY_PROG.match(t) for t in _pin_tokens(n.pinfunction or ""))
            for n, _ in pins
        )
        has_ext_chg_in = False
        for n, net in pins:
            if is_ground(net) or net.lower().startswith("unconnected-"):
                continue
            toks = _pin_tokens(n.pinfunction or "")
            name = _pin_name(n.pinfunction or "")
            ctl_tok = _match_pin_token(n.pinfunction or "", CTRL_PIN)
            is_ctl = bool(ctl_tok) and n.pintype not in ("output", "open_collector", "open_emitter", "power_out")
            if is_ctl:
                ctrls.append((n.pin, n.pinfunction, net))
            if is_ctl and n.pintype not in ("power_in", "power_out"):
                continue
            # Internal decoupling/flying-cap pins (VCAP, BYP, CREF, CFLY) are not regulator outputs unless another IC takes power_in
            is_int_cap = bool(toks) and all(_INTERNAL_CAP_PIN.match(t) for t in toks) and not any(
                x.ref != ref and x.pintype == "power_in" for x in nl.nets.get(net, [])
            )
            if is_int_cap:
                continue
            bat_tok = next((t for t in toks if BAT_PIN.match(t) and not BATT_SIG.search(t) and not _BAT_SIG_PIN.match(t)), None)
            out_tok = None if n.pintype in ("input", "power_in", "no_connect") else next(
                (t for t in toks if PWR_OUT_PIN.match(t) and not _OUT_NON_PWR.search(t)
                 and not _BAT_SIG_PIN.match(t) and not (BAT_PIN.match(t) and BATT_SIG.search(t)) and not CTRL_PIN.match(t)),
                None,
            )
            in_tok = next((t for t in toks if PWR_IN_PIN.match(t) and not _BAT_SIG_PIN.match(t)
                           and not (BAT_PIN.match(t) and BATT_SIG.search(t)) and not CTRL_PIN.match(t)), None)
            if bat_tok:
                bats.add(net)
                if n.pintype == "power_out":
                    bat_po.add(net)
            elif n.pintype == "power_out" or (
                out_tok and (not BARE_OUT_PIN.match(out_tok) or looks_like_power(net) or is_reg_part)
            ):
                outs.add(net)
                out_pins.setdefault(net, set()).add((out_tok or name).upper())
                strong |= n.pintype == "power_out"
                if out_tok and STRONG_OUT_PIN.match(out_tok):
                    strong_out = True
            elif n.pintype == "power_in" or (
                in_tok and (not BARE_IN_PIN.match(in_tok) or looks_like_power(net) or is_reg_part)
            ):
                ins.add(net)
                if in_tok and STRONG_IN_PIN.match(in_tok) and (not BARE_IN_PIN.match(in_tok) or looks_like_power(net) or is_reg_part):
                    strong = True
                    sup.add(net)
                    if re.match(r"^(?:VBUS|VAC|AC|USB|CHG_?IN|DC_?IN)$", in_tok, re.I) \
                            and (is_reg_part or n.pintype not in ("input", "bidirectional")):
                        has_ext_chg_in = True
        has_power_like_out = any(
            looks_like_power(o) or any(re.match(r"^(?:SW|LX|L[12]|PH)\w*$", x, re.I) for x in out_pins.get(o, ()))
            for o in outs
        )
        if not is_reg_part and not any(n.pintype == "power_out" for n, _ in pins) and not has_power_like_out:
            strong = False
        if strong_out and ins and (ctrls or is_reg_part) and (has_power_like_out or is_reg_part):
            strong = True
        is_charger = bool(
            bats and (ins - bats) and (
                bool(bat_po)
                or CHARGER_TEXT.search(comp.ident())
                or has_chg_prog
                or has_ext_chg_in
                or (bool(sup - bats) and (not outs or any(x in ("OUT", "SYS", "VSYS", "PMID")
                                                          for names in out_pins.values() for x in names)))
            )
        )
        if is_charger:
            outs.update(bats)
            for bn in bats:
                out_pins.setdefault(bn, set()).add("BAT")
            strong = True
            if not sup:
                int_ldo = {o for o, names in out_pins.items() if any(_INT_LDO_PIN.match(x) for x in names)}
                sup |= (ins - bats - int_ldo)
        else:
            ins.update(bats)
            if bats:
                strong = True
                sup |= bats
        int_ldo_outs = {o for o, names in out_pins.items() if any(_INT_LDO_PIN.match(x) for x in names)}
        outs -= ((sup or ins) - int_ldo_outs)
        ins -= outs
        if ins and outs and strong:
            parts[ref] = PowerPart(ref, ins, outs, ctrls, sup & ins,
                                   {k: v for k, v in out_pins.items() if k in outs})

    links: dict[str, list[tuple[str, str]]] = {}
    filters: dict[str, set[str]] = {}
    inductors: dict[str, set[str]] = {}
    rev_diodes: dict[str, set[str]] = {}
    for ref, comp in nl.components.items():
        pair = _two_pin(nl, ref)
        if not pair or any(is_ground(x) for x in pair):
            continue
        a, b = pair
        if (comp.prefix == "R" and comp.ohms is not None and comp.ohms <= 100.0) or comp.prefix in ("FB", "F", "FL"):
            filters.setdefault(a, set()).add(b)
            filters.setdefault(b, set()).add(a)
        if comp.prefix == "L":
            inductors.setdefault(a, set()).add(b)
            inductors.setdefault(b, set()).add(a)
        if comp.prefix in ("L", "FB", "F", "FL") or (comp.prefix == "R" and comp.ohms is not None and comp.ohms <= 1.0):
            links.setdefault(a, []).append((b, ref))
            links.setdefault(b, []).append((a, ref))
        elif comp.prefix == "D" and not LED_TEXT.search(comp.ident()) and not BIDIR_DIODE.search(comp.ident()):
            k, known = cathode_evidence(nl, ref)
            if k in pair and known:
                anode = b if k == a else a
                if _diode_forward_pair(anode, k, k):
                    links.setdefault(anode, []).append((k, ref))
                    rev_diodes.setdefault(k, set()).add(anode)
                elif _diode_forward_pair(k, anode, k):
                    links.setdefault(k, []).append((anode, ref))
                    rev_diodes.setdefault(anode, set()).add(k)
    return PowerTree(parts, links, filters, inductors, rev_diodes)


def control_sources(nl: Netlist, net: str) -> list[tuple[str, str]]:
    """Where a control pin gets its level: the net itself, and the far side of resistors on it (following
    series resistor chains through passive midpoints, e.g. EN - R1 - MID - R2 - VOUT). Grounds are dropped."""
    nl = nl.fitted()
    if is_ground(net):
        return []
    out = [(net, "tied to")]
    seen = {net}
    queue: list[tuple[str, list[str]]] = [(net, [])]
    while queue:
        cur, via = queue.pop(0)
        if len(via) >= 20:
            continue
        for ref, val, other in resistors(nl, cur):
            if not other or is_ground(other) or other in seen:
                continue
            seen.add(other)
            chain = via + [f"{ref} ({val})"]
            out.append((other, f"pulled through {' + '.join(chain)} to"))
            nodes_o = nl.nets.get(other, [])
            has_driver = any(n.pintype in ("power_out", "output") for n in nodes_o)
            passive_only = all(
                n.ref in nl.components and nl.components[n.ref].prefix in ("R", "RN", "C", "CP", "TP", "H", "MH", "FID")
                for n in nodes_o
            )
            if not has_driver and (not looks_like_power(other) or passive_only):
                queue.append((other, chain))
    return out
