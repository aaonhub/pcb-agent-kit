"""Rules taken from vendor guides and assembler pages, with the source named in every finding.

Each rule cites a source ID from docs/knowledge.md (S1, S4 ...) and a provenance tag:

- source: the number was read on the cited page or section.
- snippet: only a search-result summary of the source was read (IPC standards are paywalled).
- heuristic: no source gives the number; it is a rule of thumb and the message says so.

Netlist rules (run by ``netlint``): NL015 to NL019, plus extra NL005 findings for source-side Rp values.
Board rules (run by ``footprint`` when it gets a .kicad_pcb): FP000 (geometry/path diagnostics) and FP015 to FP019.
"""
from __future__ import annotations

import math
import re

from ..analysis import (BIDIR_DIODE, BOOTSTRAP_PIN, LED_TEXT, Analysis, _pin_name, _real_partners, caps_to_ground,
                        cathode_evidence, power_tree, resistors)
from ..board import Board, Footprint, Pad
from ..layout import (Layout, copper_layers, in_pad, load_layout, pad_center, resolve_fiducial_pad,
                      resolve_pad_mask_margin, track_pad_exits, track_touches_pad, trapezoid_corners,
                      via_drill_in_pad, via_touches_pad, zone_connection)
from ..netlist import Netlist
from ..report import Report
from ..values import chip_size, is_chassis, is_ground, looks_like_power, parse_value, rail_voltage

CONN = ("J", "CN", "CON", "P", "USB", "USBC", "X")
IC = ("U", "IC", "M", "MOD", "A", "MK")
_XTAL_X_TEXT = re.compile(r"XTAL|CRYSTAL|QUARTZ|OSCILLATOR|TCXO|VCXO|OCXO|RESONATOR|\bOSC\b|\d+\s*[kM]Hz", re.I)


def _src(sid: str, where: str, prov: str) -> dict:
    return {"source": sid, "where": where, "provenance": prov}


def _cite(sid: str, where: str, prov: str) -> str:
    return f"Source: {sid} {where} ({prov})."


def _conns_on(nl: Netlist, net: str) -> list[str]:
    out = []
    for ref in nl.refs_on(net, CONN):
        c = nl.components.get(ref)
        if c and c.prefix == "X" and _XTAL_X_TEXT.search(c.ident()):
            continue
        out.append(ref)
    return out


def _pins(nl: Netlist, ref: str, fallback_num: bool = False) -> list[tuple[str, str, str]]:
    """(pin name, pin type, net) for every pin of ``ref``. Uses pinfunction only unless ``fallback_num``."""
    out = []
    for net, nodes in nl.nets.items():
        for n in nodes:
            if n.ref == ref:
                name = (n.pinfunction or n.pin) if fallback_num else (n.pinfunction or "")
                out.append((name, n.pintype, net))
    return out


def _farads_partial(nl: Netlist, refs: list[str]) -> tuple[float, list[str]]:
    """(total capacitance of parseable positive finite refs, list of unreadable/non-positive refs)."""
    total = 0.0
    bad = []
    for r in refs:
        v = parse_value(nl.components[r].value) if r in nl.components else None
        if v is None or not math.isfinite(v) or v <= 0:
            bad.append(r)
        else:
            total += v
    return total, bad


def _uF(f: float) -> str:
    if f >= 1e-6:
        return f"{f * 1e6:.3g} µF"
    if f >= 1e-9:
        return f"{f * 1e9:.3g} nF"
    return f"{f * 1e12:.3g} pF"


def _ohms_str(r: float) -> str:
    if r >= 1e6:
        return f"{r / 1e6:.3g} MΩ"
    if r >= 1e3:
        return f"{r / 1e3:.3g} kΩ"
    return f"{r:.3g} Ω"


def _is_rail(nl: Netlist, net: str, power: set[str]) -> bool:
    return not is_ground(net) and (net in power or looks_like_power(net))


def _parallel_ohms(items: list[tuple[str, float | None, str]]) -> tuple[float | None, list[str]]:
    """(equivalent parallel resistance in ohms, list of unreadable/negative refs).

    Negative or non-finite values are treated as unreadable (never as 0 Ω shorts). Exact 0 Ω returns
    ``(0.0, bad)`` after scanning all items so unreadable siblings are never hidden.
    """
    vals = []
    bad = []
    has_zero = False
    for ref, ohms, _other in items:
        if ohms is None or not math.isfinite(ohms) or ohms < 0:
            bad.append(ref)
        elif ohms == 0:
            has_zero = True
        else:
            vals.append(ohms)
    if has_zero:
        return 0.0, bad
    if bad or not vals:
        return None, bad
    return 1.0 / sum(1.0 / v for v in vals), []


# --------------------------------------------------------------------------------------------------------------
# NL015 / NL016  ESP32 strapping pins, EN RC and supply bulk
# --------------------------------------------------------------------------------------------------------------

ESP32_TEXT = re.compile(r"(?<![A-Z0-9])(?:ESP32|ESP-WROOM-32)(?![0-9])", re.I)
ESP32_S3 = re.compile(r"(?<![A-Z0-9])ESP32[-_ ]?S3(?:$|(?=[-_\s,;/()])|(?=R\d|N\d|FH?\d))", re.I)
ESP32_OTHER = re.compile(r"(?<![A-Z0-9])ESP32[-_ ]?(S2|S\d+|C\d+|H\d+|P\d+)(?![0-9])", re.I)
ESP32_CLASSIC = re.compile(
    r"(?<![A-Z0-9])(?:ESP-WROOM-32|ESP32[-_ ]?(?:WROOM[-_ ]?(?:32|DA)|WROVER|MINI|PICO|SOLO|D0WD|D2WD|U4WDH|S0WD|DEVKIT)"
    r"|ESP32(?=$|[,;/()]|\s+(?:MCU|SOC|MODULE|BOARD|CHIP|CLASSIC)\b))",
    re.I,
)
_ESP32_BRIDGE = re.compile(r"\b(?:CP210\d|CH34\d|FT232|FT2232|BRIDGE|ADAPTER|PROGRAMMER)\b", re.I)
_ESP32_VAL_HEAD = re.compile(r"^\s*(?:ESP32|ESP-WROOM-32)\b", re.I)
GPIO_TOKEN = re.compile(r"(?<![A-Z0-9])(?:GPIO|IO)(\d{1,2})(?!\d)")
_RTC_GPIO = re.compile(r"(?<![A-Z0-9])RTC_GPIO\d+", re.I)
_SUPERVISOR_PIN = re.compile(r"^(RST_?OUT|RESET_?OUT|N?RESET|RST|PG|PGOOD|PWRGD|POK|WDO)$", re.I)
_SUPERVISOR_PASSIVE_PIN = re.compile(r"^(RST_?OUT|RESET_?OUT|PG|PGOOD|PWRGD|POK|WDO)$", re.I)
_SUPERVISOR_TEXT = re.compile(
    r"TPS38|MAX809|MAX810|APX803|ADM809|MCP100|MCP130|LM809|STM809|TLV809|CAT809|TCM809|SUPERVIS|RESET[-_ ]?IC|\bPOR\b",
    re.I,
)
_ESP32_INT_PU_OHMS = 45e3      # Espressif classic/S3 weak internal pull-up (~45 kOhm typical)
_ESP32_INT_PD_OHMS = 45e3      # Espressif classic/S3 weak internal pull-down (~45 kOhm typical)
_EN_R_MIN = 4.7e3              # heuristic EN pull-up range
_EN_R_MAX = 100e3
_EN_C_MIN = 100e-9 - 1e-12     # exact 100 nF heuristic floor (with FP epsilon)
_GPIO0_C_MAX = 1.0e-6 + 1e-12  # exact 1 uF heuristic ceiling (with FP epsilon)
_EN_TSTBL_MIN = 50e-6          # S1 rule 6: tSTBL >= 50 us
_ZERO_OHM_MAX = 1.0            # heuristic <= 1 ohm direct-tie / jumper threshold


def _is_esp32_bridge(c) -> bool:
    if not _ESP32_BRIDGE.search(c.ident()):
        return False
    # Do not suppress an actual ESP32 part whose value itself begins with ESP32 / ESP-WROOM-32
    return not bool(_ESP32_VAL_HEAD.match(c.value or ""))


def esp32_family(nl: Netlist, ref: str) -> str | None:
    """'classic', 's3' or None. Other Espressif chips (S2, C3, C6, H2, P4) and unknown suffixes return None."""
    c = nl.components.get(ref)
    if not c or c.prefix not in IC:
        return None
    t = c.ident()
    if not ESP32_TEXT.search(t) or _is_esp32_bridge(c):
        return None
    if ESP32_S3.search(t):
        return "s3"
    if ESP32_OTHER.search(t):
        return None
    if ESP32_CLASSIC.search(t):
        return "classic"
    return None


def _is_unsupported_esp32(nl: Netlist, ref: str) -> bool:
    c = nl.components.get(ref)
    if not c or c.prefix not in IC:
        return False
    t = c.ident()
    return bool(ESP32_TEXT.search(t) and not _is_esp32_bridge(c) and esp32_family(nl, ref) is None)


def gpio_number(fn: str, family: str | None = None) -> int | None:
    """'IO0', 'GPIO12', 'MTDI/GPIO12', 'RTC_GPIO11/GPIO0' -> GPIO number.

    Ignores ``RTC_GPIO*`` aliases so composite classic pin names extract the digital GPIO number.
    MTDI/MTDO map to 12/15 on classic ESP32 (default) and 41/40 on ESP32-S3.
    """
    s = (fn or "").upper()
    cleaned = _RTC_GPIO.sub("", s)
    m = GPIO_TOKEN.search(cleaned)
    if m:
        return int(m.group(1))
    if re.search(r"(?<![A-Z])MTDI(?![A-Z])", cleaned):
        return 41 if family == "s3" else 12
    if re.search(r"(?<![A-Z])MTDO(?![A-Z])", cleaned):
        return 40 if family == "s3" else 15
    return None


def _pulls_detail(nl: Netlist, net: str, power: set[str]) -> tuple[list[tuple[str, float | None, str]],
                                                                  list[tuple[str, float | None, str]]]:
    """(pull-up [(ref, ohms, rail)], pull-down [(ref, ohms, gnd)]) on ``net``."""
    up, down = [], []
    for ref, val, other in resistors(nl, net):
        if not other:
            continue
        ohms = parse_value(val)
        if is_ground(other):
            down.append((ref, ohms, other))
        elif _is_rail(nl, other, power):
            up.append((ref, ohms, other))
    return up, down


# (family, gpio) -> (level the boot needs, what goes wrong, source)
STRAPS = {
    ("classic", 2): ("low", "download boot needs GPIO2 low (GPIO0=0 and GPIO2=0); a pull-up blocks flashing over UART",
                     "rules 1-2"),
    ("classic", 12): ("low", "MTDI (GPIO12) high at reset selects 1.8 V for VDD_SDIO; a 3.3 V flash then fails to boot",
                      "rule 5"),
    ("s3", 46): ("low", "download boot needs GPIO46 low (GPIO0=0 with GPIO46=0); its default is a pull-down",
                 "rule 1"),
    ("s3", 45): ("low", "GPIO45 selects the VDD_SPI voltage; its default is a pull-down (3.3 V); pulled up it selects "
                 "1.8 V unless an eFuse overrides it, and the flash voltage must match", "rules 1 and 4"),
}


def _check_esp32_rail_voltage(r: Report, rule: str, ref: str, fn: str, net: str,
                              rails_info: list[tuple[str | None, str]], chip_supply_nets: set[str],
                              v_ih: float, sid: str, where: str, check_low: bool = False) -> None:
    """Validate rail voltage on direct ties or pull-ups to ESP32 EN / strap pins (fail closed on >3.6 V)."""
    for rref, rail in rails_info:
        v = rail_voltage(rail)
        via = f"pulled up through {rref} to" if rref else "tied to"
        if v is not None and v > 3.6:
            r.add(rule, "error", f"{ref} {fn} is {via} {rail} ({v:g} V): exceeds the 3.3 V (3.6 V max) "
                  "ESP32 supply domain", ref=ref, net=net,
                  hint="Connect ESP32 pins only to the chip's 3.3 V rail, never to 5 V or higher. "
                       + _cite(sid, where, "source"),
                  data=_src(sid, where, "source"))
        elif check_low and v is not None and v < v_ih:
            r.add(rule, "warning", f"{ref} {fn} is {via} {rail} ({v:g} V): below the ESP32 0.75 * VDD "
                  f"logic-high threshold ({v_ih:.3g} V)", ref=ref, net=net,
                  hint="Pull ESP32 EN/GPIO0 to the chip's 3.3 V supply rail. " + _cite(sid, where, "source"),
                  data=_src(sid, where, "source"))
        elif v is None and rail not in chip_supply_nets:
            r.add(rule, "warning", f"{ref} {fn} is {via} {rail} (voltage not in net name and not the chip's "
                  "supply net): cannot verify 3.3 V ESP32 domain compatibility", ref=ref, net=net,
                  hint="Verify this rail is the ESP32's 3.3 V supply (<= 3.6 V) or pull up to the chip's 3.3 V rail. "
                       + _cite(sid, where, "source"), data=_src(sid, where, "source"))


def _check_esp32_zero_ohm_shorts(r: Report, rule: str, ref: str, fn: str, net: str, direct_rail: bool,
                                 zero_up: list[tuple[str, float, str]], zero_dn: list[tuple[str, float, str]],
                                 sid: str, where: str) -> None:
    """Flag inter-rail shorts and supply-to-ground shorts formed by <= 1 ohm links on EN or strap nets."""
    tied_rails = ({net} if direct_rail else set()) | {rail for _, _, rail in zero_up}
    if len(tied_rails) > 1:
        refs = [x for x, _, _ in zero_up]
        r.add(rule, "error", f"{ref} {fn} shorts multiple supply rails ({', '.join(sorted(tied_rails))}) together "
              f"through <= 1 Ω link(s) ({', '.join(refs)})", ref=ref, net=net,
              hint="Never join two supply rails through 0 Ω links on a control or strapping pin. "
                   + _cite(sid, where, "heuristic"), data=_src(sid, where, "heuristic"))
    if (direct_rail or zero_up) and zero_dn:
        up_desc = ", ".join(x for x, _, _ in zero_up) if zero_up else net
        dn_desc = ", ".join(x for x, _, _ in zero_dn)
        r.add(rule, "error", f"{ref} {fn} forms a direct supply-to-ground short ({up_desc} to {dn_desc} <= 1 Ω)",
              ref=ref, net=net,
              hint="Remove the conflicting 0 Ω link(s) so supply and ground are not shorted together. "
                   + _cite(sid, where, "heuristic"), data=_src(sid, where, "heuristic"))


def _millman_node(up: list[tuple[str, float | None, str]], down: list[tuple[str, float | None, str]],
                  vdd: float, chip_supply_nets: set[str],
                  int_pu: float | None = None, int_pd: float | None = None) -> tuple[float | None, float | None, list[str], bool]:
    """Compute (V_thevenin, R_thevenin, unreadable_refs, has_unknown_rail_v) via Millman's theorem."""
    g_sum = 0.0
    iv_sum = 0.0
    bad: list[str] = []
    unk_v = False
    has_zero_up = False
    has_zero_dn = False
    zero_up_v: float | None = None
    for ref, oh, rail in up:
        if oh is None or not math.isfinite(oh) or oh < 0:
            bad.append(ref)
            continue
        v = rail_voltage(rail)
        if v is None:
            if rail in chip_supply_nets:
                v = vdd
            else:
                unk_v = True
                v = vdd
        if oh == 0:
            has_zero_up = True
            zero_up_v = v
        else:
            g = 1.0 / oh
            g_sum += g
            iv_sum += v * g
    for ref, oh, _gnd in down:
        if oh is None or not math.isfinite(oh) or oh < 0:
            bad.append(ref)
            continue
        if oh == 0:
            has_zero_dn = True
        else:
            g_sum += 1.0 / oh
    if int_pu and int_pu > 0:
        g_sum += 1.0 / int_pu
        iv_sum += vdd / int_pu
    if int_pd and int_pd > 0:
        g_sum += 1.0 / int_pd
    if has_zero_dn and not has_zero_up:
        return 0.0, 0.0, bad, unk_v
    if has_zero_up and not has_zero_dn:
        return zero_up_v, 0.0, bad, unk_v
    if has_zero_up and has_zero_dn:
        return 0.0, 0.0, bad, unk_v
    if bad or g_sum <= 0:
        return None, None, bad, unk_v
    return iv_sum / g_sum, 1.0 / g_sum, [], unk_v


def _can_pull_low(nl: Netlist, net: str, exclude_ref: str) -> bool:
    """True if a button/switch/transistor on ``net`` can pull ``net`` low (has another terminal on GND, or is a transistor)."""
    for n in nl.nets.get(net, []):
        if n.ref == exclude_ref or n.ref not in nl.components:
            continue
        c = nl.components[n.ref]
        if c.prefix in ("SW", "S", "BTN", "B", "K", "KEY", "PB"):
            other_nets = nl.nets_of(n.ref) - {net}
            if any(is_ground(on) for on in other_nets):
                return True
        elif c.prefix == "Q" or (
            c.prefix in ("U", "IC") and re.search(r"UMH3|MMDT|BC847BS|DTA\d|DTC\d|TRANSISTOR|DUAL_NPN", c.ident(), re.I)
        ):
            return True
    return False


def _led_pullup_to_rail(nl: Netlist, net: str, power: set[str]) -> list[tuple[str, str]]:
    """Detect active-low LED+resistor chains from ``net`` to a positive rail (can bias low-required ESP32 straps high)."""
    found: list[tuple[str, str]] = []
    # Pattern 1: net -> R -> mid -> LED -> rail
    for rref, _val, mid in resistors(nl, net):
        if not mid or is_ground(mid) or _is_rail(nl, mid, power):
            continue
        for dref in nl.refs_on(mid, ("D", "LED")):
            c = nl.components.get(dref)
            if not c or (c.prefix == "D" and not LED_TEXT.search(c.ident())):
                continue
            far = nl.other_net(dref, mid)
            if far and _is_rail(nl, far, power):
                found.append((f"{rref}+{dref}", far))
    # Pattern 2: net -> LED -> mid -> R -> rail
    for dref in nl.refs_on(net, ("D", "LED")):
        c = nl.components.get(dref)
        if not c or (c.prefix == "D" and not LED_TEXT.search(c.ident())):
            continue
        mid = nl.other_net(dref, net)
        if not mid or is_ground(mid) or _is_rail(nl, mid, power):
            continue
        for rref, _val, far in resistors(nl, mid):
            if far and _is_rail(nl, far, power):
                found.append((f"{dref}+{rref}", far))
    return found


def _esp32(nl: Netlist, a: Analysis, r: Report, power: set[str]) -> None:
    for ref in sorted(nl.components):
        fam = esp32_family(nl, ref)
        if not fam:
            if _is_unsupported_esp32(nl, ref):
                r.add("NL016", "info", f"{ref} ({nl.components[ref].value}) is an Espressif variant outside the "
                      "classic ESP32 / ESP32-S3 rule set; strapping, EN and bulk checks were not run", ref=ref,
                      hint="Verify strapping pins, EN RC and supply decoupling against this chip's datasheet. "
                           + _cite("S1", "S1/S3 scope", "source"), data=_src("S1", "S1/S3 scope", "source"))
            continue
        sid = "S1" if fam == "classic" else "S3"
        en_where = "rule 6" if sid == "S1" else "rule 2"
        pins = _pins(nl, ref)
        if pins and not any(fn for fn, _, _ in pins):
            r.add("NL016", "warning", f"{ref} has no pin-function names in the netlist; ESP32 EN, strapping and "
                  "bulk checks could not run", ref=ref,
                  hint="Export the schematic netlist with pin functions so ESP32 checks can identify EN and straps. "
                       + _cite(sid, en_where, "source"), data=_src(sid, en_where, "source"))
            continue

        # Identify chip supply nets and nominal VDD (default 3.3 V)
        raw_supply_pins = [(fn, t, net) for fn, t, net in pins
                           if not re.search(r"SDIO|SPI", fn or "", re.I)
                           and (t == "power_in" or re.match(r"^(VDD\w*|VCC\w*|3V3|3\.3V|VDDA\w*)$", _pin_name(fn) or "", re.I))
                           and not re.match(r"^(GND\w*|VSS\w*|EP|PAD|THERMAL)$", _pin_name(fn) or "", re.I)]
        supply_nets = {net for _, _, net in raw_supply_pins
                       if net and not is_ground(net) and not net.lower().startswith("unconnected-")}
        vdd_vals = [v for snet in supply_nets if (v := rail_voltage(snet)) is not None and 2.0 <= v <= 4.0]
        vdd = vdd_vals[0] if vdd_vals else 3.3
        v_ih = 0.75 * vdd
        v_il = 0.25 * vdd

        # ---- NL016 EN (CHIP_PU) first so we know EN's RC time constant when evaluating GPIO0 cap
        en_tau: float | None = None
        en_pins = [(fn, t, net) for fn, t, net in pins if (_pin_name(fn) or "").upper() in ("EN", "CHIP_PU", "CHIP_EN")]
        if not en_pins and len(pins) >= 3:
            r.add("NL016", "warning", f"{ref} has no EN/CHIP_PU pin in the netlist; reset and RC delay could not be "
                  "verified", ref=ref,
                  hint="Check that EN/CHIP_PU is wired (10 kΩ to 3.3 V and 1 µF to GND, or a reset supervisor). "
                       + _cite(sid, en_where, "source"), data=_src(sid, en_where, "source"))
        for fn, _t, net in en_pins:
            if not net or net.lower().startswith("unconnected-"):
                r.add("NL016", "error", f"{ref} {fn} is unconnected: EN/CHIP_PU has no internal pull-up and must never float",
                      ref=ref, net=net,
                      hint="Feed EN through 10 kΩ from the 3.3 V rail with 1 µF to GND (Espressif reference), or from a "
                           "supervisor. " + _cite(sid, en_where, "source"), data=_src(sid, en_where, "source"))
                continue
            if is_ground(net):
                r.add("NL016", "error", f"{ref} {fn} is tied to ground ({net}): the chip is held permanently in reset "
                      "and never boots", ref=ref, net=net,
                      hint="EN/CHIP_PU is active-high and must be pulled up to 3.3 V through an RC delay (10 kΩ / 1 µF) "
                           "or driven by a reset supervisor. " + _cite(sid, en_where, "source"),
                      data=_src(sid, en_where, "source"))
                continue
            up, down = _pulls_detail(nl, net, power)
            direct_rail = _is_rail(nl, net, power)
            zero_up = [(x, oh, rail) for x, oh, rail in up if oh is not None and math.isfinite(oh) and 0 <= oh <= _ZERO_OHM_MAX]
            zero_dn = [(x, oh, gnd) for x, oh, gnd in down if oh is not None and math.isfinite(oh) and 0 <= oh <= _ZERO_OHM_MAX]
            _check_esp32_zero_ohm_shorts(r, "NL016", ref, fn, net, direct_rail, zero_up, zero_dn, sid, en_where)
            if zero_dn and not (direct_rail or zero_up):
                r.add("NL016", "error", f"{ref} {fn} is pulled to ground through <= 1 Ω ({', '.join(x for x, _, _ in zero_dn)}): "
                      "the chip is held permanently in reset and never boots", ref=ref, net=net,
                      hint="Remove the 0 Ω pull-down on EN; pull up through 10 kΩ / 1 µF or a reset supervisor. "
                           + _cite(sid, en_where, "source"), data=_src(sid, en_where, "source"))
                continue
            if direct_rail or zero_up:
                rails_to_check: list[tuple[str | None, str]] = ([(None, net)] if direct_rail else []) + [
                    (x, rail) for x, _, rail in up
                ]
                _check_esp32_rail_voltage(r, "NL016", ref, fn, net, rails_to_check, supply_nets, v_ih, sid, en_where, check_low=True)
                en_tau = 0.0
                if zero_up:
                    via_desc = ", ".join(f"{x} ({_ohms_str(oh)}) to {rail}" for x, oh, rail in zero_up)
                    msg = f"{ref} {fn} is tied straight through {via_desc}: no RC delay, so the chip can start before its supply is stable"
                    prov = "heuristic"
                else:
                    msg = f"{ref} {fn} is tied straight to {net}: no RC delay, so the chip can start before its supply is stable"
                    prov = "source"
                r.add("NL016", "warning", msg, ref=ref, net=net,
                      hint="Feed EN through 10 kΩ from the 3.3 V rail with 1 µF to GND (Espressif reference), or from a "
                           "supervisor. " + ("The <= 1 Ω direct-tie threshold is a heuristic. " if prov == "heuristic" else "")
                           + _cite(sid, en_where, prov), data=_src(sid, en_where, prov))
                continue
            other_ic_nodes = [n for n in nl.nets.get(net, []) if n.ref != ref and n.ref in nl.components
                              and nl.components[n.ref].prefix in IC and n.ref not in a.esd_parts]
            push_pull = [
                n.ref for n in other_ic_nodes
                if n.pintype == "output" and (
                    _SUPERVISOR_TEXT.search(nl.components[n.ref].ident())
                    or _SUPERVISOR_PIN.match(_pin_name(n.pinfunction or "") or "-")
                )
            ]
            open_drain = [
                n.ref for n in other_ic_nodes
                if n.pintype == "open_collector" and (
                    _SUPERVISOR_TEXT.search(nl.components[n.ref].ident())
                    or _SUPERVISOR_PIN.match(_pin_name(n.pinfunction or "") or "-")
                )
            ]
            passive_sup = [
                n.ref for n in other_ic_nodes
                if n.pintype in ("passive", "", "unspecified", "tri_state") and (
                    _SUPERVISOR_TEXT.search(nl.components[n.ref].ident())
                    or _SUPERVISOR_PASSIVE_PIN.match(_pin_name(n.pinfunction or "") or "-")
                )
            ]
            # Check if a push-pull EN driver itself is powered solely from > 3.6 V
            for sref in sorted(set(push_pull)):
                sup_vs = [v for snet in nl.nets_of(sref) if _is_rail(nl, snet, power) and (v := rail_voltage(snet)) is not None]
                if sup_vs and min(sup_vs) > 3.6:
                    r.add("NL016", "error", f"{ref} {fn} is driven by {sref}, whose supply is > 3.6 V "
                          f"({min(sup_vs):g} V): exceeds the 3.3 V ESP32 supply domain", ref=ref, net=net,
                          hint="Power the reset supervisor from the ESP32's 3.3 V rail or use an open-drain supervisor "
                               "pulled up to 3.3 V. " + _cite(sid, en_where, "source"), data=_src(sid, en_where, "source"))
            has_od_or_passive_sup = bool(open_drain or passive_sup)
            has_push_pull_sup = bool(push_pull)
            if passive_sup and not open_drain and not has_push_pull_sup:
                r.add("NL016", "info", f"{ref} {fn} shares net {net} with {', '.join(sorted(set(passive_sup)))} "
                      "(passive/untyped pin): assuming it is a reset supervisor; confirm its timing and pull-up requirement",
                      ref=ref, net=net, hint=_cite(sid, en_where, "source"), data=_src(sid, en_where, "source"))
            caps = caps_to_ground(nl, net)
            cap_total, cap_bad = _farads_partial(nl, caps)
            if not has_push_pull_sup and not has_od_or_passive_sup:
                if not caps:
                    en_tau = 0.0
                    r.add("NL016", "warning", f"{ref} {fn} has no capacitor to ground: no power-on delay", ref=ref, net=net,
                          hint="Add the RC Espressif uses: 10 kΩ to the 3.3 V rail and 1 µF to GND, or drive EN from a "
                               "supervisor. " + _cite(sid, en_where, "source"), data=_src(sid, en_where, "source"))
                else:
                    if cap_bad:
                        r.add("NL016", "warning", f"{ref} {fn} delay capacitor value not readable ({', '.join(cap_bad)}); "
                              "power-on RC delay could not be verified", ref=ref, net=net,
                              hint="Write capacitor values (e.g. 1uF) so the RC delay can be checked. "
                                   + _cite(sid, en_where, "source"), data=_src(sid, en_where, "source"))
                    if not cap_bad and cap_total < _EN_C_MIN:
                        r.add("NL016", "warning", f"{ref} {fn} delay capacitor is only {_uF(cap_total)} ({', '.join(caps)}); "
                              "the Espressif reference is 1 µF", ref=ref, net=net,
                              hint="Use 1 µF with 10 kΩ, or check the power-up timing. The 100 nF floor used here is a "
                                   "heuristic. " + _cite(sid, en_where, "heuristic"), data=_src(sid, en_where, "heuristic"))
            if not up:
                if not has_push_pull_sup:
                    why = ("open-drain supervisor needs an external pull-up" if open_drain
                           else "EN must never float")
                    r.add("NL016", "warning", f"{ref} {fn} has no pull-up resistor to a rail: {why}",
                          ref=ref, net=net,
                          hint="Add 10 kΩ from EN to the 3.3 V rail (with 1 µF to GND). " + _cite(sid, en_where, "source"),
                          data=_src(sid, en_where, "source"))
            else:
                _check_esp32_rail_voltage(r, "NL016", ref, fn, net, [(x, rail) for x, _, rail in up],
                                          supply_nets, v_ih, sid, en_where, check_low=True)
                r_up, bad_up = _parallel_ohms(up)
                if bad_up:
                    r.add("NL016", "warning", f"{ref} {fn} pull-up value not readable ({', '.join(bad_up)}); EN bias "
                          "and RC timing could not be verified", ref=ref, net=net,
                          hint="Write the resistance (e.g. 10k). " + _cite(sid, en_where, "source"),
                          data=_src(sid, en_where, "source"))
                elif r_up is not None and not has_push_pull_sup and not has_od_or_passive_sup:
                    if r_up < _EN_R_MIN or r_up > _EN_R_MAX:
                        r.add("NL016", "warning", f"{ref} {fn} pull-up is {_ohms_str(r_up)}; Espressif reference is "
                              "10 kΩ (4.7–100 kΩ heuristic range)", ref=ref, net=net,
                              hint="Use 10 kΩ with 1 µF to meet tSTBL >= 50 µs and avoid weak-bias noise pickup. "
                                   "The 4.7–100 kΩ band is a heuristic. " + _cite(sid, en_where, "heuristic"),
                              data=_src(sid, en_where, "heuristic"))
                v_en, r_thev, bad_div, _unk = _millman_node(up, down, vdd, supply_nets)
                if down and not has_push_pull_sup:
                    if bad_div or v_en is None:
                        r.add("NL016", "warning", f"{ref} {fn} has a competing pull-down ({', '.join(x for x, _, _ in down)}) "
                              "with unreadable resistor values; EN high voltage could not be verified", ref=ref, net=net,
                              hint="Remove unnecessary pull-downs on EN or verify V_EN > 0.75 * VDD. "
                                   + _cite(sid, en_where, "source"), data=_src(sid, en_where, "source"))
                    elif v_en < v_ih:
                        r.add("NL016", "warning", f"{ref} {fn} pull-up/pull-down divider holds EN at {v_en:.2f} V "
                              f"({v_en / vdd * 100:.0f}% of {vdd:g} V VDD, below V_IH = 0.75 * VDD ({v_ih:.2f} V))",
                              ref=ref, net=net,
                              hint="Remove the pull-down or strengthen the pull-up so EN cleanly exceeds 0.75 * VDD. "
                                   + _cite(sid, en_where, "source"), data=_src(sid, en_where, "source"))
                if r_thev is not None and r_thev > 0 and caps and not cap_bad and not has_push_pull_sup and not has_od_or_passive_sup:
                    en_tau = r_thev * cap_total
                    if v_en is not None and v_en > v_ih:
                        t_cross = -en_tau * math.log(1.0 - v_ih / v_en)
                        if t_cross < _EN_TSTBL_MIN:
                            r.add("NL016", "warning", f"{ref} {fn} step-supply RC rise to 0.75*VDD is {t_cross * 1e6:.1f} µs "
                                  f"(τ = {en_tau * 1e6:.1f} µs), below Espressif's 50 µs minimum tSTBL", ref=ref, net=net,
                                  hint="Use 10 kΩ with 1 µF (τ = 10 ms) per Espressif reference, or a reset supervisor "
                                       "for slow-ramping supplies. " + _cite(sid, en_where, "source"),
                                  data=_src(sid, en_where, "source"))

        # ---- NL015 strapping pins
        for fn, _t, net in pins:
            g = gpio_number(fn, family=fam)
            if g is None or not net or net.lower().startswith("unconnected-"):
                continue
            up, down = _pulls_detail(nl, net, power)
            up_refs = [x for x, _, _ in up]
            dn_refs = [x for x, _, _ in down]
            direct_rail = _is_rail(nl, net, power)
            zero_up = [(x, oh, rail) for x, oh, rail in up if oh is not None and math.isfinite(oh) and 0 <= oh <= _ZERO_OHM_MAX]
            zero_dn = [(x, oh, gnd) for x, oh, gnd in down if oh is not None and math.isfinite(oh) and 0 <= oh <= _ZERO_OHM_MAX]
            tied_high = direct_rail or bool(zero_up)
            if g == 0:
                other_strap = "GPIO2" if fam == "classic" else "GPIO46"
                _check_esp32_zero_ohm_shorts(r, "NL015", ref, fn, net, direct_rail, zero_up, zero_dn, sid, "rules 1-2")
                if is_ground(net):
                    r.add("NL015", "error", f"{ref} GPIO0 ({fn}) is tied to ground: the chip cannot enter normal SPI "
                          f"boot (enters download mode when {other_strap} is low, else stalls)", ref=ref, net=net,
                          hint="Normal boot needs GPIO0 high. Give it its own net with a pull-up and a button to "
                               "GND for flashing. " + _cite(sid, "rules 1-2", "source"),
                          data=_src(sid, "rules 1-2", "source"))
                    continue
                if tied_high:
                    rails_to_check = ([(None, net)] if direct_rail else []) + [(x, rail) for x, _, rail in up]
                    _check_esp32_rail_voltage(r, "NL015", ref, fn, net, rails_to_check, supply_nets, v_ih,
                                              sid, "rules 1-2", check_low=True)
                    # Tying GPIO0 directly or via <= 1 ohm to a supply blocks UART download boot,
                    # and shorts the rail if a button/transistor on this net can pull it low.
                    has_short_risk = _can_pull_low(nl, net, ref)
                    via = (f" through {', '.join(f'{x} ({_ohms_str(oh)}) to {rail}' for x, oh, rail in zero_up)}"
                           if zero_up else f" to rail {net}")
                    prov = "heuristic" if zero_up else "source"
                    r.add("NL015", "error" if has_short_risk else "warning",
                          f"{ref} GPIO0 ({fn}) is tied straight{via}: blocks UART download mode and any "
                          "boot switch or auto-reset transistor will short the supply rail to ground", ref=ref, net=net,
                          hint="Pull GPIO0 up through a resistor (e.g. 10 kΩ) rather than wiring it directly to the "
                               "supply rail. " + ("The <= 1 Ω direct-tie threshold is a heuristic. " if zero_up else "")
                               + _cite(sid, "rules 1-2", prov),
                          data=_src(sid, "rules 1-2", prov))
                    continue
                if up:
                    _check_esp32_rail_voltage(r, "NL015", ref, fn, net, [(x, rail) for x, _, rail in up],
                                              supply_nets, v_ih, sid, "rules 1-2", check_low=True)
                v_g0, r_thev_g0, bad_g0, _unk = _millman_node(up, down, vdd, supply_nets, int_pu=_ESP32_INT_PU_OHMS)
                if bad_g0:
                    r.add("NL015", "warning", f"{ref} GPIO0 ({fn}) has unreadable bias resistor value(s) "
                          f"({', '.join(bad_g0)}); boot level and RC timing cannot be verified", ref=ref, net=net,
                          hint="Write explicit resistor values (e.g. 10k) so V_GPIO0 > 0.75 * VDD can be checked. "
                               + _cite(sid, "rules 1-2", "source"), data=_src(sid, "rules 1-2", "source"))
                elif down and v_g0 is not None and v_g0 < v_ih:
                    if not up:
                        r.add("NL015", "warning", f"{ref} GPIO0 ({fn}) pull-down ({', '.join(dn_refs)}) with no "
                              f"external pull-up pulls GPIO0 to ~{v_g0:.2f} V (vs ~45 kΩ internal pull-up, below "
                              f"{v_ih:.2f} V V_IH): holds GPIO0 low at reset and prevents normal boot (enters download "
                              f"mode if {other_strap} is also low)", ref=ref, net=net,
                              hint="Normal boot needs GPIO0 high at reset. Pull it up (10 kΩ is common) and pull it low "
                                   "only to flash. " + _cite(sid, "rules 1-2", "source"),
                              data=_src(sid, "rules 1-2", "source"))
                    else:
                        r.add("NL015", "warning", f"{ref} GPIO0 ({fn}) divider ({', '.join(up_refs)} up, "
                              f"{', '.join(dn_refs)} down) holds GPIO0 at {v_g0:.2f} V ({v_g0 / vdd * 100:.0f}% of "
                              f"{vdd:g} V VDD, below V_IH = 0.75 * VDD ({v_ih:.2f} V)): may hold GPIO0 low at reset and prevent "
                              "normal boot", ref=ref, net=net,
                              hint="Remove the pull-down or raise it so GPIO0 reads high at reset. "
                                   + _cite(sid, "rules 1-2", "source"), data=_src(sid, "rules 1-2", "source"))
                caps = caps_to_ground(nl, net)
                if caps:
                    c_total, c_bad = _farads_partial(nl, caps)
                    cap_where = "rule 3" if sid == "S1" else "rule 1 (and S1 rule 3)"
                    if c_bad:
                        r.add("NL015", "warning", f"{ref} GPIO0 capacitor value not readable ({', '.join(c_bad)}); "
                              "boot-time capacitance could not be verified", ref=ref, net=net,
                              hint="Write the capacitor value so GPIO0 rise time can be checked. "
                                   + _cite(sid, cap_where, "heuristic"), data=_src(sid, cap_where, "heuristic"))
                    if c_total > _GPIO0_C_MAX:
                        r.add("NL015", "warning", f"{ref} GPIO0 has {_uF(c_total)} to ground ({', '.join(caps)}): a large "
                              f"capacitor can hold it low at reset and force download mode (when {other_strap} is low)",
                              ref=ref, net=net,
                              hint="Keep GPIO0 capacitance small. Espressif gives no number; the 1 µF limit used here is "
                                   "a heuristic. " + _cite(sid, cap_where, "heuristic"),
                              data=_src(sid, cap_where, "heuristic"))
                    elif en_tau is not None and not bad_g0 and r_thev_g0 is not None and r_thev_g0 > 0 and c_total > 0:
                        g0_tau = r_thev_g0 * c_total
                        rc_race = (en_tau > 0 and g0_tau >= 0.5 * en_tau) or (en_tau == 0.0 and g0_tau >= _EN_TSTBL_MIN)
                        if rc_race:
                            en_desc = "0 ms (no EN RC delay)" if en_tau == 0.0 else f"τ ≈ {en_tau * 1e3:.2g} ms"
                            r.add("NL015", "warning", f"{ref} GPIO0 RC ({_uF(c_total)} with R_thev ≈ {_ohms_str(r_thev_g0)}, "
                                  f"τ ≈ {g0_tau * 1e3:.2g} ms) rises too slowly compared to EN ({en_desc}) and can "
                                  f"latch download mode (when {other_strap} is low)", ref=ref, net=net,
                                  hint="Keep GPIO0 RC well below EN RC (reduce GPIO0 capacitance or add a stronger pull-up). "
                                       "The 0.5x EN time-constant ratio is a heuristic. "
                                       + _cite(sid, cap_where, "heuristic"),
                                  data=_src(sid, cap_where, "heuristic"))
                continue
            rule = STRAPS.get((fam, g))
            if not rule:
                continue
            _need, why, where = rule
            _check_esp32_zero_ohm_shorts(r, "NL015", ref, fn, net, direct_rail, zero_up, zero_dn, sid, where)
            if tied_high:
                rails_to_check = ([(None, net)] if direct_rail else []) + [(x, rail) for x, _, rail in up]
                _check_esp32_rail_voltage(r, "NL015", ref, fn, net, rails_to_check, supply_nets, v_ih, sid, where, check_low=False)
                r.add("NL015", "warning", f"{ref} strapping pin GPIO{g} ({fn}) is tied to {net}: {why}", ref=ref, net=net,
                      hint="Remove the tie to the rail or make sure the pin reads low at reset, unless you mean that mode. "
                           + _cite(sid, where, "source"), data=_src(sid, where, "source"))
            elif up:
                _check_esp32_rail_voltage(r, "NL015", ref, fn, net, [(x, rail) for x, _, rail in up],
                                          supply_nets, v_ih, sid, where, check_low=False)
                v_st, _r_st, bad_st, _unk = _millman_node(up, down, vdd, supply_nets, int_pd=_ESP32_INT_PD_OHMS)
                strap_high = True if (bad_st or v_st is None) else (v_st > v_il)
                if strap_high:
                    r.add("NL015", "warning", f"{ref} strapping pin GPIO{g} ({fn}) is pulled up by {', '.join(up_refs)}: "
                          f"{why}", ref=ref, net=net,
                          hint="Remove the pull-up or make sure the pin reads low at reset, unless you mean that mode. "
                               + _cite(sid, where, "source"), data=_src(sid, where, "source"))
            else:
                led_ups = _led_pullup_to_rail(nl, net, power)
                if led_ups:
                    desc = ", ".join(f"{p} to {rn}" for p, rn in led_ups)
                    r.add("NL015", "warning", f"{ref} strapping pin GPIO{g} ({fn}) has an active-low LED pull-up path "
                          f"({desc}): forward drop may bias GPIO{g} above V_IL ({v_il:.2f} V) at reset ({why})",
                          ref=ref, net=net,
                          hint="Avoid active-low LEDs tied to supply on low-required strapping pins, or buffer the LED. "
                               + _cite(sid, where, "source"), data=_src(sid, where, "source"))

        # ---- NL016 supply pins and bulk (classic ESP32 per S1 rule 7; ESP32-S3 VDD_SPI per S3 rule 4)
        for sfn, _st, snet in raw_supply_pins:
            if is_ground(snet):
                r.add("NL016", "error", f"{ref} supply pin {sfn} is tied to ground ({snet})", ref=ref, net=snet,
                      hint="Wire the ESP32 supply pin to the 3.3 V supply rail, never to ground. "
                           + _cite(sid, "rule 7" if sid == "S1" else "rule 4", "source"),
                      data=_src(sid, "rule 7" if sid == "S1" else "rule 4", "source"))
            elif not snet or snet.lower().startswith("unconnected-"):
                r.add("NL016", "warning", f"{ref} supply pin {sfn} is unconnected; power wiring is incomplete",
                      ref=ref, net=snet,
                      hint="Connect every ESP32 supply pin to its rail with local decoupling. "
                           + _cite(sid, "rule 7" if sid == "S1" else "rule 4", "source"),
                      data=_src(sid, "rule 7" if sid == "S1" else "rule 4", "source"))
        if fam == "s3":
            vdd_spi_nets = sorted({net for fn, _t, net in pins if re.search(r"VDD_?SPI", fn or "", re.I)
                                   and net and not is_ground(net) and not net.lower().startswith("unconnected-")})
            for snet in vdd_spi_nets:
                caps = caps_to_ground(nl, snet)
                total, bad_caps = _farads_partial(nl, caps)
                if bad_caps:
                    r.add("NL016", "warning", f"{ref} VDD_SPI net {snet} has unreadable capacitor value(s) "
                          f"({', '.join(bad_caps)})", ref=ref, net=snet,
                          hint="Espressif asks for 0.1 µF and 1 µF on VDD_SPI. " + _cite("S3", "rule 4", "source"),
                          data=_src("S3", "rule 4", "source"))
                if total < 1.0e-6 - 1e-12 and not bad_caps:
                    r.add("NL016", "warning", f"{ref} VDD_SPI net {snet} has {_uF(total) if total else 'no'} "
                          "capacitance to ground; Espressif asks for 0.1 µF and 1 µF on VDD_SPI", ref=ref, net=snet,
                          hint="Add 0.1 µF and 1 µF decoupling on VDD_SPI. " + _cite("S3", "rule 4", "source"),
                          data=_src("S3", "rule 4", "source"))
            continue
        supply = sorted(supply_nets)
        for snet in supply:
            caps = caps_to_ground(nl, snet)
            total, bad_caps = _farads_partial(nl, caps)
            if bad_caps:
                r.add("NL016", "warning", f"{ref} supply {snet} has unreadable capacitor value(s) "
                      f"({', '.join(bad_caps)})"
                      + (f" and only {_uF(total) if total else 'no'} parsed capacitance" if total < 10e-6 - 1e-12 else ""),
                      ref=ref, net=snet,
                      hint="Write capacitor values (e.g. 10uF) so bulk capacitance can be verified. "
                           + _cite("S1", "rule 7", "source"), data=_src("S1", "rule 7", "source"))
            if total < 10e-6 - 1e-12 and not bad_caps:
                # Recognize Espressif CLC pi-filter (local >= 0.1 uF behind L/FB from an upstream rail with >= 10 uF)
                upstream_bulk = False
                if total >= 100e-9 - 1e-12:
                    for lref in nl.refs_on(snet, ("L", "FB")):
                        far = nl.other_net(lref, snet)
                        if far and not is_ground(far) and far != snet:
                            ftot, fbad = _farads_partial(nl, caps_to_ground(nl, far))
                            if not fbad and ftot >= 10e-6 - 1e-12:
                                upstream_bulk = True
                                break
                if not upstream_bulk:
                    r.add("NL016", "warning", f"{ref} supply {snet} has {_uF(total) if total else 'no'} "
                          "capacitance to ground; Espressif asks for at least 10 µF at the power entrance", ref=ref,
                          net=snet,
                          hint="Add a 10 µF bulk capacitor where the 3.3 V supply enters the chip, plus 0.1 µF per VDD3P3 "
                               "pin. " + _cite("S1", "rule 7", "source"), data=_src("S1", "rule 7", "source"))


# --------------------------------------------------------------------------------------------------------------
# NL017  crystal load capacitors
# --------------------------------------------------------------------------------------------------------------

CRYSTAL_TEXT = re.compile(r"CRYSTAL|XTAL|QUARTZ|\d\s*[kM]Hz", re.I)
CRYSTAL_EXPLICIT = re.compile(r"CRYSTAL|XTAL|QUARTZ", re.I)
ACTIVE_OSC_TEXT = re.compile(r"TCXO|VCXO|OCXO|SIT\d|DSC\d|RESONATOR|CSTCE|CSTNE|CERALOCK|SAW|FILTER|CONN|HEADER", re.I)
AMBIG_OSC_TEXT = re.compile(r"OSCILLATOR|\bOSC\b|\bXO\b", re.I)
_OSC_SUPPLY_OR_CTRL = re.compile(r"^(VDD\w*|VCC\w*|V\+|CLK\w*|OE|EN|ST|E/D|TRI\w*|VC|VCON\w*)$", re.I)
_OSC_OUT_PIN = re.compile(r"^OUT\w*$", re.I)
_XTAL_IN_PIN = re.compile(r"^(X?IN|XI|XTAL\w*)$", re.I)
CASE_PIN = re.compile(r"^(GND\w*|VSS\w*|CASE|SHIELD|SH|LID|NC|N\.C\.?)$", re.I)
CL_FIELD = re.compile(r"^(CL|C_?L|C_?LOAD|LOAD[ _]?CAP\w*|LOAD[ _]?CAPACITANCE)$", re.I)
CS_FIELD = re.compile(r"^(C_?STRAY|CS)$", re.I)
PF = re.compile(r"(?<![A-Za-z0-9.])(-?(?:\d+(?:\.\d+)?|\.\d+))\s*pF\b", re.I)
DEFAULT_CSTRAY = 3e-12          # RP2040 guide p11 assumes 3 pF; ST AN2867 p13 uses 5 pF in its example
CL_TOLERANCE = 2e-12            # heuristic upper cap; tightened to 20% of CL for low-CL crystals


def _is_passive_crystal(nl: Netlist, ref: str) -> bool:
    c = nl.components.get(ref)
    if not c or c.prefix not in ("Y", "X", "XTAL", "XT"):
        return False
    t = c.text()
    if not CRYSTAL_TEXT.search(t) or ACTIVE_OSC_TEXT.search(t):
        return False
    if AMBIG_OSC_TEXT.search(t) and not CRYSTAL_EXPLICIT.search(t):
        return False
    pins = _pins(nl, ref, fallback_num=False)
    pnames = [_pin_name(fn) or "" for fn, _, _ in pins]
    if any(pt in ("power_in", "power_out", "output") or _OSC_SUPPLY_OR_CTRL.match(pn)
           for (_, pt, _), pn in zip(pins, pnames)):
        return False
    # Reject active oscillator OUT pin unless paired with a passive IN/XIN pin on the same crystal
    if any(_OSC_OUT_PIN.match(pn) for pn in pnames) and not any(_XTAL_IN_PIN.match(pn) for pn in pnames):
        return False
    return True


def _crystal_pin_analysis(nl: Netlist, ref: str) -> tuple[tuple[str, str] | None, str | None]:
    """Return ((net1, net2), anomaly_kind).

    anomaly_kind is 'shorted', 'one_pin', 'all_grounded', 'all_unconnected', 'extra_nets', 'case_non_gnd', or None.
    """
    if not _is_passive_crystal(nl, ref):
        return None, None
    all_nodes = [(n.pin, n.pinfunction or "", n.pintype, net) for net, nodes in nl.nets.items()
                 for n in nodes if n.ref == ref]
    if not all_nodes:
        return None, None
    case_non_gnd = any(
        CASE_PIN.match(_pin_name(fn) or "")
        and net and not is_ground(net) and not net.lower().startswith("unconnected-")
        for _pin, fn, _pt, net in all_nodes
    )
    non_case = [(pin, fn, net) for pin, fn, _pt, net in all_nodes if not CASE_PIN.match(_pin_name(fn) or "")]
    # Standard 4-pin SMD crystal: pins 1 & 3 shorted together even when a case pin sits on another non-ground net
    if len(all_nodes) == 4:
        p13_nets = [net for pin, _fn, _pt, net in all_nodes
                    if pin in ("1", "3") and net and not is_ground(net) and not net.lower().startswith("unconnected-")]
        if len(p13_nets) == 2 and p13_nets[0] == p13_nets[1]:
            return (p13_nets[0], p13_nets[0]), "shorted"
    sig_nodes = [(pin, fn, net) for pin, fn, net in non_case if not is_ground(net)]
    connected = [(pin, fn, net) for pin, fn, net in sig_nodes if net and not net.lower().startswith("unconnected-")]
    nets = sorted({net for _, _, net in connected})
    if len(nets) == 0:
        if len(all_nodes) >= 2:
            if any(is_ground(net) for _, _, net in non_case):
                return None, "all_grounded"
            return None, "all_unconnected"
        return None, None
    if len(nets) == 2:
        return (nets[0], nets[1]), ("case_non_gnd" if case_non_gnd else None)
    if len(nets) == 1:
        if len(connected) >= 2:
            return (nets[0], nets[0]), "shorted"
        return (nets[0], ""), "one_pin"
    if len(nets) > 2:
        # 4-pin SMD crystal with non-ground case/shield pin(s): try identifying pins 1 & 3 (or XI/XO named pins)
        named = sorted({net for pin, fn, net in connected
                        if re.match(r"^(X?IN|X?OUT|XI|XO|XTAL\w*)$", _pin_name(fn) or "", re.I)})
        if len(named) == 2:
            return (named[0], named[1]), "extra_nets"
        p13 = sorted({net for pin, _fn, net in connected if pin in ("1", "3")})
        if len(all_nodes) == 4 and len(p13) == 2:
            return (p13[0], p13[1]), "extra_nets"
        return None, "extra_nets"
    return None, None


def crystal_nets(nl: Netlist, ref: str) -> tuple[str, str] | None:
    """The two signal nets of a passive crystal, or None for anything else (an oscillator has a supply pin)."""
    nets, anomaly = _crystal_pin_analysis(nl, ref)
    if anomaly in ("shorted", "one_pin", "all_grounded", "all_unconnected"):
        return None
    return nets


def _parse_pf_text(raw: str, allow_zero: bool = False) -> tuple[float | None, str]:
    """Parse a capacitance field string (e.g. '10', '10p', '10pF', '0.01nF').

    Returns (farads_or_None, err_kind) where err_kind is '' (ok), 'empty', 'nonpositive', 'negative',
    'out_of_range' (>= 1 nF), or 'unparseable'. Bare numbers without SI prefix are interpreted as pF.
    """
    s = (raw or "").strip()
    if not s:
        return None, "empty"
    if s.startswith("-"):
        return None, "negative"
    if re.search(r"[pnuUµμ]|F\b", s, re.I):
        v = parse_value(s)
    else:
        v = parse_value(s + "pF")
    if v is None or not math.isfinite(v):
        return None, "unparseable"
    if v < 0:
        return None, "negative"
    if v == 0:
        return (0.0, "") if allow_zero else (None, "nonpositive")
    if v >= 1e-9:
        return None, "out_of_range"
    return v, ""


def _crystal_cl_detail(c) -> tuple[float | None, float, bool, str, str]:
    """(cl_farads, cstray_farads, cstray_supplied, cl_err, cs_err)."""
    cl: float | None = None
    cl_err = ""
    cl_field_seen = False
    for k, v in c.fields.items():
        if CL_FIELD.match(k.strip()) and (v or "").strip():
            cl_field_seen = True
            parsed, err = _parse_pf_text(v, allow_zero=False)
            if err:
                cl_err = f"field {k}={v!r} ({err})"
            else:
                cl = parsed
            break
    if not cl_field_seen:
        m = PF.search(c.value or "")
        if m:
            raw_num = m.group(1)
            val = float(raw_num) * 1e-12
            if not math.isfinite(val) or val <= 0:
                cl_err = f"value {m.group(0)!r} ({'negative' if val < 0 else 'nonpositive'})"
            elif val >= 1e-9:
                cl_err = f"value {m.group(0)!r} (out_of_range)"
            else:
                cl = val
    cs = DEFAULT_CSTRAY
    cs_supplied = False
    cs_err = ""
    for k, v in c.fields.items():
        if CS_FIELD.match(k.strip()) and (v or "").strip():
            parsed, err = _parse_pf_text(v, allow_zero=True)
            if err:
                cs_err = f"field {k}={v!r} ({err})"
            else:
                assert parsed is not None
                cs = parsed
                cs_supplied = True
            break
    return cl, cs, cs_supplied, cl_err, cs_err


def crystal_cl(c) -> tuple[float | None, float]:
    """(load capacitance from a CL field or a 'pF' in the value, stray capacitance) in farads."""
    cl, cs, _supplied, _cl_err, _cs_err = _crystal_cl_detail(c)
    return cl, cs


def _net_reaches_ic(nl: Netlist, net: str, exclude_ref: str) -> bool:
    """True when ``net`` connects to a non-ESD IC pin directly or through a 2-pin series damping resistor."""
    def _has_ic(target: str) -> bool:
        return any(
            n.ref != exclude_ref and n.ref in nl.components and nl.components[n.ref].prefix in IC
            for n in nl.nets.get(target, [])
        )
    if _has_ic(net):
        return True
    for _rref, _val, other in resistors(nl, net):
        if other and not is_ground(other) and not other.lower().startswith("unconnected-") and _has_ic(other):
            return True
    return False


def _crystals(nl: Netlist, r: Report) -> None:
    for ref in sorted(nl.components):
        nets, anomaly = _crystal_pin_analysis(nl, ref)
        if anomaly == "shorted" and nets:
            r.add("NL017", "error", f"crystal {ref} signal pins are shorted together on net {nets[0]}", ref=ref,
                  net=nets[0],
                  hint="Wire the two crystal pins to separate XIN and XOUT nets with load capacitors to GND. "
                       + _cite("S5", "AN2867 p12-13", "source"), data=_src("S5", "AN2867 p12-13", "source"))
            continue
        if anomaly == "all_grounded":
            r.add("NL017", "error", f"crystal {ref} signal pins are all tied to ground (or unconnected): crystal cannot oscillate",
                  ref=ref,
                  hint="Connect the two crystal signal pins to separate XIN and XOUT nets with load capacitors to GND. "
                       + _cite("S5", "AN2867 p12-13", "source"), data=_src("S5", "AN2867 p12-13", "source"))
            continue
        if anomaly == "all_unconnected":
            r.add("NL017", "warning", f"crystal {ref} signal pins are unconnected", ref=ref,
                  hint="Connect both crystal signal pins to the oscillator XIN/XOUT pins with load capacitors to GND. "
                       + _cite("S5", "AN2867 p12-13", "source"), data=_src("S5", "AN2867 p12-13", "source"))
            continue
        if anomaly == "one_pin" and nets:
            r.add("NL017", "warning", f"crystal {ref} has only one connected signal net ({nets[0]}); the other "
                  "signal pin is unconnected or grounded", ref=ref, net=nets[0],
                  hint="Connect both crystal pins to the oscillator XIN/XOUT pins with matching load capacitors to GND. "
                       + _cite("S5", "AN2867 p12-13", "source"), data=_src("S5", "AN2867 p12-13", "source"))
            continue
        if anomaly in ("extra_nets", "case_non_gnd"):
            msg = (f"crystal {ref} has a named case/shield/NC pin connected to a non-ground net"
                   if anomaly == "case_non_gnd"
                   else f"crystal {ref} has more than two non-ground nets (a case/shield pin may not be on ground)")
            r.add("NL017", "warning", msg, ref=ref,
                  hint="Tie crystal case/shield pins to the appropriate ground per the MCU oscillator guide. "
                       + _cite("S5", "AN2867 p45", "source"), data=_src("S5", "AN2867 p45", "source"))
        if not nets:
            continue
        # Validate explicit CL and Cstray fields regardless of whether load capacitors pass
        cl, cs, cs_supplied, cl_err, cs_err = _crystal_cl_detail(nl.components[ref])
        if cl_err:
            r.add("NL017", "warning", f"crystal {ref} has an invalid CL specification: {cl_err}", ref=ref,
                  hint="Set CL to the positive load capacitance (< 1 nF) from the crystal datasheet (e.g. CL=10pF). "
                       + _cite("S5", "AN2867 p12-13", "source"), data=_src("S5", "AN2867 p12-13", "source"))
        if cs_err:
            r.add("NL017", "warning", f"crystal {ref} has an invalid Cstray specification: {cs_err}; using 3 pF default",
                  ref=ref,
                  hint="Set Cstray to a non-negative capacitance (< 1 nF), e.g. Cstray=3pF or 5pF. "
                       + _cite("S5", "AN2867 p12-13", "source"), data=_src("S5", "AN2867 p12-13", "source"))
        n1, n2 = nets
        if not _net_reaches_ic(nl, n1, ref) or not _net_reaches_ic(nl, n2, ref):
            r.add("NL017", "warning", f"crystal {ref} signal net(s) ({n1}, {n2}) do not connect to an oscillator IC pin",
                  ref=ref,
                  hint="Wire both crystal pins to the MCU/oscillator XIN and XOUT pins (series damping resistor allowed). "
                       + _cite("S5", "AN2867 p12-13", "source"), data=_src("S5", "AN2867 p12-13", "source"))
        c1, c2 = caps_to_ground(nl, n1), caps_to_ground(nl, n2)
        if not c1 and not c2:
            r.add("NL017", "warning", f"crystal {ref} has no load capacitor on either pin ({n1}, {n2})", ref=ref,
                  hint="A Pierce oscillator needs a capacitor from each crystal pin to GND: C = 2 x (CL - Cstray). "
                       "Skip this only if the IC has built-in load capacitance (some radio SoCs do). "
                       + _cite("S5", "AN2867 p12-13", "source"), data=_src("S5", "AN2867 p12-13", "source"))
            continue
        if not c1 or not c2:
            have, miss = (n1, n2) if c1 else (n2, n1)
            r.add("NL017", "warning", f"crystal {ref} has a load capacitor on {have} but none on {miss}", ref=ref, net=miss,
                  hint="Fit a matching capacitor from each crystal pin to GND (unless the IC datasheet specifies "
                       "asymmetric or built-in load capacitance). " + _cite("S5", "AN2867 p12-13", "source"),
                  data=_src("S5", "AN2867 p12-13", "source"))
            continue
        f1, b1 = _farads_partial(nl, c1)
        f2, b2 = _farads_partial(nl, c2)
        if b1 or b2:
            bad_all = b1 + b2
            r.add("NL017", "warning", f"crystal {ref} load capacitor value not readable ({', '.join(bad_all)}); "
                  "load capacitance could not be verified", ref=ref,
                  hint="Write load capacitor values (e.g. 15pF) so CL can be checked. "
                       + _cite("S5", "AN2867 p12-13", "source"), data=_src("S5", "AN2867 p12-13", "source"))
        if max(f1, f2) > 100e-12:
            r.add("NL017", "warning", f"crystal {ref} has {_uF(max(f1, f2))} on a crystal pin: far above any load "
                  "capacitor; most crystals will not start", ref=ref,
                  hint="Check that this is not a decoupling capacitor on the wrong net. The 100 pF bound is a "
                       "heuristic. " + _cite("S5", "AN2867 p12-13", "heuristic"),
                  data=_src("S5", "AN2867 p12-13", "heuristic"))
            continue
        if b1 or b2:
            continue
        if abs(f1 - f2) / max(f1, f2) > 0.1:
            r.add("NL017", "warning", f"crystal {ref} load capacitors differ: {_uF(f1)} on {n1} ({', '.join(c1)}) and "
                  f"{_uF(f2)} on {n2} ({', '.join(c2)})", ref=ref,
                  hint="Use the same value on both pins unless the crystal datasheet says otherwise. The 10% "
                       "asymmetry threshold is a heuristic. " + _cite("S5", "AN2867 p12-13", "heuristic"),
                  data=_src("S5", "AN2867 p12-13", "heuristic"))
        if cl_err:
            continue
        eff = f1 * f2 / (f1 + f2) + cs
        cs_note = f"Cstray={cs * 1e12:.3g} pF from part field" if cs_supplied else f"an assumed {cs * 1e12:.0f} pF stray"
        if cl is None:
            cite_where = "AN2867 p12-13" if cs_supplied else "AN2867 p12-13; stray 3 pF from S4 p11"
            r.add("NL017", "info", f"crystal {ref}: {_uF(f1)} and {_uF(f2)} give CL = {eff * 1e12:.1f} pF with "
                  f"{cs_note}; the crystal's CL is not in its value or a CL field", ref=ref,
                  hint="Add a CL field (for example CL=10pF) so the check can compare. CL = C1*C2/(C1+C2) + Cstray. "
                       + _cite("S5", cite_where, "source"), data=_src("S5", cite_where, "source"))
        elif cl <= cs:
            r.add("NL017", "warning", f"crystal {ref} CL ({cl * 1e12:.3g} pF) is not above stray capacitance "
                  f"({cs * 1e12:.3g} pF): no external load capacitors can achieve this CL", ref=ref,
                  hint="Check the crystal CL and Cstray fields: C = 2 x (CL - Cstray) requires CL > Cstray. "
                       + _cite("S5", "AN2867 p12-13", "source"), data=_src("S5", "AN2867 p12-13", "source"))
        else:
            tol = min(CL_TOLERANCE, 0.20 * cl)
            if abs(eff - cl) > tol:
                want = 2 * (cl - cs)
                cite_where = "AN2867 p12-13" if cs_supplied else "AN2867 p12-13; S4 p11"
                r.add("NL017", "warning", f"crystal {ref} wants CL {cl * 1e12:.3g} pF but {_uF(f1)} and {_uF(f2)} give "
                      f"{eff * 1e12:.1f} pF (with {cs_note})", ref=ref,
                      hint=f"Use about {want * 1e12:.0f} pF on each pin (C = 2 x (CL - Cstray)), or set a "
                           "Cstray field if your layout differs. The 3 pF stray default comes from the RP2040 guide; ST "
                           f"uses 5 pF in its example. The ±{tol * 1e12:.2g} pF tolerance is a heuristic. "
                           + _cite("S5", cite_where, "heuristic"),
                      data=_src("S5", cite_where, "heuristic"))


# --------------------------------------------------------------------------------------------------------------
# NL018  regulator input and output capacitors
# --------------------------------------------------------------------------------------------------------------

LDO_1117_FAMILY = re.compile(r"\b(?:AMS|LM|LD|AZ)1117\b", re.I)
BQ2407X_FAMILY = re.compile(r"\bBQ2407[23459]\b", re.I)
LDO_FAMILY = re.compile(
    r"AMS1117|LM1117|LD1117|AZ1117|AP21\d\d|AP7\d{3}|MCP17\d\d|MIC5\d{3}|TLV7\d{2}|TPS7\w+|XC6\d{3}|"
    r"RT9\d{3}|LP59\d\d|LP29\d\d|NCP1\d\d|HT7\d{3}|ME6\d{3}|LDL\d+|SPX\d{4}|ADP1\d\d|LM317|LM337|"
    r"(?<![A-Z0-9])(?:LM|L|MC|UA|KA)?7[89][LM]?(?:05|06|08|09|10|12|15|18|24)(?![0-9])",
    re.I,
)
REG_TEXT = re.compile(r"\bLDO\b|REGULAT|BUCK|BOOST|DC[- ]?DC|POWER[- ]?CONVERTER|STEP[- ]?(?:UP|DOWN)|"
                      r"SWITCHING[- ]?REG|CHARG|\bPMIC\b", re.I)
SW_NAME = re.compile(r"^(SW|LX|SWN|PHASE)\d*$", re.I)
SW_REG_EXTRA = re.compile(r"^(PH|L)\d*$", re.I)
FB_NAME = re.compile(r"^(V?FB\d?|ADJ|VADJ|VSENSE|VOS)$", re.I)
MIN_REG_CAP_F = 100e-9 - 1e-12        # exact 0.1 uF heuristic floor for generic regulator inputs/outputs
MIN_LDO_OUT_CAP_F = 1.0e-6 - 1e-12    # 1 uF heuristic output floor for listed LDOs
MIN_1117_OUT_CAP_F = 10.0e-6 - 1e-12  # 10 uF typical output floor for 1117-family LDOs (plus ESR window)
MIN_BQ2407X_OUT_F = 4.7e-6 - 1e-12    # S30 p8: 4.7-47 uF on BQ2407x OUT/BAT


def _nl002_covers(nl: Netlist, a: Analysis, net: str) -> bool:
    """NL002 already reports a net with no capacitor when an IC power_in pin sits on it."""
    return a.has_pintypes and any(n.pintype == "power_in" and n.ref in nl.components
                                  and nl.components[n.ref].prefix in ("U", "IC", "X", "Y", "OSC")
                                  for n in nl.nets.get(net, []))


def _check_reg_cap(nl: Netlist, r: Report, ref: str, net: str, desc: str, sid: str, where: str,
                   hint_missing: str, skip_missing: bool = False,
                   min_f: float = MIN_REG_CAP_F, min_label: str = "0.1 µF",
                   floor_prov: str = "heuristic") -> None:
    caps = caps_to_ground(nl, net)
    if not caps:
        if not skip_missing:
            r.add("NL018", "warning", f"{desc} has no capacitor to ground", ref=ref, net=net,
                  hint=f"{hint_missing} " + _cite(sid, where, "source"), data=_src(sid, where, "source"))
        return
    total, bad = _farads_partial(nl, caps)
    if bad:
        r.add("NL018", "warning", f"{desc} has unreadable capacitor value(s) ({', '.join(bad)}); minimum capacitance "
              "could not be verified", ref=ref, net=net,
              hint=f"Write capacitor values (e.g. 10uF). {hint_missing} " + _cite(sid, where, "source"),
              data=_src(sid, where, "source"))
    if total < min_f and not bad:
        r.add("NL018", "warning", f"{desc} has only {_uF(total)} to ground ({', '.join(caps)}), below the {min_label} "
              f"{'datasheet' if floor_prov == 'source' else 'heuristic'} floor for this regulator", ref=ref, net=net,
              hint=f"{hint_missing} "
                   + ("" if floor_prov == "source" else f"The {min_label} floor is a heuristic; check the datasheet minimum. ")
                   + _cite(sid, where, floor_prov), data=_src(sid, where, floor_prov))


def _rectifier_far_net(nl: Netlist, dref: str, sw_net: str, expect_mode: str) -> tuple[str | None, str]:
    """For a 2-pin rectifier diode on ``sw_net``, return ``(far_net, status)``.

    ``expect_mode``: 'boost' (cathode on far), 'inverting' (cathode on sw_net), or 'either'.
    ``status`` is 'ok', 'unknown_polarity', 'reversed', or 'skip'.
    """
    comp = nl.components.get(dref)
    if not comp or LED_TEXT.search(comp.ident()) or BIDIR_DIODE.search(comp.ident()):
        return None, "skip"
    far = nl.other_net(dref, sw_net)
    if not far or is_ground(far):
        return None, "skip"
    cathode, known = cathode_evidence(nl, dref)
    if not known:
        return far, "unknown_polarity"
    if expect_mode == "boost":
        return (far, "ok") if cathode == far else (far, "reversed")
    if expect_mode == "inverting":
        return (far, "ok") if cathode == sw_net else (far, "reversed")
    return (far, "ok") if cathode in (far, sw_net) else (None, "skip")


def _regulators(nl: Netlist, a: Analysis, r: Report) -> None:
    tree = power_tree(nl)
    sw_nets = set(nl.switch_nets())
    for ref, part in sorted(tree.parts.items()):
        comp = nl.components.get(ref)
        if not comp or comp.prefix not in ("U", "IC", "PS", "VR"):
            continue
        pins = _pins(nl, ref, fallback_num=False)
        names = {(_pin_name(fn) or "").upper() for fn, _, _ in pins if fn}
        ident = comp.ident()
        is_1117 = bool(LDO_1117_FAMILY.search(ident))
        is_bq2407x = bool(BQ2407X_FAMILY.search(ident))
        is_ldo = bool(LDO_FAMILY.search(ident))
        is_reg_text = bool(REG_TEXT.search(ident) or is_ldo)
        if not (is_reg_text or any(FB_NAME.match(n) for n in names) or any(SW_NAME.match(n) for n in names)):
            continue
        part_in = part.supply | part.inputs
        part_sw = {net for net, onames in part.out_pins.items()
                   if net in sw_nets or any(SW_NAME.match(x) for x in onames)
                   or (is_reg_text and any(SW_REG_EXTRA.match(x) for x in onames))}
        all_sw = sw_nets | part_sw
        has_direct_dc_out = any(
            not is_ground(n) and n not in part_sw and not all(BOOTSTRAP_PIN.match(x) for x in onames)
            for n, onames in part.out_pins.items()
        )
        checked_outs: set[str] = set()

        for net, onames in sorted(part.out_pins.items()):
            if is_ground(net) or all(BOOTSTRAP_PIN.match(x) for x in onames):
                continue
            if net in part_sw:
                # Switching node: follow buck inductor, boost/inverting rectifier diode, or SEPIC coupling cap + diode
                has_gnd_inductor = False
                has_in_inductor = False
                has_sw_bridge = False
                found_path = False
                for lref in nl.refs_on(net, ("L",)):
                    rail = nl.other_net(lref, net)
                    if not rail:
                        continue
                    if is_ground(rail):
                        has_gnd_inductor = True
                        continue
                    if rail in part_in:
                        has_in_inductor = True
                        continue
                    if rail in all_sw:
                        has_sw_bridge = True
                        continue          # 4-switch buck-boost SW1-L-SW2: never ask for a cap on the second switch node
                    # Switching charger current-sense shunt (SW -> L -> MID -> R_SNS <= 1 ohm -> VBAT):
                    # step across R_SNS when MID has no cap and R_SNS feeds a downstream rail
                    target_rail = rail
                    via_desc = lref
                    if not caps_to_ground(nl, rail):
                        for sref, sval, sfar in resistors(nl, rail):
                            sv = parse_value(sval)
                            if sv is not None and math.isfinite(sv) and 0 < sv <= 1.0 and sfar \
                                    and not is_ground(sfar) and sfar not in part_in and sfar not in all_sw \
                                    and (looks_like_power(sfar) or caps_to_ground(nl, sfar)):
                                target_rail = sfar
                                via_desc = f"{lref} and sense resistor {sref}"
                                break
                    found_path = True
                    if target_rail in checked_outs:
                        continue
                    checked_outs.add(target_rail)
                    _check_reg_cap(nl, r, ref, target_rail,
                                   f"{ref} switch node {net} feeds {target_rail} through {via_desc} and {target_rail}",
                                   "S6", "AN-1149 p2",
                                   "Add the output capacitor the datasheet asks for, next to the inductor and the IC ground.")
                # Asynchronous boost (SW -> D -> +VOUT) or inverting buck-boost (SW -> L -> GND, SW -> D -> -VOUT)
                expect_mode = "inverting" if (has_gnd_inductor and not has_in_inductor) else (
                    "boost" if has_in_inductor else "either"
                )
                for dref in nl.refs_on(net, ("D",)):
                    rail, status = _rectifier_far_net(nl, dref, net, expect_mode=expect_mode)
                    if status == "skip" or not rail or rail in part_in or rail in all_sw:
                        continue
                    found_path = True
                    if status == "reversed":
                        r.add("NL018", "warning", f"{ref} switch node {net} rectifier diode {dref} to {rail} appears "
                              f"reversed for a {expect_mode} stage", ref=dref, net=net,
                              hint="Verify diode cathode/anode polarity against the converter topology (boost: cathode "
                                   "to +VOUT; inverting: cathode to SW). " + _cite("S6", "AN-1149 p2", "source"),
                              data=_src("S6", "AN-1149 p2", "source"))
                        continue
                    if status == "unknown_polarity":
                        r.add("NL018", "warning", f"{ref} switch node {net} diode {dref} to {rail} has unidentifiable "
                              "pin polarity; rectifier orientation could not be verified", ref=dref, net=net,
                              hint="Use explicit A/K pin names on rectifier diodes so orientation can be verified. "
                                   + _cite("S6", "AN-1149 p2", "source"), data=_src("S6", "AN-1149 p2", "source"))
                    if rail in checked_outs:
                        continue
                    checked_outs.add(rail)
                    _check_reg_cap(nl, r, ref, rail, f"{ref} switch node {net} feeds {rail} through rectifier {dref} "
                                   f"and {rail}", "S6", "AN-1149 p2",
                                   "Add the output capacitor the datasheet asks for after the rectifier diode, next to "
                                   "the diode and IC ground.")
                # SEPIC: SW -> C_couple -> MID -> D -> VOUT (when input inductor sits on SW)
                if has_in_inductor:
                    for cref in nl.refs_on(net, ("C", "CP")):
                        mid = nl.other_net(cref, net)
                        if not mid or is_ground(mid) or mid in part_in or mid in all_sw:
                            continue
                        for dref in nl.refs_on(mid, ("D",)):
                            rail, status = _rectifier_far_net(nl, dref, mid, expect_mode="boost")
                            if status == "skip" or not rail or rail in part_in or rail in all_sw:
                                continue
                            found_path = True
                            if status == "reversed":
                                r.add("NL018", "warning", f"{ref} SEPIC rectifier diode {dref} to {rail} appears reversed",
                                      ref=dref, net=mid,
                                      hint="Check SEPIC rectifier cathode orientation toward VOUT. "
                                           + _cite("S6", "AN-1149 p2", "source"), data=_src("S6", "AN-1149 p2", "source"))
                                continue
                            if status == "unknown_polarity":
                                r.add("NL018", "warning", f"{ref} SEPIC diode {dref} to {rail} has unidentifiable pin "
                                      "polarity; rectifier orientation could not be verified", ref=dref, net=mid,
                                      hint="Use explicit A/K pin names on rectifier diodes. "
                                           + _cite("S6", "AN-1149 p2", "source"), data=_src("S6", "AN-1149 p2", "source"))
                            if rail in checked_outs:
                                continue
                            checked_outs.add(rail)
                            _check_reg_cap(nl, r, ref, rail, f"{ref} switch node {net} feeds {rail} through {cref} and "
                                           f"{dref} and {rail}", "S6", "AN-1149 p2",
                                           "Add the output capacitor the datasheet asks for after the SEPIC rectifier diode.")
                if not found_path and not has_sw_bridge and not has_direct_dc_out:
                    r.add("NL018", "warning", f"{ref} switch node {net} has no recognized output inductor or rectifier "
                          "path; output capacitance could not be verified", ref=ref, net=net,
                          hint="Verify the switching power stage (inductor/rectifier) and output capacitor against the "
                               "datasheet. " + _cite("S6", "AN-1149 p2", "source"), data=_src("S6", "AN-1149 p2", "source"))
                continue
            if net in checked_outs:
                continue
            checked_outs.add(net)
            if is_1117:
                _check_reg_cap(nl, r, ref, net, f"regulator {ref} output {net} ({'/'.join(sorted(onames))})",
                               "S29", "SLVA115A p2-3",
                               "1117-family LDOs typically require >= 10 µF output capacitance within their datasheet ESR "
                               "window (100 nF ceramics can oscillate).",
                               min_f=MIN_1117_OUT_CAP_F, min_label="10 µF", floor_prov="heuristic")
            elif is_bq2407x:
                _check_reg_cap(nl, r, ref, net, f"regulator {ref} output {net} ({'/'.join(sorted(onames))})",
                               "S30", "SLUS810N p8",
                               "BQ2407x datasheet specifies 4.7–47 µF ceramic bypass on OUT and BAT.",
                               min_f=MIN_BQ2407X_OUT_F, min_label="4.7 µF", floor_prov="source")
            elif is_ldo:
                _check_reg_cap(nl, r, ref, net, f"regulator {ref} output {net} ({'/'.join(sorted(onames))})",
                               "S29", "SLVA115A p3",
                               "Fit at least the minimum output capacitance in the datasheet, close to the pin; many LDOs "
                               "oscillate or become unstable with only 100 nF.",
                               min_f=MIN_LDO_OUT_CAP_F, min_label="1 µF", floor_prov="heuristic")
            else:
                _check_reg_cap(nl, r, ref, net, f"regulator {ref} output {net} ({'/'.join(sorted(onames))})",
                               "S29", "SLVA115A p3",
                               "Fit at least the minimum output capacitance in the datasheet, close to the pin; many LDOs "
                               "and chargers oscillate or become unstable without it.")

        for net in sorted(part_in):
            if is_ground(net):
                continue
            _check_reg_cap(nl, r, ref, net, f"regulator {ref} input {net}",
                           "S7", "AN-1229 p2",
                           "Put a ceramic input capacitor next to the input pin and the IC ground (the datasheet gives "
                           "the value).",
                           skip_missing=_nl002_covers(nl, a, net))


# --------------------------------------------------------------------------------------------------------------
# NL019  USB series resistors (RP2040, ESP32-S3)
# --------------------------------------------------------------------------------------------------------------

_RP2040_USB_PIN = re.compile(r"^USB_?(?:D[PMN]|D[+-]|D_[PN])$", re.I)
_S3_USB_PIN = re.compile(r"USB_?(?:D[PMN]|D[+-]|D_[PN])", re.I)
_USB_PART_TEXT = re.compile(
    r"USB|HUB|MUX|SWITCH|TUSB|FSUSB|USBLC|CH34|CP210|FT23|FE1\.1|SL2\.1|GL85\d|USB25\d|LAN95\d", re.I
)
_USB_CONN_PIN = re.compile(r"^(?:(?:USB|UP|DN)_?)?(?:D[PMN]|D[+-]|DATA[+-]|D_[PN])\d*$", re.I)


def _usb_polarity(name: str) -> str | None:
    """Return '+' for D+/DP/DATA+, '-' for D-/DM/DN/DATA-, or None."""
    s = (name or "").strip().upper()
    if re.search(r"(?:^|[_/])(?:USB_?)?(?:DP|D\+|D_P|DATA\+)\d*$", s):
        return "+"
    if re.search(r"(?:^|[_/])(?:USB_?)?(?:DM|DN|D-|D_N|DATA-)\d*$", s):
        return "-"
    return None


def _choke_partner_nets(nl: Netlist, ref: str, cur: str) -> list[str]:
    """Return electrically coupled partner net(s) across a 2-pin or 4-pin choke/filter without crossing windings."""
    pins = nl.pins_of(ref)
    if len(pins) <= 2:
        other = nl.other_net(ref, cur)
        return [other] if other else []
    # 4-pin common-mode choke: identify the same winding (never jump D+ to D-!)
    node_info = [(n.pin, (n.pinfunction or "").strip(), net) for net, nodes in nl.nets.items()
                 for n in nodes if n.ref == ref]
    cur_pins = [(pin, fn) for pin, fn, net in node_info if net == cur]
    if not cur_pins:
        return []
    cur_pol = _usb_polarity(cur)
    partners: list[str] = []
    # 1) Pin-function winding match (e.g. IN1/OUT1 or D+_IN/D+_OUT)
    for cpin, cfn in cur_pins:
        m_ch = re.search(r"(\d+)$", cfn)
        cfn_pol = _usb_polarity(cfn)
        for pin, fn, net in node_info:
            if net == cur or pin == cpin:
                continue
            if cfn_pol and _usb_polarity(fn) == cfn_pol:
                partners.append(net)
            elif m_ch and re.search(r"(\d+)$", fn) and re.search(r"(\d+)$", fn).group(1) == m_ch.group(1):
                partners.append(net)
    if partners:
        return list(dict.fromkeys(partners))
    # 2) Net-name polarity match (never cross + to -)
    if cur_pol:
        same_pol = [net for _pin, _fn, net in node_info if net != cur and _usb_polarity(net) == cur_pol]
        if same_pol:
            return list(dict.fromkeys(same_pol))
    # 3) Standard 4-pin KiCad coupled-inductor numbering (1<->2, 3<->4)
    pair_map = {"1": "2", "2": "1", "3": "4", "4": "3"}
    for cpin, _cfn in cur_pins:
        want_pin = pair_map.get(cpin)
        if want_pin:
            for pin, _fn, net in node_info:
                if pin == want_pin and net != cur:
                    if not (cur_pol and _usb_polarity(net) and _usb_polarity(net) != cur_pol):
                        partners.append(net)
    return list(dict.fromkeys(partners))


def _trace_usb_no_resistor(nl: Netlist, start_net: str, chip_ref: str,
                           power: set[str]) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Trace from ``start_net`` through passive chokes/filters (L, FB, FL) without crossing resistors or windings.

    Returns ``(reached_connectors, reached_usb_ics)`` where each item is ``(ref, net_where_reached)``.
    """
    seen = {start_net}
    queue = [start_net]
    conns: list[tuple[str, str]] = []
    usb_ics: list[tuple[str, str]] = []
    seen_conns: set[str] = set()
    seen_ics: set[str] = set()
    while queue:
        cur = queue.pop(0)
        for cref in _conns_on(nl, cur):
            if cref != chip_ref and cref not in seen_conns:
                seen_conns.add(cref)
                conns.append((cref, cur))
        for n in nl.nets.get(cur, []):
            if n.ref == chip_ref or n.ref not in nl.components:
                continue
            c = nl.components[n.ref]
            if c.prefix in IC and n.ref not in seen_ics:
                if _USB_PART_TEXT.search(c.ident()) or _USB_CONN_PIN.match(_pin_name(n.pinfunction or "") or ""):
                    seen_ics.add(n.ref)
                    usb_ics.append((n.ref, cur))
            # Step through 2-pin/4-pin chokes or ferrites (L, FB, FL) along the same winding only
            if c.prefix in ("L", "FB", "FL"):
                for nxt in _choke_partner_nets(nl, n.ref, cur):
                    if nxt not in seen and not is_ground(nxt) and not _is_rail(nl, nxt, power) \
                            and not nxt.lower().startswith("unconnected-"):
                        seen.add(nxt)
                        queue.append(nxt)
    return conns, usb_ics


def _looks_like_usb_conn(nl: Netlist, conn_hits: list[tuple[str, str]]) -> bool:
    for cref, cnet in conn_hits:
        c = nl.components.get(cref)
        if c and _USB_PART_TEXT.search(c.ident()):
            return True
        if any(n.ref == cref and _USB_CONN_PIN.match((n.pinfunction or "").strip()) for n in nl.nets.get(cnet, [])):
            return True
    return False


def _endpoint_polarities(nl: Netlist, conn_hits: list[tuple[str, str]], ic_hits: list[tuple[str, str]]) -> set[str]:
    pols: set[str] = set()
    for cref, cnet in conn_hits + ic_hits:
        for n in nl.nets.get(cnet, []):
            if n.ref == cref and n.pinfunction:
                pol = _usb_polarity(n.pinfunction)
                if pol:
                    pols.add(pol)
    return pols


def _usb_series(nl: Netlist, a: Analysis, power: set[str], r: Report) -> None:
    usb_nets = set(a.usb_nets)
    for ref in sorted(nl.components):
        comp = nl.components[ref]
        if comp.prefix not in IC:
            continue
        t = comp.ident()
        if re.search(r"(?<![A-Z0-9])RP2040(?![0-9])", t, re.I):
            chip, want, sev, sid, where = "RP2040", "27 Ω", "warning", "S4", "p12"
            is_usb_pin = lambda fn: bool(_RP2040_USB_PIN.match(_pin_name(fn) or ""))
        elif esp32_family(nl, ref) == "s3":
            chip, want, sev, sid, where = "ESP32-S3", "22 or 33 Ω (confirm vs 0 Ω for your module revision)", "info", "S3", "rule 3"
            is_usb_pin = lambda fn: gpio_number(fn, family="s3") in (19, 20) or bool(_S3_USB_PIN.search(fn or ""))
        else:
            continue
        far_nets_by_pol: dict[str, set[str]] = {"+": set(), "-": set()}
        for fn, _t, net in _pins(nl, ref, fallback_num=False):
            if not fn or not is_usb_pin(fn) or not net or net.lower().startswith("unconnected-"):
                continue
            pin_pol = _usb_polarity(_pin_name(fn) or "") or (
                "-" if (chip == "ESP32-S3" and gpio_number(fn, family="s3") == 19) else (
                    "+" if (chip == "ESP32-S3" and gpio_number(fn, family="s3") == 20) else None
                )
            )
            series_rs = [(rref, val, other) for rref, val, other in resistors(nl, net)
                         if not other or (not is_ground(other) and not _is_rail(nl, other, power))]
            conn_hits, ic_hits = _trace_usb_no_resistor(nl, net, ref, power)
            if chip == "ESP32-S3":
                # Confirm USB usage from external evidence (net name, connector/IC reached directly or across
                # series resistors and chokes) — never solely from the chip's muxed IO19/USB_D- pin label.
                far_usb = False
                for _, _, other in series_rs:
                    if not other:
                        continue
                    f_conns, f_ics = _trace_usb_no_resistor(nl, other, ref, power)
                    if other in usb_nets or _looks_like_usb_conn(nl, f_conns) or bool(f_ics):
                        far_usb = True
                        break
                confirmed_usb = (net in usb_nets or _looks_like_usb_conn(nl, conn_hits) or bool(ic_hits) or far_usb)
                if not confirmed_usb:
                    continue
            targets = [c for c, _ in conn_hits] or [u for u, _ in ic_hits]
            if targets:
                # A resistor-free path already reaches a USB connector or transceiver (even if a branch resistor exists)
                r.add("NL019", sev, f"{chip} {ref} {fn} reaches {', '.join(targets)} with no series resistor",
                      ref=ref, net=net,
                      hint=f"Put {want} in series on each USB data line, close to the chip. "
                           + _cite(sid, where, "source"), data=_src(sid, where, "source"))
                continue
            # Group series resistors by far net so parallel resistors are evaluated by equivalent resistance
            by_far: dict[str, list[tuple[str, str]]] = {}
            for rref, val, other in series_rs:
                if not other or other.lower().startswith("unconnected-") or not _real_partners(nl, other, rref):
                    r.add("NL019", "warning", f"{chip} {ref} {fn} series resistor {rref} leads to an unconnected net "
                          f"({other or '?'})", ref=rref, net=net,
                          hint="Wire the far side of the USB series resistor to the connector or USB transceiver. "
                               + _cite(sid, where, "source"), data=_src(sid, where, "source"))
                    continue
                by_far.setdefault(other, []).append((rref, val))
            for other, items in sorted(by_far.items()):
                f_conns, f_ics = _trace_usb_no_resistor(nl, other, ref, power)
                reaches_usb = bool(f_conns or f_ics or other in usb_nets)
                if chip == "ESP32-S3" and not reaches_usb:
                    continue
                if pin_pol and reaches_usb:
                    far_nets_by_pol[pin_pol].add(other)
                if chip == "RP2040" and not reaches_usb:
                    r.add("NL019", "warning", f"{chip} {ref} {fn} series resistor(s) "
                          f"{', '.join(x for x, _ in items)} lead to {other}, which does not reach a USB connector "
                          "or USB transceiver", ref=items[0][0], net=net,
                          hint="Verify the far side of the USB series resistor routes to the USB connector or hub/PHY. "
                               + _cite(sid, where, "source"), data=_src(sid, where, "source"))
                if pin_pol and (f_conns or f_ics):
                    ep_pols = _endpoint_polarities(nl, f_conns, f_ics)
                    opp = "-" if pin_pol == "+" else "+"
                    if opp in ep_pols and pin_pol not in ep_pols:
                        r.add("NL019", "warning", f"{chip} {ref} {fn} (D{pin_pol}) connects through "
                              f"{', '.join(x for x, _ in items)} to a D{opp} USB endpoint on {other}: possible D+/D- swap",
                              ref=items[0][0], net=other,
                              hint="Check USB D+ and D- polarity between the MCU and the USB connector/transceiver. "
                                   + _cite(sid, where, "source"), data=_src(sid, where, "source"))
                parsed_items: list[tuple[str, float | None, str]] = [(x, parse_value(v), other) for x, v in items]
                r_eq, bad_rs = _parallel_ohms(parsed_items)
                if bad_rs or r_eq is None:
                    bad_desc = ", ".join(f"{x} ({v!r})" for x, v in items if x in bad_rs) or items[0][0]
                    r.add("NL019", "warning", f"{chip} {ref} {fn} series resistor {bad_desc} value cannot be read",
                          ref=items[0][0], net=net,
                          hint=f"Write the resistance clearly (e.g. {'27' if chip == 'RP2040' else '22'}). "
                               + _cite(sid, where, "source"), data=_src(sid, where, "source"))
                    continue
                names = ", ".join(f"{x} ({v})" for x, v in items)
                val_desc = f"{_ohms_str(r_eq)} effective ({names})" if len(items) > 1 else items[0][1]
                if chip == "RP2040":
                    if r_eq <= 1.0:
                        r.add("NL019", "warning", f"{chip} {ref} {fn} series resistor {items[0][0]} is {val_desc} "
                              "(0 Ω jumper); RP2040 requires 27 Ω series termination", ref=items[0][0], net=net,
                              hint="27 Ω matches the RP2040 driver to a 90 Ω differential pair. "
                                   + _cite(sid, where, "source"), data=_src(sid, where, "source"))
                    elif r_eq > 100.0:
                        r.add("NL019", "warning", f"{chip} {ref} {fn} series resistor {items[0][0]} is {val_desc}: "
                              "far above RP2040's 27 Ω USB termination (breaks Full-Speed signalling)",
                              ref=items[0][0], net=net,
                              hint="Use 27 Ω series termination on RP2040 USB lines (the >100 Ω ceiling is a heuristic). "
                                   + _cite(sid, where, "heuristic"), data=_src(sid, where, "heuristic"))
                    elif abs(r_eq - 27.0) / 27.0 > 0.1:
                        r.add("NL019", "info", f"{chip} {ref} {fn} series resistor {items[0][0]} is {val_desc}; the "
                              "RP2040 guide uses 27 Ω (±10% tolerance is a heuristic)", ref=items[0][0], net=net,
                              hint="27 Ω matches the RP2040 driver to a 90 Ω differential pair. The ±10% tolerance is "
                                   "a heuristic. " + _cite(sid, where, "heuristic"), data=_src(sid, where, "heuristic"))
                else:
                    if r_eq > 100.0:
                        r.add("NL019", "warning", f"{chip} {ref} {fn} series resistor {items[0][0]} is {val_desc}: "
                              "far above normal USB series termination (0–33 Ω)", ref=items[0][0], net=net,
                              hint="High series resistance breaks USB Full-Speed signalling. Use 22–33 Ω (or 0 Ω per your "
                                   "S3 revision). " + _cite(sid, where, "heuristic"), data=_src(sid, where, "heuristic"))
                    elif r_eq > 36.3:
                        r.add("NL019", "info", f"{chip} {ref} {fn} series resistor {items[0][0]} is {val_desc}; "
                              "ESP32-S3 uses 22–33 Ω (or 0 Ω per revision)", ref=items[0][0], net=net,
                              hint="Confirm USB series termination against the ESP32-S3 hardware design guidelines. "
                                   + _cite(sid, where, "heuristic"), data=_src(sid, where, "heuristic"))
        shared_dp_dm = sorted(far_nets_by_pol["+"] & far_nets_by_pol["-"])
        for snet in shared_dp_dm:
            r.add("NL019", "error", f"{chip} {ref} USB D+ and D- series resistors both terminate on the same net "
                  f"({snet}): differential pair is shorted together", ref=ref, net=snet,
                  hint="Route USB D+ and D- through separate series resistors to distinct D+ and D- connector nets. "
                       + _cite(sid, where, "source"), data=_src(sid, where, "source"))


# --------------------------------------------------------------------------------------------------------------
# NL005 extension: source-side Rp values, Rd and Rp on one pin
# --------------------------------------------------------------------------------------------------------------

# (nominal ohms, USB Type-C tolerance, advertised current label)
RP_5V = ((56e3, 0.20, "default USB"), (22e3, 0.05, "1.5 A"), (10e3, 0.05, "3 A"))
RP_3V3 = ((36e3, 0.20, "default USB"), (12e3, 0.05, "1.5 A"), (4.7e3, 0.05, "3 A"))
_CC_CTRL_TOK = re.compile(r"^(?:(?:USB|UCPD\d*|PD|TYPEC)_?)?CC_?[12]$|^CC(?:_?IN|_?OUT|_?DET)$", re.I)


def _is_cc_controller_pin(fn: str) -> bool:
    for tok in re.split(r"[/,\s]+", (fn or "").strip()):
        if tok and _CC_CTRL_TOK.match(tok):
            return True
    return False


def _has_cc_controller(nl: Netlist, a: Analysis, net: str, conns: list[str]) -> bool:
    for n in nl.nets.get(net, []):
        if n.ref in nl.components and n.ref not in conns and nl.components[n.ref].prefix in ("U", "IC") \
                and n.ref not in a.esd_parts and _is_cc_controller_pin(n.pinfunction or ""):
            return True
    return False


def _cc_jumped_cluster(nl: Netlist, start_net: str, power: set[str]) -> list[str]:
    """BFS over <= 1 ohm series jumpers on CC (non-ground, non-rail) to collect the full electrically joined CC cluster."""
    seen = [start_net]
    seen_set = {start_net}
    queue = [start_net]
    while queue:
        cur = queue.pop(0)
        for _x, v, o in resistors(nl, cur):
            if not o or o in seen_set or is_ground(o) or _is_rail(nl, o, power) or o.lower().startswith("unconnected-"):
                continue
            pv = parse_value(v)
            if pv is not None and math.isfinite(pv) and 0 <= pv <= _ZERO_OHM_MAX:
                seen_set.add(o)
                seen.append(o)
                queue.append(o)
    return seen


def _cc_rp(nl: Netlist, a: Analysis, power: set[str], r: Report) -> None:
    conn_ads: dict[str, list[tuple[str, str]]] = {}  # connector_ref -> [(cc_net, advertised_current_label)]
    for net in a.cc_nets:
        conns = _conns_on(nl, net)
        if not conns:
            continue
        cluster = _cc_jumped_cluster(nl, net, power)
        # Safety check 1: direct copper short of CC (or jumped CC net) to a supply rail
        if any(_is_rail(nl, cnet, power) for cnet in cluster):
            already = any(f.rule == "NL005" and f.severity == "error" and f.net == net
                          and "shorted directly to supply" in f.message for f in r.findings)
            if not already:
                r.add("NL005", "error", f"CC net {net} is shorted directly to a supply rail", ref=conns[0], net=net,
                      hint="Never tie a USB-C CC pin directly to a supply rail; use a standard Rp pull-up or 5.1 kΩ Rd. "
                           + _cite("S11", "rule 2", "snippet"), data=_src("S11", "rule 2", "snippet"))
            continue
        has_ctrl = any(_has_cc_controller(nl, a, cnet, conns) for cnet in cluster)
        pulls: list[str] = []
        rps: list[tuple[str, str, str]] = []
        seen_rp_refs: set[str] = set()
        seen_pull_refs: set[str] = set()
        for cnet in cluster:
            for x, v, o in resistors(nl, cnet):
                if not o:
                    continue
                if is_ground(o) and not is_chassis(o):
                    if x not in seen_pull_refs:
                        seen_pull_refs.add(x)
                        pulls.append(x)
                elif _is_rail(nl, o, power):
                    if x not in seen_rp_refs:
                        seen_rp_refs.add(x)
                        rps.append((x, v, o))
        mixed_rd_rp = bool(pulls and rps)
        if mixed_rd_rp and not has_ctrl:
            r.add("NL005", "warning", f"CC pin has both a pull-down ({', '.join(pulls)}) and a pull-up "
                  f"({', '.join(x for x, _, _ in rps)}) and no controller", net=net, ref=rps[0][0],
                  hint="A sink has only Rd (5.1 kΩ to GND); a source has only Rp. Both on one pin make a divider "
                       "that neither side reads correctly; a dual-role port needs a controller (derived from S11). "
                       + _cite("S11", "rules 1-2", "snippet"),
                  data=_src("S11", "rules 1-2", "snippet"))
        if not rps:
            continue
        # Group pull-ups by rail so parallel Rp resistors are evaluated by equivalent resistance.
        # Safety errors (<= 10 ohm short to rail, out-of-range rail voltage > 5.5 V or < 3.135 V) ALWAYS run,
        # even when a CC controller or mixed Rd/Rp is present!
        by_rail: dict[str, list[tuple[str, str, float]]] = {}
        for x, v, other in rps:
            ohms = parse_value(v)
            if ohms is None or not math.isfinite(ohms) or ohms < 0:
                if not has_ctrl:
                    r.add("NL005", "warning", f"CC pull-up {x} ({v!r}) to {other}: resistance value cannot be read",
                          ref=x, net=net,
                          hint="Write a standard Rp value (56k/22k/10k to 5 V, or 36k/12k/4.7k to 3.3 V). "
                               + _cite("S11", "rule 2", "snippet"), data=_src("S11", "rule 2", "snippet"))
                continue
            if ohms <= 10.0:
                r.add("NL005", "error", f"CC pin is shorted to supply rail {other} through {x} ({v}): puts full rail "
                      "voltage on CC and can damage peer devices", ref=x, net=net,
                      hint="Never strap CC directly or through 0 Ω to a supply rail; use a standard Rp (56k/22k/10k to "
                           "5 V or 36k/12k/4.7k to 3.3 V). " + _cite("S11", "rule 2", "snippet"),
                      data=_src("S11", "rule 2", "snippet"))
                continue
            by_rail.setdefault(other, []).append((x, v, ohms))
        if len(by_rail) > 1 and not has_ctrl:
            r.add("NL005", "warning", f"CC pin has pull-up resistors to multiple rails ({', '.join(sorted(by_rail))})",
                  ref=rps[0][0], net=net,
                  hint="Terminate a USB-C source CC pin to a single 5 V or 3.3 V rail with one standard Rp value. "
                       + _cite("S11", "rule 2", "snippet"), data=_src("S11", "rule 2", "snippet"))
        matched_ad: str | None = None
        for other, items in sorted(by_rail.items()):
            r_eq = 1.0 / sum(1.0 / oh for _, _, oh in items if oh)
            names = ", ".join(f"{x} ({v})" for x, v, _ in items)
            if r_eq <= 10.0:
                r.add("NL005", "error", f"CC pin is effectively shorted to supply rail {other} through parallel "
                      f"resistors {names} ({_ohms_str(r_eq)} effective): puts full rail voltage on CC and can damage "
                      "peer devices", ref=items[0][0], net=net,
                      hint="Use a single standard Rp (56k/22k/10k to 5 V or 36k/12k/4.7k to 3.3 V). "
                           + _cite("S11", "rule 2", "snippet"), data=_src("S11", "rule 2", "snippet"))
                continue
            volts = rail_voltage(other)
            if volts is not None:
                if 4.75 <= volts <= 5.5:
                    table, label = RP_5V, f"{volts:g} V"
                elif 3.135 <= volts <= 3.465:
                    table, label = RP_3V3, f"{volts:g} V"
                else:
                    r.add("NL005", "error", f"CC pull-up {names} pulls CC to {other} ({volts:g} V): outside the "
                          "permitted 5 V (4.75–5.5 V) and 3.3 V ±5% (3.135–3.465 V) Rp supply ranges",
                          ref=items[0][0], net=net,
                          hint="Pulling CC to >5.5 V can destroy 6 V-rated peer CC pins, and outside 3.3 V ±5% can "
                               "mis-advertise current (e.g. 12 kΩ on 3.6 V exceeds vRd-3.0). "
                               "Use 56k/22k/10k to 5 V or 36k/12k/4.7k to 3.3 V ±5%. "
                               + _cite("S11", "rule 2", "snippet"),
                          data=_src("S11", "rule 2", "snippet"))
                    continue
            else:
                if not has_ctrl:
                    r.add("NL005", "warning", f"CC pull-up {names} pulls CC to {other} whose voltage is unknown: "
                          "cannot verify Rp safety (<= 5.5 V) or current-advertisement table (5 V vs 3.3 V)",
                          ref=items[0][0], net=net,
                          hint="Name the pull-up rail with its voltage (e.g. +5V or +3V3) and match Rp to that rail. "
                               + _cite("S11", "rule 2", "snippet"), data=_src("S11", "rule 2", "snippet"))
                continue
            if has_ctrl or mixed_rd_rp:
                continue
            match = next((ad for nom, tol, ad in table if abs(r_eq - nom) / nom <= tol), None)
            if match is None:
                val_desc = f"{r_eq / 1e3:.3g} kΩ effective ({names})" if len(items) > 1 else f"{names}"
                r.add("NL005", "warning", f"CC pull-up {val_desc} to {other} ({label}): not a standard Rp value",
                      ref=items[0][0], net=net,
                      hint="A source advertises current with Rp: to 5 V use 56k ±20% (default USB), 22k ±5% (1.5 A) or "
                           "10k ±5% (3 A); to 3.3 V ±5% use 36k ±20%, 12k ±5% or 4.7k ±5%. "
                           + _cite("S11", "rule 2", "snippet"),
                      data=_src("S11", "rule 2", "snippet"))
            elif len(by_rail) == 1:
                matched_ad = match
        if matched_ad:
            for cref in conns:
                conn_ads.setdefault(cref, []).append((net, matched_ad))
    # Verify CC1 and CC2 on the same USB-C source connector advertise the same current capability
    for cref, ads in sorted(conn_ads.items()):
        unique_ads = sorted({ad for _, ad in ads})
        if len(ads) >= 2 and len(unique_ads) > 1:
            detail = ", ".join(f"{n}={ad}" for n, ad in ads)
            r.add("NL005", "warning", f"USB-C connector {cref} CC pins advertise conflicting source currents "
                  f"({detail})", ref=cref, net=ads[0][0],
                  hint="Fit identical Rp values on CC1 and CC2 so both plug orientations advertise the same current. "
                       + _cite("S11", "rule 2", "snippet"), data=_src("S11", "rule 2", "snippet"))


def lint_netlist(nl: Netlist, a: Analysis, r: Report) -> None:
    """Run the knowledge-base netlist rules on a fitted netlist (rebuilding Analysis if unfitted input is passed)."""
    fitted = nl.fitted()
    if len(fitted.components) != len(nl.components) or a.nl is not nl:
        from ..analysis import analyze
        nl = fitted
        a = analyze(nl)
    power = set(nl.power_nets())
    _esp32(nl, a, r, power)
    _crystals(nl, r)
    _regulators(nl, a, r)
    _usb_series(nl, a, power, r)
    _cc_rp(nl, a, power, r)


# --------------------------------------------------------------------------------------------------------------
# Board rules
# --------------------------------------------------------------------------------------------------------------

DEFAULT_STENCIL_MM = 0.12
AR_MIN = 0.66           # IPC-7525 via S15 (snippet)
AR_COMPROMISE = 0.56    # IPC-7525 via S15 rule 3 (snippet)
ASPECT_MIN = 1.5
FID_NAME = re.compile(r"fiducial", re.I)
FID_STRICT_REF = re.compile(r"^FID\d*$", re.I)
FID_LOOSE_REF = re.compile(r"^(FD|FM)\d", re.I)
JLC_EDGE_MM = 3.35      # S16 JLCPCB page (verified)
PCBWAY_EDGE_MM = 5.0    # S16 PCBWay page (verified)
FID_CLUSTER_MM = 5.0    # heuristic minimum spacing between global fiducials
FID_COLLINEAR_MM = 2.0  # heuristic minimum perpendicular offset for 3+ non-collinear fiducials
TOMB_SIZES = ("01005", "0201", "0402")
WIDTH_RATIO = 2.0       # heuristic: the source says "within about 50%"
PAD_DIFF_RATIO = 0.10   # heuristic: 10% pad area/dimension mismatch


def _side_layer(fp: Footprint, kind: str) -> str:
    return ("B." if fp.side == "bottom" else "F.") + kind


def _has_fiducial_geometry(fp: Footprint) -> bool:
    """Single-pad, netless, paste-free SMD circular pad: distinguishes a fiducial from FD1 (photodiode/fuse) or FM1."""
    if len(fp.pads) != 1:
        return False
    p = fp.pads[0]
    if p.net or p.kind not in ("smd", "connect") or p.shape != "circle":
        return False
    return not any(l.endswith(".Paste") for l in p.layers)


def is_fiducial(fp: Footprint, lay: Layout | None = None, index: int | None = None) -> bool:
    """True when ``fp`` is a dedicated fiducial footprint (never True for a multi-pad IC/BGA with an embedded local fiducial)."""
    cu = _side_layer(fp, "Cu")
    cu_pads = [(j, p) for j, p in enumerate(fp.pads) if any(l == cu or l == "*.Cu" for l in p.layers)]
    if lay is not None and index is not None and cu_pads:
        # Dedicated fiducial footprint if every copper pad on it is marked as a fiducial pad
        kinds = [resolve_fiducial_pad(lay, fp, p, index, j) for j, p in cu_pads]
        if all(k is not None for k in kinds):
            return True
        if any(k is not None for k in kinds):
            return False  # multi-pad IC/BGA carrying an embedded local/global fiducial pad alongside signal pads
    if FID_NAME.search(fp.lib_id) or FID_NAME.search(fp.name) or FID_STRICT_REF.match(fp.ref or ""):
        return True
    return bool(FID_LOOSE_REF.match(fp.ref or "") and _has_fiducial_geometry(fp))


def _aperture(p: Pad, board: Board) -> tuple[float, float]:
    from .footprint import _paste_rect
    x0, y0, x1, y1 = _paste_rect(p, board)
    return x1 - x0, y1 - y0


def _aperture_area_perim_minw(p: Pad, w: float, h: float) -> tuple[float, float, float]:
    """(opening area mm^2, wall perimeter mm, minimum aperture width mm for aspect ratio)."""
    if p.shape == "circle":
        if abs(w - h) <= 1e-6:
            return math.pi * w * w / 4.0, math.pi * w, min(w, h)
        # Ellipse approximation (Ramanujan perimeter)
        a, b = w / 2.0, h / 2.0
        area = math.pi * a * b
        perim = math.pi * (3 * (a + b) - math.sqrt((3 * a + b) * (a + 3 * b)))
        return area, perim, min(w, h)
    if p.shape == "oval":
        d = min(w, h)
        straight = max(w, h) - d
        area = d * straight + math.pi * (d / 2.0) ** 2
        perim = 2.0 * straight + math.pi * d
        return area, perim, d
    if p.shape == "roundrect":
        rr = 0.25 if p.roundrect_rratio is None else max(0.0, min(0.5, p.roundrect_rratio))
        r = rr * min(w, h)
        area = w * h - (4.0 - math.pi) * r * r
        perim = 2.0 * (w + h) - (8.0 - 2.0 * math.pi) * r
        if p.chamfer_ratio and p.chamfers:
            c = max(0.0, min(0.5, p.chamfer_ratio)) * min(w, h)
            n_ch = len(p.chamfers)
            area += n_ch * ((4.0 - math.pi) * r * r / 4.0 - 0.5 * c * c)
            perim += n_ch * ((2.0 - 0.5 * math.pi) * r - (2.0 - math.sqrt(2.0)) * c)
        return max(0.0, area), max(1e-9, perim), min(w, h)
    if p.shape == "trapezoid" and p.rect_delta:
        # Exact KiCad PAD::BuildPadPolygon convention: dx tapers height along X, dy tapers width along Y
        verts = trapezoid_corners(w, h, p.rect_delta)
        # Shoelace area + edge perimeter
        area = 0.5 * abs(sum(verts[i][0] * verts[(i + 1) % 4][1] - verts[(i + 1) % 4][0] * verts[i][1] for i in range(4)))
        perim = sum(math.hypot(verts[(i + 1) % 4][0] - verts[i][0], verts[(i + 1) % 4][1] - verts[i][1]) for i in range(4))
        dx_d, dy_d = p.rect_delta
        min_w = min(w, h)
        if dx_d != 0:
            min_w = min(min_w, max(0.0, h + dx_d), max(0.0, h - dx_d))
        if dy_d != 0:
            min_w = min(min_w, max(0.0, w + dy_d), max(0.0, w - dy_d))
        return max(0.0, area), max(1e-9, perim), min_w
    return w * h, 2.0 * (w + h), min(w, h)


def _aperture_area_perim(p: Pad, w: float, h: float) -> tuple[float, float]:
    """(opening area, wall perimeter) of a stencil aperture in mm^2 and mm."""
    area, perim, _ = _aperture_area_perim_minw(p, w, h)
    return area, perim


def _fmt_ratio(val: float, *limits: float) -> str:
    """Format a failing ratio so it never rounds up to or past any threshold it is strictly below."""
    below = [lim for lim in limits if val < lim]
    for prec in (2, 3, 4, 5, 6):
        s = f"{val:.{prec}f}"
        if all(float(s) < lim for lim in below):
            return s
    return f"{val:.6g}"


def _paste(board: Board, r: Report, t: float) -> None:
    """FP015: stencil area ratio and aspect ratio of every paste aperture (including board_only/DNP pads carrying .Paste)."""
    groups: dict[tuple, list[tuple[str, str, float, float]]] = {}
    custom_pads: list[tuple[str, str]] = []
    collapsed_pads: list[tuple[str, str]] = []
    for fp in board.footprints:
        for p in fp.pads:
            has_paste = any(l.endswith(".Paste") for l in p.layers)
            if not has_paste:
                continue
            base_lbl = f"{fp.ref} pad {p.number}".strip() if p.number else (fp.ref or fp.name or "footprint")
            label = f"{base_lbl} [DNP]" if fp.dnp else base_lbl
            if p.shape == "custom":
                if all(lbl != label for _, lbl in custom_pads):
                    custom_pads.append((fp.ref, label))
                continue
            w, h = _aperture(p, board)
            if not (math.isfinite(w) and math.isfinite(h)) or w <= 0 or h <= 0:
                if all(lbl != label for _, lbl in collapsed_pads):
                    collapsed_pads.append((fp.ref, label))
                continue
            area, perim, min_w = _aperture_area_perim_minw(p, w, h)
            ar = area / (perim * t)
            aspect = min_w / t
            bad = []
            if ar < AR_MIN:
                bad.append("ar")
            # IPC-7525 defines Aspect Ratio for rectangular/slot apertures; circular apertures are governed by Area Ratio
            if p.shape != "circle" and aspect < ASPECT_MIN:
                bad.append("aspect")
            if not bad:
                continue
            below_floor = ar < AR_COMPROMISE
            key = (fp.lib_id or fp.name, round(w, 3), round(h, 3), p.shape, tuple(bad), below_floor)
            entry = groups.setdefault(key, [])
            if all(lbl != label for _, lbl, _, _ in entry):
                entry.append((fp.ref, label, ar, aspect))
    for (lib, w, h, shape, bad, below_floor), items in sorted(groups.items()):
        where = [lbl for _, lbl, _, _ in items]
        ar = min(x for _, _, x, _ in items)
        aspect = min(x for _, _, _, x in items)
        parts = []
        if "ar" in bad:
            zone = " (below the 0.56 compromise floor too)" if below_floor else " (0.56-0.66 is the compromise zone)"
            parts.append(f"area ratio {_fmt_ratio(ar, AR_MIN, AR_COMPROMISE)} < {AR_MIN}{zone}")
        if "aspect" in bad:
            parts.append(f"aspect ratio {_fmt_ratio(aspect, ASPECT_MIN)} < {ASPECT_MIN}")
        shown = ", ".join(where[:8]) + (f" and {len(where) - 8} more" if len(where) > 8 else "")
        first_ref = items[0][0]
        r.add("FP015", "warning", f"{lib}: {w:.2f} x {h:.2f} mm {shape} paste aperture with a {t:.2f} mm foil has "
              f"{' and '.join(parts)}: paste may not release ({shown})", ref=first_ref,
              hint="Use a thinner foil (--stencil-mm 0.10), a stepped stencil, or a bigger aperture; an "
                   "electropolished or nano-coated foil helps in the 0.56-0.66 zone. "
                   + _cite("S15", "IPC-7525 via JLCPCB", "snippet"),
              data={**_src("S15", "IPC-7525", "snippet"), "area_ratio": round(ar, 6),
                    "aspect_ratio": round(aspect, 6), "foil_mm": t})
    if custom_pads:
        lbls = [lbl for _, lbl in custom_pads]
        shown = ", ".join(lbls[:8]) + (f" and {len(lbls) - 8} more" if len(lbls) > 8 else "")
        r.add("FP015", "info", f"custom-shape paste aperture(s) were not area-ratio checked ({shown})",
              ref=custom_pads[0][0],
              hint="Verify stencil release area ratio (>= 0.66) on custom apertures in your fab stencil check. "
                   + _cite("S15", "IPC-7525 via JLCPCB", "snippet"), data=_src("S15", "IPC-7525", "snippet"))
    if collapsed_pads:
        lbls = [lbl for _, lbl in collapsed_pads]
        shown = ", ".join(lbls[:8]) + (f" and {len(lbls) - 8} more" if len(lbls) > 8 else "")
        r.add("FP015", "warning", f"paste margin or ratio collapses aperture(s) to <= 0 mm ({shown})",
              ref=collapsed_pads[0][0],
              hint="Check pad, footprint and board solder_paste_margin / ratio settings. "
                   + _cite("S15", "IPC-7525 via JLCPCB", "snippet"), data=_src("S15", "IPC-7525", "snippet"))


def _fiducial_pads(board: Board, lay: Layout) -> dict[str, list[tuple[Footprint, Pad, int, int]]]:
    """Return per-side global fiducial pads as ``(fp, pad, fp_idx, pad_idx)`` at per-pad granularity."""
    from .footprint import _has
    out: dict[str, list[tuple[Footprint, Pad, int, int]]] = {"top": [], "bottom": []}
    for i, fp in enumerate(board.footprints):
        if fp.side not in out or fp.dnp:
            continue
        cu = _side_layer(fp, "Cu")
        # 1) Explicit per-pad KiCad fiducial properties (handles multi-target / mixed footprints accurately)
        explicit_globs = [(j, p) for j, p in enumerate(fp.pads)
                          if _has(p.layers, cu) and resolve_fiducial_pad(lay, fp, p, i, j) == "global"]
        explicit_locs = {j for j, p in enumerate(fp.pads) if resolve_fiducial_pad(lay, fp, p, i, j) == "local"}
        if explicit_globs:
            for j, p in explicit_globs:
                out[fp.side].append((fp, p, i, j))
            continue
        if explicit_locs:
            continue  # footprint has only local fiducial pad(s), no global fiducials
        # 2) Legacy / name-based dedicated fiducial footprints (no explicit pad properties)
        if not is_fiducial(fp, lay, i):
            continue
        for j, p in enumerate(fp.pads):
            if _has(p.layers, cu):
                out[fp.side].append((fp, p, i, j))
                break
    return out


def _fiducials(board: Board, lay: Layout, r: Report, has_layout: bool = True) -> None:
    """FP016 count, pad quality and geometry per assembled side; FP017 distance to the board edge."""
    from .footprint import _has
    fids = _fiducial_pads(board, lay)
    for side in ("top", "bottom"):
        paste = "F.Paste" if side == "top" else "B.Paste"
        mask = "F.Mask" if side == "top" else "B.Mask"
        # Detect assembled side for standard SMD pads with paste AND footprints with separate paste-only apertures
        smd = [fp.ref for i, fp in enumerate(board.footprints) if fp.side == side and not fp.dnp
               and "board_only" not in fp.attrs and not is_fiducial(fp, lay, i)
               and any(p.kind == "smd" for p in fp.pads) and any(_has(p.layers, paste) for p in fp.pads)]
        n = len(fids[side])
        if not smd:
            continue
        if n == 0:
            r.add("FP016", "info", f"no global fiducials on the {side} side, which has {len(smd)} SMD parts",
                  hint="Add 3 fiducials in an L near the board corners (1 mm copper, mask opening twice the pad), or "
                       "let the assembler put them on panel rails. " + _cite("S16", "PCBWay and JLCPCB pages", "source"),
                  data=_src("S16", "PCBWay, JLCPCB", "source"))
        elif n == 1:
            r.add("FP016", "warning", f"only one fiducial ({fids[side][0][0].ref}) on the {side} side: a machine needs at "
                  "least two to correct rotation", ref=fids[side][0][0].ref,
                  hint="Add fiducials far apart on a diagonal; PCBWay asks for 3 in an L (S16 rule 5). "
                       + _cite("S16", "rule 1", "snippet"),
                  data=_src("S16", "rule 1", "snippet"))
        elif n == 2:
            r.add("FP016", "info", f"two fiducials on the {side} side; PCBWay asks for 3 in an L shape",
                  hint="Two works for many assemblers; a third, not in line, removes ambiguity. "
                       + _cite("S16", "PCBWay page", "source"), data=_src("S16", "rule 5", "source"))
        # Validate individual fiducial pad quality (mask opening, no paste, circular shape, diameter 1.0-3.0 mm)
        for fp, p, fi, pi in fids[side]:
            if _has(p.layers, paste):
                r.add("FP016", "warning", f"fiducial {fp.ref} has a {paste} layer: solder paste will cover the target",
                      ref=fp.ref,
                      hint="Remove the paste layer from fiducial pads. " + _cite("S16", "rule 2", "snippet"),
                      data=_src("S16", "rule 2", "snippet"))
            diam = min(p.w, p.h)
            if not _has(p.layers, mask):
                r.add("FP016", "warning", f"fiducial {fp.ref} has no {mask} opening: solder mask will hide the copper",
                      ref=fp.ref,
                      hint="Expose the fiducial copper with a solder-mask opening (2x pad diameter). "
                           + _cite("S16", "rules 5 and 7", "source"), data=_src("S16", "rules 5 and 7", "source"))
            elif has_layout:
                mm = resolve_pad_mask_margin(lay, fp, p, fi, pi)
                if mm is not None:
                    mask_diam = diam + 2.0 * mm
                    if mask_diam <= diam + 1e-6:
                        r.add("FP016", "warning", f"fiducial {fp.ref} solder_mask_margin ({mm:g} mm) leaves "
                              f"{max(0.0, mask_diam):g} mm opening (<= {diam:g} mm pad): solder mask encroaches on the target",
                              ref=fp.ref,
                              hint="Set solder_mask_margin >= 0.5x pad diameter so the mask opening is at least 2x pad "
                                   "diameter. " + _cite("S16", "rules 5 and 7", "source"),
                              data=_src("S16", "rules 5 and 7", "source"))
                    elif mask_diam < 2.0 * diam - 0.05:
                        r.add("FP016", "warning", f"fiducial {fp.ref} mask opening is {mask_diam:.2f} mm "
                              f"(below recommended 2x pad diameter = {2.0 * diam:.2f} mm)", ref=fp.ref,
                              hint="Set solder_mask_margin >= 0.5x pad diameter (2x opening per JLCPCB/PCBWay). "
                                   + _cite("S16", "rules 5 and 7", "source"), data=_src("S16", "rules 5 and 7", "source"))
            if p.shape != "circle" or abs(p.w - p.h) > 0.05:
                r.add("FP016", "warning", f"fiducial {fp.ref} pad is {p.shape} ({p.w:g} x {p.h:g} mm), not circular",
                      ref=fp.ref,
                      hint="Use a circular 1.0–2.0 mm copper pad for global fiducials. " + _cite("S16", "rule 2", "snippet"),
                      data=_src("S16", "rule 2", "snippet"))
            if diam < 1.0 - 1e-6 or diam > 3.0 + 1e-6:
                r.add("FP016", "warning", f"fiducial {fp.ref} diameter is {diam:g} mm (outside typical 1.0–3.0 mm "
                      "global fiducial range)", ref=fp.ref,
                      hint="Use a 1.0 mm (JLCPCB) to 3.0 mm (PCBWay) circular copper pad. "
                           + _cite("S16", "rules 5 and 7", "source"), data=_src("S16", "rules 5 and 7", "source"))
        sizes = sorted({round(min(p.w, p.h), 2) for _, p, _, _ in fids[side]})
        if len(sizes) > 1 and sizes[-1] - sizes[0] > 0.05:
            r.add("FP016", "warning", f"{side} fiducials use different sizes ({', '.join(f'{s:g} mm' for s in sizes)})",
                  ref=fids[side][0][0].ref,
                  hint="Use one size for all fiducials in a set (the 0.05 mm tolerance is a heuristic). "
                       + _cite("S16", "rule 4", "heuristic"), data=_src("S16", "rule 4", "heuristic"))
        # Separation and non-collinearity checks for 2+ global fiducials
        pts = [(fp.ref, pad_center(fp, p)) for fp, p, _, _ in fids[side]]
        if len(pts) >= 2:
            dists = [(math.hypot(a[0] - b[0], a[1] - b[1]), ra, rb)
                     for idx_a, (ra, a) in enumerate(pts) for rb, b in pts[idx_a + 1:]]
            min_d, ra, rb = min(dists, key=lambda x: x[0])
            if min_d < FID_CLUSTER_MM:
                r.add("FP016", "warning", f"{side} fiducials {ra} and {rb} are only {min_d:.2f} mm apart: "
                      "clustered or coincident marks cannot accurately resolve board rotation", ref=ra,
                      hint="Spread global fiducials near opposite corners of the board. The 5 mm clustering threshold "
                           "is a heuristic. " + _cite("S16", "rule 1", "heuristic"),
                      data=_src("S16", "rule 1", "heuristic"))
        if len(pts) >= 3:
            # Find longest chord and check maximum perpendicular distance of any other fiducial from that line
            span, (_, p1), (_, p2) = max(
                (math.hypot(a[0] - b[0], a[1] - b[1]), (ra, a), (rb, b))
                for idx_a, (ra, a) in enumerate(pts) for rb, b in pts[idx_a + 1:]
            )
            if span >= FID_CLUSTER_MM:
                max_perp = max(
                    abs((p2[0] - p1[0]) * (p1[1] - q[1]) - (p1[0] - q[0]) * (p2[1] - p1[1])) / span
                    for _, q in pts
                )
                if max_perp < FID_COLLINEAR_MM:
                    r.add("FP016", "warning", f"{side} fiducials ({', '.join(ra for ra, _ in pts)}) are nearly "
                          f"collinear (max offset {max_perp:.2f} mm from line): cannot unambiguously detect flip",
                          ref=pts[0][0],
                          hint="Place 3 global fiducials in a non-collinear L shape near the board corners. The 2 mm "
                               "offset threshold is a heuristic. " + _cite("S16", "rules 1 and 5", "heuristic"),
                          data=_src("S16", "rules 1 and 5", "heuristic"))
    if not has_layout:
        return
    all_fids = fids["top"] + fids["bottom"]
    if not lay.has_outline:
        if all_fids:
            r.add("FP017", "info", "board has no Edge.Cuts outline; fiducial edge-clearance check was skipped",
                  ref=all_fids[0][0].ref,
                  hint="Add a closed Edge.Cuts board outline so fiducial edge clearances can be verified. "
                       + _cite("S16", "rules 5 and 7", "source"), data=_src("S16", "rules 5 and 7", "source"))
        return
    if all_fids and not lay.outline_closed:
        r.add("FP017", "warning", "board Edge.Cuts outline is not closed; fiducial enclosure inside the board could "
              "not be verified", ref=all_fids[0][0].ref,
              hint="Close the Edge.Cuts board outline so edge-clearance checks can confirm fiducials sit on the board. "
                   + _cite("S16", "rules 5 and 7", "source"), data=_src("S16", "rules 5 and 7", "source"))
    for side in ("top", "bottom"):
        for fp, p, _fi, _pi in fids[side]:
            x, y = pad_center(fp, p)
            inside = lay.contains_point(x, y)
            if inside is False:
                r.add("FP017", "warning", f"fiducial {fp.ref} at ({x:.2f}, {y:.2f}) lies outside the board outline",
                      ref=fp.ref,
                      hint="Place fiducials inside the board outline (at least 3.35 mm for JLCPCB or 5 mm for PCBWay "
                           "from the edge), or on panel rails. " + _cite("S16", "rules 5 and 7", "source"),
                      data=_src("S16", "rules 5 and 7", "source"))
                continue
            d = lay.edge_distance(x, y, outer_only=True)
            if d is None:
                r.add("FP017", "warning", f"fiducial {fp.ref} edge clearance could not be computed from Edge.Cuts",
                      ref=fp.ref,
                      hint="Check that the board has valid Edge.Cuts geometry. "
                           + _cite("S16", "rules 5 and 7", "source"), data=_src("S16", "rules 5 and 7", "source"))
                continue
            d -= max(p.w, p.h) / 2.0
            if d < JLC_EDGE_MM:
                r.add("FP017", "warning", f"fiducial {fp.ref} is {d:.2f} mm from the board edge: the conveyor rails "
                      "can hide it", ref=fp.ref,
                      hint=f"Keep the fiducial at least {JLC_EDGE_MM} mm (JLCPCB) or {PCBWAY_EDGE_MM:g} mm (PCBWay) from "
                           "the edge, or put the fiducials on panel rails. "
                           + _cite("S16", "JLCPCB and PCBWay pages", "source"), data=_src("S16", "rules 5 and 7", "source"))
            elif d < PCBWAY_EDGE_MM:
                r.add("FP017", "info", f"fiducial {fp.ref} is {d:.2f} mm from the board edge: fine for JLCPCB "
                      f"({JLC_EDGE_MM} mm), short of PCBWay's {PCBWAY_EDGE_MM:g} mm", ref=fp.ref,
                      hint="Check your assembler's edge rule. " + _cite("S16", "PCBWay page", "source"),
                      data=_src("S16", "rule 5", "source"))


def _tracks_on(lay: Layout, fp: Footprint, p: Pad) -> list[float]:
    """Effective exiting copper widths of positive-width tracks leaving ``p`` on ``p.net``.

    A continuous track passing straight through a pad exits on two sides and contributes ``2 * width``.
    Collinear/overlapping segments exiting along the same direction (within ~15 deg) are deduplicated to
    their maximum width so split router segments do not double-count one physical trace.
    """
    side_cu = _side_layer(fp, "Cu")
    exit_dirs: list[tuple[float, float]] = []  # (angle_rad, max_width)
    for t in lay.tracks:
        if t.width <= 0 or t.net != p.net or (t.layer != side_cu and p.kind == "smd"):
            continue
        exits = track_pad_exits(fp, p, t, slack=0.01)
        for ex, ey in exits:
            ang = math.atan2(ey, ex)
            merged = False
            for idx, (ea, ew) in enumerate(exit_dirs):
                diff = abs((ang - ea + math.pi) % (2 * math.pi) - math.pi)
                if diff < math.radians(15.0):
                    exit_dirs[idx] = (ea, max(ew, t.width))
                    merged = True
                    break
            if not merged:
                exit_dirs.append((ang, t.width))
    return [w for _, w in exit_dirs]


def _vias_in(lay: Layout, fp: Footprint, p: Pad) -> tuple[int, int]:
    """Return ``(total_touching_vias, drill_in_pad_vias)`` on ``p``."""
    touch = 0
    drill = 0
    for v in lay.vias:
        if not v.net or not p.net or v.net == p.net:
            if via_touches_pad(v, fp, p):
                touch += 1
                if via_drill_in_pad(v, fp, p):
                    drill += 1
    return touch, drill


def _tombstone(board: Board, lay: Layout, r: Report, has_layout: bool = True) -> None:
    """FP018: thermal or geometric imbalance between the two pads of a small chip part."""
    from .footprint import _extent
    zone_groups: dict[str, list[str]] = {}
    for i, fp in enumerate(board.footprints):
        if fp.dnp or "board_only" in fp.attrs:
            continue
        size = chip_size(" ".join([fp.lib_id, fp.name, fp.value]))
        if size not in TOMB_SIZES:
            continue
        idx = [j for j, p in enumerate(fp.pads) if p.kind == "smd" and p.number and any(l.endswith(".Cu") for l in p.layers)]
        if len(idx) != 2 or len({fp.pads[j].number for j in idx}) != 2:
            continue
        a, b = (fp.pads[j] for j in idx)
        cite_snip = _cite("S17", "Autodesk, Cadence, GlobalSpec", "snippet")
        cite_heur = _cite("S17", "Autodesk, Cadence, GlobalSpec", "heuristic")
        area_diff = abs(a.area - b.area) / max(a.area, b.area, 1e-9)
        ea, eb = _extent(a), _extent(b)
        dim_diff = max(abs(ea[0] - eb[0]) / max(ea[0], eb[0], 1e-9),
                       abs(ea[1] - eb[1]) / max(ea[1], eb[1], 1e-9))
        if a.shape != b.shape or area_diff > PAD_DIFF_RATIO or dim_diff > PAD_DIFF_RATIO:
            prov = "snippet" if a.shape != b.shape else "heuristic"
            r.add("FP018", "warning", f"{fp.ref} ({size}) pads differ: pad {a.number} {a.w:.2f} x {a.h:.2f} {a.shape}, "
                  f"pad {b.number} {b.w:.2f} x {b.h:.2f} {b.shape}", ref=fp.ref,
                  hint="Use matching pads on a small two-pad part so both ends wet at the same time. "
                       + ("The 10% size/area threshold is a heuristic. " if prov == "heuristic" else "")
                       + (cite_heur if prov == "heuristic" else cite_snip),
                  data=_src("S17", "rule 2", prov))
        if not has_layout:
            continue
        za, zb = zone_connection(lay, board, i, idx[0]), zone_connection(lay, board, i, idx[1])
        if (za == "solid") != (zb == "solid"):
            solid = a if za == "solid" else b
            zone_groups.setdefault(solid.net, []).append(f"{fp.ref}.{solid.number}")
        ta, tb = _tracks_on(lay, fp, a), _tracks_on(lay, fp, b)
        if ta and tb and "solid" not in (za, zb):
            wa, wb = sum(ta), sum(tb)
            if min(wa, wb) > 0 and max(wa, wb) / min(wa, wb) > WIDTH_RATIO:
                r.add("FP018", "warning", f"{fp.ref} ({size}) track widths differ: {wa:.2f} mm on pad {a.number}, "
                      f"{wb:.2f} mm on pad {b.number}", ref=fp.ref,
                      hint="Neck the wide track down near the pad so both pads heat alike. The source says within "
                           "about 50%; the 2:1 limit used here is a heuristic. " + cite_heur,
                      data=_src("S17", "rule 4", "heuristic"))
        (va, da), (vb, db) = _vias_in(lay, fp, a), _vias_in(lay, fp, b)
        if va != vb:
            if (va == 0) != (vb == 0):
                side_pad = a.number if va else b.number
                has_drill = (da > 0) if va else (db > 0)
                kind_txt = "via in pad" if has_drill else "via touching pad"
                msg = f"{fp.ref} ({size}) has a {kind_txt} {side_pad} only"
            else:
                msg = f"{fp.ref} ({size}) has unequal via counts in its pads ({va} on pad {a.number}, {vb} on pad {b.number})"
            r.add("FP018", "warning", msg, ref=fp.ref,
                  hint="Move vias off the pads, or match via count on both pads so they wet evenly. " + cite_snip,
                  data=_src("S17", "rule 5", "snippet"))
    for net, where in sorted(zone_groups.items()):
        shown = ", ".join(where[:12]) + (f" and {len(where) - 12} more" if len(where) > 12 else "")
        r.add("FP018", "warning", f"{len(where)} small chip part(s) have one pad solid-connected to the {net} zone and "
              f"the other pad not: {shown}", ref=where[0].split(".")[0], net=net,
              hint="Use thermal-relief spokes on the plane-side pad (pad or footprint zone connection: thermal) so "
                   "both ends heat alike. " + _cite("S17", "Autodesk, Cadence, GlobalSpec", "snippet"),
              data=_src("S17", "rule 3", "snippet"))


def _thermal_tht(board: Board, lay: Layout, r: Report) -> None:
    """FP019: through-hole pads joined solid to any copper pour zone are hard to hand-solder."""
    from .footprint import _is_mech
    for i, fp in enumerate(board.footprints):
        if fp.dnp or "board_only" in fp.attrs or re.search(r"MountingHole|Fiducial|NetTie", fp.lib_id, re.I):
            continue
        hits = []
        for j, p in enumerate(fp.pads):
            if p.kind != "thru_hole" or _is_mech(p) or not p.net:
                continue
            if zone_connection(lay, board, i, j) == "solid":
                hits.append(p)
        if hits:
            nets = sorted({p.net for p in hits})
            r.add("FP019", "warning", f"{fp.ref} through-hole pad(s) {', '.join(p.number for p in hits)} join the "
                  f"{', '.join(nets)} zone solid, with no thermal relief", ref=fp.ref, net=", ".join(nets),
                  hint="Set the pad or zone connection to thermal relief so the joint can be soldered by hand; keep "
                       "it solid only for a pad that carries high current. "
                       + _cite("S17", "rule 3; S18 assembler pages", "snippet"), data=_src("S17", "rule 3", "snippet"))


def lint_layout(board: Board, r: Report, stencil_mm: float | None = DEFAULT_STENCIL_MM) -> None:
    """Run the knowledge-base board rules. ``board.path`` must point at the .kicad_pcb (zones, tracks, outline)."""
    if stencil_mm is None:
        stencil_mm = DEFAULT_STENCIL_MM
    if isinstance(stencil_mm, bool) or not isinstance(stencil_mm, (int, float)):
        raise ValueError(f"invalid stencil_mm {stencil_mm!r}: must be a positive finite number in mm")
    try:
        st_f = float(stencil_mm)
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError(f"invalid stencil_mm {stencil_mm!r}: must be a positive finite number in mm") from e
    if not math.isfinite(st_f) or st_f <= 0:
        raise ValueError(f"invalid stencil_mm {stencil_mm!r}: must be a positive finite number in mm")
    _paste(board, r, st_f)
    if not board.path:
        r.add("FP000", "warning", "board.path is not set: layout checks FP016 (pad-property fiducials/mask margins) and "
              "FP017-FP019 (outline, zones, tracks, vias) were skipped",
              hint="Load the board from a .kicad_pcb file path to run geometry-dependent layout checks. "
                   + _cite("S19", "KiCad board format", "source"), data=_src("S19", "KiCad board format", "source"))
        _fiducials(board, Layout(), r, has_layout=False)
        _tombstone(board, Layout(), r, has_layout=False)
        return
    lay = load_layout(board.path)
    for w in lay.warnings:
        r.add("FP000", "warning", f"layout geometry warning: {w}",
              hint="Inspect the .kicad_pcb geometry warning so layout checks cover the full board. "
                   + _cite("S19", "KiCad board format", "source"), data=_src("S19", "KiCad board format", "source"))
    _fiducials(board, lay, r, has_layout=True)
    _tombstone(board, lay, r, has_layout=True)
    _thermal_tht(board, lay, r)
