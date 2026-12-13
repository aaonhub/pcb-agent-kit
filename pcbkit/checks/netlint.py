"""Netlist rules that ERC does not cover, aimed at the mistakes that kill first boards."""
from __future__ import annotations

import re

from ..analysis import (BATT_MINUS, BIDIR_DIODE, BOOTSTRAP_PIN, CTRL_PIN, EN_PIN, FB_PIN, I2C_PIN, LED_TEXT,
                        MODE_PIN, PROG_PIN, PWR_IN_PIN, PWR_OUT_PIN, RESET_PIN, SHDN_PIN, _IC_GND_EXPLICIT,
                        _INT_LDO_PIN, _match_pin_token, _pin_name, _pin_tokens, _real_partners, active_low, analyze,
                        caps_to_ground, cathode_evidence, channel_tag, cold_start_effect, control_sources,
                        is_battery_rail, is_bulk_tvs, power_tree, resistors)
from ..netlist import Netlist, load
from ..report import Report
from ..values import is_chassis, is_ground, parse_value, rail_voltage, short_net

# matched on comp.ident() (value, footprint and library only): "Samsung Electro-Mechanics" or "Murata Electronics" in a
# manufacturer field is not an electrolytic capacitor; "Polymer Film" / "Polymer-Film" is a non-polarized film capacitor
POLARIZED_CAP = re.compile(
    r"CP_|C_Polarized|CPol|\bElec(?:trolytic)?\b|Tantal|(?:^|[^A-Za-z0-9])TANT(?:$|[^A-Za-z0-9])|CAPAE|E-CAP|POSCAP|OS-?CON"
    r"|(?<!Film[\s-])\bPolymer\b(?![\s-]*Film\b)|\bCP\b",
    re.I,
)
_NON_POLAR_CAP = re.compile(r"\b(?:BIPOLAR|NON[-_ ]?POLAR(?:IZED)?|NP|BP)\b", re.I)


def _is_polarized_cap(ident: str) -> bool:
    return bool(POLARIZED_CAP.search(ident) and not _NON_POLAR_CAP.search(ident))


# a bidirectional TVS/ESD: SMAJ5.0CA, P6KE6.8C, PESD5V0S1BA, ESD9B5.0ST5G, "bidir"; matched on ident() only
BIDIRECTIONAL = BIDIR_DIODE
SHDN_BARE = re.compile(r"^(SHDN\w*|SD)$", re.I)    # a shutdown pin whose polarity the name does not settle
NEG_RAIL = re.compile(r"^(?:[AD]?VEE|V_?NEG|NEG_?\d|V_?MINUS|-|V-\d|V-$)|(^|_)MINUS$", re.I)


# a no-connect pin name: NC, NC1, NC_3, N.C., DNC; not nCS, nCE or nCHG
NC_PIN = re.compile(r"^(NC|N\.C\.?|DNC)(\d+|_\w*)?$", re.I)
# supply input pin names for passive-typed or untyped vendor IC symbols (checked as NL002 warning)
_PASSIVE_SUPPLY_PIN = re.compile(
    r"^(VDD\w*|VCC\w*|AVDD\w*|DVDD\w*|PVDD\w*|VDDIO\w*|IOVDD\w*|AVCC\w*|PVCC\w*|VIN\d*|PVIN\d*|AVIN|VBAT\w*|VIO\w*|VS)$",
    re.I,
)
_USB_CONN_PFX = ("J", "CN", "CON", "P", "USB", "X")
_CRYSTAL_TEXT = re.compile(r"XTAL|CRYSTAL|\bOSC\b|\d+\s*[kM]Hz", re.I)
_USBC_IDENT = re.compile(r"\b(?:USB[-_ ]?C|TYPE[-_ ]?C)(?![A-Za-z])", re.I)
_USBC_PLUG = re.compile(r"\b(?:USB[-_ ]?C|TYPE[-_ ]?C)[-_ ]?PLUG\b", re.I)
_CC_PIN_RX = re.compile(r"^(?:[AB]5_)?CC_?([12])$", re.I)
_CC_CTRL_PIN = re.compile(r"^(?:(?:USB|UCPD\d*)_?)?CC(?:_?[12]|_?OUT)?$", re.I)
# Only push-pull supervisor/logic outputs count as passive-typed drivers; PG/PGOOD/POK/NRESET are typically open-drain
_SUPERVISOR_OUT = re.compile(r"^(RST_?OUT|RESET_?OUT|OUT|Y\d?|Q\d?)$", re.I)
_ESD_NON_CH_PIN = re.compile(r"^(VCC\w*|VDD\w*|VBUS\w*|GND\w*|VSS\w*|EN\w*|SHDN\w*|NC\w*|N\.C\.?|DNC)$", re.I)
_PLACEHOLDER_VAL = re.compile(r"^(TBD|TODO|PLACEHOLDER|XXX|\?+|\s*)$", re.I)
_BACKUP_SUP_PIN = re.compile(r"^(V?BAT\w*|VBACKUP|VRTC|VREF\w*|VDDA|AVDD|AVCC)$", re.I)
_DIODE_PFX = ("D", "TVS", "ESD", "Z", "ZD")
_BOOT_SWITCH_PARTNER = re.compile(r"^(?:V?SWN?|LX|PH(?:ASE)?|LL|HS|VS|SOURCE|SR)(?:_?[A-D\d]+)?$|^L[12]$", re.I)
_FLYING_CAP_PIN = re.compile(r"^(?:CFLY\w*|C[12][+-]|C[+-]|CAP[+-]?|CB)$", re.I)
_LOCAL_RETURN_PIN = re.compile(r"^(?:VSSA\w*|VSSB\w*|VSS[12]\w*|GNDA\w*|GNDB\w*|GND[12]\w*|VS\d*|HS\d*|SW\d*|LX\d*|PH\d*|COM\d*|VEE\d*)$", re.I)
# Known Li-ion charger current-programming equations:
# (part regex, pin-kind regex, K_prog [A*ohm], I_max [A], is_charge_current_pin)
# Uses (?![0-9]) after base digits so orderable MPN suffixes (MCP73831T-2ACI/OT, BQ24075RGTR, TP4056E, LTC4054ES5-4.2) match.
_CHARGER_IPROG = (
    (re.compile(r"\bMCP7383[12](?![0-9])", re.I), re.compile(r"^(?:PROG|ISET|ICHG|ICHARGE)$", re.I), 1000.0, 0.50, True),
    (re.compile(r"\bMCP7383[34](?![0-9])", re.I), re.compile(r"^(?:PROG|ISET|ICHG|ICHARGE)$", re.I), 1000.0, 1.00, True),
    (re.compile(r"\b(?:TP4056|TC4056)(?![0-9])", re.I), re.compile(r"^(?:PROG|ISET|ICHG|ICHARGE)$", re.I), 1200.0, 1.00, True),
    (re.compile(r"\bCN3052(?![0-9])", re.I), re.compile(r"^(?:PROG|ISET|ICHG|ICHARGE)$", re.I), 1800.0, 0.50, True),
    (re.compile(r"\bCN3063(?![0-9])", re.I), re.compile(r"^(?:PROG|ISET|ICHG|ICHARGE)$", re.I), 1800.0, 0.60, True),
    (re.compile(r"\b(?:TP4054|LTC4054)(?![0-9])", re.I), re.compile(r"^(?:PROG|ISET|ICHG|ICHARGE)$", re.I), 1000.0, 0.80, True),
    (re.compile(r"\bTP4057(?![0-9])", re.I), re.compile(r"^(?:PROG|ISET|ICHG|ICHARGE)$", re.I), 1000.0, 0.50, True),
    (re.compile(r"\bBQ2407[23459](?![0-9])", re.I), re.compile(r"^(?:ISET|PROG|ICHG|ICHARGE)$", re.I), 890.0, 1.50, True),
    (re.compile(r"\bBQ2407[23459](?![0-9])", re.I), re.compile(r"^(?:ILIM|IIN|IINLIM)$", re.I), 1550.0, 1.50, False),
    (re.compile(r"\bBQ2423[02](?![0-9])", re.I), re.compile(r"^(?:ISET|PROG|ICHG|ICHARGE)$", re.I), 870.0, 0.50, True),
    (re.compile(r"\bBQ2423[02](?![0-9])", re.I), re.compile(r"^(?:ILIM|IIN|IINLIM)$", re.I), 1610.0, 0.50, False),
)
_CURR_PROG_PINS = {"PROG", "ISET", "ICHG", "ILIM", "IIN", "IINLIM", "ICHARGE"}
_TEMP_PROG_PINS = {"TS", "NTC", "THERM", "TEMP", "THM"}


def _usb_conns(nl: Netlist, net: str) -> list[str]:
    out = []
    for ref in nl.refs_on(net, _USB_CONN_PFX):
        c = nl.components.get(ref)
        if c and c.prefix == "X" and _CRYSTAL_TEXT.search(c.ident()):
            continue
        out.append(ref)
    return out


def _is_usbc_conn(nl: Netlist, ref: str) -> bool:
    c = nl.components.get(ref)
    if not c or c.prefix not in _USB_CONN_PFX or (c.prefix == "X" and _CRYSTAL_TEXT.search(c.ident())):
        return False
    if _USBC_IDENT.search(c.ident()):
        return True
    return any(
        _CC_PIN_RX.match(t) for nname in nl.nets_of(ref) for n in nl.nets.get(nname, [])
        if n.ref == ref for t in _pin_tokens(n.pinfunction or "")
    )


def _negative(net: str) -> bool:
    """A negative rail: a negative voltage in the name, or VEE / AVEE / VNEG / NEG5V / -5V / V-5 / V- / *_MINUS."""
    v = rail_voltage(net)
    return (v is not None and v < 0) or (v is None and bool(NEG_RAIL.search(short_net(net))))


def _cap_plus(nets: dict[str, str], fns: dict[str, str]) -> tuple[str | None, bool]:
    """(the + pin of a polarized capacitor, known). Known from a pin name (+, POS, PLUS, A, ANODE, or a pin
    on the OPPOSITE net from -, NEG, MINUS, K, CATHODE) or a pin number of + / - / A / K; contradictory
    polarity labels (including pinfunction contradicting +/-/A/K pad numbers) return (None, False);
    else pin 1 by KiCad convention."""
    pins = list(nets)
    other = lambda p: next((x for x in pins if nets[x] != nets[p]), None)  # noqa: E731
    results: list[tuple[str | None, str | None, bool]] = []  # (plus_pin, plus_net, conflict)
    for names_plus, names_minus, src in (
        (("+", "POS", "PLUS", "A", "ANODE"), ("-", "NEG", "MINUS", "K", "CATHODE"), {p: fn for p, fn in fns.items() if p in nets}),
        (("+", "A"), ("-", "K"), {p: p.upper() for p in pins}),
    ):
        plus_pins = [pin for pin, fn in src.items() if fn in names_plus]
        minus_pins = [pin for pin, fn in src.items() if fn in names_minus]
        plus_nets = {nets[p] for p in plus_pins}
        minus_nets = {nets[p] for p in minus_pins}
        if len(plus_nets) > 1 or len(minus_nets) > 1 or (plus_nets & minus_nets):
            return None, False
        if plus_pins:
            results.append((plus_pins[0], nets[plus_pins[0]], False))
        elif minus_pins:
            opp = other(minus_pins[0])
            if opp is None:
                return None, False
            results.append((opp, nets[opp], False))
    if len(results) == 2 and results[0][1] != results[1][1]:
        return None, False
    if results:
        return results[0][0], True
    return ("1" if "1" in nets else None), False


def _domain_tag(text: str) -> str | None:
    """Extract an isolation or channel side tag from a supply or ground name:
    'VCC2'/'GND2'/'VSS2' -> '2', 'VDDA'/'VSSA'/'GNDA' -> 'A', 'VCC_ISO'/'GND_ISO' -> 'ISO', 'VDD_HS'/'VS' -> 'HS'."""
    s = short_net(text or "").upper()
    if not s:
        return None
    if m := re.search(r"(?:^|_)(ISO|ISOL|SEC|PRI|HS|LS)(?:$|_)", s):
        return m.group(1)[:3]
    if m := re.match(r"^(?:VDD|VCC|VSS|GND|VEE)([12]|[AB])$", s):
        return m.group(1)
    if m := re.match(r"^(?:VDD|VCC|VSS|GND|VEE)_([12]|[AB])$", s):
        return m.group(1)
    return None


def _own_output(nl: Netlist, tree, d, target_net: str | None = None) -> tuple[bool, bool]:
    """(is_own_output, part_known). True when ``target_net`` (default ``d.net``) sits on ``d.ic``'s own
    (channel-matched when multi-channel) output pin or a net its outputs reach through inductors, ferrites,
    fuses and links without backtracking through the part's supply inputs."""
    tnet = target_net or d.net
    part = tree.parts.get(d.ic)
    fb_fn = next(
        (n.pinfunction or "" for n in nl.nets.get(d.net, []) if n.ref == d.ic and n.pin == d.pin),
        "",
    )
    fb_tag = channel_tag(fb_fn) if fb_fn else None

    def _pin_matches_channel(pin_fn: str, multi_ch: bool) -> bool:
        if not multi_ch or not fb_tag:
            return True
        pt = channel_tag(pin_fn or "")
        if not pt:
            return False
        if pt == fb_tag:
            return True
        if re.fullmatch(r"\d+|[A-D]", fb_tag) and re.search(rf"(?<!\d){re.escape(fb_tag)}$", pt):
            return True
        if re.fullmatch(r"\d+|[A-D]", pt) and re.search(rf"(?<!\d){re.escape(pt)}$", fb_tag):
            return True
        return False

    if part:
        # Determine whether this part has multiple distinct output channel tags
        has_unnumbered_vout = any(
            re.match(r"^(?:V?OUT|VO|V?SYS)$", x, re.I) for names in part.out_pins.values() for x in names
        )
        tagged_outs: list[tuple[str, str]] = []
        for onet, names in part.out_pins.items():
            for x in names:
                if has_unnumbered_vout and re.match(r"^(?:SW|LX)[12]$", x, re.I):
                    continue
                ot = channel_tag(x)
                if ot:
                    tagged_outs.append((onet, ot))
        distinct_tags = {t for _, t in tagged_outs}
        multi_ch = len(distinct_tags) >= 2
        if multi_ch and fb_tag:
            ch_start = {onet for onet, t in tagged_outs if t == fb_tag}
            if not ch_start and re.fullmatch(r"\d+|[A-D]", fb_tag):
                by_suf = {t for _, t in tagged_outs if re.search(rf"(?<!\d){re.escape(fb_tag)}$", t)}
                if len(by_suf) == 1:
                    only = next(iter(by_suf))
                    ch_start = {onet for onet, t in tagged_outs if t == only}
            if not ch_start:
                # fb_tag refers to a channel tag not matched by any output on this multi-channel part
                return False, True
        else:
            ch_start = set(part.outputs)
        if tnet in part.supply and tnet not in ch_start:
            return False, True
        if tnet in ch_start:
            return True, True
        # Walk tree.links from ch_start while pruning own_input/supply (prevents boost SW->L->VIN->VBUS false ownership)
        blocked = (tree.own_input(d.ic) | part.supply) - ch_start
        seen, todo = set(ch_start), list(ch_start)
        while todo:
            cur = todo.pop()
            for nxt, _ in tree.links.get(cur, []):
                if nxt not in seen and nxt not in blocked and not is_ground(nxt):
                    seen.add(nxt)
                    todo.append(nxt)
        return (tnet in seen), True

    # Unrecognized regulator (absent from tree.parts): check direct output-pin match first (channel-matched if tagged)
    ic_out_tags = {
        channel_tag(t)
        for nname in nl.nets_of(d.ic)
        for n in nl.nets.get(nname, [])
        if n.ref == d.ic and (n.pintype == "power_out" or any(PWR_OUT_PIN.match(t) for t in _pin_tokens(n.pinfunction or "")))
        for t in _pin_tokens(n.pinfunction or "")
        if channel_tag(t)
    }
    multi_unrec = len(ic_out_tags) >= 2
    if any(
        n.ref == d.ic and n.pin != d.pin
        and (n.pintype == "power_out" or any(PWR_OUT_PIN.match(t) for t in _pin_tokens(n.pinfunction or "")))
        and _pin_matches_channel(n.pinfunction or "", multi_unrec)
        for n in nl.nets.get(tnet, [])
    ):
        return True, True
    # Fallback for an unrecognized regulator with unnamed output pin: reject inputs, controls, status, and NC pins
    _NON_OUT_FALLBACK = re.compile(r"^(?:PG|PGOOD|POK|STAT\w*|INT|IRQ|FLT|FAULT|SYNC|CLK|NC\w*|DNC)$", re.I)
    touches = any(
        n.ref == d.ic and n.pin != d.pin
        and n.pintype not in ("power_in", "input", "no_connect")
        and not any(
            PWR_IN_PIN.match(t) or CTRL_PIN.match(t) or EN_PIN.match(t) or PROG_PIN.match(t)
            or FB_PIN.match(t) or MODE_PIN.match(t) or _NON_OUT_FALLBACK.match(t)
            for t in _pin_tokens(n.pinfunction or "")
        )
        for n in nl.nets.get(tnet, [])
    )
    return touches, False


def run(path: str) -> Report:
    nl = load(path)
    return lint(nl)


def lint(nl: Netlist) -> Report:
    r = Report("netlint")
    if not any(nl.nets.values()):
        r.could_not_run = True
        msg = ("netlist has components but no connected nets, so no electrical check can run"
               if nl.components else "netlist has no components or nets, so no electrical check can run")
        r.add("NL000", "error", msg,
              hint="Export the netlist with connectivity (kicad-cli sch export netlist --format kicadsexpr).")
        return r
    full, nl = nl, nl.fitted()          # DNP parts are not on the board: they must not satisfy any rule
    dnp = sorted(set(full.components) - set(nl.components))
    if dnp:
        r.add("NL000", "info", f"DNP parts left out of the electrical checks: {', '.join(dnp)}")
    if not any(nl.nets.values()):
        r.could_not_run = True
        r.add("NL000", "error", "no fitted nets remain once DNP parts are removed, so no electrical check can run",
              hint="Check DNP markings and export the netlist with fitted connectivity.")
        return r
    a = analyze(nl)
    rails = set(a.rails)
    switch_nets = set(nl.switch_nets())

    # NL001 floating nets, on the fitted board: a pin whose only partner is a DNP part, TP, or an unwired passive floats too
    for net, nodes in nl.nets.items():
        if len(nodes) == 1:
            n0 = nodes[0]
            if n0.pintype == "no_connect" or NC_PIN.match(n0.pinfunction or ""):
                continue
            c = nl.components.get(n0.ref)
            if c and c.prefix in ("TP", "H", "MH", "FID"):
                continue
            if net.lower().startswith("unconnected-"):
                # Unused GPIOs/outputs/passive pins stay quiet; unwired input, power_in, named supply/ground pins
                # on ICs/oscillators, or MOSFET gate pins float
                toks0 = _pin_tokens(n0.pinfunction or "")
                is_q_gate = bool(c and c.prefix == "Q" and any(re.match(r"^(?:G|GATE)\d*$", t, re.I) for t in toks0))
                is_passive_pwr = bool(
                    c and c.prefix in ("U", "IC", "X", "Y", "OSC") and n0.pintype in ("passive", "")
                    and any(_PASSIVE_SUPPLY_PIN.match(t) or _IC_GND_EXPLICIT.match(t) for t in toks0)
                )
                if (n0.pintype == "input" and c and c.prefix in ("U", "IC", "X", "Y", "OSC", "Q")) or is_q_gate:
                    r.add("NL001", "warning", f"input pin {n0.ref} pin {n0.pin} ({n0.pinfunction or 'input'}) is unconnected",
                          ref=n0.ref, net=net, hint="An unwired input/gate floats. Tie it to a rail, ground or a driver "
                                                    "(checking polarity, startup state and voltage rating), or mark it no-connect if unused.")
                elif (n0.pintype == "power_in" and c and c.prefix in ("U", "IC", "X", "Y", "OSC")) or is_passive_pwr:
                    r.add("NL001", "warning", f"power input pin {n0.ref} pin {n0.pin} ({n0.pinfunction or 'power_in'}) is unconnected",
                          ref=n0.ref, net=net, hint="An unwired power/ground pin leaves the part unpowered or ungrounded. "
                                                    "Wire it to its rail or ground.")
                continue
            via_dnp = len(full.nets.get(net, [])) > 1
            r.add("NL001", "warning", f"net touches only {n0.ref} pin {n0.pin}"
                  + (" once DNP parts are left off" if via_dnp else ""), net=net,
                  hint="Its other connections are DNP: check the pin may float in this build variant." if via_dnp
                  else "A one-pin net is usually a label typo or a missing wire.")
        elif not net.lower().startswith("unconnected-") and not is_ground(net) and net not in rails:
            real = [n for n in nodes if n.ref not in nl.components or nl.components[n.ref].prefix not in ("TP", "H", "MH", "FID")]
            if len(real) == 1:
                n0 = real[0]
                c = nl.components.get(n0.ref)
                if c and c.prefix in ("U", "IC", "X", "Y", "OSC", "Q") and n0.pintype != "no_connect" \
                        and not NC_PIN.match(n0.pinfunction or ""):
                    r.add("NL001", "warning", f"{n0.ref} pin {n0.pin} ({n0.pinfunction or 'pin'}) connects only to a test point "
                          "or mechanical pad", ref=n0.ref, net=net,
                          hint="A test point does not drive or terminate a pin; confirm this pin is intentionally unused.")
            elif len(real) == 2:
                ic_nodes = [n for n in real if n.ref in nl.components and nl.components[n.ref].prefix in ("U", "IC", "X", "Y", "OSC", "Q")]
                pass_nodes = [n for n in real if n.ref in nl.components and nl.components[n.ref].prefix in ("R", "C", "L", "FB")]
                if len(ic_nodes) == 1 and len(pass_nodes) == 1:
                    pref = pass_nodes[0].ref
                    far = nl.other_net(pref, net)
                    if not far or far.lower().startswith("unconnected-") or not _real_partners(nl, far, pref):
                        r.add("NL001", "warning", f"{ic_nodes[0].ref} pin {ic_nodes[0].pin} connects only to {pref}, "
                              f"whose far end ({far or 'unconnected'}) is unconnected", ref=ic_nodes[0].ref, net=net,
                              hint="The passive's far end goes nowhere, leaving the IC/transistor pin floating.")

    # NL002 decoupling on IC / oscillator power pins
    done: set[tuple[str, str]] = set()
    done_boot: set[tuple[str, str]] = set()

    def _cap_connects_with_damping(start_net: str, targets: set[str]) -> bool:
        """True if a capacitor C/CP joins start_net to any net in targets directly or through one <=100 ohm damping R."""
        # Direct: start_net -- C -- target
        for cref in nl.refs_on(start_net, ("C", "CP")):
            other = nl.other_net(cref, start_net)
            if not other or is_ground(other) or other.lower().startswith("unconnected-"):
                continue
            if other in targets:
                return True
            # BOOT -- C_boot -- MID -- R_boot(<=100R) -- SW
            for _rref, rval, far in resistors(nl, other):
                rv = parse_value(rval)
                if far and far in targets and rv is not None and 0 <= rv <= 100.0:
                    return True
        # BOOT -- R_boot(<=100R) -- MID -- C_boot -- SW
        for _rref, rval, mid in resistors(nl, start_net):
            rv = parse_value(rval)
            if not mid or is_ground(mid) or mid.lower().startswith("unconnected-") or rv is None or not (0 <= rv <= 100.0):
                continue
            for cref in nl.refs_on(mid, ("C", "CP")):
                far = nl.other_net(cref, mid)
                if far and far in targets:
                    return True
        return False

    for net, nodes in nl.nets.items():
        if is_ground(net) or net.lower().startswith("unconnected-"):
            continue
        for n in nodes:
            comp = nl.components.get(n.ref)
            if not comp or comp.prefix not in ("U", "IC", "X", "Y", "OSC"):
                continue
            fn_clean = (n.pinfunction or "").replace("~", "").strip("{}")
            fn_toks = _pin_tokens(n.pinfunction or "")
            is_boot_name = bool(BOOTSTRAP_PIN.match(fn_clean) or any(BOOTSTRAP_PIN.match(t) for t in fn_toks))
            is_pi = n.pintype == "power_in"
            is_boot = is_boot_name and n.pintype in ("power_in", "passive", "input", "")
            if is_boot:
                if (n.ref, n.pin) in done_boot:
                    continue
                done_boot.add((n.ref, n.pin))
                is_flying = bool(_FLYING_CAP_PIN.match(fn_clean) or any(_FLYING_CAP_PIN.match(t) for t in fn_toks))
                boot_tag = channel_tag(n.pinfunction or "")
                ic_sw_tagged: list[tuple[str, str | None]] = []
                ic_fly_nets: set[str] = set()
                for on in nl.nets_of(n.ref):
                    if on == net or is_ground(on) or on.lower().startswith("unconnected-"):
                        continue
                    for x in nl.nets.get(on, []):
                        if x.ref != n.ref or x.pin == n.pin:
                            continue
                        xtoks = _pin_tokens(x.pinfunction or "")
                        xclean = (x.pinfunction or "").replace("~", "").strip("{}")
                        if _FLYING_CAP_PIN.match(xclean) or any(_FLYING_CAP_PIN.match(t) for t in xtoks):
                            ic_fly_nets.add(on)
                        sw_t = next((t for t in xtoks if _BOOT_SWITCH_PARTNER.match(t)), None)
                        if sw_t:
                            ic_sw_tagged.append((on, channel_tag(sw_t)))
                if is_flying:
                    partner_nets = ic_fly_nets
                    partner_hint = "Add the flying capacitor between this pin and its paired flying-capacitor pin on the same IC, never to GND."
                else:
                    distinct_sw_tags = {t for _, t in ic_sw_tagged if t}
                    if boot_tag and len(distinct_sw_tags) >= 2:
                        partner_nets = {on for on, t in ic_sw_tagged if t == boot_tag}
                    elif ic_sw_tagged:
                        partner_nets = {on for on, _ in ic_sw_tagged}
                    else:
                        # Unnamed switch pins fallback: accept only switch_nets actually touching THIS IC
                        partner_nets = {on for on in nl.nets_of(n.ref) if on != net and on in switch_nets}
                    partner_hint = "Add the bootstrap capacitor between this pin and this IC's own switch node (SW/LX/HS), never to GND."
                boot_ok = bool(partner_nets) and _cap_connects_with_damping(net, partner_nets)
                gnd_boot_caps = caps_to_ground(nl, net)
                if gnd_boot_caps:
                    r.add("NL002", "error", f"{n.ref} bootstrap pin {n.pin} ({n.pinfunction or 'BOOT'}) is decoupled to "
                          f"ground instead of its switch node ({', '.join(gnd_boot_caps)})",
                          ref=n.ref, net=net,
                          hint="Wire the bootstrap/flying capacitor only between BOOT/BST and the IC's own switch/partner node, never to GND.")
                if not boot_ok and not gnd_boot_caps:
                    r.add("NL002", "error", f"{n.ref} bootstrap pin {n.pin} ({n.pinfunction or 'BOOT'}) has no bootstrap "
                          "capacitor to its switch/flying-partner node", ref=n.ref, net=net, hint=partner_hint)
                continue
            if (n.ref, net) in done:
                continue
            # A floating/local ground-return pin (VSSA, VSSB, VS, VSS2, VEE2, or an inverting regulator's GND pin on -VOUT)
            # is the return terminal, not a positive supply pin to decouple to global GND.
            if any(_LOCAL_RETURN_PIN.match(t) or _IC_GND_EXPLICIT.match(t) for t in fn_toks) and not any(
                re.match(r"^(?:VDD|VCC|VIN|PVIN|AVIN|VBAT|VBUS|VIO)", t, re.I) for t in fn_toks
            ):
                continue
            is_passive_sup = (
                not is_pi and n.pintype in ("passive", "")
                and net in rails
                and any(_PASSIVE_SUPPLY_PIN.match(t) for t in fn_toks)
            )
            if not is_pi and not is_passive_sup:
                continue
            done.add((n.ref, net))
            ic_gnds = {g for g in nl.nets_of(n.ref) if is_ground(g) and not is_chassis(g)}
            # Domain-matched grounds when an isolated IC has multiple ground domains (e.g. GND1 vs GND2)
            sup_tag = _domain_tag(n.pinfunction or "") or _domain_tag(net)
            allowed_gnds = ic_gnds
            if len(ic_gnds) > 1 and sup_tag:
                matched_gnds = {
                    g for g in ic_gnds
                    if _domain_tag(g) == sup_tag or any(
                        x.ref == n.ref and _domain_tag(x.pinfunction or "") == sup_tag for x in nl.nets.get(g, [])
                    )
                }
                if matched_gnds:
                    allowed_gnds = matched_gnds
            caps_ok = caps_to_ground(nl, net, allowed_grounds=allowed_gnds or None)
            # Floating high-side gate-driver supplies (VDDA/VDDB/VDD2/VCC2/VCC_HS -> VSSA/VSSB/VSS2/VS/HS) or inverting
            # buck-boost supplies referenced to the IC's own local non-ground return pin (e.g. IC GND on -VOUT).
            # Never let a ground-referenced VCC/VDD pin on an IC with circuit GND accept a cap to SW as valid decoupling!
            local_ret_nets: dict[str, set[str]] = {}
            for on in nl.nets_of(n.ref):
                if on == net or is_ground(on) or on.lower().startswith("unconnected-"):
                    continue
                for x in nl.nets.get(on, []):
                    if x.ref != n.ref or x.pin == n.pin:
                        continue
                    xtoks = _pin_tokens(x.pinfunction or "")
                    if any(_LOCAL_RETURN_PIN.match(t) or _IC_GND_EXPLICIT.match(t) for t in xtoks):
                        local_ret_nets.setdefault(on, set()).update(xtoks)
            is_named_floating_sup = bool(
                re.search(r"(?:^|_)(?:HS|HIGH|FLOAT|VBS|VDRV|DRV)(?:$|_)", (n.pinfunction or "") + " " + short_net(net), re.I)
            )
            floating_ret_targets: set[str] = set()
            if local_ret_nets:
                if not ic_gnds:
                    # IC has NO global circuit ground (e.g. isolated gate driver or inverting buck-boost with IC GND on -VOUT)
                    floating_ret_targets = set(local_ret_nets)
                elif sup_tag:
                    # Half-bridge / dual-channel isolated driver with global GND AND domain-tagged floating side (VDDA->VSSA, VCC2->VSS2/VEE2)
                    floating_ret_targets = {
                        on for on, xtoks in local_ret_nets.items()
                        if _domain_tag(on) == sup_tag or any(_domain_tag(t) == sup_tag for t in xtoks)
                    }
                elif is_named_floating_sup:
                    floating_ret_targets = set(local_ret_nets)
            local_caps_ok = False
            if not caps_ok and floating_ret_targets:
                local_caps_ok = any(
                    (o := nl.other_net(c, net)) in floating_ret_targets
                    for c in nl.refs_on(net, ("C", "CP"))
                )
            if not caps_ok and not local_caps_ok:
                other_gnd_caps = caps_to_ground(nl, net) if allowed_gnds else []
                domain_note = (f" (capacitor(s) {', '.join(other_gnd_caps)} return to a different ground domain than "
                               f"{', '.join(sorted(allowed_gnds))})" if other_gnd_caps else "")
                is_floating_sup = bool(floating_ret_targets)
                if is_floating_sup:
                    ret_names = ", ".join(sorted(floating_ret_targets))
                    r.add("NL002", "error" if is_pi else "warning",
                          f"{n.ref} floating supply pin {n.pin} ({n.pinfunction or 'power_in'}) has no bypass capacitor "
                          f"to its local return ({ret_names})", ref=n.ref, net=net,
                          hint=f"Add a local bypass capacitor between this floating supply pin and its local return "
                               f"({ret_names}), NOT to global GND (a cap to GND AC-shorts the floating/switching node).")
                elif is_pi:
                    r.add("NL002", "error", f"{n.ref} power pin {n.pin} ({n.pinfunction or 'power_in'}) has no capacitor to "
                          f"ground on this net{domain_note}",
                          ref=n.ref, net=net, hint="Add a local bypass capacitor next to the pin returning to the IC's own ground.")
                else:
                    r.add("NL002", "warning", f"{n.ref} supply pin {n.pin} ({n.pinfunction}) is typed "
                          f"{n.pintype or 'untyped'} (not power_in) and has no capacitor to ground on this net{domain_note}",
                          ref=n.ref, net=net, hint="Add a local bypass capacitor next to the pin, and verify the symbol pin type.")
    if a.has_pintypes:
        # one bulk capacitor on a rail does not decouple multiple ICs or multiple supply pins
        for net in dict.fromkeys(a.rails):
            pi_nodes = [n for n in nl.nets.get(net, []) if n.pintype == "power_in" and n.ref in nl.components
                        and nl.components[n.ref].prefix in ("U", "IC", "X", "Y", "OSC")]
            ics = {n.ref for n in pi_nodes}
            caps = caps_to_ground(nl, net)
            if (len(ics) > 1 and len(caps) < len(ics)) or (len(pi_nodes) >= 2 and len(caps) < len(pi_nodes)):
                r.add("NL002", "info", f"{len(ics)} IC(s) ({len(pi_nodes)} power pins) take power from this rail and it has "
                      f"{len(caps)} capacitor(s) to ground", net=net,
                      hint="One capacitor on the net passes the per-pin check for every IC. Confirm in the layout "
                           "that each IC power pin has its own bypass capacitor next to it.")
    else:
        r.add("NL002", "warning", "netlist carries no power_in pin types; only named passive supply pins were checked for decoupling",
              hint="Use a schematic netlist (kicad-cli sch export netlist --format kicadsexpr) or a KiCad 7+ board.")

    # NL004 USB data without ESD protection
    for net in a.usb_nets:
        conns = _usb_conns(nl, net)
        esd_here = []
        for ref in nl.refs_on(net):
            if ref not in a.esd_parts:
                continue
            # An ESD array touching USB data only on a supply/control/NC pin is not clamping that line (applies to U/IC and >2-pin D/TVS/ESD arrays)
            comp_e = nl.components.get(ref)
            if comp_e and (comp_e.prefix in ("U", "IC") or len(nl.pins_of(ref)) > 2):
                pins_on_net = [n for n in nl.nets.get(net, []) if n.ref == ref]
                if pins_on_net and all(
                    n.pintype in ("power_in", "power_out", "no_connect")
                    or (n.pinfunction and (NC_PIN.match(n.pinfunction.strip()) or _ESD_NON_CH_PIN.match(_pin_name(n.pinfunction) or "-")))
                    for n in pins_on_net
                ):
                    continue
            esd_here.append(ref)
        if conns and not esd_here:
            r.add("NL004", "warning", f"USB data net reaches {', '.join(conns)} with no ESD/TVS part on it", net=net,
                  hint="Put a low-capacitance ESD array between the connector and the transceiver.")
        conn_gnds = {g for c in conns for g in nl.nets_of(c) if is_ground(g) and not is_chassis(g)}
        for ref in esd_here + [x for x in nl.refs_on(net, ("D", "TVS")) if x not in esd_here and is_bulk_tvs(nl, x)]:
            comp = nl.components[ref]
            if is_bulk_tvs(nl, ref):
                r.add("NL004", "warning", f"{ref} ({comp.value}) is a power TVS on a USB data line",
                      ref=ref, net=net, hint="Power TVS diodes typically have high junction capacitance and break USB signalling. "
                                             "Use a low-capacitance ESD array.")
            # If the ESD part names an explicit GND/VSS/COM pin, require THAT ground pin to be on a ground net
            esd_gnd_pins = [
                (nname, x) for nname in nl.nets_of(ref) for x in nl.nets.get(nname, [])
                if x.ref == ref and any(_IC_GND_EXPLICIT.match(t) or t.upper() == "COM" for t in _pin_tokens(x.pinfunction or ""))
            ]
            if esd_gnd_pins:
                esd_gnds = {nname for nname, _ in esd_gnd_pins if is_ground(nname)}
            else:
                esd_gnds = {x for x in nl.nets_of(ref) if is_ground(x)}
            if not esd_gnds:
                r.add("NL004", "warning", f"ESD part {ref} has no ground return pin connected to ground", ref=ref, net=net,
                      hint="An ESD clamp with no ground return protects nothing.")
            elif conn_gnds and not (esd_gnds & conn_gnds):
                r.add("NL004", "warning", f"ESD part {ref} returns to {', '.join(sorted(esd_gnds))}, not the USB "
                      f"connector ground ({', '.join(sorted(conn_gnds))})", ref=ref, net=net,
                      hint="Return the USB ESD clamp to the same circuit ground domain as the USB connector/transceiver.")
            # A unidirectional single ESD diode (incl. 3-pin SOT-23 with an NC/unconnected pad) forward-biased
            # from USB data to ground clamps data low, or from a positive rail into USB data drives data high
            if comp.prefix in _DIODE_PFX and not LED_TEXT.search(comp.ident()) and not BIDIRECTIONAL.search(comp.ident()):
                d_nets = nl.pins_of(ref)
                d_fns = {x.pin: (x.pinfunction or "").upper() for dn in set(d_nets.values()) for x in nl.nets.get(dn, []) if x.ref == ref}
                d_act = {p: dn for p, dn in d_nets.items() if not dn.lower().startswith("unconnected-") and not NC_PIN.match(d_fns.get(p, ""))}
                if len(set(d_act.values())) == 2:
                    k, known = cathode_evidence(nl, ref)
                    if k and is_ground(k):
                        r.add("NL004", "error" if known else "warning",
                              f"ESD diode {ref} ({comp.value}) on USB line {net} has its cathode on ground"
                              + ("" if known else " (pin 1 = cathode assumed)") + ": it forward-clamps positive USB data",
                              ref=ref, net=net, hint="A unidirectional ESD diode from USB data to GND must have its cathode on the data line.")
                    elif k == net:
                        other_n = next((dn for dn in set(d_act.values()) if dn != net), None)
                        if other_n and other_n in rails and not _negative(other_n):
                            r.add("NL004", "error" if known else "warning",
                                  f"ESD diode {ref} ({comp.value}) on USB line {net} has its anode on rail {other_n} and "
                                  "cathode on the data line: it forward-conducts from the rail into USB data",
                                  ref=ref, net=net, hint="A clamping diode to VBUS/VDD must have its cathode on the supply rail.")

    # NL005 USB-C CC pull-downs
    for ref, comp in nl.components.items():
        if comp.prefix not in _USB_CONN_PFX or (comp.prefix == "X" and _CRYSTAL_TEXT.search(comp.ident())):
            continue
        cc: dict[str, set[str]] = {}
        unwired_cc: set[str] = set()
        for net, nodes in nl.nets.items():
            for n in nodes:
                if n.ref != ref:
                    continue
                m = next((mm for t in _pin_tokens(n.pinfunction or "") if (mm := _CC_PIN_RX.match(t))), None)
                if not m:
                    continue
                cname = f"CC{m.group(1)}"
                # Check physical short to GND/rail BEFORE no_connect pintype (fail closed on contradictory wiring)
                if is_ground(net):
                    cc.setdefault(cname, set()).add(net)
                    r.add("NL005", "error", f"{ref} {cname} is shorted directly to ground ({net})", ref=ref, net=net,
                          hint="Direct CC-to-GND sits below the 800-1200 Ω Ra band (reads as Ra to the source) instead of "
                               "5.1 kΩ (Rd), shorting VCONN on e-marked cables and blocking VBUS. Terminate each CC pin "
                               "independently (5.1 kΩ Rd for a sink, Rp for a source, or a CC controller).")
                elif net in rails:
                    cc.setdefault(cname, set()).add(net)
                    r.add("NL005", "error", f"{ref} {cname} is shorted directly to supply rail {net}", ref=ref, net=net,
                          hint="Never tie a USB-C CC pin directly to a supply rail; use a standard Rp pull-up or 5.1 kΩ Rd.")
                elif net.lower().startswith("unconnected-") or n.pintype == "no_connect":
                    unwired_cc.add(cname)
                else:
                    cc.setdefault(cname, set()).add(net)
        for cname in sorted(unwired_cc - set(cc)):
            r.add("NL005", "warning", f"USB-C connector {ref} {cname} is unconnected", ref=ref,
                  hint="Terminate each CC pin independently (5.1 kΩ Rd to GND for a sink, Rp for a source, or a CC controller) "
                       "so the plug works in both orientations.")
        if "CC1" in cc and "CC2" in cc:
            if cc["CC1"] & cc["CC2"]:
                r.add("NL005", "error", f"{ref} CC1 and CC2 are on the same net", ref=ref,
                      net=", ".join(sorted(cc["CC1"] & cc["CC2"])),
                      hint="Each CC pin needs its own independent termination (5.1 kΩ to GND for a sink). With them joined, "
                           "e-marked cables and many chargers see the wrong termination and give no power.")
            else:
                # Also detect CC1 and CC2 bridged via a fitted <= 10 ohm jumper resistor
                bridges = [
                    (rref, rval, n1, n2)
                    for n1 in sorted(cc["CC1"])
                    for rref, rval, n2 in resistors(nl, n1)
                    if n2 in cc["CC2"] and (rv := parse_value(rval)) is not None and 0 <= rv <= 10.0
                ]
                if bridges:
                    b0 = bridges[0]
                    r.add("NL005", "error", f"{ref} CC1 ({b0[2]}) and CC2 ({b0[3]}) are bridged through {b0[0]} ({b0[1]})",
                          ref=ref, net=b0[2],
                          hint="Remove the 0 Ω / low-ohm bridge between CC1 and CC2; each CC pin needs its own independent termination.")
        elif len(cc) == 1 and not unwired_cc and len(nl.pins_of(ref)) >= 4 and not _USBC_PLUG.search(comp.ident()):
            present = next(iter(cc))
            missing = "CC2" if present == "CC1" else "CC1"
            r.add("NL005", "warning", f"USB-C connector {ref} has {present} wired but {missing} is absent", ref=ref,
                  hint="A USB-C receptacle has both CC1 and CC2; terminate each independently so the plug works both ways.")
        elif not cc and not unwired_cc and _USBC_IDENT.search(comp.ident()) and not _USBC_PLUG.search(comp.ident()) and len(nl.pins_of(ref)) >= 4:
            r.add("NL005", "warning", f"USB-C connector {ref} has no recognized CC1 or CC2 pins wired", ref=ref,
                  hint="A USB-C receptacle needs independent CC1 and CC2 terminations (5.1 kΩ Rd for a sink, Rp for a source, or a CC controller).")
    for net in a.cc_nets:
        if is_ground(net) or net in rails or net.lower().startswith("unconnected-"):
            continue
        conns = _usb_conns(nl, net)
        if not conns:
            continue
        usbc_conns = [c for c in conns if _is_usbc_conn(nl, c)]
        if len(usbc_conns) > 1:
            r.add("NL005", "error", f"multiple USB-C connectors ({', '.join(usbc_conns)}) share CC net {net}",
                  ref=usbc_conns[0], net=net,
                  hint="Each USB-C port needs its own independent CC nets and termination; sharing CC shorts attached sources.")
        cc_conn_gnds = {g for c in conns for g in nl.nets_of(c) if is_ground(g) and not is_chassis(g)}
        res = resistors(nl, net)
        pulls = [(ref, val) for ref, val, other in res if other and is_ground(other) and not is_chassis(other)]
        wrong_gnd_pulls = [
            (ref, val, other) for ref, val, other in res
            if other and is_ground(other) and not is_chassis(other) and cc_conn_gnds and other not in cc_conn_gnds
        ]
        chassis_pulls = [(ref, val, other) for ref, val, other in res if other and is_chassis(other)]
        rps = [(ref, val, other) for ref, val, other in res if other and other in rails]
        dangling = [(ref, val, other) for ref, val, other in res
                    if not other or (not is_ground(other) and other not in rails
                                     and (other.lower().startswith("unconnected-") or not _real_partners(nl, other, ref)))]
        # a controller is an IC with a CC/CC1/CC2/CC_OUT pin on this net (not CC_DET, CC_IN, CC_ADC, CCO, or ESD)
        controllers = [n.ref for n in nl.nets.get(net, []) if n.ref in nl.components and n.ref not in conns
                       and nl.components[n.ref].prefix in ("U", "IC") and n.ref not in a.esd_parts
                       and any(_CC_CTRL_PIN.match(t) for t in _pin_tokens(n.pinfunction or ""))]
        if net in a.arrays:
            r.add("NL005", "info", f"CC termination goes through resistor array {', '.join(a.arrays[net])}; which "
                  "element sits on this pin is not in the netlist, so the array element was not checked", net=net,
                  hint="Check by hand that this CC pin has its own 5.1 kΩ element to GND (for a sink) or standard Rp (for a source).")
        for ref, val, other in chassis_pulls:
            r.add("NL005", "warning", f"CC pull-down {ref} ({val}) returns to {other} (chassis/shield) instead of circuit GND",
                  ref=ref, net=net, hint="USB-C Rd (5.1 kΩ) must return to USB circuit GND, not shield or chassis.")
        for ref, val, other in wrong_gnd_pulls:
            r.add("NL005", "warning", f"CC pull-down {ref} ({val}) returns to {other}, not the USB connector ground "
                  f"({', '.join(sorted(cc_conn_gnds))})", ref=ref, net=net,
                  hint="Return USB-C Rd (5.1 kΩ) to the same circuit ground domain as the USB-C receptacle.")
        for ref, val, other in dangling:
            r.add("NL005", "warning", f"CC resistor {ref} ({val}) leads to an unconnected net ({other or '?'})",
                  ref=ref, net=net, hint="Wire the far end of the CC resistor to GND (5.1 kΩ Rd) or a supply rail (Rp).")
        for ref, val, other in rps:
            if _negative(other):
                r.add("NL005", "warning", f"CC pull-up {ref} ({val}) goes to negative rail {other}",
                      ref=ref, net=net, hint="USB-C Rp must pull up to a positive supply (typically 5 V or 3.3 V).")
            v = parse_value(val)
            if v is None or v < 0:
                r.add("NL005", "warning", f"CC pull-up {ref} ({val}) to {other} has an unreadable value",
                      ref=ref, net=net, hint="Write a standard Rp resistance (56k/22k/10k to 5 V or 36k/12k/4.7k to 3.3 V).")
            elif v <= 10.0:
                r.add("NL005", "error", f"CC pin is shorted to rail {other} through {ref} ({val})",
                      ref=ref, net=net, hint="Remove the 0 Ω / low-ohm link; use a standard Rp value.")
            elif v < 1000:
                r.add("NL005", "warning", f"CC pull-up {ref} ({val}) to {other} is far below any USB-C Rp value",
                      ref=ref, net=net, hint="A low-ohm resistor shorts CC to the rail; use a standard Rp (56k/22k/10k to 5 V).")
        if pulls and rps and (controllers or net in a.arrays):
            r.add("NL005", "warning", f"CC pin has both pull-down ({', '.join(x for x, _ in pulls)}) and pull-up "
                  f"({', '.join(x for x, _, _ in rps)}) resistors", net=net, ref=pulls[0][0],
                  hint="Simultaneous Rp and Rd create a divider that violates USB-C CC thresholds; confirm the controller topology.")
        if not pulls and not controllers and not rps and net not in a.arrays:
            r.add("NL005", "warning", "USB-C CC pin has no pull-down, pull-up or controller", net=net,
                  hint="A USB-C sink needs 5.1 kΩ Rd from each CC pin to GND; a source needs Rp; a dual-role port needs a controller.")
        if pulls:
            vals = [parse_value(v) for _, v in pulls]
            zero_pulls = [(x, val) for (x, val), pv in zip(pulls, vals) if pv is not None and 0 <= pv <= 10.0]
            if zero_pulls:
                r.add("NL005", "error", f"CC pin is shorted to ground through {', '.join(f'{x} ({val})' for x, val in zero_pulls)}",
                      ref=zero_pulls[0][0], net=net,
                      hint="A 0 Ω / low-ohm pull-down shorts CC to GND (Ra < 800 Ω); use 5.1 kΩ Rd for a sink.")
            elif controllers:
                r.add("NL005", "warning", f"CC pin has external pull-down(s) ({', '.join(f'{x} {val}' for x, val in pulls)}) "
                      f"in parallel with CC controller {', '.join(controllers)}", ref=pulls[0][0], net=net,
                      hint="An external Rd in parallel with a controller's internal Rd halves effective Rd (~2.55 kΩ); confirm datasheet.")
            elif any(v is None or v < 0 for v in vals):
                r.add("NL005", "warning", f"CC pull-down value not understood: {', '.join(f'{x} {v}' for x, v in pulls)}",
                      net=net, hint="Write the value as 5.1k so the check can read it.")
            else:
                eff = 1 / sum(1 / v for v in vals)
                if abs(eff - 5100) / 5100 > 0.05:
                    r.add("NL005", "warning", f"CC pull-down is {eff / 1000:.3g} kΩ in total "
                          f"({', '.join(f'{x} {v}' for x, v in pulls)}); a sink needs 5.1 kΩ (within ±5% nominal so resistor tolerance stays inside ±10%)",
                          net=net, ref=pulls[0][0])

    # NL006 feedback dividers
    tree_early = power_tree(nl)
    for g in a.fb_grounded:
        r.add("NL006", "error", f"feedback pin of {g['ic']} pin {g['pin']} ({g['function']}) is tied to ground",
              ref=g["ic"], net=g["net"],
              hint="With FB at 0 V an adjustable regulator drives its output to the maximum. A few dual-mode parts "
                   "select a fixed output this way: confirm it in the datasheet before you accept it.")
    # Bare ADJ/VADJ (not ADJ/GND) on GND of a floating LM317/AMS1117-ADJ regulator feeding a >1.5 V named rail
    for net, nodes in nl.nets.items():
        if not is_ground(net):
            continue
        for n in nodes:
            fn_raw = (n.pinfunction or "").strip()
            if not re.match(r"^V?ADJ$", fn_raw, re.I):
                continue
            if any(g["ic"] == n.ref and g["pin"] == n.pin for g in a.fb_grounded):
                continue
            comp = nl.components.get(n.ref)
            if comp and re.search(r"[-_](1\.[258]|2\.5|3\.3|5(?:\.0)?|12)\b", comp.value or ""):
                continue
            part = tree_early.parts.get(n.ref)
            if part:
                outs = part.outputs
            else:
                # Exclude input pins (VIN, power_in) when falling back for an unrecognized regulator
                outs = {
                    rn for rn in (nl.nets_of(n.ref) & rails)
                    if not any(
                        x.ref == n.ref and (x.pintype == "power_in" or any(PWR_IN_PIN.match(t) for t in _pin_tokens(x.pinfunction or "")))
                        for x in nl.nets.get(rn, [])
                    )
                }
            vref_g = next((parse_value(v) for k, v in (comp.fields.items() if comp else [])
                           if k.strip().upper() in ("VREF", "VFB", "V_REF", "V_FB") and parse_value(v)), None)
            vref_nom = abs(vref_g) if vref_g else 1.25
            for onet in sorted(outs):
                v = rail_voltage(onet)
                if v is not None and abs(v) > max(1.5, vref_nom * 1.1):
                    ref_lbl = f"{vref_nom:g} V" if vref_g else "~1.25 V (assumed)"
                    r.add("NL006", "warning", f"{n.ref} pin {n.pin} ({fn_raw}) is grounded, setting {ref_lbl} on {onet} ({v:g} V)",
                          ref=n.ref, net=onet,
                          hint="A floating adjustable regulator (LM317, AMS1117-ADJ) with ADJ grounded outputs its reference "
                               "voltage (~1.25 V), not the named rail voltage. Fit a divider or confirm it is a fixed-output part.")
    for d in a.dividers:
        what = f"{d.ic} pin {d.pin}" if d.ic else "FB-named net"
        other_ics = sorted({ic for ic, _ in d.extra_ics if ic and ic != d.ic})
        if other_ics:
            joined_ics = [x for x in [d.ic] + other_ics if x]
            r.add("NL006", "error", f"feedback net {d.net} joins feedback pins of multiple regulators: "
                  f"{', '.join(joined_ics)}", ref=d.ic, net=d.net,
                  hint="Each regulator needs its own feedback net; tying two FB pins together corrupts both control loops.")
        # Detect two distinct feedback channels on the SAME multi-channel IC shorted together (e.g. FB1 + FB2)
        same_ic_extras = [(ic, pin) for ic, pin in d.extra_ics if d.ic and ic == d.ic and pin != d.pin]
        if same_ic_extras:
            fb_fns_here = {
                (x.pinfunction or "").upper() for x in nl.nets.get(d.net, [])
                if x.ref == d.ic and x.pin in ({d.pin} | {p for _, p in same_ic_extras})
            }
            if len(fb_fns_here) > 1:
                r.add("NL006", "error", f"feedback net {d.net} shorts multiple feedback channels of {d.ic} "
                      f"({', '.join(sorted(fb_fns_here))})", ref=d.ic, net=d.net,
                      hint="Each regulator channel needs its own feedback net; shorting two FB channels corrupts both loops.")
        for ref, val, far in d.open:
            r.add("NL006", "error", f"feedback resistor {ref} ({val}) of {what} leads to "
                  + ("the FB net itself" if far == d.net else "nothing" if far == "?" or far.lower().startswith("unconnected-")
                     else f"{far}, which has no DC feedback path"), ref=ref, net=d.net,
                  hint=("An open ADJ-to-GND leg on a floating regulator drives its output to the maximum; wire the far end "
                        "to GND or OUT." if d.floating else
                        "An open divider leg can leave FB without the output and drive the regulator to the maximum. "
                        "Wire the resistor's far end to the regulated output (top) or ground (bottom)."))
        if d.truncated:
            r.add("NL006", "warning", f"feedback divider chain of {what} exceeded traversal depth; divider ratio was not checked",
                  ref=d.ic, net=d.net, hint="Verify the feedback network manually against the datasheet.")
        ohms = lambda ref: nl.components[ref].ohms if ref in nl.components else None  # noqa: E731
        outs = {t[2] for t in d.top}
        top_net_one = next(iter(outs)) if len(outs) == 1 else None
        # Detect inverting buck-boost (IC's own explicit GND/VSS pin sits on the negative output rail) EARLY
        # so shorted-leg, direct-tie, missing-leg, no-Vref, and cold-check hints all apply the right polarity!
        neg_out_cand = d.net if d.tied else top_net_one
        ic_gnd_on_out = bool(
            d.ic and neg_out_cand and (
                (rail_voltage(neg_out_cand) is not None and rail_voltage(neg_out_cand) < 0) or _negative(neg_out_cand)
            ) and any(
                x.ref == d.ic and any(_IC_GND_EXPLICIT.match(t) for t in _pin_tokens(x.pinfunction or ""))
                for x in nl.nets.get(neg_out_cand, [])
            )
        )
        # Dangerous shorted leg: OUT-to-ADJ for floating LM317, FB-to-(-Vout=IC_GND) for inverting buck-boost,
        # else FB-to-GND for conventional regulators
        crit_legs = d.top if (d.floating or ic_gnd_on_out) else d.bottom
        other_legs = d.bottom if (d.floating or ic_gnd_on_out) else d.top
        shorted = [ref for ref, *_ in crit_legs if d._leg(ohms, ref) == 0]
        if shorted:
            where_s = ("its output / IC ground" if ic_gnd_on_out else ("its output" if d.floating else "ground"))
            r.add("NL006", "error", f"feedback node of {what} is shorted to {where_s} through {', '.join(shorted)} (0 Ω)",
                  ref=d.ic, net=d.net,
                  hint="The regulator sees zero feedback voltage and drives its output to the maximum. Fit the divider "
                       "resistor the datasheet gives.")
        shorted_other = [ref for ref, *_ in other_legs if d._leg(ohms, ref) == 0]
        if d.led:
            r.add("NL006", "info", f"feedback node of {what} carries an LED string: a current-mode LED driver, "
                  "so the voltage divider ratio checks are skipped", ref=d.ic, net=d.net,
                  hint="Check the sense resistor against the datasheet's LED current formula.")
            continue
        part = nl.components.get(d.ic)
        vref_raw = next((v for k, v in (part.fields.items() if part else [])
                         if k.strip().upper() in ("VREF", "VFB", "V_REF", "V_FB") and (v or "").strip()), None)
        stated = parse_value(vref_raw) if vref_raw is not None else None
        if vref_raw is not None and (stated is None or stated == 0):
            r.add("NL006", "warning", f"Vref field {vref_raw!r} on {d.ic} could not be read; nominal Vref divider check skipped",
                  ref=d.ic, net=d.net, hint="Write a numeric voltage such as '0.6V' or '0.8' in the Vref field.")
            stated = None
        if shorted_other:
            # Deterministically pick the endpoint of the shorted top resistor(s) rather than iterating an unordered set
            short_top_nets = sorted({t[2] for t in d.top if t[0] in shorted_other}) if not (d.floating or ic_gnd_on_out) else []
            v_short_out = rail_voltage(short_top_nets[0]) if len(short_top_nets) == 1 else None
            if not d.floating and not ic_gnd_on_out and stated is not None and v_short_out is not None \
                    and abs(abs(v_short_out) - abs(stated)) / max(abs(v_short_out), abs(stated)) > 0.05:
                r.add("NL006", "error", f"feedback node of {what} (Vref {abs(stated):g} V) has a 0 Ω top resistor "
                      f"({', '.join(shorted_other)}) tying FB to {short_top_nets[0]} ({v_short_out:g} V)",
                      ref=d.ic, net=d.net,
                      hint="A 0 Ω top resistor makes the regulator output Vref, not the named rail voltage.")
            else:
                r.add("NL006", "warning", f"feedback node of {what} has a 0 Ω resistor ({', '.join(shorted_other)}) in its "
                      + ("bottom" if (d.floating or ic_gnd_on_out) else "top") + " leg; the divider ratio was not checked",
                      ref=d.ic, net=d.net,
                      hint=("A 0 Ω FB-to-GND resistor ties FB straight to system GND (|Vout| = Vref). Confirm this is intended."
                            if ic_gnd_on_out else
                            "A 0 Ω ADJ-to-GND resistor ties ADJ to ground (Vout ≈ Vref, ~1.25 V). Confirm this is intended."
                            if d.floating else "A 0 Ω top resistor ties FB straight to the output (Vout = Vref). Confirm this is intended."))
        if not d.top and not d.bottom and not d.tied and d.ic:
            if d.net in a.arrays:
                r.add("NL006", "info", f"feedback pin of {what} goes to resistor array {', '.join(a.arrays[d.net])}; "
                      "the divider was not checked", net=d.net, ref=d.ic,
                      hint="Check by hand which array elements form the divider and what output they set.")
            else:
                r.add("NL006", "error", f"feedback pin of {what} has no divider and is not tied to an output", net=d.net,
                      ref=d.ic, hint="An adjustable regulator with FB open or floating can drive its output to the maximum. "
                                     "Fit the divider (is it DNP?) or tie FB to the output for a fixed-output part.")
        if d.tied and d.ic:
            own_ok, known_part = _own_output(nl, tree_early, d)
            if d.floating:
                r.add("NL006", "error", f"floating regulator {what} has ADJ tied straight to {d.net}: "
                      "V(OUT)-V(ADJ)=0 V drives the output to full input voltage", ref=d.ic, net=d.net,
                      hint="On LM317/LM337/AMS1117-ADJ class parts, Vref sits between OUT and ADJ; shorting ADJ to OUT "
                           "removes feedback and drives the rail to maximum VIN. Fit the OUT-to-ADJ and ADJ-to-GND resistors.")
            elif ic_gnd_on_out:
                r.add("NL006", "error", f"inverting buck-boost {what} has FB tied straight to {d.net} (the IC's own GND): "
                      "FB at 0 V relative to IC GND drives the negative output to maximum magnitude", ref=d.ic, net=d.net,
                      hint="On an inverting buck-boost with IC GND on -Vout, tying FB to -Vout shorts FB to IC GND and "
                           "drives -Vout to its maximum. Fit the divider between system GND and -Vout.")
            elif not own_ok:
                r.add("NL006", "error" if known_part else "warning",
                      f"feedback pin of {what} sits on {d.net}, which is not an output of {d.ic}",
                      ref=d.ic, net=d.net,
                      hint="FB tied to another part's rail cannot regulate this part's output, which can then rise to its "
                           "maximum. Confirm it is this part's own output (remote sense) and a fixed-output part.")
            elif stated is not None:
                v_tied = rail_voltage(d.net)
                if v_tied is not None and abs(abs(v_tied) - abs(stated)) / max(abs(v_tied), abs(stated)) > 0.05:
                    r.add("NL006", "error", f"feedback pin of {what} (Vref {abs(stated):g} V) is tied straight to "
                          f"{d.net} ({v_tied:g} V) with no divider", ref=d.ic, net=d.net,
                          hint="An adjustable regulator with FB shorted to Vout regulates to Vref, not the named rail voltage "
                               "(over-volting the rail if Vref > nominal).")
            else:
                r.add("NL006", "info", f"feedback pin of {what} is tied straight to {d.net} (assumed fixed-output; no Vref "
                      "field on symbol to verify)", ref=d.ic, net=d.net,
                      hint="Confirm this is a fixed-output variant or add a Vref field to verify the direct tie.")
        # The dangerous missing leg: FB to output for normal part, ADJ to GND for floating (LM317), FB to GND for inverting buck-boost.
        if d.top and not d.bottom:
            r.add("NL006", "error" if (d.floating or ic_gnd_on_out) else "warning",
                  f"feedback node of {what} has resistors to {sorted({t[2] for t in d.top})} but none to ground",
                  net=d.net, ref=d.ic,
                  hint=("An inverting buck-boost (IC GND on -Vout) with no FB-to-GND resistor pulls FB to IC GND and drives "
                        "-Vout to its maximum negative voltage." if ic_gnd_on_out else
                        "A floating regulator (LM317 class) with no ADJ-to-GND resistor drives its output to the maximum."
                        if d.floating else "An adjustable regulator needs a bottom resistor; check the datasheet's fixed-output variant."))
        if d.bottom and not d.top:
            r.add("NL006", "warning" if (d.floating or ic_gnd_on_out) else "error",
                  f"feedback node of {what} has a resistor to ground but none to an output", net=d.net, ref=d.ic,
                  hint=("An inverting buck-boost with only FB-to-GND clamps near Vref; check the output."
                        if ic_gnd_on_out else
                        "A floating regulator with only ADJ-to-GND sits near its reference voltage; check the output."
                        if d.floating else "With no top resistor FB reads 0 V and an adjustable regulator drives its output "
                                           "to the maximum."))
        # Verify divider bottom return-domain integrity (including matching the regulator's own reference ground domain)
        bnets = sorted({d.bottom_nets[ref] for ref, _ in d.bottom if ref in d.bottom_nets})
        if any(is_chassis(g) for g in bnets):
            r.add("NL006", "warning", f"feedback divider bottom leg of {what} returns to chassis/shield ({', '.join(bnets)})",
                  ref=d.ic, net=d.net, hint="Return the feedback divider to the regulator's own analog/circuit GND, not chassis.")
        elif len(bnets) > 1:
            r.add("NL006", "warning", f"feedback divider bottom legs of {what} return to distinct grounds ({', '.join(bnets)})",
                  ref=d.ic, net=d.net, hint="Return all bottom divider resistors to the regulator's single reference ground.")
        elif len(bnets) == 1 and d.ic and not d.floating and not ic_gnd_on_out:
            ic_ref_gnds = {g for g in nl.nets_of(d.ic) if is_ground(g) and not is_chassis(g)}
            if ic_ref_gnds and bnets[0] not in ic_ref_gnds:
                r.add("NL006", "error", f"feedback divider bottom leg of {what} returns to {bnets[0]}, not the regulator's "
                      f"own reference ground ({', '.join(sorted(ic_ref_gnds))})", ref=d.ic, net=d.net,
                      hint="A feedback divider returned to a different/isolated ground domain loses its DC reference and "
                           "can drive the regulator to maximum output. Return it to the regulator's own GND.")
        # Verify divider top-leg ownership (even when multiple top nets exist, at least one MUST sense d.ic's own output!)
        if d.top and d.ic:
            if len(outs) == 1:
                own_top, known_top = _own_output(nl, tree_early, d, target_net=top_net_one)
                if not own_top:
                    r.add("NL006", "error" if known_top else "warning",
                          f"feedback divider top leg of {what} senses {top_net_one}, which is not an output of {d.ic}",
                          ref=d.ic, net=d.net,
                          hint="A divider sensing VIN or another regulator's rail leaves this regulator running open-loop "
                               "toward maximum output. Wire the top resistor to this regulator's own output.")
            else:
                own_results = [_own_output(nl, tree_early, d, target_net=tn) for tn in sorted(outs)]
                if not any(ok for ok, _ in own_results):
                    known_any = any(kn for _, kn in own_results)
                    r.add("NL006", "error" if known_any else "warning",
                          f"feedback divider top legs of {what} ({', '.join(sorted(outs))}) do not sense any output of {d.ic}",
                          ref=d.ic, net=d.net,
                          hint="None of the top divider legs connect to this regulator's own output, leaving it open-loop "
                               "toward maximum output.")
                elif len(outs & rails) > 1:
                    r.add("NL006", "warning", f"feedback divider top legs of {what} connect to multiple power rails "
                          f"({', '.join(sorted(outs & rails))})", ref=d.ic, net=d.net,
                          hint="Confirm intentional tracking/margining; accidental cross-coupling corrupts output regulation.")
                else:
                    r.add("NL006", "warning", f"feedback divider top legs of {what} connect to multiple nets "
                          f"({', '.join(sorted(outs))}); nominal voltage ratio was not checked", ref=d.ic, net=d.net,
                          hint="Confirm intentional trim/margining/DAC injection and verify worst-case Vout against the datasheet.")
        if d.top and d.bottom and not shorted and not shorted_other and any(ohms(x) is None for x in d.refs()):
            r.add("NL006", "warning", f"divider for {what} has a resistor value that cannot be read; the output it "
                  "sets was not checked", ref=d.ic, net=d.net, hint="Write the resistance in the Value field (10k, 4k7).")
        rng = d.top_bottom(ohms) if d.top and d.bottom else None
        vout = rail_voltage(top_net_one) if rng and top_net_one else None
        v_mag = abs(vout) if vout is not None and vout != 0 else None
        vref_stated = abs(stated) if stated is not None and stated != 0 else None
        ratio_note = ""
        if rng and rng[0] > 0 and rng[1] > 0 and d.floating:
            # LM317 / LM337 / AMS1117-ADJ: no ground pin, the reference sits between OUT and ADJ. Rt is OUT->ADJ.
            rt, rb = rng
            vref = vref_stated or 1.25
            ratio_mismatch = False
            if v_mag:
                vset = vref * (1 + rb / rt)
                if abs(vset - v_mag) / v_mag > (0.03 if vref_stated else 0.05):
                    ratio_mismatch = True
                    r.add("NL006", "error" if vref_stated else "warning",
                          f"divider for {what} sets {vset:.3g} V from the {vref:g} V OUT-to-ADJ reference"
                          f"{'' if vref_stated else ' (typical, assumed)'}, but the rail is named {vout:g} V",
                          net=d.net, ref=d.ic,
                          hint="A floating regulator (LM317, LM337, AMS1117-ADJ class): |Vout| = Vref x (1 + R_ADJ-GND / R_OUT-ADJ) "
                               "(I_ADJ x R_ADJ-GND omitted; nominal screen). Here the ADJ-to-GND resistor is the dangerous one: "
                               "open, it drives the output to its maximum. Check Vref, tolerances and I_ADJ in the datasheet.")
            # Screen minimum load current (~3.5-10 mA -> R_OUT-ADJ <= ~357 ohm at 1.25 V) and I_ADJ*Rb error (50-100 uA)
            # Runs even when the output rail name has no numeric voltage!
            if not ratio_mismatch and (rt > 360.0 or (v_mag and 100e-6 * rb > 0.05 * v_mag)):
                r.add("NL006", "warning",
                      f"floating-regulator divider for {what} uses high resistances (R_OUT-ADJ={rt:g} Ω, R_ADJ-GND={rb:g} Ω): "
                      f"bias current ({vref / rt * 1e3:.2g} mA) may miss minimum load (3.5-10 mA) and I_ADJ (~50-100 µA) adds "
                      f"~{50e-6 * rb:.2g}-{100e-6 * rb:.2g} V", ref=d.ic, net=d.net,
                      hint="LM317/LM337/AMS1117-ADJ regulators typically need R_OUT-ADJ around 120-240 Ω (<= ~357 Ω for 3.5 mA) "
                           "to meet minimum load current and keep I_ADJ x R_ADJ-GND negligible. Verify against the datasheet.")
            ratio_note = (" (nominal 3% screen; I_ADJ x R_ADJ-GND omitted)" if (v_mag and vref_stated)
                          else " (nominal check: assumed 1.25 V reference; I_ADJ x R_ADJ-GND omitted)" if v_mag
                          else " (divider ratio not checked: rail voltage not in net name)")
        elif rng and v_mag and rng[0] > 0 and rng[1] > 0 and vref_stated:
            rt, rb = rng
            if ic_gnd_on_out:
                vset = vref_stated * (1 + rb / rt)
                if abs(vset - v_mag) / v_mag > 0.03:
                    r.add("NL006", "error", f"inverting buck-boost divider for {what} sets {vset:.3g} V from its "
                          f"{vref_stated:g} V reference, but the rail is named {vout:g} V", net=d.net, ref=d.ic,
                          hint="With IC GND on -Vout: |Vout| = Vref x (1 + R_FB-GND / R_FB-VOUT) (nominal 3% screen).")
            else:
                vset = vref_stated * (1 + rt / rb)
                if abs(vset - v_mag) / v_mag > 0.03:
                    r.add("NL006", "error", f"divider for {what} sets {vset:.3g} V from its {vref_stated:g} V reference, but the "
                          f"rail is named {vout:g} V", net=d.net, ref=d.ic,
                          hint="|Vout| = Vref x (1 + Rtop/Rbottom) (nominal 3% screen; also check resistor/Vref tolerances "
                               "and I_FB bias current against the datasheet). Fix the resistor values or the net name.")
        elif rng and v_mag and rng[0] > 0 and rng[1] > 0:
            rt, rb = rng
            vref = (v_mag * rt / (rt + rb)) if ic_gnd_on_out else (v_mag * rb / (rt + rb))
            # generic screen; a Vref field on the regulator symbol gives a nominal 3% check against datasheet Vref
            if not 0.35 <= vref <= 1.3 or vref >= 0.99 * v_mag:
                r.add("NL006", "warning", f"divider for {what} implies a reference of {vref:.3g} V for a {vout:g} V rail",
                      net=d.net, ref=d.ic,
                      hint="Most regulator references are 0.4-1.25 V; some controllers use 1.4-2.5 V. Check the "
                           "datasheet: a value may be wrong, or the top and bottom resistors swapped. Add a Vref field "
                           "to the regulator symbol for a nominal 3% Vref screen.")
            else:
                ratio_note = f" (Vref ratio check skipped: no Vref field on symbol; implied Vref {vref:.3g} V only screened against 0.35-1.3 V)"
        elif d.top and d.bottom and not shorted and not shorted_other:
            ratio_note = " (divider ratio not checked: rail voltage not in net name, multiple top nets, or unresolved leg)"
        if d.top or d.bottom:
            top = ", ".join(f"{x[0]} {x[1]} to {x[2]}" for x in d.top) or "-"
            bot = ", ".join(f"{x[0]} {x[1]}" for x in d.bottom) or "-"
            r.add("NL006", "info", f"regulator feedback divider for {what}: top {top}; bottom {bot}{ratio_note}",
                  ref=d.ic, net=d.net,
                  hint=("Safety-critical: an open FB-to-GND resistor drives this inverting buck-boost regulator "
                        "to its maximum negative output. " if ic_gnd_on_out else
                        "Safety-critical: an open ADJ-to-GND resistor drives this floating-reference regulator "
                        "to its maximum output. " if d.floating else
                        "Safety-critical: an open top resistor drives the rail to its maximum output. ") +
                       "Bring-up must cold-check FB to GND and FB to the output before first power "
                       "(pcbkit bringup lists both).")

    # NL007 charger / PMIC programming pins
    for p in a.programming:
        fn = p.get("kind", p["function"].upper())
        # a 0 Ω link to ground is a short to ground, and a 0 Ω link to a rail ties the pin to that rail. An unreadable
        # value (a part number on a thermistor) or negative value is not a link.
        links = [o for _, v, o in p["parts"] if o and (pv := parse_value(v)) is not None and 0 <= pv <= 1.0]
        gnd_link = any(is_ground(o) and not is_chassis(o) for o in links)
        if not p["grounded"] and gnd_link:
            p = dict(p, grounded=True)
        tied_rail = p["net"] if p["net"] in rails else next((o for o in links if o in rails), None)
        if tied_rail:
            r.add("NL007", "warning", f"{p['ic']} {p['function']} pin is tied straight to the rail {tied_rail}",
                  ref=p["ic"], net=p["net"], hint="Check the datasheet: a programming pin on a supply usually "
                                                   "disables the function or sets a fault state.")
        # Cold-start circular bias: programming pin biased from a rail created downstream of the same charger/PMIC
        # (run even when tied_rail or grounded is set; exempt the charger's own internal REGN/VREF/INTVCC bias ONLY
        # on temperature-sense pins TS/NTC/THERM/TEMP/THM, matching the datasheet ratiometric bias topology!)
        if p["ic"] in tree_early.parts and (not p["grounded"] or tied_rail):
            own_p = tree_early.downstream(p["ic"])
            part_p = tree_early.parts[p["ic"]]
            int_ldo_nets = {
                onet for onet, names in part_p.out_pins.items()
                if any(_INT_LDO_PIN.match(x) for x in names)
            } if fn in _TEMP_PROG_PINS else set()
            prog_srcs = [(tied_rail, "tied to")] if tied_rail else []
            prog_srcs += [x for x in control_sources(nl, p["net"]) if x[0] != tied_rail]
            for src, how in prog_srcs:
                if src in own_p and src not in part_p.supply and src not in int_ldo_nets:
                    r.add("NL012", "error", f"{p['ic']} programming pin {p['function']} (pin {p['pin']}) is {how} {src}, "
                          f"a rail that {p['ic']} itself feeds", ref=p["ic"], net=p["net"],
                          hint="Biasing a charger ILIM/TS/PROG network from a downstream rail fails at a cold start "
                               "with no battery. Take its bias from an input or internal LDO rail (REGN/VREF) that rises first.")
        if tied_rail and not p["grounded"]:
            continue
        if p["grounded"] and not p["safety"]:
            sev_g = "error" if fn in _CURR_PROG_PINS else "warning"
            r.add("NL007", sev_g, f"{p['ic']} {p['function']} pin is tied straight to ground",
                  ref=p["ic"], net=p["net"],
                  hint="On many chargers a current-set pin at 0 Ω programs maximum uncontrolled current or a fault state. "
                       "Fit the datasheet programming resistor.")
        if p["grounded"] and p["safety"]:
            r.add("NL007", "warning", f"{p['ic']} {p['function']} pin is tied straight to ground",
                  ref=p["ic"], net=p["net"],
                  hint="On many chargers this silently disables the safety timer or battery-temperature check. "
                       "Confirm in the datasheet that this is intended.")
        nowhere = [x for x, _, o in p["parts"]
                   if not o or (not is_ground(o) and o not in rails
                                and (o.lower().startswith("unconnected-") or not _real_partners(nl, o, x)))]
        if nowhere and not p["grounded"]:
            r.add("NL007", "warning", f"{p['ic']} {p['function']} resistor {', '.join(nowhere)} leads to an unconnected "
                  "net", ref=p["ic"], net=p["net"],
                  hint="The resistor's far end connects to nothing (or loops back onto the pin), so the pin floats. "
                       "Wire it to GND or to the datasheet's reference node.")
        # Catch placeholder/TBD values on current-set / timing resistors (never flagging thermistor MPNs)
        if fn not in _TEMP_PROG_PINS and not p["grounded"]:
            bad_vals = [f"{x} ({v!r})" for x, v, _ in p["parts"] if _PLACEHOLDER_VAL.match((v or "").strip())]
            if bad_vals:
                r.add("NL007", "warning", f"{p['ic']} {p['function']} resistor {', '.join(bad_vals)} has a placeholder/blank value",
                      ref=p["ic"], net=p["net"], hint="Replace placeholder values with the datasheet programming resistance.")
        # Check known charger current-programming equations against IC max rating and optional Imax / Cell_mAh field
        if fn in _CURR_PROG_PINS and not p["grounded"] and p["parts"]:
            comp_p = nl.components.get(p["ic"])
            chg_gnds = {g for g in nl.nets_of(p["ic"]) if is_ground(g) and not is_chassis(g)}
            gnd_parts = [(x, v, o) for x, v, o in p["parts"] if o and is_ground(o)]
            chassis_prog = [(x, v, o) for x, v, o in gnd_parts if is_chassis(o)]
            for x, v, o in chassis_prog:
                r.add("NL007", "warning", f"{p['ic']} {p['function']} resistor {x} ({v}) returns to chassis/shield ({o})",
                      ref=p["ic"], net=p["net"], hint="Return the charger programming resistor to the charger IC's own circuit GND.")
            wrong_dom_prog = [(x, v, o) for x, v, o in gnd_parts if not is_chassis(o) and chg_gnds and o not in chg_gnds]
            for x, v, o in wrong_dom_prog:
                r.add("NL007", "warning", f"{p['ic']} {p['function']} resistor {x} ({v}) returns to {o}, not the charger's "
                      f"reference ground ({', '.join(sorted(chg_gnds))})", ref=p["ic"], net=p["net"],
                      hint="Return the programming resistor to the charger IC's own circuit ground domain.")
            ckt_gnd_parts = [(x, v, o) for x, v, o in gnd_parts if not is_chassis(o) and (not chg_gnds or o in chg_gnds)]
            unreadable_prog = [
                f"{x} ({v!r})" for x, v, _ in ckt_gnd_parts
                if not _PLACEHOLDER_VAL.match((v or "").strip()) and ((pv := parse_value(v)) is None or pv <= 0)
            ]
            if unreadable_prog:
                r.add("NL007", "warning", f"{p['ic']} {p['function']} resistor {', '.join(unreadable_prog)} has an "
                      "unreadable or non-positive value; programmed current could not be verified", ref=p["ic"], net=p["net"],
                      hint="Write a positive numeric resistance (e.g. '2k') so programmed charge current can be checked.")
            gnd_vals = [pv for _, v, _ in ckt_gnd_parts if (pv := parse_value(v)) is not None and pv > 0]
            if comp_p and gnd_vals and not unreadable_prog:
                r_prog = 1.0 / sum(1.0 / v for v in gnd_vals)
                ident = " ".join(filter(None, [comp_p.ident(), comp_p.fields.get("MPN", "")]))
                matched_ic = False
                for pat_ic, pat_pin, k_prog, i_ic_max, is_chg_pin in _CHARGER_IPROG:
                    if pat_ic.search(ident) and pat_pin.match(fn):
                        matched_ic = True
                        i_prog = k_prog / r_prog
                        if i_prog > i_ic_max * 1.001:
                            r.add("NL007", "error",
                                  f"{p['ic']} {p['function']} resistor ({r_prog:g} Ω) programs ~{i_prog * 1e3:.0f} mA, "
                                  f"exceeding the {comp_p.value} maximum rating ({i_ic_max * 1e3:.0f} mA)",
                                  ref=p["ic"], net=p["net"],
                                  hint="Increase the programming resistor to stay within both the charger IC and cell ratings.")
                        elif is_chg_pin:
                            # Optional user-supplied cell/charge limit field on the charger symbol (charge pins only, not ILIM/IIN)
                            imax_raw = next((v for k, v in comp_p.fields.items()
                                             if k.strip().upper() in ("IMAX", "ICHG_MAX", "I_MAX") and (v or "").strip()), None)
                            mah_raw = next((v for k, v in comp_p.fields.items()
                                            if k.strip().upper() in ("CELL_MAH", "BATTERY_MAH") and (v or "").strip()), None)
                            i_lim: float | None = None
                            if imax_raw is not None:
                                iv = parse_value(imax_raw)
                                if iv is None or iv <= 0:
                                    r.add("NL007", "warning", f"{p['ic']} IMAX/ICHG_MAX field {imax_raw!r} is unreadable or non-positive; "
                                          "cell charge-limit check skipped", ref=p["ic"], net=p["net"],
                                          hint="Write a positive current with unit (e.g. '500mA' or '0.5A').")
                                elif iv > 50.0 and not re.search(r"[mM]?A\b", imax_raw):
                                    r.add("NL007", "warning", f"{p['ic']} IMAX/ICHG_MAX field {imax_raw!r} has no unit and parses as "
                                          f"{iv:g} A; write an explicit unit (e.g. '{iv:g}mA')", ref=p["ic"], net=p["net"],
                                          hint="Include 'mA' or 'A' in IMAX/ICHG_MAX so the charge limit is unambiguous.")
                                else:
                                    i_lim = iv
                            elif mah_raw is not None:
                                mval = parse_value(mah_raw)
                                if mval is None or mval <= 0:
                                    r.add("NL007", "warning", f"{p['ic']} CELL_MAH field {mah_raw!r} is unreadable or non-positive; "
                                          "cell C-rate check skipped", ref=p["ic"], net=p["net"],
                                          hint="Write a positive cell capacity in mAh (e.g. '500') and set IMAX from the cell datasheet.")
                                else:
                                    i_lim_1c = mval / 1000.0
                                    if i_prog > i_lim_1c * 1.001:
                                        r.add("NL007", "error",
                                              f"{p['ic']} {p['function']} resistor ({r_prog:g} Ω) programs ~{i_prog * 1e3:.0f} mA, "
                                              f"exceeding the 1C cell/design limit ({i_lim_1c * 1e3:.0f} mA from {mval:g} mAh)",
                                              ref=p["ic"], net=p["net"],
                                              hint="Increase the programming resistor so charge current stays within the cell datasheet limit.")
                                    elif i_prog > 0.5 * i_lim_1c * 1.001:
                                        c_rate = i_prog / i_lim_1c
                                        r.add("NL007", "warning",
                                              f"{p['ic']} {p['function']} resistor ({r_prog:g} Ω) programs ~{i_prog * 1e3:.0f} mA "
                                              f"({c_rate:.2g}C of {mval:g} mAh): CELL_MAH alone does not establish safe >0.5C charging",
                                              ref=p["ic"], net=p["net"],
                                              hint="Verify the cell datasheet's maximum charge C-rate and set an explicit IMAX/ICHG_MAX field.")
                            if i_lim is not None and i_prog > i_lim * 1.001:
                                r.add("NL007", "error",
                                      f"{p['ic']} {p['function']} resistor ({r_prog:g} Ω) programs ~{i_prog * 1e3:.0f} mA, "
                                      f"exceeding the specified cell/design limit ({i_lim * 1e3:.0f} mA)",
                                      ref=p["ic"], net=p["net"],
                                      hint="Increase the programming resistor so charge current stays within the cell datasheet limit.")
                        break
                if not matched_ic and r_prog <= 10.0:
                    r.add("NL007", "warning", f"{p['ic']} {p['function']} resistor ({r_prog:g} Ω) is <= 10 Ω to ground "
                          "(near-short current-set resistance)", ref=p["ic"], net=p["net"],
                          hint="Verify against the charger datasheet; a 2-10 Ω current-set resistor usually programs extreme or fault current.")
        if not p["parts"] and p["net"] in a.arrays:
            r.add("NL007", "info", f"{p['ic']} {p['function']} pin goes to resistor array {', '.join(a.arrays[p['net']])}; "
                  "the programming value was not checked", ref=p["ic"], net=p["net"])
        elif not p["parts"] and not p["grounded"] and p["net"] not in rails:
            # a timer capacitor (TMR) or an off-board pack thermistor (TS/NTC/THERM/TEMP/THM) is a valid programming part;
            # a capacitor or a header on a current-set pin is not
            to_pack = nl.refs_on(p["net"], ("J", "BT", "CN", "P")) if fn in ("TS", "NTC", "THERM", "TEMP", "THM") else []
            pack_with_ret = [c for c in to_pack if any((is_ground(n) and not is_chassis(n)) or BATT_MINUS.search(n)
                                                       for n in nl.nets_of(c))]
            cap_ok = caps_to_ground(nl, p["net"]) if fn in ("TMR", "TIMER") else []
            if to_pack and not pack_with_ret:
                r.add("NL007", "warning", f"{p['ic']} {p['function']} pin reaches header {', '.join(to_pack)} with no "
                      "ground/return pin for the pack thermistor", ref=p["ic"], net=p["net"],
                      hint="Confirm the pack thermistor has a return path and any required bias resistor per the charger datasheet.")
            elif not cap_ok and not pack_with_ret:
                r.add("NL007", "warning", f"{p['ic']} {p['function']} pin has no programming resistor",
                      ref=p["ic"], net=p["net"])

    # NL008 I2C pull-ups (plus hard-shorted SDA/SCL pins on ground, supply rails, or shorted to each other)
    for net, nodes in nl.nets.items():
        if not (is_ground(net) or net in rails):
            continue
        for n in nodes:
            comp = nl.components.get(n.ref)
            if not comp or comp.prefix not in ("U", "IC") or n.pintype in ("power_in", "power_out", "no_connect"):
                continue
            # Only flag dedicated I2C pins (first/sole token is SDA/SCL, not muxed MCU GPIOs like PC4/ADC4/SDA)
            toks_i2c = _pin_tokens(n.pinfunction or "")
            if toks_i2c and I2C_PIN.match(toks_i2c[0]):
                r.add("NL008", "error", f"I2C pin {n.ref} pin {n.pin} ({n.pinfunction}) is shorted directly to {net}",
                      ref=n.ref, net=net, hint="SDA/SCL must be open-drain with a pull-up resistor (2.2-10 kΩ), never tied to GND or a rail.")
    for net in a.i2c_nets:
        nodes_i2c = nl.nets.get(net, [])
        # Detect SDA and SCL shorted together onto the same net
        has_sda = any(I2C_PIN.match(t) and "SDA" in t.upper() for n in nodes_i2c for t in _pin_tokens(n.pinfunction or ""))
        has_scl = any(I2C_PIN.match(t) and "SCL" in t.upper() for n in nodes_i2c for t in _pin_tokens(n.pinfunction or ""))
        if has_sda and has_scl:
            r.add("NL008", "error", f"I2C SDA and SCL pins are shorted together on net {net}", net=net,
                  hint="Separate SDA and SCL onto distinct nets with their own pull-up resistors.")
        if len(nodes_i2c) < 2:
            continue
        direct_res = resistors(nl, net)
        # (ref, val_desc, rail_net, total_ohms_or_none) — always inspect both direct AND 1-hop series-damped pull-ups
        to_rail: list[tuple[str, str, str, float | None]] = [
            (ref, val, other, parse_value(val)) for ref, val, other in direct_res if other and other in rails
        ]
        for ref_s, val_s, mid in direct_res:
            vs = parse_value(val_s)
            if mid and not is_ground(mid) and mid not in rails and vs is not None and 0 <= vs <= 330.0:
                for ref_f, val_f, far in resistors(nl, mid):
                    if far and far in rails:
                        vf = parse_value(val_f)
                        tot = (vs + vf) if (vf is not None and vf >= 0) else None
                        to_rail.append((ref_f, f"{val_s}+{val_f}", far, tot))
        neg_ups = [x for x in to_rail if _negative(x[2])]
        pos_ups = [x for x in to_rail if not _negative(x[2])]
        pds = [x for x in direct_res if x[2] and is_ground(x[2])]
        for ref, val, gnd_n in pds:
            vp = parse_value(val)
            if vp is not None and 0 <= vp <= 10.0:
                r.add("NL008", "error", f"I2C line is shorted to {gnd_n} through {ref} ({val})",
                      ref=ref, net=net, hint="A 0 Ω / low-ohm resistor to ground dead-shorts the I2C bus; remove it.")
            else:
                r.add("NL008", "warning", f"I2C line has a pull-down resistor {ref} ({val}) to {gnd_n}",
                      ref=ref, net=net, hint="I2C is open-drain: a pull-down forms a voltage divider with the pull-up and can pull idle high below V_IH.")
        for ref, val, rail_n, _ in neg_ups:
            r.add("NL008", "warning", f"I2C line is pulled via {ref} ({val}) to negative rail {rail_n}",
                  ref=ref, net=net, hint="Pull I2C lines up to the positive bus supply rail, not a negative rail.")
        shorted_ups = [x for x in pos_ups if x[3] is not None and 0 <= x[3] <= 10.0]
        for ref, val, rail_n, _ in shorted_ups:
            r.add("NL008", "error", f"I2C line is shorted to {rail_n} through {ref} ({val})",
                  ref=ref, net=net, hint="A 0 Ω / low-ohm resistor prevents open-drain drivers from pulling the bus low; use 2.2-10 kΩ.")
        ups = [x for x in pos_ups if x not in shorted_ups]
        if not ups and not shorted_ups and net in a.arrays:
            r.add("NL008", "info", f"I2C line goes to resistor array {', '.join(a.arrays[net])}; the pull-up was not "
                  "checked", net=net, hint="Check by hand that one element pulls this line to the bus supply.")
        elif not ups and not shorted_ups:
            r.add("NL008", "warning", "I2C line has no pull-up resistor to a supply rail", net=net,
                  hint="Unless a module on the bus provides it, add 2.2-10 kΩ to the bus supply.")
        elif ups:
            pos_rails = sorted({x[2] for x in ups})
            if len(pos_rails) > 1:
                r.add("NL008", "warning", f"I2C line is pulled up to multiple distinct rails ({', '.join(pos_rails)})",
                      ref=ups[0][0], net=net,
                      hint="Pull-ups to different supply domains can back-feed the lower rail or violate V_IH/V_abs_max; "
                           "pull up to a single bus rail or use a level shifter.")
            # Check single-rail pull-up voltage against connected I2C ICs' logic supply rails (back-powering / V_abs_max risk)
            pu_rail_vs = [(rn, rv) for rn in pos_rails if (rv := rail_voltage(rn)) is not None and rv > 0]
            if pu_rail_vs:
                pu_rail_name, pu_v = max(pu_rail_vs, key=lambda x: x[1])
                _io_sup_pin = re.compile(r"^(?:V?DD_?IO|IO_?VDD|V_?IO\d*|V_?LOGIC|VL|DVDD_?IO|PVDD_?IO)$", re.I)
                _logic_sup_pin = re.compile(r"^(?:A?V(?:DD|CC)\w*|DVDD\w*|VCORE\w*|V_?SUPPLY|VSUP\w*)$", re.I)
                seen_ic_v: set[str] = set()
                for n_i2c in nodes_i2c:
                    ic_ref = n_i2c.ref
                    if ic_ref in seen_ic_v:
                        continue
                    ic_comp = nl.components.get(ic_ref)
                    if not ic_comp or ic_comp.prefix not in ("U", "IC"):
                        continue
                    seen_ic_v.add(ic_ref)
                    io_vs: list[tuple[str, float]] = []
                    logic_vs: list[tuple[str, float]] = []
                    other_vs: list[tuple[str, float]] = []
                    for sup_net, sup_nodes in nl.nets.items():
                        if sup_net not in rails:
                            continue
                        sv = rail_voltage(sup_net)
                        if sv is None or sv <= 0:
                            continue
                        for sup_node in sup_nodes:
                            if sup_node.ref != ic_ref:
                                continue
                            ptoks = _pin_tokens(sup_node.pinfunction or "")
                            if any(_io_sup_pin.match(t) for t in ptoks):
                                io_vs.append((sup_net, sv))
                            elif any(_logic_sup_pin.match(t) for t in ptoks):
                                logic_vs.append((sup_net, sv))
                            elif sup_node.pintype == "power_in":
                                other_vs.append((sup_net, sv))
                    ic_vs = io_vs or logic_vs or other_vs
                    if not ic_vs:
                        continue
                    sup_name, max_sup = max(ic_vs, key=lambda x: x[1])
                    if pu_v > max_sup + 0.5:
                        r.add("NL008", "warning",
                              f"I2C line is pulled up to {pu_rail_name} ({pu_v:g} V), which exceeds {ic_ref}'s supply "
                              f"{sup_name} ({max_sup:g} V)",
                              ref=ic_ref, net=net,
                              hint="Pulling an I2C bus above a connected IC's logic supply can back-power the rail "
                                   "through ESD clamp diodes or exceed V_abs_max; verify 5 V-tolerant / fail-safe "
                                   "open-drain pin ratings or insert an I2C level shifter.")
            bad_ups = [(ref, val) for ref, val, _, pv in ups if pv is None or pv <= 0]
            if bad_ups:
                r.add("NL008", "warning", f"I2C pull-up value not understood: {', '.join(f'{x} {v}' for x, v in bad_ups)}",
                      ref=bad_ups[0][0], net=net, hint="Write a numeric resistance (e.g. 4.7k) so the pull-up strength can be checked.")
            good_vals = [pv for _, _, _, pv in ups if pv is not None and pv > 0]
            if good_vals:
                eff = 1 / sum(1 / v for v in good_vals)
                vdd_vals = [rail_voltage(x[2]) for x in ups if rail_voltage(x[2]) is not None and rail_voltage(x[2]) > 0]
                vdd = max(vdd_vals) if vdd_vals else None
                # Standard-mode / Fast-mode I2C (NXP UM10204): Rp(min) = (VDD - 0.4 V) / 3 mA (~967 Ω at 3.3 V)
                rp_min = (vdd - 0.4) / 0.003 if (vdd is not None and vdd > 0.6) else (3.3 - 0.4) / 0.003
                if eff < rp_min:
                    v_note = f"{vdd:g} V (Rp_min ≈ {rp_min:.0f} Ω)" if vdd is not None else "3.3 V (Rp_min ≈ 967 Ω)"
                    r.add("NL008", "warning", f"I2C pull-up is {eff:g} Ω ({', '.join(f'{x[0]} {x[1]}' for x in ups)}): "
                          f"too strong for standard 3 mA I2C sink current on {v_note}", ref=ups[0][0], net=net,
                          hint="NXP UM10204 requires Rp >= (VDD - 0.4 V) / 3 mA (~967 Ω at 3.3 V, ~1.53 kΩ at 5 V). Typical pull-ups are 2.2-10 kΩ.")
                elif eff > 23.6e3 and not bad_ups:
                    r.add("NL008", "warning", f"I2C pull-up is {eff / 1000:.3g} kΩ ({', '.join(f'{x[0]} {x[1]}' for x in ups)}): "
                          "too weak for I2C rise-time limits", ref=ups[0][0], net=net,
                          hint="Typical I2C pull-ups are 2.2-10 kΩ (above ~23.6 kΩ exceeds 100 kHz rise time even at 50 pF; Fast-mode needs <= ~7 kΩ at 50 pF).")

    # NL009 reset / enable pins
    for e in a.en_nets:
        comp = nl.components.get(e["ic"])
        if not comp or comp.prefix not in ("U", "IC"):
            continue
        neg_pu = [x for x in e["parts"] if x[2] and x[2] in rails and _negative(x[2])]
        for ref_n, val_n, rail_n in neg_pu:
            r.add("NL009", "warning", f"{e['ic']} {e['function']} is pulled via {ref_n} ({val_n}) to negative rail {rail_n}",
                  ref=e["ic"], net=e["net"], hint="Confirm enable/reset pull-up goes to a valid positive logic rail.")
        chassis_pd = [x for x in e["parts"] if x[2] and is_chassis(x[2])]
        for ref_c, val_c, ch_n in chassis_pd:
            r.add("NL009", "warning", f"{e['ic']} {e['function']} is pulled via {ref_c} ({val_c}) to chassis/shield ({ch_n})",
                  ref=e["ic"], net=e["net"], hint="Return logic pull-downs to circuit GND, not chassis or shield.")
        raw_pull_up = [x for x in e["parts"] if x[2] and x[2] in rails and not _negative(x[2])]
        raw_pull_dn = [x for x in e["parts"] if x[2] and is_ground(x[2]) and not is_chassis(x[2])]
        bad_bias = [
            (ref_b, val_b) for ref_b, val_b, _ in raw_pull_up + raw_pull_dn
            if _PLACEHOLDER_VAL.match((val_b or "").strip()) or ((pv := parse_value(val_b)) is not None and (pv < 0 or pv > 10e6))
        ]
        for ref_b, val_b in bad_bias:
            r.add("NL009", "warning", f"{e['ic']} {e['function']} pull resistor {ref_b} ({val_b!r}) has a placeholder, "
                  "negative or >10 MΩ value", ref=e["ic"], net=e["net"],
                  hint="Fit a valid pull resistor (typically 10-100 kΩ) so the enable/reset level is defined.")
        bad_bias_refs = {x[0] for x in bad_bias}
        pull_up = [x for x in raw_pull_up if x[0] not in bad_bias_refs]
        pull_dn = [x for x in raw_pull_dn if x[0] not in bad_bias_refs]
        pulled = bool(pull_up or pull_dn)
        # a driver counts on the pin's net or behind a series resistor (GPIO - R - EN, an RC delay)
        reach = [(e["net"], "")] + [(o, x) for x, _, o in e["parts"] if o and o not in rails and not is_ground(o)]
        driven = any(n.ref != e["ic"] and n.pintype in ("output", "power_out") for net_, _ in reach
                     for n in nl.nets.get(net_, []))
        maybe = [n.ref + (f" (through {how})" if how else "") for net_, how in reach for n in nl.nets.get(net_, [])
                 if n.ref != e["ic"] and (
                     n.pintype in ("bidirectional", "tri_state")
                     or (n.pintype == "passive" and n.ref in nl.components and nl.components[n.ref].prefix in ("U", "IC")
                         and _SUPERVISOR_OUT.match(_pin_name(n.pinfunction or "") or "-"))
                 )]
        if not pulled and not driven and e["net"] not in rails and not is_ground(e["net"]):
            if e["net"] in a.arrays:
                r.add("NL009", "info", f"{e['ic']} {e['function']} goes to resistor array {', '.join(a.arrays[e['net']])}; "
                      "the pull direction was not checked", ref=e["ic"], net=e["net"],
                      hint="Check by hand that one array element pulls this pin to its active or inactive state.")
            elif not bad_bias:
                r.add("NL009", "warning" if not maybe else "info",
                      f"{e['ic']} {e['function']} has no pull resistor" + (f"; only {', '.join(maybe)} can drive it, and a "
                      "GPIO floats while that part is in reset" if maybe else ""), ref=e["ic"], net=e["net"],
                      hint="A floating reset/enable makes the board boot randomly; check the datasheet's EN network.")
        elif pull_dn and not pull_up and not driven and not maybe:
            # Active-low reset (NRST, ~{RESET}, PC6/~{RESET}, MCLR, XRES), active-high EN/RUN/CE/CHIP_PU, or
            # active-low ~{SHDN} pulled ONLY to ground with no driver holds the part permanently in reset or off
            fn_raw = (e["function"] or "").strip()
            rst_tok = _match_pin_token(fn_raw, RESET_PIN)
            en_tok = _match_pin_token(fn_raw, EN_PIN) or fn_raw
            pname = _pin_name(en_tok).upper()
            is_act_low_rst = bool(rst_tok and active_low(rst_tok))
            is_act_low_shdn = bool(SHDN_PIN.match(pname or "-") and active_low(en_tok))
            is_act_high_en = (
                not rst_tok and not MODE_PIN.match(pname or "-") and not SHDN_PIN.match(pname or "-")
                and not active_low(en_tok)
            )
            if is_act_low_rst or is_act_low_shdn or is_act_high_en or pname == "CHIP_PU":
                r.add("NL009", "warning", f"{e['ic']} {e['function']} is pulled only to ground ({', '.join(x[0] for x in pull_dn)}) "
                      "with no driver or pull-up", ref=e["ic"], net=e["net"],
                      hint=("An active-low reset pulled only to GND holds the chip permanently in reset; add a pull-up to its "
                            "de-asserted (inactive) level." if is_act_low_rst else
                            "An active-high enable or active-low shutdown pulled only to GND with no driver holds the part permanently off."))
        elif pull_up and not pull_dn and not driven and not maybe:
            # Symmetric pull-up-only check: active-low ~{EN}/~{CE}/EN_N/NEN, active-high SYSOFF/OFF,
            # or explicitly active-high RESET_H/RST_H pulled ONLY to a positive rail with no driver
            fn_raw = (e["function"] or "").strip()
            rst_tok = _match_pin_token(fn_raw, RESET_PIN)
            en_tok = _match_pin_token(fn_raw, EN_PIN) or fn_raw
            pname = _pin_name(en_tok).upper()
            is_act_low_en = (
                not rst_tok and not MODE_PIN.match(pname or "-") and not SHDN_PIN.match(pname or "-")
                and active_low(en_tok)
            )
            is_act_high_shdn = bool(re.match(r"^(SYSOFF|OFF)$", pname or "", re.I) and not active_low(en_tok))
            is_act_high_rst = bool(rst_tok and not active_low(rst_tok) and re.search(r"(?:^RST_?H$|^RESET_?H$)", pname or "", re.I))
            if is_act_low_en or is_act_high_shdn or is_act_high_rst:
                r.add("NL009", "warning", f"{e['ic']} {e['function']} is pulled only to supply rail "
                      f"({', '.join(x[0] for x in pull_up)}) with no driver or pull-down", ref=e["ic"], net=e["net"],
                      hint=("An active-high reset pulled only to a positive rail holds the chip permanently in reset; "
                            "pull it to its de-asserted (inactive) level." if is_act_high_rst else
                            "An active-low enable or active-high shutdown pulled only to a rail with no driver holds the part permanently off."))
    # Hard-grounded active-high EN/CHIP_PU, active-low ~{SHDN}, or active-low reset pins
    for net, nodes in nl.nets.items():
        if not is_ground(net):
            continue
        for n in nodes:
            comp = nl.components.get(n.ref)
            if not comp or comp.prefix not in ("U", "IC") or not n.pinfunction:
                continue
            fn_raw = n.pinfunction.strip()
            en_tok = _match_pin_token(fn_raw, EN_PIN)
            if not en_tok:
                continue
            rst_tok = _match_pin_token(fn_raw, RESET_PIN)
            pname = _pin_name(en_tok)
            if MODE_PIN.match(pname or "-"):
                continue
            is_act_low_shdn = bool(SHDN_PIN.match(pname or "-") and active_low(en_tok))
            if SHDN_PIN.match(pname or "-") and not is_act_low_shdn:
                continue
            is_act_low_rst = bool(rst_tok and active_low(rst_tok))
            is_act_high_en = not rst_tok and not SHDN_PIN.match(pname or "-") and not active_low(en_tok)
            if is_act_low_rst or is_act_high_en or is_act_low_shdn:
                r.add("NL009", "warning", f"{n.ref} {fn_raw} is tied straight to ground ({net}): the part is held "
                      + ("permanently in reset" if is_act_low_rst else "permanently off"), ref=n.ref, net=net,
                      hint=("Confirm this chip is intentionally held in reset; otherwise pull it to its de-asserted (inactive) level."
                            if is_act_low_rst else
                            "Confirm this chip is intentionally disabled; otherwise tie or pull it to its enabled level."))
    # Hard-tied HIGH (positive rail): active-low enable (~{EN}/~{CE}/EN_N/nEN/NEN), active-high shutdown (SYSOFF/OFF),
    # or explicitly active-high reset (RESET_H/RST_H — never bare RESET whose polarity is unmarked)
    for net, nodes in nl.nets.items():
        if net not in rails or _negative(net):
            continue
        for n in nodes:
            comp = nl.components.get(n.ref)
            if not comp or comp.prefix not in ("U", "IC") or not n.pinfunction:
                continue
            fn_raw = n.pinfunction.strip()
            en_tok = _match_pin_token(fn_raw, EN_PIN)
            if not en_tok:
                continue
            rst_tok = _match_pin_token(fn_raw, RESET_PIN)
            pname = _pin_name(en_tok)
            if MODE_PIN.match(pname or "-"):
                continue
            is_act_low_en = not rst_tok and not SHDN_PIN.match(pname or "-") and active_low(en_tok)
            is_act_high_shdn = bool(re.match(r"^(SYSOFF|OFF)$", pname or "", re.I) and not active_low(en_tok))
            is_act_high_rst = bool(rst_tok and not active_low(rst_tok) and re.search(r"(?:^RST_?H$|^RESET_?H$)", pname or "", re.I))
            if is_act_low_en or is_act_high_shdn or is_act_high_rst:
                r.add("NL009", "warning", f"{n.ref} {fn_raw} is tied straight to supply rail {net}: the part is held "
                      + ("permanently in reset" if is_act_high_rst else "permanently off"), ref=n.ref, net=net,
                      hint=("Confirm this chip is intentionally held in reset; otherwise pull it to its de-asserted (inactive) level."
                            if is_act_high_rst else
                            "Confirm this chip is intentionally disabled; otherwise tie or pull it to its enabled level."))

    # NL010 battery connectors
    for b in a.battery:
        r.add("NL010", "info", f"battery connector {b['ref']} ({b['value']}) pins {b['pins']}", ref=b["ref"], net=b["net"],
              hint="Record which physical pin is + on the mating face. Pre-made battery leads are often reversed: "
                   "DMM-verify the lead before the first connection.")
        if not b["minus"]:
            r.add("NL010", "warning", f"battery connector {b['ref']} has no pin on ground or on a battery negative "
                  "net (BAT-, BAT_N)", ref=b["ref"], net=b["net"],
                  hint="The cell's return is not on this connector, or its net name hides it. Find the - lead before "
                       "the polarity check: the plan cannot name it.")
        else:
            minus_nets = sorted({b["pins"][p] for p in b["minus"] if p in b["pins"]})
            if len(minus_nets) > 1:
                r.add("NL010", "warning", f"battery connector {b['ref']} has multiple distinct return nets "
                      f"({', '.join(minus_nets)})", ref=b["ref"], net=b["net"],
                      hint="Confirm which physical pin is the cell's negative return before the polarity check.")

    for net in a.battery_bare:
        r.add("NL010", "warning", "battery net with no battery connector, holder or wire pad on it (J, BT, BAT, B, W, "
              "CN, P)", net=net,
              hint="A cell soldered to pads or test points gets no connector polarity check. Mark which pad is + on the "
                   "board and in the bring-up plan; the plan adds a polarity check for this net in Phase 8.")

    # NL011 rails without test points
    for net in a.rails:
        if net not in a.test_points and len(nl.nets.get(net, [])) > 1:
            has_cap = bool(caps_to_ground(nl, net))
            r.add("NL011", "info", "power rail has no test point", net=net,
                  hint=("Bring-up probes will have to land on capacitor pads. A test point per rail makes the short checks fast."
                        if has_cap else "No test point or capacitor pad on this rail; confirm a reachable pad for bring-up probing."))

    # NL014 a diode or polarized capacitor that conducts or reverses: from a rail to ground (positive or negative
    # rail), between two rails of known voltage, or inside a multi-channel diode/ESD package
    for ref, comp in nl.components.items():
        nets = nl.pins_of(ref)
        fns = {x.pin: (x.pinfunction or "").upper() for n in set(nets.values()) for x in nl.nets.get(n, []) if x.ref == ref}
        # Ignore unconnected / NC pins on 3-pin diode packages (e.g. SOT-23 single diode with pin 2 NC)
        active = {p: n for p, n in nets.items() if not n.lower().startswith("unconnected-") and not NC_PIN.match(fns.get(p, ""))}
        uniq_active = set(active.values())

        # Check multi-pin ESD array supply/GND pins regardless of prefix (U/IC/D/ESD/TVS) and even if collapsed to 2 nets
        if ref in a.esd_parts and len(nets) > 2:
            vcc_entries = [(p, n) for p, n in active.items() if re.match(r"^(VCC\w*|VDD\w*|VBUS\w*|VP|V\+)$", fns.get(p, ""))]
            gnd_entries = [(p, n) for p, n in active.items() if re.match(r"^(GND\w*|VSS\w*|VN|V-)$", fns.get(p, ""))]
            bad_vcc = [(p, n) for p, n in vcc_entries if is_ground(n)]
            bad_gnd = [(p, n) for p, n in gnd_entries if n in rails and not is_ground(n) and not _negative(n)]
            if bad_vcc and bad_gnd:
                r.add("NL014", "error", f"ESD array {ref} ({comp.value}) has its supply pin on ground ({bad_vcc[0][1]}) and "
                      f"its GND pin on positive rail {bad_gnd[0][1]}: internal steering diodes short the rail",
                      ref=ref, net=bad_gnd[0][1], hint="Swap the ESD array's supply and GND connections.")
            else:
                for p_v, n_v in bad_vcc:
                    r.add("NL014", "error", f"ESD array {ref} ({comp.value}) supply pin {p_v} ({fns.get(p_v, '')}) is tied "
                          f"to ground ({n_v}): internal upper steering diodes clamp I/O signals to ~0.7 V",
                          ref=ref, net=n_v, hint="Wire the ESD array's VCC/VBUS pin to the positive supply rail, not GND.")
                for p_g, n_g in bad_gnd:
                    r.add("NL014", "error", f"ESD array {ref} ({comp.value}) GND pin {p_g} ({fns.get(p_g, '')}) is tied to "
                          f"positive rail {n_g}: internal steering diodes backfeed I/O lines and lower rails",
                          ref=ref, net=n_g, hint="Wire the ESD array's GND pin to circuit ground, not a positive supply rail.")

        # Multi-channel diode / dual clamp packages (BAV99, BAT54S, BAT54C, BAT54A):
        # run when >2 active nets OR >2 active pins carry explicit multi-channel/series-midpoint diode functions
        has_multi_diode_fns = len(active) > 2 and any(
            re.match(r"^(?:(?:A|ANODE|K|C|CATHODE)\d+|KA|AK|AC|CA|[AK]\d*[,/][AK]\d*|[AK]\d[AK]\d)$", fns.get(p, ""))
            for p in active
        )
        if len(uniq_active) > 2 or (comp.prefix in _DIODE_PFX and has_multi_diode_fns):
            if comp.prefix in _DIODE_PFX and not LED_TEXT.search(comp.ident()) and not BIDIRECTIONAL.search(comp.ident()):
                a_pins: dict[str, list[str]] = {}
                k_pins: dict[str, list[str]] = {}
                mid_ka_pins: list[str] = []
                for p, n in active.items():
                    fn = fns.get(p, "").strip()
                    # Compound series midpoint names: K1/A2, K1,A2, K1A2, A1/K2, A1,K2, A1K2
                    if m := re.match(r"^K(\d+)[,/]?A(\d+)$", fn):
                        k_pins.setdefault(m.group(1), []).append(p)
                        a_pins.setdefault(m.group(2), []).append(p)
                    elif m := re.match(r"^A(\d+)[,/]?K(\d+)$", fn):
                        a_pins.setdefault(m.group(1), []).append(p)
                        k_pins.setdefault(m.group(2), []).append(p)
                    elif re.match(r"^(?:KA|AK|AC|CA|K[,/]A|A[,/]K)$", fn):
                        # Unnumbered series midpoint (e.g. BAV99 / BAT54S with A, K, KA):
                        # diode 1 is A -> KA (KA is cathode), diode 2 is KA -> K (KA is anode); never pair outer A -> outer K!
                        mid_ka_pins.append(p)
                    elif m := re.match(r"^(?:A|ANODE)(\d*)$", fn):
                        a_pins.setdefault(m.group(1), []).append(p)
                    elif m := re.match(r"^(?:K|C|CATHODE)(\d*)$", fn):
                        k_pins.setdefault(m.group(1), []).append(p)
                pairs_ak: list[tuple[str, str]] = []
                if mid_ka_pins:
                    # Pair outer A -> midpoint and midpoint -> outer K (each individual series junction)
                    outer_a = [p for lst in a_pins.values() for p in lst]
                    outer_k = [p for lst in k_pins.values() for p in lst]
                    for mp in mid_ka_pins:
                        for ap in outer_a:
                            if active[ap] != active[mp]:
                                pairs_ak.append((ap, mp))
                        for kp in outer_k:
                            if active[mp] != active[kp]:
                                pairs_ak.append((mp, kp))
                else:
                    for tag, aps in a_pins.items():
                        kps = k_pins.get(tag) or (k_pins.get("") if tag else [p for v in k_pins.values() for p in v])
                        for ap in aps:
                            for kp in (kps or []):
                                if active[ap] != active[kp]:
                                    pairs_ak.append((ap, kp))
                if not pairs_ak and ref not in a.esd_parts and len(uniq_active) > 2:
                    r.add("NL014", "warning", f"multi-diode {ref} ({comp.value}) has no recognized A/K channel pairs; "
                          "polarity not verified", ref=ref, net=next(iter(sorted(uniq_active))),
                          hint="Check each diode junction orientation against the symbol and footprint.")
                for ap, kp in pairs_ak:
                    an_net, kn_net = active[ap], active[kp]
                    if an_net in rails and not is_ground(an_net) and not _negative(an_net) and is_ground(kn_net):
                        sure_an = (rail_voltage(an_net) or 0) > 0 or is_battery_rail(an_net) or an_net in tree_early.parts
                        r.add("NL014", "error" if (sure_an or an_net in rails) else "warning",
                              f"multi-diode {ref} ({comp.value}) has anode pin {ap} on positive rail "
                              f"{an_net} and cathode pin {kp} on ground ({kn_net}): it conducts immediately",
                              ref=ref, net=an_net, hint="Check the multi-diode/clamp orientation and pin mapping.")
                    elif kn_net in rails and not is_ground(kn_net) and _negative(kn_net) and is_ground(an_net):
                        r.add("NL014", "error", f"multi-diode {ref} ({comp.value}) has cathode pin {kp} on negative rail "
                              f"{kn_net} and anode pin {ap} on ground ({an_net}): it conducts immediately",
                              ref=ref, net=kn_net, hint="Check the multi-diode/clamp orientation and pin mapping.")
                    elif an_net in rails and kn_net in rails and not is_ground(an_net) and not is_ground(kn_net):
                        va, vk = rail_voltage(an_net), rail_voltage(kn_net)
                        if va is not None and vk is not None and va > vk + 0.3:
                            r.add("NL014", "error", f"multi-diode {ref} ({comp.value}) conducts from {an_net} ({va:g} V) "
                                  f"into lower rail {kn_net} ({vk:g} V)", ref=ref, net=kn_net,
                                  hint="Check the clamp orientation: a forward-biased diode from a higher rail over-volts the lower rail.")
            continue
        if len(uniq_active) != 2:
            continue
        gnd = [n for n in active.values() if is_ground(n)]
        rail = [n for n in dict.fromkeys(active.values()) if n in rails and not is_ground(n)]
        if not rail or (not gnd and len(rail) < 2):
            continue
        is_cap = comp.prefix in ("C", "CP")
        plus, plus_known = _cap_plus(active, {p: fns.get(p, "") for p in active}) if is_cap else (None, False)
        polarized = is_cap and (_is_polarized_cap(comp.ident()) or plus_known)
        if not gnd:
            # two rails: the + pin of a polarized capacitor belongs on the higher one; a diode must not conduct from a
            # higher rail into a lower rail (> 0.3 V difference covers Schottky Vf ~ 0.3 V as well as Si Vf ~ 0.6 V)
            v = {n: rail_voltage(n) for n in rail}
            if polarized:
                if plus not in active:
                    r.add("NL014", "warning", f"polarized capacitor {ref} between {rail[0]} and {rail[1]} has no identifiable "
                          "+ pin; polarity not verified", ref=ref, net=rail[0],
                          hint="Verify the capacitor's + terminal faces the higher-voltage rail.")
                elif not all(x is not None for x in v.values()):
                    r.add("NL014", "warning", f"polarized capacitor {ref} sits between {rail[0]} and {rail[1]} with unknown "
                          "voltage ordering; polarity not verified", ref=ref, net=rail[0],
                          hint="Verify which rail is higher and confirm the + terminal faces it.")
                else:
                    lo = min(rail, key=lambda n: v[n])
                    if active[plus] == lo and v[rail[0]] != v[rail[1]]:
                        hi = next(n for n in rail if n != lo)
                        r.add("NL014", "error" if plus_known else "warning",
                              f"polarized capacitor {ref} has its + pin ({plus}) on {lo} ({v[lo]:g} V) and its - pin on "
                              f"{hi} ({v[hi]:g} V)", ref=ref, net=lo,
                              hint="A reversed electrolytic or tantalum shorts and can burn at first power.")
            if comp.prefix in _DIODE_PFX and not LED_TEXT.search(comp.ident()) and not BIDIRECTIONAL.search(comp.ident()):
                k, known = cathode_evidence(nl, ref)
                if k is None:
                    r.add("NL014", "warning", f"diode {ref} ({comp.value}) between {rail[0]} and {rail[1]} has "
                          "ambiguous/unidentified cathode pin; polarity not verified", ref=ref, net=rail[0],
                          hint="Confirm diode cathode orientation in the symbol and footprint.")
                elif k in rail and all(x is not None for x in v.values()):
                    anode = next(n for n in rail if n != k)
                    if v[anode] > v[k] + 0.3:
                        r.add("NL014", "error" if known else "warning",
                              f"diode {ref} ({comp.value}) conducts forward from {anode} ({v[anode]:g} V) into lower rail "
                              f"{k} ({v[k]:g} V)" + ("" if known else " (pin 1 = cathode assumed)"),
                              ref=ref, net=k,
                              hint="A diode conducting from a higher-voltage rail into a lower rail over-volts the lower rail. "
                                   "Check the diode orientation.")
            continue
        rail = rail[0]
        neg = _negative(rail)
        # a definite error needs both the pin role (from pin names) and a rail whose name says its sign
        sure_rail = (rail_voltage(rail) or 0) < 0 if neg else ((rail_voltage(rail) or 0) > 0 or is_battery_rail(rail))
        sign = "negative" if neg else "positive"
        if comp.prefix in _DIODE_PFX and not LED_TEXT.search(comp.ident()) \
                and not BIDIRECTIONAL.search(comp.ident()):
            k, known = cathode_evidence(nl, ref)
            sym_bidir = (
                {fns.get(p, "") for p in active} <= {"A1", "A2", "IO1", "IO2", "D1", "D2", "IO"}
                and len(active) == 2
                and all(fns.get(p, "") for p in active)
            )
            if k is None:
                if not sym_bidir:
                    r.add("NL014", "warning", f"diode {ref} ({comp.value}) on {rail} has ambiguous/unidentified cathode pin; "
                          "polarity not verified", ref=ref, net=rail,
                          hint="Confirm diode cathode orientation in the symbol and footprint.")
            elif k == rail if neg else is_ground(k):
                r.add("NL014", "error" if known and sure_rail else "warning",
                      f"diode {ref} ({comp.value}) from the {sign} rail {rail} to ground has its cathode on "
                      + (rail if neg else "ground") + ("" if known else " (pin 1 = cathode assumed)")
                      + ": it conducts as soon as the rail comes up", ref=ref, net=rail,
                      hint="A TVS or clamp from a positive rail to GND has its cathode on the rail; from a negative "
                           "rail, its cathode on GND. Check the pin map.")
        if polarized:
            if plus not in active:
                r.add("NL014", "warning", f"polarized capacitor {ref} on {rail} has no identifiable + pin; polarity not verified",
                      ref=ref, net=rail, hint="Confirm the capacitor's + terminal polarity against the footprint.")
            elif active[plus] == rail if neg else is_ground(active[plus]):
                r.add("NL014", "error" if plus_known and sure_rail else "warning",
                      f"polarized capacitor {ref} has its + pin ({plus if plus_known else '1, by KiCad convention'}) on "
                      + (f"the negative rail {rail} and its - pin on ground" if neg else f"ground and its - pin on {rail}"),
                      ref=ref, net=rail, hint="A reversed electrolytic or tantalum shorts and can burn at first power.")

    # NL012 circular enable: a power part's enable or mode pin takes its level from a rail that the part itself feeds.
    # NL013 power sequence: which rail each enable or mode pin waits for.
    tree = tree_early
    tree_nets = {x for p in tree.parts.values() for x in p.inputs | p.outputs}

    def real_rail(net):
        """A rail by more than its name: a voltage in the name, a power_out pin, or a power part's input or
        output. 'PWREN' or 'VCC_ENABLE' looks like a rail by name alone; its pull-ups must still be followed."""
        return net in rails and (rail_voltage(net) is not None or net in tree_nets
                                 or any(n.pintype == "power_out" for n in nl.nets.get(net, [])))

    def supplies(part_ref, core_only: bool = False):
        """Nets that power a part (power_in pins or supply-named pins), grounds and unconnected- pins left out.
        When ``core_only`` is True, backup/analog-only pins (VBAT/VRTC/AVDD) are excluded if core supplies exist."""
        all_sup: set[str] = set()
        core_sup: set[str] = set()
        for net, nodes in nl.nets.items():
            if is_ground(net) or net.lower().startswith("unconnected-"):
                continue
            for n in nodes:
                if n.ref != part_ref:
                    continue
                if n.pintype == "power_in" or any(PWR_IN_PIN.match(t) for t in _pin_tokens(n.pinfunction or "")):
                    all_sup.add(net)
                    if not (n.pinfunction and _BACKUP_SUP_PIN.match(_pin_name(n.pinfunction) or "-")):
                        core_sup.add(net)
        return (core_sup or all_sup) if core_only else all_sup

    def _chan_tag(fn: str) -> str | None:
        return channel_tag(fn or "")

    def _chan_of_net(part, target_net: str) -> str | None:
        has_unnumbered_vout = any(
            re.match(r"^(?:V?OUT|VO|V?SYS)$", x, re.I) for names in part.out_pins.values() for x in names
        )
        # Only tag channel nodes on parts that actually have >= 2 distinct output channel tags
        all_tags = {
            channel_tag(x)
            for names in part.out_pins.values()
            for x in names
            if not (has_unnumbered_vout and re.match(r"^(?:SW|LX)[12]$", x, re.I))
            and channel_tag(x)
        }
        if len(all_tags) < 2:
            return None
        for ch_net, names in part.out_pins.items():
            if ch_net == target_net or target_net in tree.downstream(part.ref, through_parts=False, start={ch_net}):
                for x in sorted(names):
                    if has_unnumbered_vout and re.match(r"^(?:SW|LX)[12]$", x, re.I):
                        continue
                    t = channel_tag(x)
                    if t:
                        return t
        return None

    # Precompute global-control membership and transitively gated producers BEFORE building wait edges (order-independent!)
    parts_with_global_ctrl: set[str] = set()
    gated_parts: set[str] = set()
    for pref, ppart in tree.parts.items():
        for _, pfn, pnet in ppart.controls:
            pch = ppart.channel_outputs(pfn)
            if not pch:
                parts_with_global_ctrl.add(pref)
            if cold_start_effect(pfn, is_channel=bool(pch)) == "off" and pnet not in ppart.supply:
                gated_parts.add(pref)
    # Propagate gating transitively through ungated downstream regulators (e.g. U3.VIN <- U2 where U2 is gated)
    g_changed = True
    while g_changed:
        g_changed = False
        for pref, ppart in tree.parts.items():
            if pref in gated_parts or not ppart.supply:
                continue
            # If every supply net of pref has producers and ALL producers of that supply net are gated, pref is gated too
            sup_gated = True
            for snet in ppart.supply:
                mk = set(tree.producers(snet)) - {pref}
                if not mk or not all(m in gated_parts for m in mk):
                    sup_gated = False
                    break
            if sup_gated:
                gated_parts.add(pref)
                g_changed = True

    # Directed startup wait edges for mutual-cycle detection: (part, ch) -> [(wait_node, desc, en_net, is_mode)]
    wait_edges: dict[tuple[str, str | None], list[tuple[tuple[str, str | None], str, str, bool]]] = {}

    def _add_wait(src_n: tuple[str, str | None], dst_n: tuple[str, str | None], desc: str, en_net: str, is_mode: bool) -> None:
        wait_edges.setdefault(src_n, []).append((dst_n, desc, en_net, is_mode))
        # If target is a channel on a part that also has a global enable (or supply-fed global node),
        # channel (m, ch) cannot rise before global (m, None)
        m_ref, m_ch = dst_n
        if m_ch is not None and (m_ref in parts_with_global_ctrl or (m_ref, None) in wait_edges):
            g_edge = ((m_ref, None), f"{m_ref}.{m_ch}<-{m_ref}", en_net, False)
            if g_edge not in wait_edges.get((m_ref, m_ch), ()):
                wait_edges.setdefault((m_ref, m_ch), []).append(g_edge)

    # Record supply-input wait edges for all power parts (including ungated intermediate regulators: U3.VIN <- U2)
    for pref, ppart in tree.parts.items():
        if not ppart.supply:
            continue
        # Only add supply dependency if no supply net is an unproduced external source
        if any(not (set(tree.producers(sn)) - {pref}) for sn in ppart.supply):
            continue
        for snet in sorted(ppart.supply):
            for m in tree.producers(snet):
                if m != pref:
                    m_ch = _chan_of_net(tree.parts[m], snet)
                    _add_wait((pref, None), (m, m_ch), f"{pref}.VIN<-{snet}", snet, False)

    for ref, part in tree.parts.items():
        if not part.controls:
            continue
        own_all = tree.downstream(ref)
        for pin, fn, net in part.controls:
            # a multi-channel part (EN2 with VOUT2/SW2): the pin controls only its own channel, so VOUT1 driving
            # EN2 is a sequence, not a loop
            chan = part.channel_outputs(fn)
            own = tree.downstream(ref, start=chan) if chan else own_all
            effect = cold_start_effect(fn, is_channel=bool(chan))
            # a pin tied straight to a rail takes that rail's level; pull-ups hanging off the rail are not sources
            cs = [(net, "tied to")] if real_rail(net) else control_sources(nl, net)
            srcs = [(src, how) for src, how in cs if src not in part.supply]
            loops = [(src, how) for src, how in srcs if src in own]

            # sources that exist before the part starts: its own inputs, ungated real rails outside own,
            # or drivers ALL of whose required core supplies are outside own and ungated
            def _driver_blocked_by(drv_ref: str, blocked_nets: set[str]) -> bool:
                d_sups = supplies(drv_ref, core_only=True)
                if not d_sups:
                    return False
                return any(s in blocked_nets for s in d_sups)

            def live(src):
                if src in part.supply:
                    return True
                if real_rail(src):
                    mk = set(tree.producers(src)) - {ref}
                    if not mk:
                        return True
                    return not all(m in gated_parts for m in mk)
                drivers = {n.ref for n in nl.nets.get(src, []) if n.pintype in ("power_out", "output") and n.ref != ref}
                for d in drivers:
                    d_sups = supplies(d, core_only=True)
                    if not d_sups or _driver_blocked_by(d, set(own)):
                        continue
                    # Driver is live only if none of its required core supplies is exclusively gated
                    if all(not (mk := set(tree.producers(s)) - {d}) or not all(m in gated_parts for m in mk) for s in d_sups):
                        return True
                return False

            others = [src for src, _ in cs if src not in own and live(src)]
            for src, how in loops:
                path = " -> ".join([own[src][0]] + [step.split(" -> ")[0] for step in own[src][1:]] + [src]) \
                    if len(own[src]) > 1 else own[src][0]
                head = f"{ref} {fn} (pin {pin}) is {how} {src}, a rail that {ref} itself feeds ({path})"
                if others:
                    r.add("NL012", "warning", f"{head}; it is also pulled to {', '.join(others)}, which exists before "
                          f"{ref} starts", ref=ref, net=net,
                          hint=f"Work out the pin voltage with {src} at 0 V (the two resistors form a divider) and check "
                               f"it against the datasheet threshold for the state {ref} must start in, then again with "
                               f"{src} up.")
                elif effect == "on" and SHDN_BARE.match(_pin_name(fn) or "-") and not active_low(fn):
                    r.add("NL012", "error", f"{head}. {fn} has no polarity mark: if it is active-low (most shutdown "
                          f"pins are, and many symbols drop the bar), {src} at 0 V holds {ref} off and {src} can never "
                          f"rise; if it is active-high, {ref} starts and then turns itself off when {src} rises",
                          ref=ref, net=net,
                          hint=f"Either way it is a loop. Read the datasheet for {fn}'s polarity and take it from a rail "
                               f"that exists before {ref} starts.")
                elif effect == "on":
                    verb = "de-asserts" if active_low(fn) else "asserts"
                    r.add("NL012", "error", f"{head}. At a cold start it reads low, so {ref} starts ({fn} is "
                          f"{'active-low' if active_low(fn) else 'a shutdown pin'}); when {src} rises it {verb} {fn} and "
                          f"turns {ref} off, {src} collapses and the cycle repeats", ref=ref, net=net,
                          hint=f"A self-disabling loop: expect hiccup or oscillation. Take {fn} from a rail that exists "
                               f"before {ref} starts and check the datasheet truth table.")
                elif effect == "off":
                    r.add("NL012", "error", f"{head}. At a cold start {src} is 0 V, so {fn} holds {ref} off and "
                          f"{src} can never rise", ref=ref, net=net,
                          hint=f"A deadlock. A battery or a second source can hide it; a flat or missing one shows it. "
                               f"Take {fn} from a rail that exists before {ref} starts (within the pin's absolute maximum), "
                               f"and check the datasheet truth table.")
                else:
                    r.add("NL012", "error", f"{head}. At a cold start {src} is 0 V, so {ref} starts in its {fn}-low mode "
                          f"and stays there until {src} is up", ref=ref, net=net,
                          hint=f"Read the datasheet truth table. If the {fn}-low mode cannot carry the start-up load (for "
                               f"example a 100 mA input limit), {src} never rises and the board stays stuck. A battery can "
                               f"hide this. Take {fn} from a rail that exists before {ref} starts (within the pin's absolute "
                               f"maximum). If the low mode is safe and intended, record that in the release sheet.")
            if loops and not others:
                continue
            src_node = (ref, _chan_tag(fn) if chan else None)
            is_mode_edge = effect == "mode"
            # GPIO-mediated cold-start deadlock: EN requires high to start, has no live pre-existing rail/driver,
            # and every driver on its control nets has at least one required core supply (e.g. VCORE/DVDD) downstream
            # of this part (even if the MCU also has external IOVDD or VBAT backup power).
            if not others and effect == "off" and not loops:
                ctl_drivers = sorted({
                    n.ref for src, _ in cs for n in nl.nets.get(src, [])
                    if n.ref != ref and n.pintype in ("output", "bidirectional", "open_collector", "tri_state")
                })
                if ctl_drivers and all(_driver_blocked_by(d, set(own)) for d in ctl_drivers):
                    dep_rails = sorted({s for d in ctl_drivers for s in supplies(d, core_only=True) if s in own})
                    r.add("NL012", "error", f"{ref} {fn} (pin {pin}) is driven only by {', '.join(ctl_drivers)}, "
                          f"which requires {ref}'s own downstream core rail(s) ({', '.join(dep_rails)})",
                          ref=ref, net=net,
                          hint="Cold-start deadlock: at 0 V the driver IC cannot boot to assert EN, so the regulator "
                               "never starts. Pull EN from a pre-existing rail (within pin voltage limits) or add a startup path.")
                    continue
                # Record cross-regulator & inter-channel GPIO-mediated wait edges (even with multiple drivers sharing EN)
                if ctl_drivers and all(
                    any(set(tree.producers(s)) - {d} for s in supplies(d, core_only=True))
                    for d in ctl_drivers
                ):
                    for d in ctl_drivers:
                        for ds in sorted(supplies(d, core_only=True)):
                            for m in tree.producers(ds):
                                m_ch = _chan_of_net(tree.parts[m], ds)
                                if m != ref or (m_ch and m_ch != src_node[1]):
                                    _add_wait(src_node, (m, m_ch), f"{ref}.{fn}<-{d}({ds})", net, False)
            if chan:
                for src, how in srcs:
                    if src in own_all and src not in own:
                        r.add("NL013", "info", f"{ref} {fn} (pin {pin}) is {how} {src}, an output of another channel "
                              f"of {ref}: channel {_chan_tag(fn)} waits for it", ref=ref, net=net,
                              hint="Power sequence inside one part. Check the datasheet allows it and what the pin "
                                   "reads while that rail ramps.")
                        other_live = [o for o in others if o != src]
                        if not other_live and effect in ("off", "mode"):
                            w_ch = _chan_of_net(part, src)
                            if w_ch and w_ch != src_node[1]:
                                _add_wait(src_node, (ref, w_ch), f"{ref}.{fn}<-{src}", net, is_mode_edge)
            for src, how in srcs:
                makers = [m for m in tree.producers(src) if m != ref]
                if makers:
                    r.add("NL013", "info", f"{ref} {fn} (pin {pin}) is {how} {src}: {ref} waits for {', '.join(makers)}",
                          ref=ref, net=net,
                          hint="Power sequence. Check the bring-up order and what this pin reads while that rail ramps.")
                    other_live = [o for o in others if o != src]
                    if not other_live and effect in ("off", "mode"):
                        for m in makers:
                            m_ch = _chan_of_net(tree.parts[m], src)
                            _add_wait(src_node, (m, m_ch), f"{ref}.{fn}<-{src}", net, is_mode_edge)

    # Ensure channel-to-global edges exist for every channel node whose parent has global control or supply-input edges
    for src_k in list(wait_edges):
        for dst_n, _, en_n, _ in list(wait_edges[src_k]):
            m_ref, m_ch = dst_n
            if m_ch is not None and (m_ref in parts_with_global_ctrl or (m_ref, None) in wait_edges):
                g_edge = ((m_ref, None), f"{m_ref}.{m_ch}<-{m_ref}", en_n, False)
                if g_edge not in wait_edges.get((m_ref, m_ch), ()):
                    wait_edges.setdefault((m_ref, m_ch), []).append(g_edge)

    # Detect mutual startup cycles across regulators or channels. Collect cycles first so a hard EN deadlock
    # (cy_mode=False) is NEVER masked by a MODE warning over the same node set, and report DFS truncation!
    best_cycles: dict[frozenset, tuple[bool, str, str, list[str]]] = {}  # node_set -> (cy_mode, ref, fn_net, path_desc)
    dfs_truncated = False
    for start in sorted(wait_edges, key=lambda k: (k[0], "" if k[1] is None else k[1])):
        stack: list[tuple[tuple[str, str | None], list[tuple[str, str | None]], list[str], str, bool]] = [
            (start, [start], [], "", False)
        ]
        visits = 0
        while stack and visits < 5000:
            visits += 1
            cur, path_nodes, path_desc, first_net, has_mode = stack.pop()
            # Push MODE edges first so LIFO explores non-mode EN edges first
            edges_cur = sorted(wait_edges.get(cur, []), key=lambda e: (not e[3], e[0][0], "" if e[0][1] is None else e[0][1]))
            for nxt, desc, en_net, is_m in edges_cur:
                fn_net = first_net or en_net
                cy_mode = has_mode or is_m
                if nxt == start and len(path_nodes) >= 2:
                    key = frozenset(path_nodes)
                    prev = best_cycles.get(key)
                    if prev is None or (prev[0] and not cy_mode):
                        best_cycles[key] = (cy_mode, start[0], fn_net, path_desc + [desc])
                elif nxt not in path_nodes:
                    if len(path_nodes) < 16:
                        stack.append((nxt, path_nodes + [nxt], path_desc + [desc], fn_net, cy_mode))
                    else:
                        dfs_truncated = True
        if stack:
            dfs_truncated = True
    for _, (cy_mode, c_ref, fn_net, c_desc) in sorted(best_cycles.items(), key=lambda kv: (kv[1][1], kv[1][2], kv[1][0])):
        sev = "warning" if cy_mode else "error"
        label = "potential mutual startup cycle (involves mode pin)" if cy_mode else "mutual startup deadlock cycle"
        r.add("NL012", sev, f"{label}: {' ; '.join(c_desc)}",
              ref=c_ref, net=fn_net,
              hint=("A cycle involving a mode pin may still start if the low mode carries startup load; "
                    "confirm against the datasheet." if cy_mode else
                    "Each regulator or channel waits for the other's output before starting, so neither "
                    "can rise at a cold start. Break the cycle by feeding one enable from an upstream rail "
                    "(within the pin's voltage rating and threshold)."))
    if dfs_truncated:
        r.add("NL012", "warning", "startup dependency cycle search reached traversal depth/visit limit; "
              "remaining power-sequence paths were not exhausted",
              hint="Verify complex or long multi-regulator enable chains manually against the power tree.")

    # NL015-NL019 and NL005 Rp values: rules from the knowledge base (docs/knowledge.md)
    from .knowledge import lint_netlist
    lint_netlist(nl, a, r)

    r.summary = {
        "source": nl.source, "components": len(nl.components), "nets": len(nl.nets),
        "rails": ", ".join(a.rails) or "-", "isolated_nodes": ", ".join(a.intermediate) or "-",
        "power_parts": ", ".join(sorted(tree.parts)) or "-", "feedback_dividers": len(a.dividers), "programming_pins": len(a.programming),
        "pintype_decoupling": "full" if a.has_pintypes else "passive-fallback",
    }
    return r
