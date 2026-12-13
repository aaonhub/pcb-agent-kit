"""Findings, text/JSON output and exit codes shared by every check.

Exit codes: 0 = no errors, 1 = at least one error finding, 2 = the check could not run.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

SEVERITIES = ("error", "warning", "info")


def _clean_text(s: str) -> str:
    """Escape control characters so crafted strings cannot forge extra report lines or terminal codes."""
    out: list[str] = []
    for ch in s:
        o = ord(ch)
        if ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif o < 0x20 or 0x7F <= o <= 0x9F:
            out.append(f"\\x{o:02x}")
        else:
            out.append(ch)
    return "".join(out)


@dataclass
class Finding:
    rule: str
    severity: str           # error | warning | info
    message: str
    ref: str = ""
    net: str = ""
    hint: str = ""
    data: dict = field(default_factory=dict)

    def __setattr__(self, name: str, value) -> None:
        if name == "severity" and value not in SEVERITIES:
            raise ValueError(f"invalid finding severity {value!r} (expected one of {', '.join(SEVERITIES)})")
        if name in ("rule", "message", "ref", "net", "hint") and not isinstance(value, str):
            raise ValueError(f"finding {name} must be a string, got {type(value).__name__}")
        super().__setattr__(name, value)

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise ValueError(f"invalid finding severity {self.severity!r} (expected one of {', '.join(SEVERITIES)})")

    def line(self) -> str:
        ref = _clean_text(self.ref)
        net = _clean_text(self.net)
        where = " ".join(x for x in (ref, f"[{net}]" if net else "") if x)
        s = f"{self.severity.upper():7} {_clean_text(self.rule):8} {where + ': ' if where else ''}{_clean_text(self.message)}"
        if self.hint:
            s += f"\n                 -> {_clean_text(self.hint)}"
        return s


@dataclass
class Report:
    check: str
    findings: list[Finding] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    sections: dict = field(default_factory=dict)   # extra structured output (plans, tables)
    could_not_run: bool = False                    # the tool behind the check failed: exit 2, never a pass

    def add(self, rule: str, severity: str, message: str, **kw) -> Finding:
        if severity not in SEVERITIES:
            raise ValueError(f"invalid finding severity {severity!r} (expected one of {', '.join(SEVERITIES)})")
        f = Finding(rule, severity, message, **kw)
        self.findings.append(f)
        return f

    def count(self, severity: str) -> int:
        return sum(1 for f in self.findings if f.severity == severity)

    @property
    def exit_code(self) -> int:
        return 2 if self.could_not_run else 1 if self.count("error") else 0

    def to_dict(self) -> dict:
        return {
            "check": self.check,
            "exit_code": self.exit_code,
            "could_not_run": self.could_not_run,
            "errors": self.count("error"),
            "warnings": self.count("warning"),
            "infos": self.count("info"),
            "summary": self.summary,
            "findings": [asdict(f) for f in self.findings],
            **({"sections": self.sections} if self.sections else {}),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False, allow_nan=False)

    def to_text(self, show_info: bool = True) -> str:
        order = {s: i for i, s in enumerate(SEVERITIES)}
        status = f" [COULD NOT RUN, exit {self.exit_code}]" if self.could_not_run else ""
        lines = [f"== pcbkit {_clean_text(self.check)}: {self.count('error')} error(s), "
                 f"{self.count('warning')} warning(s), {self.count('info')} info{status}"]
        for k, v in self.summary.items():
            lines.append(f"   {_clean_text(str(k))}: {_clean_text(str(v))}")
        for f in sorted(self.findings, key=lambda f: (order[f.severity], f.rule, f.ref)):
            if f.severity == "info" and not show_info:
                continue
            lines.append(f.line())
        return "\n".join(lines)
