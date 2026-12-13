"""Lint a written assembly / bring-up guide (Markdown or text) for missing or mis-ordered safety gates.

This catches common omissions and ordering errors (for example mechanical touch-up before cold short
checks, or connecting a battery without checking polarity and protection in the same step).
It is a heuristic natural-language screen, not proof that every step's wording, numeric limits, or
multi-step procedure is electrically complete.
"""
from __future__ import annotations

import re
from pathlib import Path

from ..report import Report

TOPICS = {
    "esd": (r"\bESD[- ]?(?:mat|strap|wrist|bench|ground\w*|safe|glove|handling|precaution|workstation|footwear)\b|"
            r"\bgrounded\s+(?:dissipative\s+)?(?:ESD[- ]?(?:safe\s+)?)?(?:mat|wrist ?strap)\b|wrist ?strap|"
            r"anti-?static\s+(?:mat|strap|wrist|bench|workstation|glove|coat|footwear|pad)"),
    "bare_short": (r"\bmeasur\w*|\bmeter\b|\bDMM\b|\bcheck\w*|\btest\w*|\bprobe\w*|\bbuzz\w*|\bcontinuity\b",
                   r"\bbare\b[^.;\n]{0,60}(?:short|\bGND\b|ground|continuity|rail|return)|"
                   r"(?:short|\bGND\b|ground|continuity|rail|return)[^.;\n]{0,60}\bbare\b"),
    "paste": r"solder paste|stencil print|squeegee|paste print|print(?:ing)? (?:the )?paste|apply paste",
    "assemble": (r"pick.and.place|place (?:the |all )?(?:parts|components)|hand.?solder|"
                 r"solder (?:the |each |every )?(?:part|joint|pad|component)s?|"
                 r"\bsolder(?:ing)?\s+[A-Z]{1,4}\d+\b|stencil"),
    "place": r"\bplace\b|placement|tweezers|pick.and.place",
    "polarity_sweep": (r"\b(?:check|verify|confirm|inspect|sweep|match|photo\w*|mark|orient)\w*[^.;\n]{0,60}(?:polarity|pin.?1|cathode)|"
                       r"(?:polarity|pin.?1|cathode)[^.;\n]{0,30}\b(?:sweep|check|verif\w*|inspect\w*|confirm\w*)"),
    "reflow": (r"(?<!pre-)\breflow(?![- ](?:state|passes))(?!(?:\s+pass(?:es)?\s+limit))|"
               r"hot ?plate|hot air|(?<!bake )(?<!baking )(?<!drying )(?<!food )(?<!non-food )(?<!not )\boven\b"),
    "inspect": r"inspect|microscope|magnif|loupe",
    "short_gnd": (r"\bshort\s+check\b|"
                  r"(?:check|measur\w*|meter|test\w*|probe\w*|expect\s+no|no)\s+[^.;\n]{0,35}short[^.;\n]{0,35}(?:GND|ground)|"
                  r"(?:GND|ground)[^.;\n]{0,35}short\s+check|"
                  r"continuity[^.;\n]{0,40}(?:GND|ground)|"
                  r"(?:BLACK|RED)\s+on\s+(?:GND|ground)[^.\n]{0,60}(?:RED|BLACK)\s+on\s+(?:the\s+)?rail|"
                  r"(?:measur\w*|meter|check\w*|probe\w*|test\w*|short\s+check)[^.;\n]{0,50}(?:rail|VBUS|\+\d+V\d*)[^.;\n]{0,35}to (?:GND|ground)|"
                  r"\b(?:each|every|all)\s+rail(?:s)?\s+to\s+(?:GND|ground)"),
    "rail_rail": (r"rail[- ]to[- ]rail(?!\s+(?:op[- ]?amp|amplifier|output|input|swing|CMOS|buffer|ADC|DAC))|"
                  r"between (?:every |each )?(?:higher|power) rail|rail isolation|"
                  r"each rail to (?:every|each) other rail|each pair of (?:distinct )?rails"),
    # (action, target): both must sit in the same affirmative clause (see _pair).
    "feedback": (r"\bmeasur\w*|\bmeter\b|\bDMM\b|\breads?\b|\bprobe\w*|\bbuzz\w*",
                 r"feedback|(?<![A-Za-z])FB(?![A-Za-z])|divider|\bADJ\b"),
    # freeze spray and IPA evaporation are not offered: many sprays are flammable on a powered board
    "localize": r"thermal camera|IR camera|kelvin|milli.?ohm|inject",
    "mechanical": (r"shell stake|\bstake|through.hole (?:tab|connector|header|part)|mechanical (?:tab|anchor)|touch.?up|"
                   r"\bsolder\w* (?:\w+ ){0,3}(?:connector|header|wire|harness|pin)"),
    # an action, not a bare equipment name ("Tools: DMM, bench PSU" powers nothing); a cell or a host port counts
    "power": (r"apply(?:ing)?\s+(?:power|voltage|[+-]?\d+(?:\.\d+)?\s*(?:m?V|volts?)|(?:the\s+)?(?:bench\s+|lab\s+)?(?:PSU|supply|power supply))|"
              r"(?<!power )\bsupply(?:ing)?\s+[+-]?\d+(?:\.\d+)?\s*(?:m?V|volts?)|"
              r"power(?:ing)?\s+(?:it|the board|the PCB|the unit)\s+(?:up|on|from|with|via)|"
              r"power(?:ing)?\s+(?:up|on)|first power|smoke test|"
              r"\benergi[sz](?:e|ing)\b|bring(?:ing)? up power|"
              r"\bplug(?:ging)? (?:in )?(?:a |the |your )?(?:USB(?:-[A-Z])?(?:\s+cable)?|\d+\s*V\s+wall\s+adapter|wall\s+adapter|barrel\s+jack)|"
              r"\bconnect(?:ing)? (?:a |the |your )?(?:USB(?:-[A-Z])?(?:\s+cable)?|barrel\s+jack|wall\s+adapter)|"
              r"\bconnect(?:ing)? (?:the |a )?(?:bench |lab )?(?:PSU|power supply|supply)\s+to\s+(?:V(?:IN|BUS|BAT)|TP_|the (?:board|PCB|unit)|J\d+|input)|"
              r"(?<!back-)(?<!back )\bfeed(?:ing)?\s+(?:V(?:IN|BUS|BAT)|the (?:board|PCB|unit|battery connector))\s+(?:from|with)\s+(?:the |a )?(?:bench |lab )?(?:PSU|supply|power supply)|"
              r"(?:switch|turn)(?:ing)? on (?:the )?(?:(?:bench |lab )?(?:PSU|supply|power supply)\s+output|(?:bench |lab )?(?:PSU|supply|power supply)|output|board|unit)|"
              r"(?:switch|turn)(?:ing)? (?:the )?(?:(?:bench |lab )?(?:PSU|supply|power supply)\s+output|(?:bench |lab )?(?:PSU|supply|power supply)|output|board|unit) on|"
              r"enabl(?:e|ing) (?:the )?(?:PSU |supply )?(?:output|supply)|press(?:ing)?\s+OUTPUT|"
              r"\bplug(?:ging)? (?:\w+ ){0,3}into (?:a |the |your )?(?:laptop|computer|PC|host|charger|USB)|"
              r"\b(?:connect|plug|fit|insert|attach)(?:g?ing)? (?:in )?(?:the |a |your |real )?(?:LiPo |Li-?ion )?(?:battery|cell|LiPo)\b"),
    "current_limit": r"current.?limit|\bCC\b limit|constant.current|current-limited|\d+(?:\.\d+)?\s*m?A\s+limit\b",
    "battery": r"\bLiPo\b|\bbattery\b|\bcell\b|Li-?ion",
    "coating": r"conformal|\bcoat(?:ing|ed)?\b(?! of paste)",
    "clean": (r"\bclean(?!liness)\w*|\bwash\w*|\bscrub\w*|\brins\w*|\bwip(?:e|ed|ing)\b|\bbrush\w*|\bflush\w*",
              r"\bIPA\b|isopropyl|\bflux\b|solvent|ultrasonic|flux remover"),
    "log": r"(?<!boot )\blog\b|record (?:every|the|all)|lab record|first.article",
    "regulator": r"regulator|buck|boost|LDO|(?<!UART )(?<!serial )(?<!USB-to-UART )(?<!level )(?<!logic )(?<!protocol )\bconverter\b|\bPMIC\b|\bswitcher\b|DC-?DC|step-?(?:down|up)",
}


def split_steps(text: str) -> list[str]:
    """Split a guide into steps: headings, numbered items (`1.`, `1)`, `Step 1`) and column-0 bullets.
    A heading is a step of its own: prose under it starts a new step, so it is judged as prose, not as a heading.
    Fenced code blocks (``` or ~~~) stay attached to the step that contains them."""
    start = re.compile(r"\s*(?:#{1,6}\s|\d+[.)]\s|(?i:step)\s+\d+)|[-*+]\s")
    parts: list[list[str]] = []
    after_heading = True
    in_fence = False
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            if not parts or after_heading:
                parts.append([])
            parts[-1].append(line)
            in_fence = not in_fence
            after_heading = False
            continue
        if in_fence:
            parts[-1].append(line)
            continue
        if not line.strip():
            if parts:
                parts[-1].append(line)
            continue
        if after_heading or start.match(line) or not parts:
            parts.append([])
        parts[-1].append(line)
        after_heading = stripped.startswith("#")
    return [s for s in ("\n".join(p).strip() for p in parts) if s]


NEGATED = re.compile(
    r"\b(?:do not|don['’]t|does not|doesn['’]t|is not|isn['’]t|are not|aren['’]t|never|cannot|can['’]t|can not|"
    r"must not|mustn['’]t|should not|shouldn['’]t|need not|needn['’]t|will not|won['’]t|"
    r"not before|(?<!to )avoid|skip(?:ping)?|omit(?:ting)?|bypass(?:ing)?|"
    r"(?<!with )no(?!\s+(?:battery|cell|load|cable|USB|debugger|power|source|voltage|charger|input|stress|real|other|short(?!(?:-to-GND)?\s*(?:check|test|measur)))))\b",
    re.I,
)
WITHOUT_LOCAL = re.compile(
    r"\bwithout\s+(?!(?:a\s+|an\s+|the\s+|any\s+)?(?:battery|cell|load|cable|USB|debugger|power|source|voltage|charger|input|stress|touching|force)\b)[^,;.\n]*$",
    re.I,
)
TRAILING_NEG = re.compile(
    r"^[^,.;:\n]{0,35}\b(?:is|are|can be|may be)\s+(?:not\s+(?:required|needed|necessary|checked|measured|verified)|optional|skipped|omitted|unnecessary)\b",
    re.I,
)

_SENT_SPLIT = re.compile(
    r"(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\bvs\.)(?<!\betc\.)(?<!\bfig\.)(?<!\brev\.)(?<!\bapprox\.)(?<=[.!?])\s+"
    r"|\n(?=\s*(?:[-*+]|\d+[.)]|#{1,6}\s))"
    r"|\n\s*\n"
)


def sentences(step: str) -> list[str]:
    return [x.strip() for x in _SENT_SPLIT.split(step) if x.strip()]


def _sent_spans(step: str) -> list[tuple[int, str]]:
    """List of (start_offset, sentence_text) preserving positions inside ``step``."""
    out: list[tuple[int, str]] = []
    pos = 0
    for m in _SENT_SPLIT.finditer(step):
        seg = step[pos:m.start()]
        if seg.strip():
            lead = len(seg) - len(seg.lstrip())
            out.append((pos + lead, seg.strip()))
        pos = m.end()
    tail = step[pos:]
    if tail.strip():
        lead = len(tail) - len(tail.lstrip())
        out.append((pos + lead, tail.strip()))
    return out


def mentions(step: str, topic: str, affirmative: bool = False) -> bool:
    pats = TOPICS[topic]
    if topic in PAIRED:
        return _pair(step, *pats)
    pats = pats if isinstance(pats, tuple) else (pats,)
    if not all(re.search(p, step, re.I) for p in pats):
        return False
    if not affirmative:
        return True
    return any(_affirmed(pats[0], x) for x in sentences(step))


PAIRED = {"feedback", "clean", "bare_short"}
BEFORE = re.compile(r"\b(?:before|until|prior to|ahead of)\s+(?:\w+\s+){0,3}$", re.I)
ORDERING = re.compile(r"\b(?:before|until|prior to|after|ahead of)\s+(?:\w+\s+){0,3}$", re.I)


# A negation reaches forward over a comma list ("Never solder wires, plug a cell or ...") and across
# parenthetical qualifiers ("Never (even briefly) connect..."), but not past a clause break or an "If ...," lead.
CLAUSE = re.compile(r"[;:\u2014]|\s-\s|,?\s+(?:and|but|then)\b", re.I)
_COND_LEAD = re.compile(r"^\s*(?:if|when|once|to\s+avoid)\b[^.;\n]{0,80},\s*", re.I)


def _affirmed_pos(pattern: str, sentence: str, ordering=ORDERING):
    """First match of pattern that is not negated (and, if `ordering`, not a before/after milestone), else None."""
    for m in re.finditer(pattern, sentence, re.I):
        before = sentence[:m.start()]
        cuts = [c.end() for c in CLAUSE.finditer(before)]
        clause = before[cuts[-1]:] if cuts else before
        # An "If no fault is seen, ..." or "To avoid damage, ..." lead does not negate the main clause after the comma.
        cm_lead = _COND_LEAD.match(clause)
        if cm_lead:
            clause = clause[cm_lead.end():]
        if (NEGATED.search(clause) or WITHOUT_LOCAL.search(clause)
                or re.search(r"^\s*not\s+(?:checking|measuring|verifying|using|connecting)\b", clause, re.I)
                or (ordering and ordering.search(clause))):
            continue
        after = sentence[m.end():]
        if TRAILING_NEG.search(after):
            continue
        return m
    return None


PAIR_CLAUSE = re.compile(r"[;\u2014]|\s-\s|,?\s+(?:and|but|then)\b", re.I)


def _pair_pos(step: str, action: str, target: str) -> int | None:
    """Character offset of an affirmative action word and its un-negated target in the same clause, else None."""
    for s_off, s in _sent_spans(step):
        c_off = 0
        for cm in re.finditer(PAIR_CLAUSE.pattern, s, re.I):
            clause = s[c_off:cm.start()]
            pos = _clause_pair_pos(clause, action, target)
            if pos is not None:
                return s_off + c_off + pos
            c_off = cm.end()
        clause = s[c_off:]
        pos = _clause_pair_pos(clause, action, target)
        if pos is not None:
            return s_off + c_off + pos
    return None


def _clause_pair_pos(clause: str, action: str, target: str) -> int | None:
    for m in re.finditer(action, clause, re.I):
        before = clause[:m.start()]
        if NEGATED.search(before) or WITHOUT_LOCAL.search(before) or ORDERING.search(before):
            continue
        if TRAILING_NEG.search(clause[m.end():]):
            continue
        for tm in re.finditer(target, clause, re.I):
            t_before = clause[:tm.start()]
            if (NEGATED.search(t_before) or WITHOUT_LOCAL.search(t_before)
                    or re.search(r"\bnot\s+(?:the\s+|a\s+|any\s+)?$", t_before, re.I)):
                continue
            if tm.start() >= m.end() and re.search(r",\s*not\b|\bnot\b", clause[m.end():tm.start()], re.I):
                continue
            if TRAILING_NEG.search(clause[tm.end():]):
                continue
            return m.start()
    return None


def _pair(step: str, action: str, target: str) -> bool:
    """An affirmative action word and its target in the same clause ("Measure the divider", not
    "Inspect the divider. Measure the case width." and not "Measure the rails, not the feedback divider")."""
    return _pair_pos(step, action, target) is not None


def _affirmed(pattern: str, sentence: str, ordering=ORDERING) -> bool:
    """True if the sentence asks for the action, rather than forbidding it or naming it as a later milestone.
    Only the words before the match, in its own clause, count: 'Connect the cell, and do not leave it' still
    connects the cell, and 'Measure each rail to GND, confirming no short' still measures."""
    return _affirmed_pos(pattern, sentence, ordering) is not None


def _topic_pos(step: str, topic: str, affirmative: bool = True) -> int | None:
    """Character offset of the first match of ``topic`` inside ``step`` (or None)."""
    pats = TOPICS[topic]
    if topic in PAIRED:
        return _pair_pos(step, *pats)
    pats = pats if isinstance(pats, tuple) else (pats,)
    if not all(re.search(p, step, re.I) for p in pats):
        return None
    if not affirmative:
        m = re.search(pats[0], step, re.I)
        return m.start() if m else None
    for s_off, s in _sent_spans(step):
        m = _affirmed_pos(pats[0], s)
        if m:
            return s_off + m.start()
    return None


def step_lead(line: str) -> str:
    """The part of a step that says what it does: its **bold lead**, else its first sentence."""
    line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line)
    bold = re.match(r"\*\*(.+?)\*\*", line)
    return bold.group(1) if bold else re.split(r"(?<=[.:;])\s", line, maxsplit=1)[0]


def first(steps: list[str], topic: str, start: int = 0, affirmative: bool = False) -> int | None:
    for i in range(start, len(steps)):
        if affirmative and steps[i].lstrip().startswith("#"):
            continue  # a heading names a phase; it does not perform the action
        if mentions(steps[i], topic, affirmative):
            return i
    return None


CONNECT = (r"\b(?:plug(?:ging)?(?: it)? in|plug(?:ging)?\s+(?:into|the|it|a|an|your|battery|cell)|connect(?:ing)?|"
           r"attach(?:ing)?|insert(?:ing)?|install(?:ing)?|mate|mating)\b"
           r"|\bfit(?:ting)?\s+(?:the|a|an|your|real|each|battery|cell)\b"
           r"|\bsolder(?:ing)?\s+(?:\w+\s+){0,3}(?:battery|cell|LiPo|leads?|wires?)\b")
PRONOUN_CONNECT = r"\b(?:plug(?:ging)?\s+it\s+in|plug(?:ging)?\s+it\s+into|(?:connect|attach|insert|install|mate|fit)(?:g?ing)?\s+it)\b"
POLARITY = (r"(?:check|verify|confirm|test|meter|measur|dmm[- ]?verif)\w*[^.;\n]{0,55}"
            r"(?:polarity|\+ ?(?:and|/|vs\.?) ?[-−]|red ?(?:and|/|vs\.?) ?black|pinout|minus pin|"
            r"positive (?:and|/) negative|positive signed voltage)|"
            r"(?:with\s+)?(?:the\s+)?(?:plug\s+|cell\s+|battery\s+|lead\s+|connector\s+|JST\s+|VBAT\s+|BAT\s+)?polarity\s+"
            r"(?:checked|verified|confirmed|metered|tested)")
UNRELATED_POL_OBJ = re.compile(r"\b(?:diode|LED|capacitor|cap|resistor|IC|MCU|regulator)\b", re.I)
BAT_POL_OBJ = re.compile(r"\b(?:V?BAT|battery|cell|LiPo|plug|JST|lead|connector|terminal|harness|pack)\b", re.I)
SUPPLY = r"bench (?:PSU|supply|power supply)|\bPSU\b|lab supply|power supply"
BAT_TARGET = r"\bV?BAT\b|\bVBAT\b|\bbattery (?:connector|pads?|terminals?|input|header|port)|\bJ_?BAT\b|\bbattery\b"
# "power", "supply" and "feed" are verbs here only: not "cut power", "back-feeds", or "the bench supply"
SUPPLY_VERB = (r"\b(?:connect(?:s|ing)?(?!or)|attach(?:es|ing)?|appl(?:y|ies|ying)|(?<!back-)(?<!back )feed(?:s|ing)?|clip(?:s|ping)?|wir(?:e|es|ing)|substitut(?:e|es|ing)|inject(?:s|ing)?|hook(?:s|ing)?|solder(?:s|ing)?|"
               r"plug(?:s|ging)?(?!\s+(?:polarity|in\s+mating))|insert(?:s|ing)?|fit(?:s|ting)?)\b|"
               r"(?<!cut )(?<!kill )(?<!remove )(?<!the )(?<!no )\bpower(?:s|ed|ing)?\b(?!\s+(?:off|down|supply|source|rail))|"
               r"(?<!bench )(?<!lab )(?<!power )(?<!the )(?<!a )\bsuppl(?:y|ies|ied|ying)\b")
SUPPLY_PHYS_OFF = re.compile(
    r"\b(?:disconnect|unplug|remove)\w*[^.;\n]{0,45}"
    r"(?:bench\s+(?:PSU|supply|power supply)|\bPSU\b|lab supply|power supply|\bit\b)|"
    r"(?:bench\s+(?:PSU|supply|power supply)|\bPSU\b|lab supply|power supply)[^.;\n]{0,30}\b(?:disconnected|unplugged|removed)\b",
    re.I,
)
SUPPLY_OFF = re.compile(
    r"\b(?:disconnect|unplug|remove|turn(?:ing)?\s+(?:the\s+)?(?:bench\s+|lab\s+)?(?:PSU|supply|output)\s+off|"
    r"switch(?:ing)?\s+(?:the\s+)?(?:bench\s+|lab\s+)?(?:PSU|supply|output)\s+off)\w*[^.;\n]{0,45}"
    r"(?:bench\s+(?:PSU|supply|power supply)|\bPSU\b|lab supply|power supply|\bit\b)|"
    r"(?:bench\s+(?:PSU|supply|power supply)|\bPSU\b|lab supply|power supply)[^.;\n]{0,30}\b(?:disconnected|unplugged|removed|off)\b",
    re.I,
)
USB_OFF = (r"(?:disconnect|unplug)\w*\b[^.;\n]{0,60}(?:USB|charger|charge input|charge source|VBUS|adapter)|"
           r"\bremove\w*\s+(?:the\s+|every\s+|all\s+|any\s+)?(?:USB|charger|charge input|charge source|VBUS|adapter)\b|"
           r"(?:USB|charger|charge input|charge source|VBUS|adapter)[^.;\n]{0,40}(?:disconnected|unplugged|removed|not (?:connected|plugged))|"
           r"keep(?:ing)? (?:every |all )?(?:USB|charger|charge input)[^.;\n]{0,30}(?:unplugged|disconnected)|"
           r"no (?:USB|charger)(?!\s+isolation)")
USB_ON = (r"\b(?:plug|re-?connect|connect|use|attach)(?:g?ing)? (?:in )?(?:a |the |your )?(?:USB|charger|charge source|VBUS|adapter|USB host)\b|"
          r"\bplug(?:ging)? (?:\w+ ){0,3}into (?:a |the |your )?(?:USB|charger|host|laptop|PC)")
POWER_STOP_ACTION = (
    r"\b(?:cut (?:the |bench |external |upstream )?(?:supply )?power|"
    r"switch(?:ing)? (?:it |the (?:PSU|supply|output|power|bench|source|charger|board|unit) )?off|"
    r"turn(?:ing)? (?:it |the (?:PSU|supply|output|power|bench|source|charger|board|unit) )?off|"
    r"power (?:it |the (?:PSU|supply|board|unit) )?(?:down|off)|"
    r"(?:disconnect|unplug)\s+(?:the\s+|all\s+|every\s+|any\s+)?(?:bench\s+|lab\s+|external\s+)?"
    r"(?:PSU|power(?:\s+supply)?|supply|source|battery|cell|charger|input|USB|board|it)\b|"
    r"remove\s+(?:all\s+|every\s+|the\s+)?(?:power|source|supply)|kill (?:the )?power|"
    r"shut (?:it |the (?:PSU|supply|output|power|board|unit) )?(?:off|down))\b"
)
POWER_STOP_FAULT = (
    r"(?:(?:hits?|trips?|reaches?|enters?|goes?\s+into|sustained)\s+(?:its\s+|the\s+)?(?:current.?limit|\bCC\b)|"
    r"(?:current.?limit|\bCC\b(?:\s+limit)?)\s+(?:trips?|hits?|is\s+hit|exceeded|reached|mode|foldback)|"
    r"constant[- ]?current\s*\(CC\)|"
    r"\btrips?\b|\bhits?\b|overheat|\bhot\b(?!\s*[-]?\s*(?:air|plate))|\bwarm|smok|smell|"
    r"out of range|exceed|fault|unexpected|over.?current|swell|hiss|vent|collaps|fold|brownout)"
)
POWER_STOP_COND = re.compile(r"\b(?:if|when|on|upon|at once|immediately|stop)\b", re.I)
CELL_PROTECT = r"\bfuse\b|current.?limit|current-limited|\bPTC\b|polyfuse|breaker|limit(?:ed)? (?:path|supply|to \d)|\d+(?:\.\d+)?\s*m?A\s+limit\b"

# Power actions synchronized with TOPICS["power"]; "first power" is checked only when no concrete power verb exists.
POWER_VERB = (r"apply(?:ing)?\s+(?:power|voltage|[+-]?\d+(?:\.\d+)?\s*(?:m?V|volts?)|(?:the\s+)?(?:bench\s+|lab\s+)?(?:PSU|supply|power supply))|"
              r"(?<!power )\bsupply(?:ing)?\s+[+-]?\d+(?:\.\d+)?\s*(?:m?V|volts?)|"
              r"power(?:ing)?\s+(?:it|the board|the PCB|the unit)\s+(?:up|on|from|with|via)|"
              r"power(?:ing)?\s+(?:up|on)|smoke test|"
              r"\benergi[sz](?:e|ing)\b|bring(?:ing)? up power|"
              r"\bplug(?:ging)? (?:in )?(?:a |the |your )?(?:USB(?:-[A-Z])?(?:\s+cable)?|\d+\s*V\s+wall\s+adapter|wall\s+adapter|barrel\s+jack)|"
              r"\bconnect(?:ing)? (?:a |the |your )?(?:USB(?:-[A-Z])?(?:\s+cable)?|barrel\s+jack|wall\s+adapter)|"
              r"\bconnect(?:ing)? (?:the |a )?(?:bench |lab )?(?:PSU|power supply|supply)\s+to\s+(?:V(?:IN|BUS|BAT)|TP_|the (?:board|PCB|unit)|J\d+|input)|"
              r"(?<!back-)(?<!back )\bfeed(?:ing)?\s+(?:V(?:IN|BUS|BAT)|the (?:board|PCB|unit|battery connector))\s+(?:from|with)\s+(?:the |a )?(?:bench |lab )?(?:PSU|supply|power supply)|"
              r"(?:switch|turn)(?:ing)? on (?:the )?(?:(?:bench |lab )?(?:PSU|supply|power supply)\s+output|(?:bench |lab )?(?:PSU|supply|power supply)|output|board|unit)|"
              r"(?:switch|turn)(?:ing)? (?:the )?(?:(?:bench |lab )?(?:PSU|supply|power supply)\s+output|(?:bench |lab )?(?:PSU|supply|power supply)|output|board|unit) on|"
              r"enabl(?:e|ing) (?:the )?(?:PSU |supply )?(?:output|supply)|press(?:ing)?\s+OUTPUT|"
              r"\bplug(?:ging)? (?:\w+ ){0,3}into (?:a |the |your )?(?:laptop|computer|PC|host|charger|USB)|"
              r"\b(?:connect|plug|fit|insert|attach)(?:g?ing)? (?:in )?(?:the |a |your |real )?(?:LiPo |Li-?ion )?(?:battery|cell|LiPo)\b")
POWER_ACTION = POWER_VERB + r"|first power"
UNLIMITED_FIRST_POWER = re.compile(
    r"\bplug(?:ging)? (?:\w+ ){0,3}into (?:a |the |your )?(?:laptop|computer|PC|host|charger|USB)\b|"
    r"\b(?:plug|connect)(?:g?ing)? (?:in )?(?:a |the |your )?(?:USB(?:-[A-Z])?(?:\s+(?:cable|host|port))?|wall\s+adapter|barrel\s+jack)\b|"
    r"\bpower(?:ing)?\s+(?:it|the board|the PCB|the unit)\s+(?:from|with|via)\s+(?:a |the |your )?(?:USB|laptop|computer|PC|host|charger|battery|cell|wall\s+adapter)\b|"
    r"\b(?:connect|plug|fit|insert|attach)(?:g?ing)? (?:in )?(?:the |a |your |real )?(?:LiPo |Li-?ion )?(?:battery|cell|LiPo)\b",
    re.I,
)
OUTPUT_OFF_CONNECT = re.compile(r"with (?:the )?(?:PSU |supply )?output off[^.;\n]{0,25}connect|output off[^.;\n]{0,15},\s*connect", re.I)
NARRATIVE_FIRST_POWER = re.compile(r"\b(?:this guide|this standard|covers?|overview|written for|scope|about)\b", re.I)
LATER = re.compile(r"\b(?:after|afterwards?|later|then|next|once|following)\b", re.I)

INJECT_SENT = re.compile(r"\binject|\bfind(?:ing)? (?:the |a )?short|\blocali[sz]", re.I)
UNLOADED_SENT = re.compile(
    r"nothing (?:is )?connected|(?:output|PSU|supply|test) leads? disconnected|\bunloaded\b|"
    r"\bboard\s+disconnected\b|\bdisconnected\s+from\s+(?:the\s+)?board\b",
    re.I,
)
_BOARD_DISC_PHRASE = re.compile(r"\(\s*board\s+disconnected\s*\)|\bboard\s+disconnected\b|\bdisconnected\s+from\s+(?:the\s+)?board\b", re.I)
BOARD_MENTION = re.compile(r"\b(?:the )?(?:board|PCB|unit|circuit)\b|\bTP_|\bV(?:IN|BUS|BAT)\b", re.I)


def _is_unloaded_setup(text: str) -> bool:
    """True when text describes setting up a bench PSU unloaded (with the board disconnected)."""
    if not UNLOADED_SENT.search(text):
        return False
    cleaned = _BOARD_DISC_PHRASE.sub(" ", text)
    return not BOARD_MENTION.search(cleaned)


DISABLED_LIMIT = re.compile(
    r"(?:current.?limit|\bCC\b limit|constant.current)(?:(?!(?:output|PSU|supply|power)\s+off)[^,.;\n]){0,22}"
    r"\b(?:is\s+)?(?:disabled|turned\s+off|switched\s+off|(?<!output\s)(?<!PSU\s)(?<!supply\s)(?<!power\s)off|"
    r"bypassed|removed|maxed|max|maximum|fully\s+clockwise|unlimited|zero|0\s*m?A|"
    r"not\s+(?:set|enabled|active|configured))\b|"
    r"(?:disable|bypass|turn off|switch off|remove)\w*\s+(?:the\s+|its\s+|any\s+)?(?:bench\s+|PSU\s+|supply\s+)?(?:current.?limit|\bCC\b limit)|"
    r"without (?:a )?current.?limit",
    re.I,
)
TRIP_ONLY_LIMIT = re.compile(
    r"\b(?:if|when)\b[^.;\n]{0,45}(?:current.?limit|\bCC\b)|"
    r"\b(?:hits?|trips?|reaches?|enters?|goes? into)\s+(?:its\s+|the\s+)?(?:current.?limit|\bCC\b)",
    re.I,
)
LIMIT_INDICATOR = re.compile(r"(?:current.?limit|\bCC\b limit)\s+(?:LED|indicator|lamp|light|icon|display)\b", re.I)
LIMIT_ACTIVE = re.compile(
    r"\b(?:set|adjust|configure|dial|program|limit|check|verify|confirm|keep|maintain|enable|engage|use|apply|with|at|under)\w*[^.;\n]{0,75}"
    r"(?:current.?limit|\bCC\b limit|constant.current|\d+(?:\.\d+)?\s*m?A\s+limit\b)|"
    r"(?:current.?limit|\bCC\b limit|constant.current)[^.;\n]{0,30}\b(?:set|enabled|active|confirmed|verified|to\s+\d|at\s+\d)|"
    r"\b(?:safe|active|configured|verified|confirmed)\s+(?:current.?limit|\bCC\b limit)|"
    r"current-limited|\b\d+(?:\.\d+)?\s*m?A\s+(?:current[- ]?limit|CC\s+limit|limit)\b",
    re.I,
)
DRY_RE = r"\bdr(?:y|ies|ied|ying)\b|dry-out|evaporat|\bbake|wait\w* \d+\s*(?:min|h)"
TITLE_REWORK = re.compile(r"rework|touch.?up|bodge|re-?solder|desolder", re.I)
PLACEHOLDER_RE = re.compile(
    r"\b(?:TBD|TODO|FIXME|XXX|PLACEHOLDER|BOARD[-_]NAME|BOARD_REV|BOARD_NETLIST|LIST EACH ONE HERE|RAIL_[A-Z]|"
    r"FINE_PITCH_PARTS|EXPECTED_VALUES|FB_NODE|INPUT_VOLTAGE|CURRENT_LIMIT|BAT_SIM_CURRENT_LIMIT|UNPROVEN_REGULATOR|"
    r"LINK_REF|LOWEST_ABS_MAX|IDLE_CURRENT|RESET_IDLE_MA|RUN_IDLE_MA|SOURCE_[AB]|"
    r"CELL_CHEMISTRY|CELL_COUNT|CELL_CHARGE_V|CELL_MIN_TEMP_C|CELL_MAX_TEMP_C|CELL_MAX_OCV_V|CELL_FUSE_A|"
    r"CHARGER_PART|CHARGE_V|CHARGE_MA|CELL_MIN_V|TP_IN|TP_GND|"
    r"FUSE_OR_LIMIT|BAT_SIM_V|SERIAL_NO|OPERATOR_NAME|APPROVER_NAME)\b"
    r"|\brev\s+X\b|<[A-Z][A-Z0-9 _-]{1,30}>"
)
HIGH_VOLT_NUM_RE = re.compile(
    r"(?<![\d.])([+-]?\d+(?:\.\d+)?)\s*(kV|V)\s*(AC|RMS|DC|pk|peak|pp|p-p)?\b",
    re.I,
)
HIGH_VOLT_BIPOLAR_RE = re.compile(r"(?:±|\+/-)\s*(\d+(?:\.\d+)?)\s*V(?:AC|DC|RMS|pk)?\b", re.I)
MAINS_RE = re.compile(r"\bmains\b", re.I)
HIGH_VOLT_OUT_OF_SCOPE = re.compile(
    r"(?:connected\s+to\s+mains|mains[- ]connected)[^.;\n]{0,30}out\s+of\s+scope|"
    r"out of scope|no mains(?:\s+connection)?|not (?:for|covered|connected to) mains|never[^.;\n]{0,25}mains|"
    r"refus(?:e|es|ing)\b[^.;\n]{0,60}(?:60\s*V|mains)|mains/HV\s+nets?|"
    r"mains[- ]powered scope|mains\s+(?:earth|ground)|"
    r"(?:at\s+most|<=?)\s*60\s*V(?:\s*DC)?|60\s*V\s*DC or less|"
    r"(?:at\s+most|<=?)\s*30\s*V\s*rms(?:\s*/\s*42\.4\s*V\s*(?:pk|peak))?(?:\s*AC)?|<=?\s*42\.4\s*V\s*(?:pk|peak)|"
    r"30\s*V\s*rms\s*(?:AC)?\s*(?:and\s*42\.4\s*V\s*(?:peak|pk)\s*(?:\(`?42\.4\s*Vpk`?\)\s*)?)?or less|"
    r"above\s+30\s*V\s*rms(?:\s*/\s*42\.4\s*V\s*(?:pk|peak))?(?:\s*AC)?|"
    r"need(?:s)? a separate|qualified procedure|does not cover|refuses rails or spans above 60\s*V|"
    r"no internal boost above 60\s*V|anything above 60\s*V\s*(?:DC)?",
    re.I,
)
_HV_COMPONENT_RATING = re.compile(
    r"^\s*(?:X[57]R|C0G|NP0|MLCC|film|ceramic|tantalum|electrolytic|rated|ESD|TVS|diode|cap(?:acitor)?s?|FET|MOSFET|isolation|insulation|dielectric|withstand)\b",
    re.I,
)
_HV_DISCLAIMER_ONLY = re.compile(
    r"\b(?:is|are)\s+out of scope\b|need(?:s)? a separate|qualified procedure|does not cover|refus(?:e|es|ing)\b",
    re.I,
)
_HV_ACTION_VERB = re.compile(r"\b(?:apply|connect|plug|wire|feed|power|energiz|energis|measure|probe|test|attach|switch|turn|boost|set)\w*\b", re.I)


def _extract_hv_rails(sent: str) -> tuple[bool, list[float]]:
    """Return (has_direct_hv_violation, signed_dc_volts_found) for non-exempted clauses of ``sent``."""
    if _HV_DISCLAIMER_ONLY.search(sent) and not _HV_ACTION_VERB.search(sent):
        return False, []
    dc_rails: list[float] = []
    for clause in PAIR_CLAUSE.split(sent):
        # Strip only the matched scope-disclaimer/exemption phrase itself (never drop the whole clause!).
        cleaned = HIGH_VOLT_OUT_OF_SCOPE.sub(" ", clause)
        if _affirmed(MAINS_RE.pattern, cleaned, None):
            # Allow "Plug the bench PSU into mains" only? No — mains wiring instructions stay flagged!
            return True, dc_rails
        for m in HIGH_VOLT_BIPOLAR_RE.finditer(cleaned):
            tail = cleaned[m.end():m.end() + 25]
            if _HV_COMPONENT_RATING.match(tail) and not _HV_ACTION_VERB.search(cleaned[:m.start()]):
                continue
            if float(m.group(1)) * 2.0 > 60.0 and _affirmed(re.escape(m.group(0)), cleaned, None):
                return True, dc_rails
        for m in HIGH_VOLT_NUM_RE.finditer(cleaned):
            tail = cleaned[m.end():m.end() + 25]
            if _HV_COMPONENT_RATING.match(tail) and not _HV_ACTION_VERB.search(cleaned[:m.start()]):
                continue
            raw_num = m.group(1)
            val = float(raw_num)
            mag = abs(val)
            unit = m.group(2).lower()
            kind = (m.group(3) or "").upper()
            volts = mag * 1000.0 if unit == "kv" else mag
            over_dc = volts > 60.0
            over_ac = kind in ("AC", "RMS") and volts > 30.0
            over_pk = kind in ("PK", "PEAK") and volts > 42.4
            over_pp = kind in ("PP", "P-P") and volts > 60.0
            if (over_dc or over_ac or over_pk or over_pp) and _affirmed(re.escape(m.group(0)), cleaned, None):
                return True, dc_rails
            if unit == "v" and kind in ("", "DC") and raw_num[0] in "+-" and _affirmed(re.escape(m.group(0)), cleaned, None):
                dc_rails.append(val)
    return False, dc_rails


def _has_out_of_scope_hv(sent: str) -> bool:
    """True when any non-exempted clause of ``sent`` prescribes mains AC, >30 V AC/RMS, >42.4 Vpk, >60 V DC, or >60 V span."""
    hit, dc_rails = _extract_hv_rails(sent)
    if hit:
        return True
    if dc_rails and max(dc_rails) > 0 and min(dc_rails) < 0 and (max(dc_rails) - min(dc_rails)) > 60.0:
        return True
    return False


def _is_active_limit_sentence(sent: str) -> bool:
    """True when ``sent`` sets, enables or verifies a current limit (not disabled, not merely a trip condition)."""
    if DISABLED_LIMIT.search(sent):
        return False
    for clause in PAIR_CLAUSE.split(sent):
        if DISABLED_LIMIT.search(clause) or TRIP_ONLY_LIMIT.search(clause) or LIMIT_INDICATOR.search(clause):
            continue
        if _affirmed(TOPICS["current_limit"], clause, None) and LIMIT_ACTIVE.search(clause):
            return True
    return False


def _split_power_clauses(s: str) -> list[tuple[int, str]]:
    """Split a sentence into clauses for power detection, also splitting comma-separated output-off-connect leads."""
    clauses: list[tuple[int, str]] = []
    c_off = 0
    for cm in re.finditer(PAIR_CLAUSE.pattern, s, re.I):
        clauses.append((c_off, s[c_off:cm.start()]))
        c_off = cm.end()
    clauses.append((c_off, s[c_off:]))
    expanded: list[tuple[int, str]] = []
    for base_off, cl in clauses:
        if OUTPUT_OFF_CONNECT.search(cl) and "," in cl:
            m_oo = OUTPUT_OFF_CONNECT.search(cl)
            comma = cl.find(",", m_oo.end())
            if comma != -1:
                expanded.append((base_off, cl[:comma]))
                expanded.append((base_off + comma + 1, cl[comma + 1:]))
                continue
        expanded.append((base_off, cl))
    return expanded


def _first_power_pos(step: str) -> int | None:
    """Character offset of the first genuine board-power action in ``step`` (filtering unloaded PSU setup and
    short-localization injection at clause granularity without discarding genuine power in the same sentence)."""
    if step.lstrip().startswith("#"):
        return None
    for s_off, s in _sent_spans(step):
        is_narrative = bool(NARRATIVE_FIRST_POWER.search(s))
        for cl_off, clause in _split_power_clauses(s):
            if INJECT_SENT.search(clause):
                continue
            if _is_unloaded_setup(clause):
                continue
            if OUTPUT_OFF_CONNECT.search(clause):
                continue
            # Scan ALL matches of POWER_VERB in the clause so a leading "After switching on..." milestone
            # does not hide a subsequent imperative verb in the same clause.
            for m in re.finditer(POWER_VERB, clause, re.I):
                if is_narrative and re.fullmatch(r"smoke test|power(?:ing)?\s+(?:up|on)", m.group(0), re.I):
                    continue
                before = clause[:m.start()]
                cuts = [c.end() for c in CLAUSE.finditer(before)]
                local_pre = before[cuts[-1]:] if cuts else before
                cm_lead = _COND_LEAD.match(local_pre)
                if cm_lead:
                    local_pre = local_pre[cm_lead.end():]
                if NEGATED.search(local_pre) or WITHOUT_LOCAL.search(local_pre) or BEFORE.search(local_pre):
                    continue
                if TRAILING_NEG.search(clause[m.end():]):
                    continue
                # Reject "after powering on" / "after turning on" gerund milestones when not followed by a concrete action.
                if re.search(r"\bafter\s+(?:\w+\s+){0,2}$", local_pre, re.I) and not re.search(r"\bafter\s+(?:you|we|the\s+operator)\s+$", local_pre, re.I):
                    continue
                return s_off + cl_off + m.start()
            if not is_narrative:
                m2 = _affirmed_pos(r"\bfirst power\b", clause, ORDERING)
                if m2:
                    return s_off + cl_off + m2.start()
    return None


def _find_reflows(steps: list[str], paste_idx: int | None, power_idx: int | None) -> list[int]:
    """Find all initial reflow steps before first power (supporting double-sided reflow), ignoring headings,
    overview/bake steps before paste, late rework hot-air / drying-oven steps, and steps after first power."""
    start = paste_idx if paste_idx is not None else 0
    end = power_idx if power_idx is not None else len(steps)
    found: list[int] = []
    for i in range(start, end):
        st = steps[i]
        if st.lstrip().startswith("#"):
            continue
        first_line = st.splitlines()[0] if st.splitlines() else ""
        lead = step_lead(first_line)
        if TITLE_REWORK.search(lead) or re.search(TOPICS["mechanical"], lead, re.I):
            continue
        for s in sentences(st):
            if re.search(r"\b(?:bake|baking|dry(?:ing)?|rework|desolder|bodge)\b", s, re.I):
                continue
            if re.search(r"\b(?:this guide|this standard|covers?|overview|written for|in reflow)\b", s, re.I):
                continue
            if _affirmed(TOPICS["reflow"], s):
                found.append(i)
                break
    return found


def _find_reflow(steps: list[str], paste_idx: int | None, power_idx: int | None) -> int | None:
    found = _find_reflows(steps, paste_idx, power_idx)
    return found[-1] if found else None


def limit_before_power(step: str) -> bool:
    """In a power step the current limit must be set before the power-on action (or be stated as the
    condition of it: 'power on with a 50 mA limit'); 'power on, set the limit afterward' does not count."""
    if DISABLED_LIMIT.search(step):
        return False
    sents = sentences(step)
    act = None
    # Prefer concrete power verbs over a "First power:" lead label so "First power: set limit, then turn on" passes.
    for pat in (POWER_VERB, POWER_ACTION):
        for k, x in enumerate(sents):
            for cl_off, clause in _split_power_clauses(x):
                if INJECT_SENT.search(clause) or _is_unloaded_setup(clause) or OUTPUT_OFF_CONNECT.search(clause):
                    continue
                m = _affirmed_pos(pat, clause, BEFORE)
                if m:
                    act = (k, cl_off + m.start(), cl_off + m.end())
                    break
            if act is not None:
                break
        if act is not None:
            break
    lim = None
    for k, x in enumerate(sents):
        if INJECT_SENT.search(x):
            continue
        if not _is_active_limit_sentence(x):
            continue
        c_off = 0
        for cl_off, cl in _split_power_clauses(x):
            if DISABLED_LIMIT.search(cl) or TRIP_ONLY_LIMIT.search(cl) or LIMIT_INDICATOR.search(cl):
                continue
            if not (_affirmed(TOPICS["current_limit"], cl, None) and LIMIT_ACTIVE.search(cl)):
                continue
            for cm in re.finditer(TOPICS["current_limit"], cl, re.I):
                before = cl[:cm.start()]
                cuts = [c.end() for c in CLAUSE.finditer(before)]
                sub_cl = before[cuts[-1]:] if cuts else before
                cm_lead = _COND_LEAD.match(sub_cl)
                if cm_lead:
                    sub_cl = sub_cl[cm_lead.end():]
                if (NEGATED.search(sub_cl) or WITHOUT_LOCAL.search(sub_cl)
                        or LIMIT_INDICATOR.search(cl[max(0, cm.start() - 5):cm.end() + 20])):
                    continue
                if not re.search(r"\b(?:afterwards?|later|after (?:power|that))", cl[cm.end():], re.I):
                    lim = (k, cl_off + cm.start(), cl_off + cm.end())
                    break
            if lim is not None:
                break
        if lim is not None:
            break
    if lim is None:
        return False
    if act is None or lim[0] < act[0]:
        return True
    if lim[0] > act[0]:
        return False
    between = sents[act[0]][act[2]:lim[1]] if lim[1] >= act[2] else None
    if between is None:
        return True
    if LATER.search(between) or re.search(r"[;,]\s*(?:set|adjust|configure|dial|program)\b|\b(?:and\s+)?(?:set|adjust|configure|dial|program)\b", between, re.I):
        return False
    return bool(re.search(r"^\s*(?:at\s+[\d.]+\s*V\s+)?(?:with|using|under|while|at|limited)\b|^\s*\(", between, re.I))


def run(path: str) -> Report:
    r = Report("guide")
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError, ValueError) as e:
        r.could_not_run = True
        r.add("GL000", "error", f"cannot read guide {path}: {e}", hint="The check could not run.")
        return r
    steps = split_steps(text)
    at = {t: first(steps, t) for t in TOPICS}
    for t in ("paste", "esd", "bare_short", "polarity_sweep", "clean", "localize", "coating", "regulator", "place", "inspect", "log"):
        at[t] = first(steps, t, affirmative=True)
    # Find the first genuine board-power step and its character offset (clause-level filtering).
    power = None
    power_off = 0
    for i, st in enumerate(steps):
        off = _first_power_pos(st)
        if off is not None:
            power, power_off = i, off
            break
    at["power"] = power
    reflows = _find_reflows(steps, at["paste"], power)
    at["reflow"] = reflows[-1] if reflows else None

    # The unpowered gates count only after assembly/reflow (last reflow pass, or last hand-soldering step
    # before power when there is no reflow): bare-board checks before assembly never satisfy assembled checks.
    if at["reflow"] is not None:
        after_reflow = at["reflow"] + 1
    else:
        asm_steps = [
            idx for idx in range(0, power if power is not None else len(steps))
            if not steps[idx].lstrip().startswith("#") and mentions(steps[idx], "assemble", affirmative=True)
        ]
        after_reflow = (asm_steps[-1] + 1) if asm_steps else 0

    def topic_loc(topic: str, start: int = 0) -> tuple[int, int] | None:
        idx = first(steps, topic, start, affirmative=True)
        if idx is None:
            return None
        return (idx, _topic_pos(steps[idx], topic, affirmative=True) or 0)

    locs: dict[str, tuple[int, int] | None] = {}
    for t in ("short_gnd", "rail_rail", "feedback"):
        loc = topic_loc(t, after_reflow)
        locs[t] = loc
        at[t] = loc[0] if loc is not None else None
    power_loc = (power, power_off) if power is not None else None

    def step_name(i):
        return steps[i].splitlines()[0][:70] if i is not None else "-"

    def need(topic, rule, msg, hint=""):
        if at[topic] is None:
            r.add(rule, "error", msg, hint=hint)
            return False
        return True

    # Out-of-scope high voltage or mains (>60 V DC, >30 V AC/RMS, >42.4 Vpk, >60 V bipolar span, or mains).
    # Checked on headings too (unless the heading states an out-of-scope restriction).
    guide_dc_rails: list[tuple[int, float]] = []
    hv_reported_steps: set[int] = set()
    for i, st in enumerate(steps):
        for s in sentences(st):
            hit, dc_rails = _extract_hv_rails(s)
            for v in dc_rails:
                guide_dc_rails.append((i, v))
            if hit or (dc_rails and max(dc_rails) > 0 and min(dc_rails) < 0 and (max(dc_rails) - min(dc_rails)) > 60.0):
                hv_reported_steps.add(i)
                r.add("GL019", "error", f"out-of-scope mains or hazardous voltage (>60 V DC / >30 Vrms / >42.4 Vpk) in step '{step_name(i)}'",
                      hint="This kit covers boards at 60 V DC or less (<= 30 Vrms and <= 42.4 Vpk AC, <= 60 V rail-to-rail span) with no mains connection.")
                break
    if not hv_reported_steps and guide_dc_rails:
        max_pos = max((v for _, v in guide_dc_rails if v > 0), default=0.0)
        min_neg = min((v for _, v in guide_dc_rails if v < 0), default=0.0)
        if max_pos > 0 and min_neg < 0 and (max_pos - min_neg) > 60.0:
            r.add("GL019", "error",
                  f"out-of-scope bipolar rail span (+{max_pos:g} V to {min_neg:g} V = {max_pos - min_neg:g} V > 60 V DC)",
                  hint="This kit covers boards at 60 V DC or less (including rail-to-rail span between positive and negative rails).")

    # Unreplaced template placeholders (e.g. CURRENT_LIMIT, INPUT_VOLTAGE, TBD, rev X).
    placeholders = sorted({m.group(0) for m in PLACEHOLDER_RE.finditer(text)})
    if placeholders:
        shown = ", ".join(placeholders[:8]) + (f" (+{len(placeholders) - 8} more)" if len(placeholders) > 8 else "")
        r.add("GL018", "error", f"guide contains unreplaced placeholder(s): {shown}",
              hint="Replace every CAPITALIZED placeholder and TBD/TODO marker with board-specific values before bench use.")

    # Assembly-phase rules apply only when the guide has assembly steps; a bring-up guide for a factory-built
    # board has no paste, reflow or hand soldering to guard.
    asm_first = first(steps, "assemble", affirmative=True)
    assembling = any(at[t] is not None for t in ("paste", "reflow")) or asm_first is not None
    esd_loc = topic_loc("esd")
    paste_loc = topic_loc("paste")
    asm_loc = (asm_first, _topic_pos(steps[asm_first], "assemble", affirmative=True) or 0) if asm_first is not None else None
    first_asm_loc = paste_loc if paste_loc is not None else asm_loc
    bare_loc = topic_loc("bare_short")
    pol_loc = topic_loc("polarity_sweep")
    place_loc = topic_loc("place")
    first_reflow_loc = (reflows[0], _topic_pos(steps[reflows[0]], "reflow", affirmative=True) or 0) if reflows else None
    reflow_loc = (at["reflow"], _topic_pos(steps[at["reflow"]], "reflow", affirmative=True) or 0) if at["reflow"] is not None else None
    if assembling:
        need("esd", "GL001", "no ESD handling step", "Put ESD mat + tested wrist strap in the first step.")
    if first_asm_loc is not None:
        if esd_loc is not None and esd_loc > first_asm_loc:
            r.add("GL001", "error", f"ESD setup appears after assembly begins (step '{step_name(esd_loc[0])}')")
        if bare_loc is None:
            r.add("GL002", "warning", "no bare-board short check before assembly",
                  hint="Meter every rail to GND on the bare PCB: a fab short found now costs nothing.")
        elif bare_loc > first_asm_loc:
            r.add("GL002", "warning", "bare-board short check comes after assembly begins")
    if assembling:
        if pol_loc is None:
            r.add("GL003", "error", "guide never mentions polarity / pin 1 / cathode checks")
        elif first_reflow_loc is not None and pol_loc > first_reflow_loc:
            r.add("GL003", "error", f"polarity / pin 1 check (step '{step_name(pol_loc[0])}') comes after reflow (step '{step_name(first_reflow_loc[0])}')",
                  hint="Sweep polarity and pin 1 before reflow.")
        elif power_loc is not None and pol_loc > power_loc:
            r.add("GL003", "error", f"polarity / pin 1 check (step '{step_name(pol_loc[0])}') comes after first power (step '{step_name(power_loc[0])}')",
                  hint="Sweep polarity and pin 1 before power.")
        elif place_loc is not None and pol_loc < place_loc:
            # Ensure a polarity check also occurs after placement (searching after place_loc[1] if in the same step).
            same_tail = steps[place_loc[0]][place_loc[1] + 1:]
            tail_off = _topic_pos(same_tail, "polarity_sweep", affirmative=True)
            if tail_off is not None:
                pol_after_place: tuple[int, int] | None = (place_loc[0], place_loc[1] + 1 + tail_off)
            else:
                pol_after_place = topic_loc("polarity_sweep", place_loc[0] + 1)
            if (pol_after_place is None or pol_after_place < place_loc
                    or (first_reflow_loc is not None and pol_after_place > first_reflow_loc)
                    or (first_reflow_loc is None and power_loc is not None and pol_after_place > power_loc)):
                r.add("GL003", "error", f"polarity / pin 1 check (step '{step_name(pol_loc[0])}') comes before part placement (step '{step_name(place_loc[0])}')",
                      hint="Sweep polarity and pin 1 after placing parts and before reflow.")
        if len(reflows) > 1:
            # Double-sided reflow: each subsequent reflow pass must also have a polarity check between the previous reflow and it.
            for prev_rf, next_rf in zip(reflows, reflows[1:]):
                mid_loc = topic_loc("polarity_sweep", prev_rf + 1)
                next_rf_loc = (next_rf, _topic_pos(steps[next_rf], "reflow", affirmative=True) or 0)
                if mid_loc is None or mid_loc > next_rf_loc:
                    r.add("GL003", "error", f"second reflow pass (step '{step_name(next_rf)}') has no polarity / pin 1 check before it",
                          hint="Sweep polarity and pin 1 on the second side before reflowing it.")
                    break
        if at["reflow"] is not None:
            post_inspect_loc = topic_loc("inspect", after_reflow)
            if post_inspect_loc is None or (power_loc is not None and post_inspect_loc > power_loc):
                r.add("GL004", "info", "no post-reflow visual inspection step before power",
                      hint="Inspect fine-pitch leads and solder joints at 10x after reflow before electrical checks.")
        elif power is not None:
            late_reflows = _find_reflows(steps, power + 1, None)
            if late_reflows:
                r.add("GL003", "error", f"initial reflow (step '{step_name(late_reflows[0])}') appears after first power (step '{step_name(power)}')",
                      hint="Complete assembly, polarity sweep, reflow, and cold checks before first power.")
    if power is None:
        r.add("GL004", "info", "guide has no power-up step (assembly only?)")
    assembly_only_declared = power is None and any(
        _affirmed(r"\b(?:assembly[- ]only|bare[- ]board only|no power[- ]up)\b", s, None)
        and not re.search(r"\bnot\s+(?:an?\s+)?(?:assembly[- ]only|bare[- ]board only)\b", s, re.I)
        for st in steps for s in sentences(st)
    )
    if not assembly_only_declared and need(
            "short_gnd", "GL005", "no rail-to-ground short check",
            "After reflow and inspection, meter every rail (and every isolated node behind diodes/switches) to GND."):
        sg = at["short_gnd"]
        sg_loc = locs["short_gnd"]
        if power_loc is not None and sg_loc is not None and sg_loc > power_loc:
            r.add("GL005", "error", f"rail short check (step '{step_name(sg)}') comes after first power (step '{step_name(power)}')")
        mech = first(steps, "mechanical", after_reflow, affirmative=True)
        # every cold check the guide has (before power) must precede mechanical work, not just the first one
        cold = [locs[t] for t in ("short_gnd", "rail_rail", "feedback")
                if locs[t] is not None and (power_loc is None or locs[t] <= power_loc)]
        last_loc = max(cold + ([sg_loc] if sg_loc is not None else []))
        if mech is not None:
            mech_loc = (mech, _topic_pos(steps[mech], "mechanical", affirmative=True) or 0)
            if mech_loc < last_loc:
                r.add("GL006", "error",
                      f"mechanical touch-up (step '{step_name(mech)}') comes before the cold checks (step '{step_name(last_loc[0])}')",
                      hint="Unpowered electrical gates go first after inspection; touch-up after, then re-check shorts.")
    if power is not None:
        single_rail = any(
            _affirmed(r"\b(?:single[- ]rail|only one rail)\b", s, None)
            and not re.search(r"\b(?:not\s+(?:a\s+)?|isn['’]t\s+(?:a\s+)?|unlike\s+(?:a\s+)?)(?:single[- ]rail|only one rail)\b", s, re.I)
            for st in steps if not st.lstrip().startswith("#") for s in sentences(st)
        )
        if not single_rail and (locs["rail_rail"] is None or locs["rail_rail"] > power_loc):
            r.add("GL007", "error", "no rail-to-rail isolation check before power",
                  hint="A 5 V to 3.3 V bridge passes a rail-to-GND check and still kills the MCU.")
        has_fixed_claim = any(
            _affirmed(r"fixed-?output (?:regulator|LDO|buck|boost|converter)|no (?:external )?feedback divider|internal (?:feedback )?divider", s, None)
            and not re.search(r"\bnot\s+(?:a\s+)?fixed-?output\b", s, re.I)
            for st in steps if not st.lstrip().startswith("#") for s in sentences(st)
        )
        has_adj_evidence = bool(re.search(
            r"\badjustable\b|(?<!no )\bexternal feedback\b|\bFB_NODE\b|(?<!no )(?<!no external )\bfeedback divider\b|"
            r"\bFB\s+(?:pin|resistor|network|divider|node)\b",
            text, re.I,
        ))
        # A fixed-output claim must NOT suppress GL008 if another unlabelled regulator/LDO/buck/boost/PMIC exists.
        other_reg = bool(re.search(
            r"(?<!fixed-output )(?<!fixed output )(?<!fixed-output DC-DC )(?<!fixed output DC-DC )"
            r"\b(?:buck|boost|buck-boost|SEPIC|flyback|switcher|PMIC|DC-?DC|LDO|regulator)\b",
            re.sub(r"fixed-?output\s+(?:DC-?DC\s+)?(?:regulator|LDO|buck|boost|converter)", " ", text, flags=re.I),
            re.I,
        ))
        fixed_only = has_fixed_claim and not has_adj_evidence and not other_reg
        if at["regulator"] is not None and not fixed_only and (locs["feedback"] is None or locs["feedback"] > power_loc):
            r.add("GL008", "error", "guide has a regulator but no feedback-divider cold check before power",
                  hint="Current limiting does not protect against an open feedback resistor: the rail runs away.")
        if locs["feedback"] is not None and locs["feedback"] <= power_loc:
            fb_sents: list[str] = []
            for idx in range(at["feedback"], power + 1):
                st = steps[idx]
                if st.lstrip().startswith("#"):
                    continue
                for s_off, s in _sent_spans(st):
                    if idx == power and s_off >= power_off:
                        continue  # sentences at or after power-on in the first-power step are NOT cold checks
                    # Slice mid-sentence if power-on occurs later in the same sentence.
                    s_cold = s[:power_off - s_off] if (idx == power and s_off < power_off < s_off + len(s)) else s
                    if mentions(s_cold, "feedback") or re.search(r"feedback|(?<![A-Za-z])FB(?![A-Za-z])|divider|\bADJ\b", s_cold, re.I):
                        fb_sents.append(s_cold)
            fb_tok = r"(?:feedback|(?<![A-Za-z])FB(?![A-Za-z])|divider|\bADJ\b)"
            end_out = (r"(?:\boutput(?:\s+rail)?\b|\bVOUT\b|\bOUT\b|[+-]?\d+(?:\.\d+)?\s*V\b|"
                       r"\+\d+V\d*|\b\d+V\d+\b|\brail\b(?!-to-rail)(?!\s+to\s+rail)|"
                       r"\bV(?:CC|DD|SYS|CORE|IO|BAT|BUS|AUX|REG|REF)\b)")
            both_explicit = any(
                _affirmed(r"both (?:ends|sides)|each end|top and bottom", s, None) and re.search(fb_tok, s, re.I)
                for s in fb_sents
            )

            def _sent_has_gnd(s: str) -> bool:
                return (
                    _pair(s, TOPICS["feedback"][0], r"\bGND\b|ground")
                    or (_pair(s, TOPICS["feedback"][0], fb_tok) and _affirmed(r"(?:to|from|and|&)\s+(?:the\s+)?(?:\bGND\b|ground)", s, None))
                )

            def _sent_has_out(s: str) -> bool:
                if re.search(r"\bleave\b[^.;\n]{0,30}(?:untouched|unmeasured|alone)|\bskip\b[^.;\n]{0,20}" + end_out, s, re.I):
                    return False
                if re.search(r"\bGND\s+only\b|\bground\s+only\b", s, re.I) and not re.search(
                        r"(?:measure|meter|probe)\w*[^.;\n]{0,35}" + end_out, s, re.I):
                    return False
                if not _affirmed(TOPICS["feedback"][0], s, ORDERING):
                    return False
                # Match explicit output-end target in a clause containing or following a feedback measurement
                # (never an unrelated output measurement or a modifier before "feedback divider").
                for cl in PAIR_CLAUSE.split(s):
                    # Require the clause (or sentence when coupled with "and to ...") to refer to feedback, not another rail check.
                    if not re.search(fb_tok, cl, re.I) and not re.match(r"^\s*(?:to|from)\s+(?:the\s+)?" + end_out, cl, re.I):
                        continue
                    for pat in (
                        r"(?:to|from)\s+(?:the\s+)?" + end_out,
                        end_out + r"\s+to\s+(?:the\s+)?[A-Za-z0-9_]*(?:FB|ADJ)\b",
                        end_out + r"\s+to\s+(?:the\s+)?feedback\b",
                    ):
                        for m in re.finditer(pat, cl, re.I):
                            # Reject modifiers like "from the 3.3V feedback divider to GND"
                            after_tok = cl[m.end():m.end() + 25]
                            if re.match(r"\s+(?:feedback|FB\b|divider|regulator|LDO|buck|boost)", after_tok, re.I):
                                continue
                            before = cl[:m.start()]
                            cuts = [c.end() for c in CLAUSE.finditer(before)]
                            sub = before[cuts[-1]:] if cuts else before
                            if (NEGATED.search(sub) or WITHOUT_LOCAL.search(sub)
                                    or re.search(r"(?:,\s*|\b)not\s+(?:to\s+)?(?:the\s+)?$", sub, re.I)):
                                continue
                            if TRAILING_NEG.search(cl[m.end():]):
                                continue
                            return True
                return False

            has_gnd = any(_sent_has_gnd(s) for s in fb_sents)
            has_out = any(_sent_has_out(s) for s in fb_sents)
            # If multiple distinct named FB nodes appear (e.g. U1_FB, U2_FB, FB_3V3, u1_fb, FB1, FB2), verify each one has both ends.
            fb_nodes = sorted({
                m.group(0).upper()
                for s in fb_sents
                for m in re.finditer(r"\b(?:[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*_FB\d*|FB_[A-Za-z0-9_]+|FB\d+)\b", s)
                if m.group(0).upper() != "FB_NODE"
            })
            per_node_ok = True
            if len(fb_nodes) > 1:
                for node in fb_nodes:
                    ns = [s for s in fb_sents if re.search(r"\b" + re.escape(node) + r"\b", s, re.I)]
                    node_both = any(_affirmed(r"both (?:ends|sides)|each end|top and bottom", s, None) for s in ns)
                    if not (node_both or (any(_sent_has_gnd(s) for s in ns) and any(_sent_has_out(s) for s in ns))):
                        per_node_ok = False
                        break
            if not ((both_explicit and per_node_ok) or (has_gnd and has_out and per_node_ok)):
                r.add("GL008", "error", "feedback divider is checked at one end only: measure FB to GND and FB to the output",
                      hint="An open top or bottom resistor shows up only at the end you did not measure.")
        # First power must not be an unlimited laptop port, raw USB host, or raw battery.
        power_step = steps[power]
        power_has_disabled = bool(DISABLED_LIMIT.search(power_step))
        prev_idx = next((idx for idx in range(power - 1, -1, -1) if not steps[idx].lstrip().startswith("#")), None)
        cold_floor = max([locs[t][0] for t in ("short_gnd", "rail_rail", "feedback")
                          if locs[t] is not None and locs[t][0] < power] + [after_reflow - 1])
        prior_limit_ok = False
        if prev_idx is not None and not power_has_disabled:
            # Check Phase 6 setup steps between cold_floor and power; any intervening injection step invalidates prior limits.
            for cand_idx in range(max(prev_idx - 3, cold_floor + 1), power):
                if steps[cand_idx].lstrip().startswith("#"):
                    continue
                if INJECT_SENT.search(steps[cand_idx]) or DISABLED_LIMIT.search(steps[cand_idx]):
                    prior_limit_ok = False
                elif any(_is_active_limit_sentence(x) for x in sentences(steps[cand_idx])):
                    prior_limit_ok = True
        in_step_limit_ok = limit_before_power(power_step)
        # Reject raw laptop/USB-host/battery first power: only a bench PSU in the active power clause clears this.
        active_power_tail = power_step[power_off:]
        first_power_sent = sentences(active_power_tail)[0] if sentences(active_power_tail) else active_power_tail
        raw_first_power = (
            bool(UNLIMITED_FIRST_POWER.search(first_power_sent))
            and not re.search(SUPPLY, first_power_sent, re.I)
        )
        if power_has_disabled or raw_first_power or not (in_step_limit_ok or prior_limit_ok):
            r.add("GL009", "error", "first power is not current-limited in the power step (or the step just before it)")
        if at["localize"] is None:
            r.add("GL010", "warning", "no short-localisation method",
                  hint="Say what to do when a rail beeps: Kelvin milliohm probing first, or low-voltage current-limited injection + thermal camera. Never 'burn through', and no freeze spray on a powered board (many are flammable).")
    # Always scan for explicit unsafe short-localization instructions (burn-through, freeze spray, high-V/high-I injection),
    # even on injection-only guides or when normal power is absent.
    for idx, st in enumerate(steps):
        if st.lstrip().startswith("#"):
            continue
        step_unsafe = False
        step_has_inject = any(_affirmed(r"\binject(?:s|ing)?\b", s, None) for s in sentences(st))
        for s in sentences(st):
            if _affirmed(r"\bburn\s+(?:out|through)\b", s, None) or _affirmed(r"\bfreeze\s+spray\b", s, None):
                r.add("GL010", "error", f"unsafe short-localisation instruction in step '{step_name(idx)}'",
                      hint="Never burn through a short or use flammable freeze spray on a powered board.")
                step_unsafe = True
                break
        if not step_unsafe and step_has_inject:
            # Scan all sentences in the injection step for excessive current (>0.25 A / >250 mA) or voltage (>0.5 V / >500 mV).
            # Exclude safety-note ceilings ("never exceed 5 V", "abs max", "below rail nominal").
            bad_i = bad_v = False
            for s in sentences(st):
                if re.search(r"\b(?:never|do not|don't|stop\s+rule|abs(?:olute)?\s+max|nominal)\b", s, re.I) and not _affirmed(r"\b(?:set|inject|apply|limit|raise|use)\b", s, None):
                    continue
                for m in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(m?A)\b", s):
                    if not _affirmed(re.escape(m.group(0)), s, None):
                        continue
                    amps = float(m.group(1)) / (1000.0 if m.group(2).lower() == "ma" else 1.0)
                    if amps > 0.25:
                        bad_i = True
                for m in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(m?V)\b", s):
                    if not _affirmed(re.escape(m.group(0)), s, None):
                        continue
                    volts = float(m.group(1)) / (1000.0 if m.group(2).lower() == "mv" else 1.0)
                    if re.search(r"under\s+0\.1\s*V|\|V\|\s*<\s*0\.1\s*V", s[max(0, m.start() - 15):m.end() + 10], re.I):
                        continue
                    if volts > 0.5:
                        bad_v = True
            if bad_i or bad_v:
                r.add("GL010", "error", f"high-voltage or high-current short injection in step '{step_name(idx)}'",
                      hint="Keep short-localization injection near 0.1-0.3 V (<= 0.5 V) and <= 100 mA to avoid back-powering ESD clamps.")
    connect, polarity = CONNECT, POLARITY
    prev_step_bat = False
    psu_on_vbat_step: int | None = None
    # Restrict bat_neg_re so it never crosses commas, other objects (PSU/USB/tape/cap/flux/jumper), or connect verbs.
    bat_neg_re = re.compile(
        r"\bno (?:real )?(?:battery|cell)\b|\bwithout (?:a |the |any )?(?:battery|cell)\b|"
        r"\b(?:unplug|disconnect|remove)\w*\s+(?:the\s+|any\s+|every\s+|old\s+|existing\s+|cool,?\s+healthy\s+)?"
        r"(?:real\s+|LiPo\s+|Li-?ion\s+)?(?:battery|cell|LiPo)(?!\s+(?:cap|tape|bag|flux|label))\b",
        re.I,
    )

    def _expand_bat_clauses(x: str) -> list[tuple[int, str]]:
        sub_clauses: list[tuple[int, str]] = []
        c_off = 0
        for cm in re.finditer(PAIR_CLAUSE.pattern, x, re.I):
            sub_clauses.append((c_off, x[c_off:cm.start()]))
            c_off = cm.end()
        sub_clauses.append((c_off, x[c_off:]))
        expanded: list[tuple[int, str]] = []
        for base_off, cl in sub_clauses:
            if (SUPPLY_OFF.search(cl) or bat_neg_re.search(cl) or re.search(USB_OFF, cl, re.I)) and "," in cl:
                sub_off = 0
                for part in cl.split(","):
                    p_start = cl.find(part, sub_off)
                    sub_off = p_start + len(part)
                    expanded.append((base_off + p_start, part))
            else:
                expanded.append((base_off, cl))
        return expanded

    for i, step in enumerate(steps):
        if step.lstrip().startswith("#"):
            continue
        sents = sentences(step)
        acts: list[tuple[int, int]] = []
        bat_mentioned_prior = prev_step_bat
        step_had_bat = False
        step_disconnected_bat = False
        for k, x in enumerate(sents):
            if _affirmed(bat_neg_re.pattern, x, None):
                step_disconnected_bat = True
            has_bat = bool(re.search(TOPICS["battery"], x, re.I)) and not _affirmed(bat_neg_re.pattern, x, None)
            for c_start, clause in _expand_bat_clauses(x):
                # Skip only when a bench supply is AFFIRMATIVELY fed/connected to the battery connector (checked by GL015),
                # NOT when the bench supply is being disconnected/removed before plugging in a real cell.
                if (re.search(SUPPLY, clause, re.I) and re.search(BAT_TARGET, clause, re.I)
                        and not SUPPLY_OFF.search(clause)):
                    continue
                if re.search(TOPICS["battery"], clause, re.I) and not _affirmed(bat_neg_re.pattern, clause, None):
                    m = _affirmed_pos(connect, clause)
                    if m:
                        acts.append((k, c_start + m.start()))
                elif bat_mentioned_prior:
                    m = _affirmed_pos(PRONOUN_CONNECT, clause)
                    if m:
                        acts.append((k, c_start + m.start()))
            if has_bat:
                bat_mentioned_prior = True
                step_had_bat = True
        prev_step_bat = step_had_bat and not step_disconnected_bat and not acts
        if not acts:
            continue
        # Check EVERY real-cell connection in the step (polarity + protection must precede or accompany each one).
        pol_positions: list[tuple[int, int]] = []
        for k, x in enumerate(sents):
            if UNRELATED_POL_OBJ.search(x) and not BAT_POL_OBJ.search(x):
                continue
            m = _affirmed_pos(polarity, x, None)
            if m:
                pol_positions.append((k, m.start()))
        if not pol_positions:
            r.add("GL011", "error", f"battery step without a polarity check in the same step: '{step_name(i)}'",
                  hint="Put 'DMM-verify lead polarity before plugging in' inside this step, not in a separate note.")
        else:
            any_late = False
            for act_k, act_off in acts:
                # Find any polarity check that precedes (or tightly qualifies) this connection.
                ok_for_act = False
                for pk, poff in pol_positions:
                    if pk < act_k or (pk == act_k and poff <= act_off):
                        ok_for_act = True
                        break
                    if pk == act_k and act_off < poff:
                        between = sents[act_k][act_off:poff]
                        if re.search(r"\b(?:only\s+)?after\s+(?:checking|verifying|confirming|metering)\b", between, re.I):
                            ok_for_act = True
                            break
                if not ok_for_act:
                    any_late = True
                    break
            if any_late:
                r.add("GL011", "error", f"battery step connects first and checks polarity after: '{step_name(i)}'",
                      hint="Check polarity first, then connect.")
        # GL017: fuse / current-limited path must appear BEFORE or WITH each connection (not installed after connecting,
        # and not satisfied by an earlier "turn off the current-limited bench PSU" sentence).
        prot_ok = True
        for act_k, act_off in acts:
            act_prot = False
            for k, x in enumerate(sents):
                if DISABLED_LIMIT.search(x):
                    continue
                if SUPPLY_OFF.search(x) and not re.search(r"\bfuse\b|\bPTC\b|polyfuse|breaker", x, re.I):
                    continue
                pm = _affirmed_pos(CELL_PROTECT, x, None)
                if pm is None:
                    continue
                if k < act_k:
                    # Only accept an earlier sentence if it refers to fuse/PTC/breaker or battery/cell path (not unrelated PSU setup).
                    if re.search(r"\bfuse\b|\bPTC\b|polyfuse|breaker", x, re.I) or re.search(TOPICS["battery"], x, re.I):
                        act_prot = True
                        break
                elif k == act_k:
                    if pm.start() <= act_off:
                        act_prot = True
                        break
                    between = x[act_off:pm.start()]
                    if re.search(r"\b(?:through|via|with|using|in\s+series)\b", between, re.I) and not LATER.search(between):
                        act_prot = True
                        break
            if not act_prot:
                prot_ok = False
                break
        if not prot_ok:
            r.add("GL017", "error", f"battery step connects a cell without a fuse or current-limited path in the same step: '{step_name(i)}'",
                  hint="Connect the cell through an inline fuse or current-limited path before/during connection (docs/bringup-standard.md).")
    # GL015: a bench supply on the battery pins bypasses the charger/protection path.
    cell_live_before = False
    gl15_prev_bat = False
    for i, step in enumerate(steps):
        if step.lstrip().startswith("#"):
            continue
        sents = sentences(step)
        step_mentioned_psu = False
        gl15_bat_prior = gl15_prev_bat
        gl15_had_bat = False
        gl15_disc_bat = False
        for k, x in enumerate(sents):
            if re.search(SUPPLY, x, re.I) and not SUPPLY_OFF.search(x):
                step_mentioned_psu = True
            # Check clause-by-clause for PSU physical disconnection, USB/charger reconnection while PSU is on VBAT,
            # real-cell connect/disconnect, and new PSU-on-VBAT hookups (including post-verb USB_ON in the same step!).
            clauses = _expand_bat_clauses(x)
            for c_idx, (c_start, cl) in enumerate(clauses):
                if psu_on_vbat_step is not None:
                    if _affirmed(SUPPLY_PHYS_OFF.pattern, cl, None):
                        psu_on_vbat_step = None
                    elif _affirmed(USB_ON, cl, None) and not _affirmed(USB_OFF, cl, None):
                        r.add("GL015", "error", f"USB / charger connected while bench supply is still on the battery connector: '{step_name(i)}'",
                              hint="Turn the bench PSU off and physically disconnect it from VBAT before plugging in any charger or USB host.")
                        psu_on_vbat_step = None
                # Track real-cell state dynamically inside the step (before AND after PSU hookups).
                if _affirmed(bat_neg_re.pattern, cl, None):
                    cell_live_before = False
                    gl15_disc_bat = True
                is_real_cell_act = (
                    not (re.search(SUPPLY, cl, re.I) and re.search(BAT_TARGET, cl, re.I) and not SUPPLY_OFF.search(cl))
                    and not (step_mentioned_psu and re.search(BAT_TARGET, cl, re.I) and re.search(r"\bit\b", cl, re.I))
                    and (
                        (re.search(TOPICS["battery"], cl, re.I) and not _affirmed(bat_neg_re.pattern, cl, None) and _affirmed(connect, cl))
                        or (gl15_bat_prior and _affirmed(PRONOUN_CONNECT, cl))
                    )
                )
                if is_real_cell_act:
                    if psu_on_vbat_step is not None:
                        r.add("GL015", "error", f"real cell connected while bench supply is still on the battery connector: '{step_name(i)}'",
                              hint="Turn the bench PSU off and physically disconnect it from VBAT before connecting a real cell.")
                        psu_on_vbat_step = None
                    cell_live_before = True
                if re.search(TOPICS["battery"], cl, re.I) and not _affirmed(bat_neg_re.pattern, cl, None):
                    gl15_bat_prior = True
                    gl15_had_bat = True

                # Now check whether THIS clause connects a bench PSU to VBAT (same-sentence or multi-sentence pronoun).
                if SUPPLY_OFF.search(cl):
                    continue
                has_psu_here = bool(re.search(SUPPLY, cl, re.I)) or (step_mentioned_psu and bool(re.search(r"\bit\b", cl, re.I)))
                has_psu_sent = bool(re.search(SUPPLY, x, re.I)) or step_mentioned_psu
                if not (has_psu_sent and re.search(BAT_TARGET, cl, re.I) and (has_psu_here or re.search(SUPPLY, x[:c_start + len(cl)], re.I))):
                    continue
                vm = _affirmed_pos(SUPPLY_VERB, cl, BEFORE)
                if vm is None:
                    continue
                v = (c_start + vm.start(), c_start + vm.end())
                if re.search(r"\bcurrent.?limit\b", x[:v[0]], re.I) and not re.search(r"connect|attach|apply|(?<!back-)feed|clip|plug|power\s+on", cl, re.I):
                    continue
                psu_on_vbat_step = i
                # Build ordered list of (step_idx, sent_idx, text) strictly before this supply-on-battery action.
                floor = max(after_reflow, (power + 1) if (power is not None and i > power) else 0)
                prior_sents: list[tuple[int, int, str]] = []
                for st_idx in range(floor, i):
                    if steps[st_idx].lstrip().startswith("#"):
                        continue
                    for s_idx, y in enumerate(sentences(steps[st_idx])):
                        prior_sents.append((st_idx, s_idx, y))
                for s_idx in range(k):
                    prior_sents.append((i, s_idx, sents[s_idx]))
                same_prefix = x[:v[0]]
                last_usb_off = None
                last_usb_on = None
                ev_idx = 0
                for _, _, y in prior_sents:
                    for pcl in PAIR_CLAUSE.split(y):
                        if _affirmed(USB_OFF, pcl, None):
                            last_usb_off = ev_idx
                        if _affirmed(USB_ON, pcl, None):
                            last_usb_on = ev_idx
                        ev_idx += 1
                for pcl in PAIR_CLAUSE.split(same_prefix):
                    if _affirmed(USB_OFF, pcl, None):
                        last_usb_off = ev_idx
                    if _affirmed(USB_ON, pcl, None):
                        last_usb_on = ev_idx
                    ev_idx += 1
                prefix_usb_live = last_usb_on is not None and (last_usb_off is None or last_usb_on >= last_usb_off)
                same_with_usb_off = bool(
                    not prefix_usb_live
                    and re.search(r"\bwith\b[^.;\n]{0,40}(?:USB|charger)[^.;\n]{0,30}(?:unplugged|disconnected)", x[v[0]:], re.I)
                    and not _affirmed(USB_ON, x[v[1]:], None)
                )
                if same_with_usb_off:
                    last_usb_off = ev_idx
                usb_ok = last_usb_off is not None and (last_usb_on is None or last_usb_off > last_usb_on)
                if not usb_ok:
                    r.add("GL015", "error", f"bench supply on the battery connector without first disconnecting USB / charger inputs: '{step_name(i)}'",
                          hint="Unplug USB and every charger input first: a bench PSU cannot sink charge current, so a live charger pushes current into the PSU and drives its voltage up.")
                # Check dynamic live-cell state right before this PSU-on-VBAT action!
                if cell_live_before:
                    r.add("GL015", "error", f"bench supply on the battery connector without disconnecting the real cell first: '{step_name(i)}'",
                          hint="Disconnect the real battery cell before connecting a bench PSU to VBAT.")
                pol_prior = any(
                    _affirmed(polarity, y, None) and BAT_POL_OBJ.search(y)
                    for _, _, y in prior_sents
                ) or (
                    _affirmed(polarity, same_prefix, None)
                    and (not UNRELATED_POL_OBJ.search(same_prefix) or BAT_POL_OBJ.search(same_prefix))
                ) or any(
                    _affirmed(polarity, sents[s_idx], None) and (not UNRELATED_POL_OBJ.search(sents[s_idx]) or BAT_POL_OBJ.search(sents[s_idx]))
                    for s_idx in range(k)
                )
                if not pol_prior:
                    r.add("GL015", "error", f"bench supply on the battery connector before a polarity check of that connector: '{step_name(i)}'",
                          hint="DMM-verify BAT+ / BAT- polarity first, then connect the supply.")
                # Current limit must be set BEFORE or WITH the PSU hookup (never "connect, then set limit at 100 mA").
                prev_non_hdr = next((idx for idx in range(i - 1, -1, -1) if not steps[idx].lstrip().startswith("#")), None)
                post_v = x[v[1]:]
                post_lim_m = re.search(TOPICS["current_limit"], post_v, re.I)
                post_lim_ok = False
                if post_lim_m:
                    between_v = post_v[:post_lim_m.start()]
                    post_lim_ok = (
                        bool(re.search(r"\b(?:with|at|using|under)\b", between_v, re.I))
                        and not LATER.search(between_v)
                        and not re.search(r"[;,]\s*(?:set|adjust|configure|dial|program)\b|\b(?:and\s+)?(?:set|adjust|configure|dial|program)\b", between_v, re.I)
                    )
                same_sent_lim = _is_active_limit_sentence(x) and (_is_active_limit_sentence(same_prefix) or post_lim_ok)
                lim_ok = (
                    not DISABLED_LIMIT.search(step)
                    and (
                        same_sent_lim
                        or any(_is_active_limit_sentence(sents[s_idx]) for s_idx in range(k))
                        or (prev_non_hdr is not None and not INJECT_SENT.search(steps[prev_non_hdr])
                            and any(_is_active_limit_sentence(y) for y in sentences(steps[prev_non_hdr])))
                    )
                )
                if not lim_ok:
                    r.add("GL017", "error", f"bench supply on the battery connector without a current limit: '{step_name(i)}'",
                          hint="Set a current limit on the bench supply before feeding the battery connector.")
                # Scan the remainder of THIS clause after the hookup verb for immediate same-clause USB_ON!
                tail_after_v = cl[vm.end():]
                if psu_on_vbat_step is not None and _affirmed(USB_ON, tail_after_v, None) and not _affirmed(USB_OFF, tail_after_v, None):
                    r.add("GL015", "error", f"USB / charger connected while bench supply is still on the battery connector: '{step_name(i)}'",
                          hint="Turn the bench PSU off and physically disconnect it from VBAT before plugging in any charger or USB host.")
                    psu_on_vbat_step = None
        gl15_prev_bat = gl15_had_bat and not gl15_disc_bat and not cell_live_before
    if power is not None:
        # Accept stop rules from general guide intro (before first phase/numbered step) or from powered steps only
        # (never an unpowered Phase 5 continuity beep note or routine setup "set limit, turn output off").
        first_phase = next((idx for idx, st in enumerate(steps)
                            if (idx > 0 and st.lstrip().startswith("#"))
                            or re.match(r"^\s*(?:\d+[.)]\s|(?i:step)\s+\d+\b)", st)),
                           power)
        stop_steps = steps[:min(first_phase, power)] + steps[power:]
        stop = any(
            _affirmed(POWER_STOP_ACTION, y, None)
            and re.search(POWER_STOP_FAULT, y, re.I)
            and POWER_STOP_COND.search(y)
            for st in stop_steps if not st.lstrip().startswith("#") for y in sentences(st)
        )
        if not stop:
            r.add("GL016", "error", "powered phase has no stop condition",
                  hint="Say to cut power / switch off when the current limit is hit, a part overheats, smokes, or a rail is out of range.")
    # Coating counts where a step's lead affirms it OR a step explicitly instructs applying coating
    # ("Do not apply conformal coating" or "corrosion under coating" does NOT count).
    coat_apply_re = r"\b(?:apply|spray|brush|perform|do)\w*\s+(?:a\s+|the\s+|any\s+)?(?:conformal\s+)?coat(?:ing)?\b|\bconformal\s+coat\b"
    cs = next((i for i, x in enumerate(steps) if not x.lstrip().startswith("#") and x.splitlines()
               and _affirmed(TOPICS["coating"], step_lead(x.splitlines()[0]), None)
               and not re.search(r"\bunder\s+(?:conformal\s+)?coating\b", step_lead(x.splitlines()[0]), re.I)), None)
    if cs is None:
        cs = next((i for i, x in enumerate(steps) if not x.lstrip().startswith("#")
                   and any(_affirmed(coat_apply_re, s, None) for s in sentences(x))), None)
    if cs is not None:
        # Cleaning must be board cleaning after reflow (never Phase 1 stencil cleaning before reflow).
        clean_floor = after_reflow if after_reflow <= cs else 0
        ci = cs if mentions(steps[cs], "clean", affirmative=True) else first(steps, "clean", clean_floor, affirmative=True)
        if ci is not None and ci < cs and re.search(r"\bstencil\b", steps[ci], re.I) and not re.search(r"\bflux\b", steps[ci], re.I):
            ci = first(steps, "clean", ci + 1, affirmative=True)
        same_step_reversed = False
        coat_m = _affirmed_pos(coat_apply_re, steps[cs], None) or _affirmed_pos(TOPICS["coating"], steps[cs], None)
        if ci == cs:
            clean_off = _topic_pos(steps[cs], "clean", affirmative=True)
            if (clean_off is not None and coat_m is not None and coat_m.start() < clean_off
                    and not re.search(r"\b(?:before (?:any )?(?:conformal )?coat|coating last)\b", steps[cs], re.I)):
                same_step_reversed = True
        if ci is None or ci > cs or same_step_reversed:
            r.add("GL012", "warning", "conformal coating without a cleaning / dry-out step before it",
                  hint="Trapped flux + skin oil under coating grows dendrite shorts.")
        else:
            # Drying must be affirmed AFTER cleaning and BEFORE coating (never before cleaning or after coating).
            clean_off = _topic_pos(steps[ci], "clean", affirmative=True) or 0
            if ci == cs:
                lead_cs = step_lead(steps[cs].splitlines()[0]) if steps[cs].splitlines() else ""
                coat_lead_last = bool(re.search(r"\bcoating last\b", lead_cs, re.I))
                if coat_lead_last:
                    dry_text = steps[cs][clean_off:]
                else:
                    dry_text = steps[cs][clean_off:coat_m.start()] if coat_m and coat_m.start() > clean_off else steps[cs][clean_off:]
                dried = any(_affirmed(DRY_RE, y, None) for y in sentences(dry_text))
            else:
                dried = any(_affirmed(DRY_RE, y, None) for y in sentences(steps[ci][clean_off:]))
                if not dried:
                    dried = any(_affirmed(DRY_RE, y, None) for st in steps[ci + 1:cs] for y in sentences(st))
                if not dried and coat_m is not None:
                    dried = any(_affirmed(DRY_RE, y, None) for y in sentences(steps[cs][:coat_m.start()]))
            if not dried:
                r.add("GL012", "warning", "cleaned before conformal coating but no drying / evaporation step",
                      hint="Let the IPA evaporate or bake the board dry before coating; trapped solvent blisters the coat.")
    if at["log"] is None:
        r.add("GL013", "warning", "no first-article log / record step")
    # A re-check must reference electrical/short/gate verification (never "repeat the photograph" or "rerun firmware tests").
    recheck = (
        r"\bre-?(?:check|test|meter|measur\w*)\s+(?:\w+\s+){0,4}(?:checks?|short\w*|rail\w*|continuity|GND|ground|cold|gate\w*|5[A-D]|divider\w*|feedback|isolation|steps?\s+\d|electrical)|"
        r"\b(?:short\w*|rail\w*|continuity|cold|gate\w*|5[A-D]|divider\w*|feedback|isolation)\s+(?:\w+\s+){0,3}re-?(?:check|test|measur\w*)|"
        r"\bre-?run\s+(?:\w+\s+){0,6}(?:short\w*|continuity|cold|gates?|5[A-D]|divider\w*|feedback|isolation|electrical|steps?\s+\d)|"
        r"\b(?:check|test|meter|measure)\w*\s+(?:\w+\s+){0,4}(?:short\w*|rail\w*|continuity|GND|ground|gate\w*|divider\w*)\s+(?:\w+\s+){0,3}again\b|"
        r"\brepeat\s+(?:\w+\s+){0,8}(?:short\w*|cold\s+checks?|rail\w*|continuity|gates?|5[A-D]|electrical)"
    )
    for i, step in enumerate(steps):
        if not step.splitlines():
            continue
        title = step.splitlines()[0]
        # Judge the step by its lead (bold lead or first sentence), plus post-cold-check mechanical/wire soldering.
        lead = step_lead(title)
        if title.lstrip().startswith("#") or NEGATED.search(lead) or re.match(r"^(?:record|log)\b", lead, re.I):
            continue
        is_rework_lead = bool(TITLE_REWORK.search(lead))
        is_late_mech = (
            i >= after_reflow
            and (at["short_gnd"] is not None and i > at["short_gnd"])
            and mentions(step, "mechanical", affirmative=True)
        )
        if not (is_rework_lead or is_late_mech):
            continue
        # Recheck must follow the LAST rework/mechanical action in the step and precede any subsequent power-on action.
        rw_action_re = re.compile(
            r"touch.?up|bodge|re-?solder|desolder|(?<!each )(?<!any )(?<!post-)(?<!rechecked )\brework\b(?!\s+(?:record|blocks|occurred))",
            re.I,
        )
        rw_matches = list(rw_action_re.finditer(step)) if is_rework_lead else list(re.finditer(TOPICS["mechanical"], step, re.I))
        rw_end = rw_matches[-1].end() if rw_matches else 0
        same_pwr = _first_power_pos(step[rw_end:])
        same_pwr_abs = (rw_end + same_pwr) if same_pwr is not None else None
        rechecked = any(
            s_off + m.start() >= rw_end and (same_pwr_abs is None or s_off + m.start() < same_pwr_abs)
            for s_off, s in _sent_spans(step)
            for m in [_affirmed_pos(recheck, s)] if m is not None
        )
        if not rechecked and same_pwr_abs is None:
            # Look ahead up to 3 non-heading steps (headings do not consume lookahead slots).
            seen_non_hdr = 0
            for st in steps[i + 1:]:
                if st.lstrip().startswith("#"):
                    continue
                seen_non_hdr += 1
                if seen_non_hdr > 3:
                    break
                st_pwr = _first_power_pos(st)
                rc_pos = next(
                    (s_off + m.start() for s_off, s in _sent_spans(st)
                     for m in [_affirmed_pos(recheck, s)] if m is not None),
                    None,
                )
                if rc_pos is not None and (st_pwr is None or rc_pos < st_pwr):
                    rechecked = True
                    break
                if st_pwr is not None:
                    break  # power applied before re-checking after rework
        if not rechecked:
            r.add("GL014", "warning", f"rework step without a re-check of the short gates before power: '{step_name(i)}'",
                  hint="After any rework or post-check soldering, re-run every critical Gate 5A, 5B and 5C check plus Gate 5D on touched circuits before power.")
    r.summary = {"guide": path, "steps": len(steps),
                 "found": ", ".join(t for t, i in at.items() if i is not None)}
    return r
