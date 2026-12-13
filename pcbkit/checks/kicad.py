"""Run KiCad's own ERC and DRC through ``kicad-cli`` and fold the JSON reports into one finding list.

Needs KiCad 8 or 9 (``kicad-cli``). Set ``KICAD_CLI`` to a wrapper (for example a Docker script)
if kicad-cli is not on PATH. Excluded violations are listed separately: every exclusion needs a
written reason in the release sheet.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from .. import sexp
from ..report import Report

# Critical KiCad ERC/DRC rules that must never be silently set to "ignore" or downgraded to "warning" in .kicad_pro.
_CRITICAL_KICAD_RULES = {
    "clearance", "shorting_items", "unconnected_items", "copper_edge_clearance", "hole_clearance",
    "hole_to_hole", "annular_width", "invalid_outline", "net_conflict", "missing_footprint",
    "extra_footprint", "duplicate_footprint", "drill_out_of_range", "microvia_drill_out_of_range",
    "solder_mask_bridge", "isolated_copper", "starved_thermal", "copper_sliver",
    "tracks_crossing", "track_dangling", "via_dangling", "malformed_courtyard", "footprint_symbol_mismatch",
    "schematic_parity", "pin_not_connected", "pin_not_driven", "power_pin_not_driven", "pin_to_pin",
    "no_connect_connected", "lib_symbol_mismatch",
    "multiple_net_names", "label_dangling", "wire_dangling", "unannotated", "duplicate_reference",
}


def kicad_cli() -> list[str] | None:
    env = os.environ.get("KICAD_CLI")
    if env is not None and env != "":
        parts = shlex.split(env)
        if not parts:
            raise ValueError("KICAD_CLI is set to whitespace only")
        return parts
    exe = shutil.which("kicad-cli")
    return [exe] if exe else None


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    except (subprocess.TimeoutExpired, OSError) as e:
        return subprocess.CompletedProcess(cmd, 127, "", f"{type(e).__name__}: {e}")


def _fresh(rpt: Path, p: subprocess.CompletedProcess) -> bool:
    """A report counts only if this run wrote it (into its own temp dir) and the tool did not crash."""
    return rpt.exists() and p.returncode in (0, 5) and rpt.stat().st_size > 0


def _items(v: dict, limit: int | None = 3) -> str:
    items = [i for i in (v.get("items") or []) if isinstance(i, dict)]
    shown = items if limit is None else items[:limit]
    text = "; ".join(str(i.get("description", "")) for i in shown)
    if limit is not None and len(items) > limit:
        text += f" (+{len(items) - limit} more)"
    return text


def _valid_violations(vs) -> bool:
    """True when ``vs`` is a list of violation dicts with non-empty string severity/type/description and valid items."""
    if not isinstance(vs, list):
        return False
    for v in vs:
        if not isinstance(v, dict):
            return False
        for key in ("severity", "type", "description"):
            val = v.get(key)
            if not isinstance(val, str) or not val:
                return False
        items = v.get("items")
        if items is not None:
            if not isinstance(items, list):
                return False
            for i in items:
                if not isinstance(i, dict):
                    return False
                if "description" in i and i["description"] is not None and not isinstance(i["description"], str):
                    return False
    return True


def _valid_unconnected(items) -> bool:
    """True when ``items`` is a list of unconnected-item dicts with valid optional fields."""
    if not isinstance(items, list):
        return False
    for u in items:
        if not isinstance(u, dict):
            return False
        if "description" in u and u["description"] is not None and not isinstance(u["description"], str):
            return False
        if "excluded" in u and not isinstance(u["excluded"], bool):
            return False
        sub = u.get("items")
        if sub is not None and not (isinstance(sub, list) and all(isinstance(i, dict) for i in sub)):
            return False
    return True


def _source_matches(data: dict, target_path: str) -> bool:
    """When a KiCad JSON report carries a ``source`` field, verify its basename matches the checked file."""
    src = data.get("source")
    if src is None:
        return True
    if not isinstance(src, str):
        return False
    src_name = Path(src).name if src.strip() else ""
    if not src_name:
        return True
    return src_name == Path(target_path).name


def _remove_stale(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _fold(r: Report, kind: str, violations: list[dict], group_over: int = 5, force_error: bool = False) -> None:
    """Add one finding per violation. Non-error, non-excluded types with more than ``group_over`` hits become one
    summary line. Exclusions are always listed individually; force_error (PARITY) stays error even if excluded."""
    by_type: dict[tuple, list[dict]] = {}
    for v in violations:
        sev = v.get("severity") if isinstance(v.get("severity"), str) else "error"
        vtype = v.get("type") if isinstance(v.get("type"), str) else "?"
        excl_raw = v.get("excluded", False)
        excluded = (excl_raw is True) or sev == "exclusion"
        by_type.setdefault((f"{kind}:{vtype}", sev, excluded), []).append(v)
    for (rule, sev, excluded), vs in by_type.items():
        unknown_sev = not excluded and sev not in ("error", "warning", "info", "ignore", "action")
        if excluded:
            level = "error" if force_error else "warning"
        elif force_error or sev == "error" or unknown_sev:
            level = "error"
        elif sev in ("warning", "ignore"):
            level = "warning"
        else:
            level = "info"
        prefix = f"[unknown severity {sev!r}] " if unknown_sev else ("[ignored rule] " if (not excluded and sev == "ignore") else "")

        def _fmt(v: dict, full: bool = False) -> str:
            sheet = f"[{v['_sheet']}] " if v.get("_sheet") else ""
            desc = str(v.get("description", ""))
            it = _items(v, limit=None if full else 3) if v.get("items") else ""
            return prefix + sheet + (f"{desc} ({it})" if it else desc)

        msgs = [_fmt(v, full=excluded) for v in vs]
        if level != "error" and not excluded and len(vs) > group_over:
            first_sheet = f"[{vs[0]['_sheet']}] " if vs[0].get("_sheet") else ""
            msgs = [f"{prefix}{first_sheet}{len(vs)} x {vs[0].get('description', '')}; e.g. "
                    + " | ".join(_items(v) for v in vs[:3])]
        for msg in msgs:
            if excluded:
                hint = ("Schematic-to-PCB parity discrepancies cannot be excluded or waived: fix the mismatch and re-run."
                        if force_error else "Every exclusion needs an individual written reason in the release sheet.")
                r.add(rule, level, "EXCLUDED: " + msg, hint=hint)
            else:
                r.add(rule, level, msg)


def _board_zone_state(pcb_path: str) -> tuple[bool | None, int, str]:
    """Return (has_copper_zones | None_on_parse_error, unfilled_copper_zones, error_msg) from .kicad_pcb on disk."""
    try:
        text = Path(pcb_path).read_text(encoding="utf-8")
        root = sexp.parse(text)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        return None, 0, str(e)
    has_zones = False
    unfilled = 0
    for z in sexp.walk(root, "zone"):
        if sexp.child(z, "keepout") is not None:
            continue
        layers_node = sexp.child(z, "layers")
        layers = [x for x in (layers_node[1:] if layers_node else []) if isinstance(x, str)]
        layer_single = sexp.value(z, "layer", "")
        if layer_single:
            layers.append(layer_single)
        cu_layers = [l for l in layers if l.endswith(".Cu")]
        if not cu_layers:
            continue
        has_zones = True
        filled_layers: set[str] = set()
        valid_polys = 0
        for fp in sexp.children(z, "filled_polygon"):
            pts = sexp.child(fp, "pts")
            n_xy = sum(1 for _ in sexp.children(pts, "xy")) if pts is not None else 0
            if n_xy >= 3:
                valid_polys += 1
                fl = sexp.value(fp, "layer", "")
                if fl:
                    filled_layers.add(fl)
        if valid_polys == 0:
            unfilled += 1
            continue
        req_layers: set[str] = set()
        for l in cu_layers:
            if l == "F&B.Cu":
                req_layers.update(("F.Cu", "B.Cu"))
            elif "*" not in l and "&" not in l:
                req_layers.add(l)
        if req_layers and filled_layers and not req_layers.issubset(filled_layers):
            unfilled += 1
    return has_zones, unfilled, ""


def _audit_project_rules(r: Report, ref_path: str, check_erc: bool = True, check_drc: bool = True) -> str:
    """Audit sibling .kicad_pro for critical rules set to 'ignore' or 'warning' and check for .kicad_dru custom rules."""
    pro = Path(ref_path).with_suffix(".kicad_pro")
    dru = Path(ref_path).with_suffix(".kicad_dru")
    if check_drc and dru.exists():
        try:
            dru_text = dru.read_text(encoding="utf-8")
            # Strip comments/version boilerplate to see if custom rules exist.
            if "(rule " in dru_text or "(rule\n" in dru_text or "(rule\t" in dru_text:
                r.add("KC005", "warning", f"custom DRC rules file {dru.name} is present and not audited by pcbkit",
                      hint="Review .kicad_dru rules to verify they do not relax clearance, annular ring or drill limits below fab capability.")
        except (OSError, UnicodeDecodeError) as e:
            r.add("KC005", "error", f"could not read KiCad custom rules file {dru.name}: {e}",
                  hint="Verify .kicad_dru is readable and does not relax fabrication constraints.")
    if not pro.exists():
        return "none"
    try:
        data = json.loads(pro.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as e:
        r.add("KC005", "error", f"could not read KiCad project file {pro.name}: {e}",
              hint="Verify ERC/DRC rule severities in KiCad project settings.")
        return str(pro)
    if not isinstance(data, dict):
        r.add("KC005", "error", f"KiCad project file {pro.name} has a non-object JSON root; rule severities could not be verified",
              hint="Fix or regenerate the .kicad_pro file before release.")
        return str(pro)
    ignored: list[tuple[str, str]] = []
    downgraded: list[tuple[str, str]] = []
    malformed: list[str] = []
    if check_erc and "erc" in data and data["erc"] is not None:
        if not isinstance(data["erc"], dict):
            malformed.append("erc")
        elif "rule_severities" in data["erc"] and data["erc"]["rule_severities"] is not None:
            erc_sevs = data["erc"]["rule_severities"]
            if not isinstance(erc_sevs, dict):
                malformed.append("erc.rule_severities")
            else:
                for k, v in sorted(erc_sevs.items()):
                    if not isinstance(v, str):
                        malformed.append(f"ERC:{k}")
                    elif v == "ignore":
                        ignored.append(("ERC", str(k)))
                    elif v == "warning" and str(k) in _CRITICAL_KICAD_RULES:
                        downgraded.append(("ERC", str(k)))
    if check_drc and "board" in data and data["board"] is not None:
        board_cfg = data["board"]
        if not isinstance(board_cfg, dict):
            malformed.append("board")
        elif "design_settings" in board_cfg and board_cfg["design_settings"] is not None:
            ds = board_cfg["design_settings"]
            if not isinstance(ds, dict):
                malformed.append("board.design_settings")
            elif "rule_severities" in ds and ds["rule_severities"] is not None:
                drc_sevs = ds["rule_severities"]
                if not isinstance(drc_sevs, dict):
                    malformed.append("board.design_settings.rule_severities")
                else:
                    for k, v in sorted(drc_sevs.items()):
                        if not isinstance(v, str):
                            malformed.append(f"DRC:{k}")
                        elif v == "ignore":
                            ignored.append(("DRC", str(k)))
                        elif v == "warning" and str(k) in _CRITICAL_KICAD_RULES:
                            downgraded.append(("DRC", str(k)))
    if malformed:
        r.add("KC005", "error", f"{pro.name} has malformed rule_severities structure ({', '.join(malformed[:6])})",
              hint="Fix the .kicad_pro rule_severities section so critical ERC/DRC severities can be verified.")
    if ignored:
        crit = [f"{kind}:{name}" for kind, name in ignored if name in _CRITICAL_KICAD_RULES]
        other = [f"{kind}:{name}" for kind, name in ignored if name not in _CRITICAL_KICAD_RULES]
        if crit:
            r.add("KC005", "error", f"{pro.name} sets critical ERC/DRC rule(s) to 'ignore': {', '.join(crit)}",
                  hint="Restore error severity for critical connectivity/clearance rules in KiCad project settings.")
        if other:
            r.add("KC005", "warning", f"{pro.name} sets ERC/DRC rule(s) to 'ignore': {', '.join(other)}",
                  hint="Document any intentionally ignored KiCad rules in the release sheet.")
    if downgraded:
        dg = [f"{kind}:{name}" for kind, name in downgraded]
        r.add("KC005", "error", f"{pro.name} downgrades critical ERC/DRC rule(s) to 'warning': {', '.join(dg)}",
              hint="Restore error severity for critical connectivity/clearance rules so shorts and clearance faults fail the gate.")
    return str(pro)


def _report(rpt: Path, key: str) -> dict | None:
    """The parsed report, or None if it is not a JSON object with a ``key`` list (a truncated or foreign file)."""
    try:
        data = json.loads(rpt.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get(key), list):
        return None
    return data


def run(sch: str | None, pcb: str | None, out_dir: str = "review") -> Report:
    r = Report("kicad")
    if not sch and not pcb:
        r.could_not_run = True
        r.add("KC000", "error", "nothing to check: pass --sch and/or --pcb")
        return r
    try:
        cli = kicad_cli()
    except ValueError as e:
        r.could_not_run = True
        r.add("KC000", "error", f"invalid KICAD_CLI: {e}", hint="Set KICAD_CLI to a valid command or unset it.")
        return r
    if cli is None:
        r.could_not_run = True
        r.add("KC000", "error", "kicad-cli not found", hint="Install KiCad 8/9 or set KICAD_CLI to a wrapper command.")
        return r
    out = Path(out_dir)
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        r.could_not_run = True
        r.add("KC000", "error", f"cannot create output directory {out_dir}: {e}")
        return r
    r.summary["kicad_cli"] = " ".join(cli)
    ver = _run(cli + ["version"])
    r.summary["kicad_version"] = ver.stdout.strip() or ver.stderr.strip()
    if ver.returncode != 0:
        r.could_not_run = True
        r.add("KC000", "error", f"kicad-cli does not run: {ver.stderr.strip()[-300:]}")
        return r
    # Audit sibling .kicad_pro (both board and schematic if they belong to different projects).
    primary_ref = pcb or sch
    r.summary["project_file"] = _audit_project_rules(r, primary_ref, check_erc=True, check_drc=bool(pcb))
    if sch and pcb:
        pcb_pro = Path(pcb).resolve().with_suffix(".kicad_pro")
        sch_pro = Path(sch).resolve().with_suffix(".kicad_pro")
        if sch_pro != pcb_pro:
            r.summary["sch_project_file"] = _audit_project_rules(r, sch, check_erc=True, check_drc=False)
    # Refill zones before DRC where this kicad-cli can (stale zone fills hide clearance errors).
    refill = False
    has_zones: bool | None = False
    unfilled_zones = 0
    if pcb:
        has_zones, unfilled_zones, zone_err = _board_zone_state(pcb)
        help_p = _run(cli + ["pcb", "drc", "--help"])
        refill = help_p.returncode == 0 and "--refill-zones" in help_p.stdout
        r.summary["zones_refilled"] = False
        if has_zones is None:
            r.add("KC004", "error",
                  f"could not parse {Path(pcb).name} to inspect saved copper zone fills on disk: {zone_err}",
                  hint="Fix or save a valid .kicad_pcb file so copper zone fills on disk can be verified.")
        if not refill:
            r.add("KC004", "error" if (has_zones is None or has_zones) else "warning",
                  "kicad-cli DRC does not support --refill-zones (or capability probe failed): zones were not refilled before DRC",
                  hint="Refill all zones in KiCad (B key) and save before running DRC; stale zone fills hide clearance errors.")
        elif unfilled_zones:
            r.add("KC004", "error",
                  f"{unfilled_zones} copper zone(s) in {Path(pcb).name} have missing or incomplete saved fill on disk (--refill-zones refills in memory only)",
                  hint="Open the board in KiCad, refill all zones (B key) and save before plotting Gerbers.")
    # kicad-cli --schematic-parity always uses the schematic next to the board with the same name
    parity = bool(sch and pcb and Path(sch).resolve() == Path(pcb).resolve().with_suffix(".kicad_sch"))
    if pcb:
        r.summary["schematic_parity_checked"] = False
    if sch and pcb and not parity:
        r.add("KC003", "error", "schematic is not the board's own project schematic (same folder, same name): "
              "schematic parity was not checked",
              hint="Pass the .kicad_sch that sits next to the .kicad_pcb so DRC checks schematic-to-PCB parity.")
    elif pcb and not sch:
        r.add("KC003", "warning", "no schematic given (--sch): schematic parity was not checked",
              hint="Pass --sch <board.kicad_sch> alongside --pcb to verify schematic-to-PCB parity.")
    try:
        tmp_ctx = tempfile.TemporaryDirectory(dir=out, prefix=".kicad-run-")
    except OSError as e:
        r.could_not_run = True
        r.add("KC000", "error", f"cannot create temporary directory in {out_dir}: {e}")
        return r
    with tmp_ctx as tmp_dir:
        tmp_out = Path(tmp_dir)
        if sch:
            tmp_rpt = tmp_out / "erc.json"
            final_rpt = out / "erc.json"
            p = _run(cli + ["sch", "erc", "--format", "json", "--severity-all", "--units", "mm",
                            "--output", str(tmp_rpt), sch])
            if not _fresh(tmp_rpt, p):
                _remove_stale(final_rpt)
                r.could_not_run = True
                r.add("KC001", "error", f"ERC did not run (exit {p.returncode}): {p.stderr.strip()[-400:]}")
            else:
                data = _report(tmp_rpt, "sheets")
                bad_erc = (
                    data is None
                    or not data["sheets"]
                    or not _source_matches(data, sch)
                    or not all(isinstance(s, dict) and _valid_violations(s.get("violations")) for s in data["sheets"])
                )
                if bad_erc:
                    _remove_stale(final_rpt)
                    r.could_not_run = True
                    r.add("KC001", "error", f"ERC report {final_rpt} is missing sheets, mismatched source, or has malformed violation entries")
                else:
                    viol = []
                    for s in data["sheets"]:
                        sp = s.get("path", "") if isinstance(s.get("path"), str) else ""
                        for v in s["violations"]:
                            viol.append({**v, "_sheet": sp} if sp else v)
                    if p.returncode == 5 and not viol:
                        _remove_stale(final_rpt)
                        r.could_not_run = True
                        r.add("KC001", "error", f"ERC exited 5 (violations) but report {final_rpt} contains zero violations")
                    else:
                        _fold(r, "ERC", viol)
                        try:
                            os.replace(tmp_rpt, final_rpt)
                        except OSError as e:
                            r.could_not_run = True
                            r.add("KC000", "error", f"cannot write {final_rpt}: {e}")
                            return r
                        r.summary["erc_report"] = str(final_rpt)
        if pcb:
            tmp_rpt = tmp_out / "drc.json"
            final_rpt = out / "drc.json"
            p = _run(cli + ["pcb", "drc", "--format", "json", "--severity-all", "--units", "mm",
                            "--all-track-errors", *(["--schematic-parity"] if parity else []),
                            *(["--refill-zones"] if refill else []),
                            "--output", str(tmp_rpt), pcb])
            if not _fresh(tmp_rpt, p):
                _remove_stale(final_rpt)
                r.could_not_run = True
                r.add("KC002", "error", f"DRC did not run (exit {p.returncode}): {p.stderr.strip()[-400:]}")
            else:
                data = _report(tmp_rpt, "violations")
                bad_drc = (
                    data is None
                    or not _source_matches(data, pcb)
                    or not _valid_violations(data.get("violations"))
                    or not _valid_unconnected(data.get("unconnected_items"))
                    or (parity and not _valid_violations(data.get("schematic_parity")))
                    or ("schematic_parity" in data and not _valid_violations(data.get("schematic_parity")))
                )
                if bad_drc:
                    _remove_stale(final_rpt)
                    r.could_not_run = True
                    r.add("KC002", "error", f"DRC report {final_rpt} is missing required sections, mismatched source, or has malformed entries")
                    return r
                total_drc_items = (
                    len(data["violations"])
                    + len(data["unconnected_items"])
                    + len(data.get("schematic_parity", []))
                )
                if p.returncode == 5 and total_drc_items == 0:
                    _remove_stale(final_rpt)
                    r.could_not_run = True
                    r.add("KC002", "error", f"DRC exited 5 (violations) but report {final_rpt} contains zero findings")
                    return r
                # Verify saved on-disk zone fills when --refill-zones is used on a board with filled copper zones.
                if refill and has_zones is True and unfilled_zones == 0:
                    saved_rpt = tmp_out / "drc_saved.json"
                    ps = _run(cli + ["pcb", "drc", "--format", "json", "--severity-all", "--units", "mm",
                                     "--all-track-errors", "--output", str(saved_rpt), pcb])
                    saved_data = _report(saved_rpt, "violations") if _fresh(saved_rpt, ps) else None
                    if (saved_data is None or not _source_matches(saved_data, pcb)
                            or not _valid_violations(saved_data.get("violations"))
                            or not _valid_unconnected(saved_data.get("unconnected_items"))):
                        r.add("KC004", "error",
                              f"could not verify saved on-disk zone fills in {Path(pcb).name} (saved-fill DRC failed)",
                              hint="Open the board in KiCad, refill all zones (B key) and save before plotting Gerbers.")
                    else:
                        def _sig(vs: list[dict]) -> dict[tuple[str, str, str], int]:
                            c: dict[tuple[str, str, str], int] = {}
                            for v in vs:
                                if v.get("excluded") is True or v.get("severity") == "exclusion":
                                    continue
                                key = (v.get("type", ""), v.get("severity", ""), v.get("description", ""))
                                c[key] = c.get(key, 0) + 1
                            return c
                        ref_sigs = _sig(data["violations"])
                        sav_sigs = _sig(saved_data["violations"])
                        extra_saved = [
                            f"{t}:{sev} ({cnt - ref_sigs.get((t, sev, d), 0)}x)"
                            for (t, sev, d), cnt in sorted(sav_sigs.items())
                            if cnt > ref_sigs.get((t, sev, d), 0)
                        ]
                        sav_unconn = len([u for u in saved_data["unconnected_items"] if u.get("excluded") is not True])
                        ref_unconn = len([u for u in data["unconnected_items"] if u.get("excluded") is not True])
                        if extra_saved or sav_unconn > ref_unconn:
                            detail = ", ".join(extra_saved[:5])
                            if sav_unconn > ref_unconn:
                                detail = (detail + "; " if detail else "") + f"{sav_unconn - ref_unconn} extra unconnected item(s)"
                            r.add("KC004", "error",
                                  f"saved on-disk copper zone fills in {Path(pcb).name} are stale and introduce DRC violation(s) not seen after --refill-zones: {detail}",
                                  hint="Open the board in KiCad, refill all zones (B key) and save before plotting Gerbers.")
                _fold(r, "DRC", data["violations"])
                unconnected = [u for u in data["unconnected_items"] if u.get("excluded") is not True]
                excl_unconnected = [u for u in data["unconnected_items"] if u.get("excluded") is True]
                if unconnected:
                    r.add("DRC:unconnected", "error", f"{len(unconnected)} unrouted connection(s)",
                          hint="A board with unrouted pads is not ready for fabrication.")
                for u in excl_unconnected:
                    desc = u.get("description") or "unrouted connection"
                    it = _items(u, limit=None) if u.get("items") else ""
                    r.add("DRC:unconnected", "warning", f"EXCLUDED: {desc}" + (f" ({it})" if it else ""),
                          hint="Every exclusion needs an individual written reason in the release sheet.")
                _fold(r, "PARITY", data.get("schematic_parity", []), force_error=True)
                try:
                    os.replace(tmp_rpt, final_rpt)
                except OSError as e:
                    r.could_not_run = True
                    r.add("KC000", "error", f"cannot write {final_rpt}: {e}")
                    return r
                r.summary["zones_refilled"] = refill
                r.summary["schematic_parity_checked"] = parity
                r.summary["drc_report"] = str(final_rpt)
    return r
