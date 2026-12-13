"""One netlist model built from either a KiCad netlist (.net, kicadsexpr) or a board (.kicad_pcb).

Use the schematic netlist for design intent. Use the board when you want what will actually be built.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import sexp
from .board import Board, load_board
from .values import _parse, is_ac_net, is_ground, looks_like_power, short_net


@dataclass(frozen=True)
class Node:
    ref: str
    pin: str
    pinfunction: str = ""
    pintype: str = ""


@dataclass
class Component:
    ref: str
    value: str
    footprint: str = ""
    fields: dict[str, str] = field(default_factory=dict)
    lib: str = ""
    dnp: bool = False

    @property
    def prefix(self) -> str:
        m = re.match(r"^(#?[A-Za-z]+)", self.ref)
        return m.group(0).upper() if m else ""

    @property
    def ohms(self) -> float | None:
        """Resistance of a resistor or thermistor (R, RN, RT, TH, NTC). None when unreadable or carrying another unit."""
        if self.prefix not in ("R", "RN", "RT", "TH", "NTC"):
            return None
        v, unit = _parse(self.value)
        return v if unit in (None, "ohm") else None

    def ident(self) -> str:
        """Part-identifying text only (value, footprint, library symbol), excluding free-text properties like Sheetfile."""
        return " ".join([self.value, self.footprint, self.lib])

    def text(self) -> str:
        """Everything that might name the part, for keyword heuristics."""
        return " ".join([self.value, self.footprint, self.lib, *self.fields.values()])


@dataclass
class Netlist:
    source: str
    components: dict[str, Component]
    nets: dict[str, list[Node]]

    def pins_of(self, ref: str) -> dict[str, str]:
        """pin number -> net name for one component. A real net wins over an unconnected- synthetic net on the same pin."""
        out: dict[str, str] = {}
        for net, nodes in self.nets.items():
            for n in nodes:
                if n.ref == ref:
                    prev = out.get(n.pin)
                    if prev is None or (prev.lower().startswith("unconnected-") and not net.lower().startswith("unconnected-")):
                        out[n.pin] = net
        return out

    def nets_of(self, ref: str) -> set[str]:
        return {net for net, nodes in self.nets.items() for n in nodes if n.ref == ref}

    def other_net(self, ref: str, net: str) -> str | None:
        """For a two-terminal part, the net on the other terminal. A part with more than two pins (a resistor
        array, a feedthrough capacitor) or conflicting real nets on one pin gives None."""
        pin_real: dict[str, set[str]] = {}
        for nname, nodes in self.nets.items():
            for n in nodes:
                if n.ref == ref:
                    if not nname.lower().startswith("unconnected-"):
                        pin_real.setdefault(n.pin, set()).add(nname)
        if any(len(ns) > 1 for ns in pin_real.values()):
            return None     # a single pin sits on two conflicting real nets
        pins = self.pins_of(ref)
        nets = list(pins.values())
        all_nets = self.nets_of(ref)
        if len(nets) != 2 or len(all_nets) != 2 or net not in nets or nets[0] == nets[1]:
            return None     # both ends on one net, multi-pin, or conflicting nets: joins nothing cleanly
        return nets[1] if nets[0] == net else nets[0]

    def refs_on(self, net: str, prefix: str | tuple[str, ...] | None = None) -> list[str]:
        refs = []
        for n in self.nets.get(net, []):
            c = self.components.get(n.ref)
            if prefix is None or (c and c.prefix in ((prefix,) if isinstance(prefix, str) else prefix)):
                if n.ref not in refs:
                    refs.append(n.ref)
        return refs

    def ground_nets(self) -> list[str]:
        """Ground nets, the main circuit ground first: most pins wins; primary/isolated grounds go after main
        circuit ground (checking both hierarchical sheet path and net name), and chassis, earth and shield nets
        go last (is_ground already excludes sense lines and virtual grounds)."""
        gnds = [n for n in self.nets if is_ground(n)]
        iso = re.compile(
            r"(?:^|[_/])(?:ISO(?:L(?:ATED)?)?|SEC(?:ONDARY)?)(?:$|[_/]|(?=GND))|GND_?(?:ISO(?:L(?:ATED)?)?|SEC(?:ONDARY)?)(?:$|[_/\d])",
            re.I,
        )
        pri = re.compile(r"(?:^|[_/])PRI(?:MARY)?(?:$|[_/]|(?=GND))|GND_?PRI(?:MARY)?(?:$|[_/\d])", re.I)
        aux = re.compile(r"CHASSIS|EARTH|SHIELD", re.I)
        return sorted(
            gnds,
            key=lambda n: (
                bool(aux.search(short_net(n))),
                2 if iso.search(n) else (1 if pri.search(n) else 0),
                -len(self.nets[n]),
            ),
        )

    def fitted(self) -> "Netlist":
        """The same netlist without DNP parts: what is electrically populated on the assembled board. A net whose
        only pins were on DNP parts has no fitted component pins left and is dropped from electrical checks
        (unpopulated copper pads remain on the PCB)."""
        dnp = {r for r, c in self.components.items() if c.dnp}
        if not dnp:
            return self
        nets = {n: [x for x in nodes if x.ref not in dnp] for n, nodes in self.nets.items()}
        return Netlist(self.source, {r: c for r, c in self.components.items() if r not in dnp},
                       {n: nodes for n, nodes in nets.items() if nodes})

    def switch_nets(self) -> list[str]:
        """Switching nodes: a net driven by a power_out switching pin (SW, SW_A, VSW, LX, PH, PHASE, LL, L1/L2, BST,
        BOOT, SWN), or a non-input IC SW/VSW/LX/PH/PHASE/LL/L1/L2/SWN pin feeding an inductor (L). It carries a
        square wave, not a DC level, even if the net name looks like a rail (e.g. '+3V3_SW' on a buck SW pin)."""
        out = []
        for name, nodes in self.nets.items():
            if is_ground(name) or name.lower().startswith("unconnected-"):
                continue
            outs = [n for n in nodes if n.pintype == "power_out"]
            if outs and any(SWITCH_PIN.match(t) for n in outs for t in _fn_tokens(n.pinfunction)):
                out.append(name)
                continue
            # Passive-typed converter symbol (even alongside an unrelated power_out): an IC non-input switch pin feeding L
            has_sw = any(
                n.pintype not in ("input", "power_in", "no_connect")
                and any(SWITCH_INDUCTOR_PIN.match(t) for t in _fn_tokens(n.pinfunction))
                and n.ref in self.components and self.components[n.ref].prefix in ("U", "IC", "PS", "VR")
                for n in nodes
            )
            has_ind = any(n.ref in self.components and self.components[n.ref].prefix == "L" for n in nodes)
            if has_sw and has_ind:
                out.append(name)
        return out

    def power_nets(self) -> list[str]:
        sw = set(self.switch_nets())
        out = []
        for name, nodes in self.nets.items():
            if is_ground(name) or is_ac_net(name) or name in sw or name.lower().startswith("unconnected-"):
                continue
            if looks_like_power(name):
                out.append(name)
                continue
            po = [n for n in nodes if n.pintype == "power_out"]
            if po:
                # Ignore anonymous nets driven solely by an internal decoupling/flying-cap pin (e.g. Net-(U1-VCAP))
                # unless another part takes power_in from that net
                if name.startswith("Net-(") and not any(n.pintype == "power_in" for n in nodes) and all(
                    _INTERNAL_CAP_PIN.match(t) for n in po for t in _fn_tokens(n.pinfunction)
                ):
                    continue
                out.append(name)
        return out


SWITCH_PIN = re.compile(r"^(?:V?SWN?|LX|PH(?:ASE)?|LL)(?:_?[A-D\d]+)?$|^L[12]$|^(?:BST|BOOT|CBOOT|BTST)(?:_?[A-Z0-9]+)?$", re.I)
SWITCH_INDUCTOR_PIN = re.compile(r"^(?:V?SWN?|LX|PH(?:ASE)?|LL)(?:_?[A-D\d]+)?$|^L[12]$", re.I)
_INTERNAL_CAP_PIN = re.compile(r"^(?:VCAP\w*|BYP\w*|CBYP\w*|CREF\w*|VREF_?CAP|CFLY\w*|C[12][+-]|CAP[+-])$", re.I)


def _bare(fn: str) -> str:
    return re.sub(r"[~{}/!#*]", "", fn or "") or "-"


def _fn_tokens(fn: str) -> list[str]:
    raw = re.sub(r"[~{}#*]", "", fn or "").strip()
    if not raw:
        return ["-"]
    toks = [t.strip().lstrip("!").strip() for t in raw.split("/") if t.strip()]
    return toks or ["-"]


def _dnp_value(v: str, native: bool) -> bool:
    """True for a yes-like DNP value. ``native`` means the caller saw KiCad's own valueless flag
    (``(property (name "dnp"))`` with no value child, or a bare ``(dnp)``): that alone marks the part DNP."""
    v = (v or "").strip().lower()
    if native and v == "":
        return True
    return v in ("1", "yes", "y", "true", "dnp", "dnf", "dni", "dns", "dnm", "x")


DNP_VALUES = {"DNP", "DNI", "DO NOT POPULATE", "DO NOT FIT", "DO NOT STUFF", "DO NOT MOUNT", "DNF", "DNS", "DNL",
              "NC/DNP", "DNP/NC", "NM", "NP", "NF", "NI", "DNM", "NOT FITTED", "NOT MOUNTED", "NOT POPULATED",
              "NO POP", "NOPOP", "NO STUFF", "NOSTUFF"}
# a DNP word after or joined to the value: '10k DNP', '100nF (DNF)', '10k-DNP', 'DNP_10k', '100nF/NOPOP', '10k DNL'
_DNP_WORD = re.compile(
    r"(?<![A-Za-z0-9])(DNP|DNF|DNI|DNS|DNL|DNM|NOPOP|NO[\s_-]?POP|NO[\s_-]?STUFF|NOT[\s_-]?FITTED|NOT[\s_-]?MOUNTED|"
    r"NOT[\s_-]?POPULATED|DO[\s_-]?NOT[\s_-]?(?:POPULATE|FIT|STUFF|MOUNT))(?![A-Za-z0-9])",
    re.I,
)
# Case-sensitive uppercase NM, never after a digit (e.g. 'IR LED 940 NM') or a hyphenated MPN suffix ('...-NM')
_DNP_NM = re.compile(r"(?:^|(?<!\d)\s|[(\[_/])NM(?=$|[\s)\]_/])")
# a field that says "fitted: no" (Fitted, Populate, Populated, Mount, Mounted) or "DNP/DNI/DNF: yes"
_FIT_FIELDS = ("fitted", "populate", "populated", "mount", "mounted")


def value_says_dnp(value: str) -> bool:
    """A Value in DNP_VALUES (DNP, DNI, DNF, DNS, DO NOT POPULATE, ...) or carrying a DNP/DNF/DNI/DNL/NOPOP/NM token
    ('10k DNP', '10k-DNP', 'DNP_10k', '10k (NM)') marks the part not fitted."""
    raw = (value or "").strip()
    v = raw.upper()
    return v in DNP_VALUES or bool(_DNP_WORD.search(raw)) or bool(_DNP_NM.search(raw))


def fields_say_dnp(fields: dict[str, str]) -> bool:
    """A DNP/DNI/DNF/DNS/DNM field with a yes-like or DNP-phrase value, or a Fitted/Populate/Mount field set to no or a DNP token."""
    for k, v in fields.items():
        k_l, v_raw = k.strip().lower(), (v or "").strip()
        v_l = v_raw.lower()
        if k_l in ("dnp", "dni", "dnf", "dns", "dnm") and (_dnp_value(v_l, native=False) or value_says_dnp(v_raw)):
            return True
        if k_l in _FIT_FIELDS and (v_l in ("no", "n", "0", "false") or value_says_dnp(v_raw)):
            return True
    return False


def _check_refs(refs: list[str], source) -> None:
    if not refs:
        raise ValueError(f"{source}: the netlist has no components (an empty or wrong export?)")
    if any(not r or not r.strip() for r in refs):
        raise ValueError(f"{source}: a component has no reference designator; annotate the schematic and export again")
    dup = sorted({r for r in refs if refs.count(r) > 1})
    if dup:
        raise ValueError(f"{source}: duplicate reference designators {', '.join(dup)}; annotate the schematic "
                         "so each part has its own reference, then export again")


def from_kicad_netlist(path: str | Path) -> Netlist:
    path = Path(path)
    root = sexp.parse(path.read_text(encoding="utf-8"))
    if not isinstance(root, list) or not root or not isinstance(root[0], str):
        raise ValueError(f"{path} is not a KiCad sexpr netlist (empty or malformed root); export with "
                         "`kicad-cli sch export netlist --format kicadsexpr`")
    if root[0] != "export":
        raise ValueError(f"{path} is not a KiCad sexpr netlist (root {root[0]!r}); export with "
                         "`kicad-cli sch export netlist --format kicadsexpr`")
    comps: dict[str, Component] = {}
    refs: list[str] = []
    comps_node = sexp.unique_child(root, "components")
    for c in sexp.children(comps_node, "comp") if comps_node else []:
        fields = {}
        f_node = sexp.child(c, "fields")
        for f in sexp.children(f_node, "field") if f_node else []:
            name = sexp.value(f, "name", "")
            val = f[-1] if isinstance(f[-1], str) and len(f) > 2 else ""
            if name:
                fields[name] = val
        dnp = False
        for p in sexp.children(c, "property"):
            pname = sexp.value(p, "name", "")
            if pname:
                pval = sexp.value(p, "value", "") or ""
                # Do not let an earlier blank <field> mask a later populated <property> of the same name
                if pname not in fields or not (fields[pname] or "").strip():
                    fields[pname] = pval
                # KiCad 8/9 writes (property (name "dnp")) with no value child. A property with a value child,
                # even an empty one from a symbol template, needs a yes-like value.
                native = pname.lower() == "dnp" and sexp.child(p, "value") is None
                if pname.lower() == "dnp" and (_dnp_value(pval, native=native) or value_says_dnp(pval)):
                    dnp = True
                # Fail closed if any property (even if shadowed by an earlier <field>) marks DNP
                if fields_say_dnp({pname: pval}):
                    dnp = True
        flag = sexp.child(c, "dnp")              # (dnp) or (dnp yes); (dnp no) is fitted
        if flag is not None and (len(flag) < 2 or _dnp_value(str(flag[1]), native=True)):
            dnp = True
        dnp = dnp or any(k.lower() == "dnp" and _dnp_value(v, native=False) for k, v in fields.items())
        dnp = dnp or fields_say_dnp(fields)
        lib = sexp.child(c, "libsource")
        ref = sexp.value(c, "ref", "")
        refs.append(ref)
        value = sexp.value(c, "value", "") or ""
        dnp = dnp or value_says_dnp(value)
        comps[ref] = Component(
            ref=ref,
            value=value,
            footprint=sexp.value(c, "footprint", "") or "",
            fields=fields,
            lib=f"{sexp.value(lib, 'lib', '')}:{sexp.value(lib, 'part', '')}" if lib else "",
            dnp=dnp,
        )
    _check_refs(refs, path)
    nets: dict[str, list[Node]] = {}
    nets_node = sexp.unique_child(root, "nets")
    if nets_node is None:
        raise ValueError(f"{path}: the netlist has no (nets ...) section (an empty or wrong export?)")
    pin_seen_real: dict[tuple[str, str], str] = {}
    seen_net_names: set[str] = set()
    for n in sexp.children(nets_node, "net"):
        name = sexp.value(n, "name", "")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{path}: a net has no name; export the netlist again")
        if name in seen_net_names:
            raise ValueError(f"{path}: net {name!r} appears twice; its connections would be merged or lost. "
                             "Export the netlist again")
        seen_net_names.add(name)
        node_elems = list(sexp.children(n, "node"))
        is_synth_unconn = name.lower().startswith("unconnected-") and len(node_elems) <= 1
        nodes = []
        seen_in_net: set[tuple[str, str]] = set()
        for x in node_elems:
            nref = sexp.value(x, "ref", "")
            npin = sexp.value(x, "pin", "")
            if not isinstance(nref, str) or not nref.strip() or not isinstance(npin, str) or not npin.strip():
                raise ValueError(f"{path}: net {name!r} has a node with no reference or pin; export the netlist again")
            if nref not in comps:
                raise ValueError(f"{path}: net {name!r} references unknown component {nref!r}; export the netlist again")
            if not is_synth_unconn:
                prev_net = pin_seen_real.get((nref, npin))
                if prev_net is not None and prev_net != name:
                    raise ValueError(f"{path}: {nref} pin {npin} appears on conflicting nets {prev_net!r} and {name!r}; "
                                     "export the netlist again")
                pin_seen_real[(nref, npin)] = name
            if (nref, npin) in seen_in_net:
                continue
            seen_in_net.add((nref, npin))
            pfn = sexp.value(x, "pinfunction", "")
            ptp = sexp.value(x, "pintype", "")
            nodes.append(Node(nref, npin, pfn if isinstance(pfn, str) else "", ptp if isinstance(ptp, str) else ""))
        if nodes:
            nets[name] = nodes
    return Netlist(source=str(path), components=comps, nets=nets)


def from_board(board: Board) -> Netlist:
    comps: dict[str, Component] = {}
    nets: dict[str, list[Node]] = {}
    refs: list[str] = []
    for f in board.footprints:
        has_wired = any(p.net for p in f.pads)
        if not f.ref and has_wired:
            raise ValueError(f"{board.path}: a footprint ({f.lib_id or 'no library id'}) has wired pads but no "
                             "reference designator, so its connections would be lost; annotate it")
        if f.ref.startswith("#") and has_wired:
            raise ValueError(f"{board.path}: footprint {f.ref!r} ({f.lib_id or 'no library id'}) has wired pads on a "
                             "'#' reference, so its connections would be lost; annotate it")
        # Unwired board-only / KiCad 5 virtual footprints (fiducials sharing REF**, logos sharing G***) are mechanical only
        if not f.ref or not f.ref.strip() or f.ref.startswith("#") or (("board_only" in f.attrs or "virtual" in f.attrs) and not has_wired):
            continue
        refs.append(f.ref)
        comps[f.ref] = Component(ref=f.ref, value=f.value, footprint=f.lib_id,
                                 fields=dict(f.props), lib="", dnp=f.dnp or value_says_dnp(f.value))
        seen_idx: dict[tuple[str, str], int] = {}
        pin_real_net: dict[str, str] = {}
        wired = {p.number for p in f.pads if p.net and p.number}
        existing_nums = {p.number for p in f.pads if p.number}
        unnum = 0
        for p in f.pads:
            if not p.number:
                if not p.net:
                    continue    # unwired unnumbered pad (mounting hole, paste aperture)
                unnum += 1
                while f"__unnumbered_{unnum}" in existing_nums:
                    unnum += 1
                pnum = f"__unnumbered_{unnum}"
            else:
                if not p.net and p.number in wired:
                    continue    # an unwired copy of a wired pad number (a thermal tab, a paste-only pad) is the same pin
                pnum = p.number
            # An unwired pad has no net on the board. Give it its own one-pin net, named the way KiCad's
            # netlist export does, so pin-level rules (NL005/NL006/NL007/NL009) still see it — including pads
            # marked with a KiCad No-Connect flag (pintype == "no_connect"), matching .net export behaviour.
            net = p.net or f"unconnected-({f.ref}-Pad{pnum})"
            if not p.net and getattr(p, "kind", "") == "np_thru_hole":
                continue
            if p.net and not net.lower().startswith("unconnected-"):
                prev_real = pin_real_net.get(pnum)
                if prev_real is not None and prev_real != net:
                    raise ValueError(
                        f"{board.path}: {f.ref} pad {pnum} appears on conflicting nets {prev_real!r} and {net!r}; "
                        "fix the footprint pad nets before running electrical checks"
                    )
                pin_real_net[pnum] = net
            key = (pnum, net)
            if key in seen_idx:
                # Merge non-empty pinfunction/pintype from duplicate pads of the same pin and net
                idx = seen_idx[key]
                prev = nets[net][idx]
                if (not prev.pinfunction and p.pinfunction) or (not prev.pintype and p.pintype):
                    nets[net][idx] = Node(f.ref, pnum, prev.pinfunction or p.pinfunction, prev.pintype or p.pintype)
                continue
            lst = nets.setdefault(net, [])
            seen_idx[key] = len(lst)
            lst.append(Node(f.ref, pnum, p.pinfunction, p.pintype))
    _check_refs(refs, board.path)
    return Netlist(source=str(board.path), components=comps, nets=nets)


def load(path: str | Path) -> Netlist:
    path = Path(path)
    if path.suffix == ".kicad_pcb":
        return from_board(load_board(path))
    return from_kicad_netlist(path)
