import re
from pathlib import Path

import pytest

from pcbkit import converge as cv
from pcbkit.cli import main

ROOT = Path(__file__).resolve().parents[1]
CHECKLIST = ROOT / "templates/convergence-checklist.md"
DOMAINS = [n for n, _ in cv.checklist_domains(CHECKLIST.read_text())]
REVIEWERS = ["gpt", "gemini", "claude"]


def rules(r, sev="error"):
    return {f.rule for f in r.findings if f.severity == sev}


@pytest.fixture
def review(tmp_path):
    art = tmp_path / "design"
    art.mkdir()
    (art / "board.net").write_text("(export (version E))\n")
    (art / "notes.md").write_text("# Notes\nVBUS 5 V\n")
    d = tmp_path / "rv"
    cv.init(d, "demo", [str(art)], str(CHECKLIST), REVIEWERS)
    return d


def part_codes(d, loop, rnd):
    """Per part, every code a reviewer must acknowledge: the PACKET-MID codes and the PACKET-END token."""
    return [re.findall(r"^PACKET-MID ([0-9a-f]{12})$", p.read_text(), re.M)
            + [re.search(r"token ([0-9a-f]{12})\s*$", p.read_text()).group(1)]
            for p in sorted((d / f"loop-{loop}").glob(f"{rnd}-part*.md"))]


def tokens(d, loop, rnd):
    return [c for part in part_codes(d, loop, rnd) for c in part]


ACK_ALL = ("sed -n -e 's/^PACKET-END part [0-9]*\\/[0-9]* token \\([0-9a-f]*\\)$/PACKET-ACK \\1/p' "
           "-e 's/^PACKET-MID \\([0-9a-f]*\\)$/PACKET-ACK \\1/p'")


def answer(tmp_path, name, toks, verdict="SHIP", findings=(), domains=None, rnd="blind"):
    doms = domains if domains is not None else ({"Safety": "PASS"} if rnd == "blind" else {n: "PASS" for n in DOMAINS})
    lines = [f"PACKET-ACK {t}" for t in toks]
    lines += [f"FINDING | {sev} | Power and battery | board.net:1 | {text}" for sev, text in findings]
    lines += [f"DOMAIN | {n} | {res}" for n, res in doms.items()]
    lines.append(f"VERDICT: {verdict}")
    p = tmp_path / f"{name}.md"
    p.write_text("\n".join(lines) + "\n")
    return str(p)


def run_round(d, tmp_path, loop, rnd, per=None):
    cv.packet(d, loop, rnd)
    toks = tokens(d, loop, rnd)
    for rv in REVIEWERS:
        kw = (per or {}).get(rv, {})
        cv.record(d, loop, rnd, rv, [answer(tmp_path, f"{loop}{rnd}{rv}", kw.pop("toks", toks), rnd=rnd, **kw)])


def run_loop(d, tmp_path, loop, blind=None, checklist=None):
    run_round(d, tmp_path, loop, "blind", blind)
    run_round(d, tmp_path, loop, "checklist", checklist)


def test_two_clean_loops_converge(review, tmp_path):
    run_loop(review, tmp_path, 1)
    run_loop(review, tmp_path, 2)
    r = cv.gate(review)
    assert r.count("error") == 0, [f.line() for f in r.findings]
    assert r.summary["verdict"] == "CONVERGED"
    assert "not proof" in r.summary["meaning"]


def test_one_clean_loop_is_not_enough(review, tmp_path):
    run_loop(review, tmp_path, 1)
    r = cv.gate(review)
    assert "CV015" in rules(r) and r.summary["verdict"] == "NOT CONVERGED"


def test_needs_three_reviewers(tmp_path):
    with pytest.raises(ValueError):
        cv.init(tmp_path / "x", "demo", [str(CHECKLIST)], str(CHECKLIST), ["a", "b", "a"])


def test_checklist_needs_a_safety_domain(tmp_path):
    ck = tmp_path / "ck.md"
    ck.write_text("## Looks\n- nice\n")
    with pytest.raises(ValueError):
        cv.init(tmp_path / "x", "demo", [str(ck)], str(ck), REVIEWERS)


def test_blind_packet_has_no_checklist_or_findings(review, tmp_path):
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("MAJOR", "EN tied to its own rail")]}})
    cv.packet(review, 2, "blind")
    text = (review / "loop-2/blind-part1.md").read_text()
    assert "EN tied to its own rail" not in text and "Power and battery" not in text
    assert "Do NOT call any tools" in text


def test_checklist_packet_carries_earlier_findings(review, tmp_path):
    run_round(review, tmp_path, 1, "blind", {"gemini": {"findings": [("MAJOR", "EN tied to its own rail")]}})
    cv.packet(review, 1, "checklist")
    text = (review / "loop-1/checklist-part1.md").read_text()
    assert "EN tied to its own rail" in text and "## Power and battery [safety]" in text


def test_checklist_round_waits_for_all_blind_answers(review, tmp_path):
    cv.packet(review, 1, "blind")
    cv.record(review, 1, "blind", "gpt", [answer(tmp_path, "g", tokens(review, 1, "blind"))])
    with pytest.raises(ValueError):
        cv.packet(review, 1, "checklist")


def test_next_loop_waits_for_last_loop(review, tmp_path):
    run_round(review, tmp_path, 1, "blind")
    with pytest.raises(ValueError):
        cv.packet(review, 2, "blind")


def test_one_safety_partial_blocks_without_majority(review, tmp_path):
    run_loop(review, tmp_path, 1)
    doms = {n: "PASS" for n in DOMAINS} | {"Bring-up and bench procedure": "PARTIAL"}
    run_loop(review, tmp_path, 2, checklist={"claude": {"domains": doms}})
    r = cv.gate(review)
    assert "CV008" in rules(r) and r.summary["verdict"] == "NOT CONVERGED"


def test_missing_safety_rating_blocks(review, tmp_path):
    run_loop(review, tmp_path, 1)
    doms = {n: "PASS" for n in DOMAINS if n != "Power and battery"}
    run_round(review, tmp_path, 2, "blind")
    cv.packet(review, 2, "checklist")
    toks = tokens(review, 2, "checklist")
    r = cv.record(review, 2, "checklist", "gpt", [answer(tmp_path, "nodom", toks, rnd="checklist", domains=doms)])
    assert "CV014" in rules(r)
    assert "gpt" not in {t["reviewer"] for t in cv.load(review)["transcript"] if t["loop"] == 2 and t["round"] == "checklist"}
    for rv in ("gemini", "claude"):
        cv.record(review, 2, "checklist", rv, [answer(tmp_path, f"ok{rv}", toks, rnd="checklist")])
    assert {"CV002"} <= rules(cv.gate(review))


def test_blocking_finding_in_last_loop_blocks_even_when_fixed(review, tmp_path):
    run_loop(review, tmp_path, 1)
    run_loop(review, tmp_path, 2, checklist={"gemini": {"findings": [("MAJOR", "gate passes an open divider")],
                                                        "verdict": "SHIP AFTER FIXES"}})
    led = cv.load(review)
    for f in led["finding"]:
        f["disposition"], f["evidence"] = "FIXED", "commit abc, test_open_divider"
    cv.save(review, led)
    r = cv.gate(review)
    assert "CV008" in rules(r) and "CV006" not in rules(r)


def test_open_major_from_earlier_loop_blocks(review, tmp_path):
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("CRITICAL", "battery before polarity check")],
                                                 "verdict": "DO NOT SHIP"}})
    run_loop(review, tmp_path, 2)
    assert "CV006" in rules(cv.gate(review))


def test_dispositions_need_evidence_and_approval(review, tmp_path):
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("CRITICAL", "a"), ("MAJOR", "b"), ("MAJOR", "c")],
                                                 "verdict": "DO NOT SHIP"}})
    run_loop(review, tmp_path, 2)
    led = cv.load(review)
    a, b, c = led["finding"]
    a["disposition"], a["evidence"] = "LIMITATION", "docs/limits.md"
    b["disposition"], b["evidence"] = "DISPUTED", "datasheet p.12"
    c["disposition"] = "FIXED"
    cv.save(review, led)
    msgs = " ".join(f.message for f in cv.gate(review).findings if f.rule == "CV007")
    assert "cannot be closed as a limitation" in msgs and "approved_by" in msgs and "without evidence" in msgs
    b["approved_by"] = "A. Engineer"
    a["disposition"], a["evidence"] = "FIXED", "commit def, test_a"
    c["evidence"] = "commit def, test_c"
    cv.save(review, led)
    run_loop(review, tmp_path, 3)                 # loop 1 had blocking findings: loops 2 and 3 must both be clean
    r = cv.gate(review)
    assert r.count("error") == 0, [f.line() for f in r.findings]


def test_duplicate_follows_same_as(review, tmp_path):
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("MAJOR", "x")], "verdict": "DO NOT SHIP"},
                                         "claude": {"findings": [("MAJOR", "x again")], "verdict": "DO NOT SHIP"}})
    run_loop(review, tmp_path, 2)
    led = cv.load(review)
    first, dup = led["finding"]
    dup["disposition"], dup["same_as"] = "DUPLICATE", first["id"]
    cv.save(review, led)
    assert "CV006" in rules(cv.gate(review))
    first["disposition"], first["evidence"] = "FIXED", "commit 1, test_x"
    cv.save(review, led)
    run_loop(review, tmp_path, 3)
    assert cv.gate(review).count("error") == 0


def test_truncated_input_does_not_count(review, tmp_path):
    run_loop(review, tmp_path, 1)
    cv.packet(review, 2, "blind")
    toks = tokens(review, 2, "blind")
    r = cv.record(review, 2, "blind", "gemini", [answer(tmp_path, "cut", toks[:-1])])
    assert "CV004" in rules(r)
    led = cv.load(review)
    assert not [t for t in led["transcript"] if t["loop"] == 2] and len(led["rejected"]) == 1
    assert "CV004" in rules(cv.gate(review), "warning") and "CV002" in rules(cv.gate(review))
    # the reviewer can be asked again; the rejected answer stays on file
    assert cv.record(review, 2, "blind", "gemini", [answer(tmp_path, "whole", toks)]).count("error") == 0
    assert (review / led["rejected"][0]["path"]).exists()


def test_gate_rederives_acks_from_the_answer(review, tmp_path):
    run_loop(review, tmp_path, 1)
    run_loop(review, tmp_path, 2)
    ans = review / "loop-2/blind-gpt.md"
    led = cv.load(review)
    text = ans.read_text()
    first = tokens(review, 2, "blind")[0]
    ans.write_text(text.replace(f"PACKET-ACK {first}\n", ""))
    for t in led["transcript"]:
        if t["path"].endswith("blind-gpt.md"):
            t["sha256"] = cv.sha256(ans)          # a forged ledger that hides the missing acknowledgement
    cv.save(review, led)
    assert "CV004" in rules(cv.gate(review))


def test_large_artifacts_split_into_acknowledged_parts(tmp_path):
    art = tmp_path / "big"
    art.mkdir()
    for i in range(4):
        (art / f"f{i}.txt").write_text("x" * 15_000)
    d = tmp_path / "rv"
    cv.init(d, "big", [str(art)], str(CHECKLIST), REVIEWERS, part_bytes=30_000)
    r = cv.packet(d, 1, "blind")
    codes = part_codes(d, 1, "blind")
    assert r.summary["parts"] == len(codes) > 1
    for p in (d / "loop-1").glob("blind-part*.md"):
        assert p.stat().st_size <= 30_000
    # every answer file acknowledges part 1 only: the other parts were not read
    one = cv.record(d, 1, "blind", "gpt", [answer(tmp_path, f"one{i}", codes[0]) for i in range(len(codes))])
    assert "CV004" in rules(one)
    with pytest.raises(ValueError):
        cv.record(d, 1, "blind", "gpt", [answer(tmp_path, "all", tokens(d, 1, "blind"))])   # one file for N parts


def test_changed_artifact_after_last_loop_blocks(review, tmp_path):
    run_loop(review, tmp_path, 1)
    run_loop(review, tmp_path, 2)
    (review.parent / "design/notes.md").write_text("# Notes\nVBUS 20 V\n")
    assert "CV005" in rules(cv.gate(review))


def test_edited_answer_or_downgraded_severity_detected(review, tmp_path):
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("MAJOR", "x")], "verdict": "DO NOT SHIP"}})
    run_loop(review, tmp_path, 2)
    led = cv.load(review)
    led["finding"][0]["severity"] = "MINOR"
    cv.save(review, led)
    assert "CV011" in rules(cv.gate(review))
    ans = review / "loop-2/blind-claude.md"
    ans.write_text(ans.read_text() + "\nlater edit\n")
    assert len([f for f in cv.gate(review).findings if f.rule == "CV011"]) >= 2


def test_changed_checklist_blocks(review, tmp_path, monkeypatch):
    run_loop(review, tmp_path, 1)
    led = cv.load(review)
    led["review"]["checklist_sha256"] = "0" * 64
    cv.save(review, led)
    assert "CV012" in rules(cv.gate(review))


def test_max_loops_escalates(review, tmp_path):
    bad = {"gpt": {"findings": [("MAJOR", "still wrong")], "verdict": "DO NOT SHIP"}}
    for n in (1, 2, 3):
        run_loop(review, tmp_path, n, checklist={k: dict(v) for k, v in bad.items()})
    assert "CV009" in rules(cv.gate(review))
    with pytest.raises(ValueError):
        cv.packet(review, 4, "blind")


def test_record_needs_verdict_and_known_reviewer(review, tmp_path):
    cv.packet(review, 1, "blind")
    p = tmp_path / "nov.md"
    p.write_text("".join(f"PACKET-ACK {t}\n" for t in tokens(review, 1, "blind")) + "DOMAIN | Safety | PASS\n")
    assert "CV013" in rules(cv.record(review, 1, "blind", "gpt", [str(p)]))
    with pytest.raises(ValueError):
        cv.record(review, 1, "blind", "nobody", [str(p)])
    cv.record(review, 1, "blind", "gpt", [answer(tmp_path, "good", tokens(review, 1, "blind"))])
    with pytest.raises(ValueError):
        cv.record(review, 1, "blind", "gpt", [str(p)])


def test_parser_tolerates_markdown():
    got = cv.parse_answer("- `FINDING | major | Power | a.py:1 | bad thing`\n**VERDICT: DO NOT SHIP**\n"
                          "DOMAIN | Power and battery | partial\n")
    assert got["verdict"] == "DO NOT SHIP"
    assert got["findings"][0]["severity"] == "MAJOR" and got["findings"][0]["summary"] == "bad thing"
    assert got["domains"] == [("Power and battery", "PARTIAL")]


def test_cli_round_trip(review, tmp_path, capsys):
    assert main(["converge", "gate", str(review)]) == 1
    assert main(["converge", "packet", str(review), "--loop", "1", "--round", "checklist"]) == 2
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "convergence.toml").write_text("[review]\nname = 'x'\n")
    assert main(["converge", "gate", str(bad)]) == 2


def test_run_sends_parts_and_records(review, tmp_path):
    cv.packet(review, 1, "blind")
    acks = "".join(f"PACKET-ACK {t}\\n" for t in tokens(review, 1, "blind"))
    good = f"printf '{acks}DOMAIN | Safety | PASS\\nVERDICT: SHIP\\n'"
    r = cv.run(review, 1, "blind", {"gpt": good, "gemini": good + " # second model", "claude": "exit 3"})
    assert "CV016" in rules(r)
    assert {t["reviewer"] for t in cv.load(review)["transcript"]} == {"gpt", "gemini"}
    r = cv.run(review, 1, "blind", {"gpt": "exit 9", "claude": good + " # third model"})
    assert r.count("error") == 0
    assert {t["reviewer"] for t in cv.load(review)["transcript"]} == set(REVIEWERS)


def test_run_reads_packet_on_stdin(review, tmp_path):
    cv.packet(review, 1, "blind")
    # the reviewer echoes the token it can only see at the end of its input
    cmd = ACK_ALL + "; echo 'DOMAIN | Safety | PASS'; echo 'VERDICT: SHIP'"
    r = cv.run(review, 1, "blind", {x: cmd + f" # {x}" for x in REVIEWERS})
    assert r.count("error") == 0, [f.line() for f in r.findings]


def test_cli_run(review, tmp_path):
    assert main(["converge", "packet", str(review), "--loop", "1", "--round", "blind"]) == 0
    cmd = ACK_ALL + "; echo 'DOMAIN | Safety | PASS'; echo 'VERDICT: SHIP'"
    args = ["converge", "run", str(review), "--loop", "1", "--round", "blind"]
    for rv in REVIEWERS:
        args += ["--cmd", f"{rv}={cmd} # {rv}"]
    assert main(args) == 0
    assert len(cv.load(review)["transcript"]) == 3


def test_checklist_parts_carry_the_findings_for_their_own_files(tmp_path):
    art = tmp_path / "big"
    art.mkdir()
    for i in range(4):
        (art / f"f{i}.txt").write_text("x" * 15_000)
    d = tmp_path / "rv"
    cv.init(d, "big", [str(art)], str(CHECKLIST), REVIEWERS, part_bytes=40_000)
    cv.packet(d, 1, "blind")
    codes = part_codes(d, 1, "blind")
    for rv in REVIEWERS:
        files = []
        for k, toks in enumerate(codes):
            p = tmp_path / f"{rv}{k}.md"
            p.write_text("\n".join([f"PACKET-ACK {t}" for t in toks] + ([
                f"FINDING | MAJOR | Safety | big/f0.txt:1 | first-file defect {rv}",
                f"FINDING | MAJOR | Safety | f3.txt:2 | last-file defect {rv}",
                f"FINDING | MINOR | Safety | elsewhere.c:9 | unlisted-file defect {rv}"] if k == 0 else []) + [
                "DOMAIN | Safety | PASS", "VERDICT: SHIP AFTER FIXES"]) + "\n")
            files.append(str(p))
        assert cv.record(d, 1, "blind", rv, files).count("error") == 0
    r = cv.packet(d, 1, "checklist")
    parts = [p.read_text() for p in sorted((d / "loop-1").glob("checklist-part*.md"))]
    assert r.summary["parts"] == len(parts) > 1
    for text in parts:
        assert len(text.encode()) <= 40_000
        assert ("first-file defect" in text) == ("f0.txt (" in text)
        assert ("last-file defect" in text) == ("f3.txt (" in text)
    assert "unlisted-file defect gpt" in parts[0]
    assert sum(t.count("defect gemini") for t in parts) == 3


# ---------------------------------------------------------------- triage of loop-1 review findings

def test_worst_verdict_of_a_multi_part_answer_wins():
    got = cv.parse_answer("VERDICT: DO NOT SHIP\nmore text\nVERDICT: SHIP\n")
    assert got["verdict"] == "DO NOT SHIP"


def test_qualified_verdict_or_domain_does_not_pass():
    assert cv.parse_answer("VERDICT: SHIP if the divider is fixed\n")["verdict"] == ""
    assert cv.parse_answer("**VERDICT: SHIP**.\n")["verdict"] == "SHIP"
    got = cv.parse_answer("DOMAIN | Safety | PASS except the battery step\nDOMAIN | Other | NA\n")
    assert got["domains"] == [("Safety", "PARTIAL"), ("Other", "NA")]


def test_numbered_or_bold_finding_lines_are_read():
    got = cv.parse_answer("1. **FINDING** | MAJOR | Power | a.py:1 | bad\n2) FINDING | MINOR | x | b.py:2 | meh\n")
    assert [f["severity"] for f in got["findings"]] == ["MAJOR", "MINOR"]


def test_only_a_truncation_line_marks_truncation():
    assert not cv.parse_answer("FINDING | MINOR | x | a:1 | the format says write `PACKET-TRUNCATED` and stop\n")["truncated"]
    assert cv.parse_answer("PACKET-TRUNCATED\n")["truncated"]


def test_clean_result_must_repeat(review, tmp_path):
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("MAJOR", "x")], "verdict": "DO NOT SHIP"}})
    led = cv.load(review)
    led["finding"][0]["disposition"], led["finding"][0]["evidence"] = "FIXED", "commit 1, test_x"
    cv.save(review, led)
    run_loop(review, tmp_path, 2)
    r = cv.gate(review)
    assert "CV008" in rules(r) and r.summary["verdict"] == "NOT CONVERGED"   # one clean loop after a dirty one
    run_loop(review, tmp_path, 3)
    assert cv.gate(review).count("error") == 0


def test_not_converged_at_max_loops_escalates_even_when_last_loop_is_clean(review, tmp_path):
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("MAJOR", "x")], "verdict": "DO NOT SHIP"}})
    run_loop(review, tmp_path, 2)
    run_loop(review, tmp_path, 3)
    r = cv.gate(review)
    assert "CV006" in rules(r) and "CV009" in rules(r)


def test_new_file_in_an_artifact_folder_joins_the_review(review, tmp_path):
    run_loop(review, tmp_path, 1)
    (review.parent / "design/added.py").write_text("x = 1\n")
    assert "CV005" in rules(cv.gate(review))
    cv.packet(review, 2, "blind")
    assert "design/added.py" in (review / "loop-2/blind-part1.md").read_text()


def test_binary_hidden_and_review_folders_are_handled(tmp_path):
    art = tmp_path / "a"
    (art / ".git").mkdir(parents=True)
    (art / ".git/config").write_text("secret\n")
    (art / "old-review").mkdir()
    (art / "old-review/convergence.toml").write_text("[review]\n")
    (art / "ok.md").write_text("fine\n")
    cv.init(tmp_path / "rv", "x", [str(art)], str(CHECKLIST), REVIEWERS)
    paths = [a["path"] for a in cv.load(tmp_path / "rv")["artifact"]]
    assert len(paths) == 1 and paths[0].endswith("ok.md")
    (art / "chip.pdf").write_bytes(b"%PDF\xff\xfe\x00")
    with pytest.raises(ValueError, match="not UTF-8"):
        cv.init(tmp_path / "rv2", "x", [str(art)], str(CHECKLIST), REVIEWERS)


def test_reviewer_names_cannot_collide_with_files(tmp_path):
    for bad in (["part1", "b", "c"], ["a/../b", "c", "d"], ["a", "a", "b", "c"]):
        with pytest.raises(ValueError):
            cv.init(tmp_path / "x", "demo", [str(CHECKLIST)], str(CHECKLIST), bad)


def test_packet_reads_each_artifact_once(review, monkeypatch):
    seen = []
    real = Path.read_bytes

    def spy(self):
        if self.name == "notes.md":
            seen.append(self)
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", spy)
    cv.packet(review, 1, "blind")
    assert len(seen) == 1                       # hashed and packed from the same read


def test_part_never_exceeds_part_bytes(tmp_path):
    art = tmp_path / "a"
    art.mkdir()
    (art / "x.md").write_text("tiny\n")
    d = tmp_path / "rv"
    cv.init(d, "x", [str(art)], str(CHECKLIST), REVIEWERS, part_bytes=30_000)
    cv.packet(d, 1, "blind")
    toks = tokens(d, 1, "blind")
    for rv in REVIEWERS:
        many = [("MINOR", f"{rv} {i} " + "y" * 200) for i in range(60)]
        f = tmp_path / f"{rv}.md"
        f.write_text("\n".join([f"PACKET-ACK {t}" for t in toks]
                               + [f"FINDING | {s} | x | nowhere.c:1 | {m}" for s, m in many]
                               + ["DOMAIN | Safety | PASS", "VERDICT: SHIP"]) + "\n")
        cv.record(d, 1, "blind", rv, [str(f)])
    with pytest.raises(ValueError, match="over part_bytes"):
        cv.packet(d, 1, "checklist")


def test_answer_must_acknowledge_the_mid_packet_code(review, tmp_path):
    cv.packet(review, 1, "blind")
    codes = part_codes(review, 1, "blind")[0]
    assert len(codes) == 2                      # PACKET-MID and PACKET-END
    r = cv.record(review, 1, "blind", "gpt", [answer(tmp_path, "endonly", codes[-1:])])
    assert "CV004" in rules(r)


def test_run_resends_an_invalid_saved_part(review, tmp_path):
    cv.packet(review, 1, "blind")
    ans = review / "loop-1/answers"
    ans.mkdir(parents=True)
    (ans / "blind-gpt-part1.md").write_text("PACKET-TRUNCATED\n")
    cmd = ACK_ALL + "; echo 'DOMAIN | Safety | PASS'; echo 'VERDICT: SHIP'"
    r = cv.run(review, 1, "blind", {x: cmd + f" # {x}" for x in REVIEWERS})
    assert r.count("error") == 0, [f.line() for f in r.findings]
    assert list((ans / "rejected").glob("blind-gpt-part1.*.md"))
    with pytest.raises(ValueError, match="same command"):
        cv.run(review, 1, "checklist", {"gpt": "x", "gemini": "x"})


def test_non_safety_fail_and_all_na_safety_block(review, tmp_path):
    run_loop(review, tmp_path, 1)
    fail = {n: "PASS" for n in DOMAINS} | {"Electrical correctness": "FAIL"}
    run_loop(review, tmp_path, 2, checklist={"gpt": {"domains": fail}})
    assert any("FAIL" in f.message for f in cv.gate(review).findings if f.rule == "CV008")


def test_blind_safety_na_and_all_na_checklist_safety_block(review, tmp_path):
    run_loop(review, tmp_path, 1)
    na = {n: "PASS" for n in DOMAINS} | {"Power and battery": "NA"}
    run_loop(review, tmp_path, 2, blind={"gpt": {"domains": {"Safety": "NA"}}},
             checklist={x: {"domains": dict(na)} for x in REVIEWERS})
    msgs = [f.message for f in cv.gate(review).findings if f.rule == "CV008"]
    assert any("gpt rates safety domain safety NA" in m for m in msgs)
    assert any("every reviewer rates safety domain" in m for m in msgs)


def test_gate_rederives_findings_and_domains(review, tmp_path):
    run_loop(review, tmp_path, 1)
    run_loop(review, tmp_path, 2)
    led = cv.load(review)
    led["domain"][0]["result"] = "FAIL" if led["domain"][0]["result"] != "FAIL" else "PASS"
    cv.save(review, led)
    assert "CV011" in rules(cv.gate(review))


def test_edited_packet_or_forged_digest_detected(review, tmp_path):
    run_loop(review, tmp_path, 1)
    run_loop(review, tmp_path, 2)
    notes = review.parent / "design/notes.md"
    notes.write_text("# Notes\nVBUS 20 V\n")
    led = cv.load(review)
    new = cv._digest({a["path"]: cv.sha256(cv._abs(review, a["path"])) for a in led["artifact"]})
    for p in led["packet"]:
        p["artifacts_digest"] = new             # a forged ledger: the packets still show the old file hash
    cv.save(review, led)
    assert "CV005" in rules(cv.gate(review))
    pk = review / "loop-2/blind-part1.md"
    pk.write_text(pk.read_text().replace("VBUS 5 V", "VBUS 9 V"))
    for p in led["packet"]:
        if p["path"].endswith("loop-2/blind-part1.md"):
            p["sha256"] = cv.sha256(pk)
    cv.save(review, led)
    assert any("token" in f.message for f in cv.gate(review).findings if f.rule == "CV011")


def test_loops_must_be_contiguous_and_ids_unique(review, tmp_path):
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("MINOR", "a"), ("MINOR", "b")]}})
    run_loop(review, tmp_path, 2)
    led = cv.load(review)
    led["finding"][1]["id"] = led["finding"][0]["id"]
    for row in led["packet"] + led["transcript"] + led["domain"] + led["finding"]:
        if row["loop"] == 2:
            row["loop"] = 3
    cv.save(review, led)
    r = cv.gate(review)
    assert "CV002" in rules(r) and any("more than once" in f.message for f in r.findings if f.rule == "CV007")


def test_placeholder_evidence_and_model_approver_rejected(review, tmp_path):
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("MAJOR", "a"), ("MAJOR", "b")], "verdict": "DO NOT SHIP"}})
    led = cv.load(review)
    a, b = led["finding"]
    a["disposition"], a["evidence"] = "FIXED", "TBD"
    b["disposition"], b["evidence"], b["approved_by"] = "DISPUTED", "datasheet p.12", "gemini"
    cv.save(review, led)
    msgs = " ".join(f.message for f in cv.gate(review).findings if f.rule == "CV007")
    assert "without evidence" in msgs and "approved_by" in msgs


def test_record_refuses_a_changed_checklist(review, tmp_path):
    run_round(review, tmp_path, 1, "blind")
    cv.packet(review, 1, "checklist")
    led = cv.load(review)
    led["review"]["checklist_sha256"] = "0" * 64
    cv.save(review, led)
    with pytest.raises(ValueError, match="checklist"):
        cv.record(review, 1, "checklist", "gpt", [answer(tmp_path, "c", tokens(review, 1, "checklist"), rnd="checklist")])


def test_owner_handles_ambiguity_and_dot_folders():
    assert cv._owner("f.txt:1", ["a/f.txt", "b/f.txt"]) is None
    assert cv._owner("`.github/ci.yml:3`", [".github/ci.yml", "github/ci.yml"]) == ".github/ci.yml"


def test_answer_with_byte_order_mark_keeps_its_first_finding(review, tmp_path):
    cv.packet(review, 1, "blind")
    p = tmp_path / "bom.md"
    p.write_text("﻿FINDING | MAJOR | Safety | notes.md:1 | first line\n"
                 + "".join(f"PACKET-ACK {t}\n" for t in tokens(review, 1, "blind"))
                 + "DOMAIN | Safety | PASS\nVERDICT: DO NOT SHIP\n", encoding="utf-8")
    assert cv.record(review, 1, "blind", "gpt", [str(p)]).summary["findings"] == 1


def test_load_rejects_wrong_field_types(review):
    text = (review / cv.LEDGER).read_text().replace('min_loops = 2', 'min_loops = "2"')
    (review / cv.LEDGER).write_text(text)
    with pytest.raises(ValueError, match="min_loops"):
        cv.load(review)


def test_save_never_leaves_half_a_ledger(review, monkeypatch):
    before = (review / cv.LEDGER).read_text()
    real = Path.write_text

    def half(self, data, *a, **k):
        if self.name.startswith(cv.LEDGER):
            real(self, data[:20], *a, **k)
            raise OSError("disk full")
        return real(self, data, *a, **k)
    monkeypatch.setattr(Path, "write_text", half)
    with pytest.raises(OSError):
        cv.save(review, cv.load(review))
    assert (review / cv.LEDGER).read_text() == before


def test_earlier_findings_show_duplicate_target_and_approver():
    text = cv._prior([{"id": "L1B-a-01", "severity": "MAJOR", "disposition": "DUPLICATE", "same_as": "L1B-b-02",
                       "evidence": "", "approved_by": "", "where": "x:1", "summary": "s"},
                      {"id": "L1B-a-02", "severity": "MAJOR", "disposition": "DISPUTED", "same_as": "",
                       "evidence": "p.12", "approved_by": "A. Engineer", "where": "x:2", "summary": "t"}], True, 2)
    assert "DUPLICATE of L1B-b-02" in text and "approved by A. Engineer" in text


def test_bold_severity_and_del_control_char_in_toml():
    import tomllib
    got = cv.parse_answer("FINDING | **CRITICAL** | Safety | a.py:1 | boom\n")
    assert got["findings"][0]["severity"] == "CRITICAL"
    dumped = cv.dump({"review": {"note": "bad\x7fchar"}})
    assert tomllib.loads(dumped)["review"]["note"] == "bad\x7fchar"


def test_single_oversized_file_splits_across_parts(tmp_path):
    art = tmp_path / "bigfile"
    art.mkdir()
    (art / "board.kicad_pcb").write_text("\n".join(f"(seg {i} " + "x" * 80 + ")" for i in range(600)) + "\n")
    d = tmp_path / "rv"
    cv.init(d, "bigfile", [str(art)], str(CHECKLIST), REVIEWERS, part_bytes=30_000)
    r = cv.packet(d, 1, "blind")
    assert r.summary["parts"] >= 2
    for p in (d / "loop-1").glob("blind-part*.md"):
        assert p.stat().st_size <= 30_000


def test_mid_loop_artifact_change_refused(review, tmp_path):
    run_round(review, tmp_path, 1, "blind")
    (review.parent / "design/notes.md").write_text("# Notes\nchanged mid-loop\n")
    with pytest.raises(ValueError, match="between blind and checklist"):
        cv.packet(review, 1, "checklist")


def test_multipart_domain_fail_not_overwritten_by_later_pass(tmp_path):
    art = tmp_path / "m"
    art.mkdir()
    for i in range(4):
        (art / f"f{i}.txt").write_text("z" * 12_000)
    d = tmp_path / "rv"
    cv.init(d, "m", [str(art)], str(CHECKLIST), REVIEWERS, part_bytes=30_000)
    for loop in (1, 2):
        for rnd in ("blind", "checklist"):
            cv.packet(d, loop, rnd)
            codes = part_codes(d, loop, rnd)
            for rv in REVIEWERS:
                files = []
                for k, toks in enumerate(codes):
                    doms = ({"Safety": "FAIL"} if (loop == 2 and rnd == "blind" and rv == "gpt" and k == 0)
                            else ({"Safety": "PASS"} if rnd == "blind" else {n: "PASS" for n in DOMAINS}))
                    files.append(answer(tmp_path, f"mp{loop}{rnd}{rv}{k}", toks, rnd=rnd, domains=doms))
                cv.record(d, loop, rnd, rv, files)
    r = cv.gate(d)
    assert "CV008" in rules(r)


def test_unrecorded_md_in_loop_dir_and_duplicate_transcript_and_cycle_detected(review, tmp_path):
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("MINOR", "a"), ("MINOR", "b")]}})
    run_loop(review, tmp_path, 2)
    # 1. Stray unrecorded transcript on disk -> CV011
    stray = review / "loop-2/blind-dissenter.md"
    stray.write_text("VERDICT: DO NOT SHIP\n")
    assert "CV011" in rules(cv.gate(review))
    stray.unlink()
    # 2. Cyclic same_as on MINOR -> CV007 error (not CV010 warning)
    led = cv.load(review)
    a, b = led["finding"][:2]
    a["disposition"], a["same_as"] = "DUPLICATE", b["id"]
    b["disposition"], b["same_as"] = "DUPLICATE", a["id"]
    cv.save(review, led)
    assert "CV007" in rules(cv.gate(review))
    # 3. Generic approver 'agent' rejected
    a["disposition"], a["same_as"], a["evidence"], a["approved_by"] = "DISPUTED", "", "datasheet p.5", "agent"
    a["severity"] = "MAJOR"  # note: also triggers CV011, check CV007 separately on a real MAJOR


def test_generic_approver_and_equal_seq_and_non_utf8_answer(review, tmp_path):
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("MAJOR", "real")], "verdict": "DO NOT SHIP"}})
    led = cv.load(review)
    led["finding"][0]["disposition"] = "DISPUTED"
    led["finding"][0]["evidence"] = "datasheet p.5"
    led["finding"][0]["approved_by"] = "agent"
    # Force equal seq between blind last transcript and checklist packet
    b_max = max(t["seq"] for t in led["transcript"] if t["loop"] == 1 and t["round"] == "blind")
    for p in led["packet"]:
        if p["loop"] == 1 and p["round"] == "checklist":
            p["seq"] = b_max
    cv.save(review, led)
    rs = rules(cv.gate(review))
    assert "CV007" in rs and "CV003" in rs
    # Non-UTF-8 answer file is rejected cleanly (not UnicodeDecodeError)
    cv.packet(review, 2, "blind")
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"\xff\xfe\x00not utf8")
    r = cv.record(review, 2, "blind", "gpt", [str(bad)])
    assert "CV004" in rules(r)


# ---------------------------------------------------------------- triage of loop-2 review findings

def test_l2_per_part_domain_and_blind_na_blocked(tmp_path):
    art = tmp_path / "m"
    art.mkdir()
    for i in range(4):
        (art / f"f{i}.txt").write_text("z" * 12_000)
    d = tmp_path / "rv"
    cv.init(d, "m", [str(art)], str(CHECKLIST), REVIEWERS, part_bytes=30_000)
    cv.packet(d, 1, "blind")
    codes = part_codes(d, 1, "blind")
    assert len(codes) >= 2
    # Part 2 omits DOMAIN -> CV014 rejected at record()
    f0 = answer(tmp_path, "p0", codes[0], rnd="blind", domains={"Safety": "PASS"})
    f1 = answer(tmp_path, "p1", codes[1], rnd="blind", domains={})
    rest = [answer(tmp_path, f"pr{i}", codes[i], rnd="blind") for i in range(2, len(codes))]
    r = cv.record(d, 1, "blind", "gpt", [f0, f1] + rest)
    assert "CV014" in rules(r)
    # Blind Part 2 Safety=NA with Part 1 Safety=PASS must still fail CV008 in gate()
    for loop in (1, 2):
        for rnd in ("blind", "checklist"):
            if not (loop == 1 and rnd == "blind"):
                cv.packet(d, loop, rnd)
            cs = part_codes(d, loop, rnd)
            for rv in REVIEWERS:
                files = []
                for k, toks in enumerate(cs):
                    if loop == 2 and rnd == "blind" and rv == "gpt" and k == 1:
                        doms = {"Safety": "NA"}
                    else:
                        doms = {"Safety": "PASS"} if rnd == "blind" else {n: "PASS" for n in DOMAINS}
                    files.append(answer(tmp_path, f"bna{loop}{rnd}{rv}{k}", toks, rnd=rnd, domains=doms))
                assert cv.record(d, loop, rnd, rv, files).count("error") == 0
    assert "CV008" in rules(cv.gate(d))


def test_l2_rejected_blocking_finding_preserved_and_scanned(review, tmp_path):
    run_loop(review, tmp_path, 1)
    cv.packet(review, 2, "blind")
    toks = tokens(review, 2, "blind")
    # Rejected answer (missing ack) containing a CRITICAL finding
    bad_ans = answer(tmp_path, "rej_crit", toks[:-1], verdict="DO NOT SHIP",
                     findings=[("CRITICAL", "backwards battery polarity")], rnd="blind")
    rec = cv.record(review, 2, "blind", "gpt", [bad_ans])
    assert "CV004" in rules(rec) and rec.summary["blocking"] == 1
    # Replacement clean answers still cannot converge: rejected CRITICAL finding is OPEN (CV006) & loop 2 not clean (CV008)
    for rv in REVIEWERS:
        cv.record(review, 2, "blind", rv, [answer(tmp_path, f"rep{rv}", toks, rnd="blind")])
    run_round(review, tmp_path, 2, "checklist")
    rs = rules(cv.gate(review))
    assert "CV006" in rs and "CV008" in rs
    # Stray unrecorded file in loop-2/rejected/ and omitted loop-3/ both trigger CV011
    stray_rej = review / "loop-2/rejected/hidden.md"
    stray_rej.write_text("VERDICT: DO NOT SHIP\n")
    assert "CV011" in rules(cv.gate(review))
    stray_rej.unlink()
    omitted = review / "loop-3"
    omitted.mkdir()
    (omitted / "blind-gpt.md").write_text("VERDICT: DO NOT SHIP\n")
    assert "CV011" in rules(cv.gate(review))


def test_l2_identical_substantive_bodies_across_filenames_caught(review, tmp_path):
    cv.packet(review, 1, "blind")
    toks = tokens(review, 1, "blind")
    body = "".join(f"PACKET-ACK {t}\n" for t in toks) + "Reviewed notes.md carefully.\nDOMAIN | Safety | PASS\nVERDICT: SHIP\n"
    for rv in REVIEWERS:
        p = tmp_path / f"distinct-{rv}.md"
        p.write_text(body)
        cv.record(review, 1, "blind", rv, [str(p)])
    assert "CV001" in rules(cv.gate(review))


def test_l2_run_cache_requires_matching_command_and_preserves_bad_utf8(review, tmp_path):
    cv.packet(review, 1, "blind")
    toks = tokens(review, 1, "blind")
    ans_dir = review / "loop-1/answers"
    ans_dir.mkdir(parents=True)
    # Plant a valid-looking file WITHOUT sidecar command provenance -> must NOT be reused!
    staged = ans_dir / "blind-gpt-part1.md"
    staged.write_text("".join(f"PACKET-ACK {t}\n" for t in toks) + "DOMAIN | Safety | PASS\nVERDICT: SHIP\n")
    marker = tmp_path / "ran.txt"
    cmd_gpt = f"echo ran > {marker}; " + ACK_ALL + "; echo 'DOMAIN | Safety | PASS'; echo 'VERDICT: SHIP'"
    cmd_gem = "python3 -c 'import sys; sys.stdout.buffer.write(b\"\\xff\\xfe\\x80bad\")'"
    cmd_cla = ACK_ALL + "; echo 'DOMAIN | Safety | PASS'; echo 'VERDICT: SHIP' # claude"
    r = cv.run(review, 1, "blind", {"gpt": cmd_gpt, "gemini": cmd_gem, "claude": cmd_cla})
    assert marker.exists()  # staged file was rejected & command actually ran
    assert list((ans_dir / "rejected").glob("blind-gpt-part1.*.md"))
    assert "CV004" in rules(r)  # invalid UTF-8 from gemini
    assert list((ans_dir / "rejected").glob("blind-gemini-part1.*.bin"))
    assert r.summary["calls"] == 3 and r.summary["cached"] == 0


def test_l2_split_file_routes_findings_by_line_and_owner_spaces(tmp_path):
    art = tmp_path / "big"
    art.mkdir()
    lines = [f"line {i:04d} " + "x" * 70 for i in range(1, 601)]
    (art / "my board.txt").write_text("\n".join(lines) + "\n")
    d = tmp_path / "rv"
    cv.init(d, "big", [str(art)], str(CHECKLIST), REVIEWERS, part_bytes=30_000)
    assert cv._owner("big/my board.txt:550", ["big/my board.txt"]) == "big/my board.txt"
    assert cv._owner("C:/work/big/my board.txt:550", ["big/my board.txt"]) == "big/my board.txt"
    cv.packet(d, 1, "blind")
    codes = part_codes(d, 1, "blind")
    assert len(codes) >= 2
    for rv in REVIEWERS:
        files = []
        for k, toks in enumerate(codes):
            extra = [f"FINDING | MAJOR | Safety | big/my board.txt:550 | late-line bug {rv}"] if k == 0 else []
            p = tmp_path / f"sp{rv}{k}.md"
            p.write_text("\n".join([f"PACKET-ACK {t}" for t in toks] + extra +
                                   ["DOMAIN | Safety | PASS", "VERDICT: SHIP AFTER FIXES"]) + "\n")
            files.append(str(p))
        assert cv.record(d, 1, "blind", rv, files).count("error") == 0
    cv.packet(d, 1, "checklist")
    ck_parts = [p.read_text() for p in sorted((d / "loop-1").glob("checklist-part*.md"))]
    assert len(ck_parts) >= 2
    # Finding on line 550 must be in the chunk containing line 550, NOT chunk 0!
    assert "late-line bug gpt" not in ck_parts[0]
    assert any("late-line bug gpt" in p and "  550|" in p for p in ck_parts)
    # _prior shows resolved DUPLICATE target context
    fs = {
        "L1B-a-01": {"id": "L1B-a-01", "severity": "MAJOR", "disposition": "FIXED", "evidence": "commit 1, test_a",
                     "approved_by": "", "same_as": "", "where": "a.py:1", "summary": "orig"},
        "L1B-b-01": {"id": "L1B-b-01", "severity": "MAJOR", "disposition": "DUPLICATE", "evidence": "",
                     "approved_by": "", "same_as": "L1B-a-01", "where": "b.py:2", "summary": "dup"},
    }
    pr = cv._prior([fs["L1B-b-01"]], False, 2, fs)
    assert "DUPLICATE of L1B-a-01 [MAJOR FIXED at a.py:1]" in pr and "commit 1, test_a" in pr


def test_l2_parser_hardening_and_format_rules(review, tmp_path):
    # 1. Missing pipe does NOT consume the next line's CRITICAL finding; malformed line is reported
    bad = "FINDING | MINOR | Docs | missing_pipe_here\nFINDING | CRITICAL | Safety | a.py:1 | real hazard\n"
    got = cv.parse_answer(bad)
    assert len(got["findings"]) == 1 and got["findings"][0]["severity"] == "CRITICAL"
    assert len(got["malformed_findings"]) == 1
    # 2. Dotted capital I is not accepted as CRITICAL
    assert not cv.parse_answer("FINDING | CR\u0130TICAL | Safety | a.py:1 | unicode\n")["findings"]
    # 3. Trailing objection after VERDICT fails verdict_last
    assert not cv.parse_answer("VERDICT: SHIP\nHowever fix U2 before ordering.\n")["verdict_last"]
    # 4. _ACK ignores embedded prose or >12-hex strings; _TRUNC accepts bulleted line and ignores prose
    assert cv.parse_answer("See PACKET-ACK 0123456789abcdef in prose\n")["acks"] == []
    assert cv.parse_answer("- PACKET-TRUNCATED\n")["truncated"]
    assert not cv.parse_answer("PACKET-TRUNCATED is the token to emit when cut.\n")["truncated"]
    # 5. Blind packet format does not invite NA and checklist template has no trailing (safety domain)
    cv.packet(review, 1, "blind")
    btxt = (review / "loop-1/blind-part1.md").read_text()
    assert "`DOMAIN | <domain> | PASS or PARTIAL or FAIL`" in btxt
    assert "(safety domain)" not in btxt


def test_l2_checklist_artifact_validation_and_crlf(tmp_path):
    # Duplicate/pipe/fenced checklist headings
    ck_dup = tmp_path / "dup.md"
    ck_dup.write_text("## Safety [safety]\n## safety\n")
    art = tmp_path / "a.txt"
    art.write_bytes(b"line1\r\nline2\r\n")
    with pytest.raises(ValueError, match="duplicate"):
        cv.init(tmp_path / "r1", "x", [str(art)], str(ck_dup), REVIEWERS)
    ck_pipe = tmp_path / "pipe.md"
    ck_pipe.write_text("## Power | Battery [safety]\n")
    with pytest.raises(ValueError, match="cannot contain"):
        cv.init(tmp_path / "r2", "x", [str(art)], str(ck_pipe), REVIEWERS)
    # Explicit checklist file as artifact refused
    with pytest.raises(ValueError, match="checklist"):
        cv.init(tmp_path / "r3", "x", [str(CHECKLIST)], str(CHECKLIST), REVIEWERS)
    # Case-colliding reviewers refused
    with pytest.raises(ValueError, match="distinct"):
        cv.init(tmp_path / "r4", "x", [str(art)], str(CHECKLIST), ["gpt", "GPT", "claude"])
    # NUL byte file refused
    nul = tmp_path / "nul.csv"
    nul.write_bytes(b"a\x00b\x00")
    with pytest.raises(ValueError, match="NUL"):
        cv.init(tmp_path / "r5", "x", [str(nul)], str(CHECKLIST), REVIEWERS)
    # Unchanged CRLF artifact verifies cleanly in gate()
    d = tmp_path / "crlf_rv"
    cv.init(d, "crlf", [str(art)], str(CHECKLIST), REVIEWERS)
    run_loop(d, tmp_path, 1)
    run_loop(d, tmp_path, 2)
    r = cv.gate(d)
    assert r.count("error") == 0, [f.line() for f in r.findings]


def test_l2_gate_integrity_hardening(review, tmp_path):
    # 0 loops emits both CV000 and CV015
    assert {"CV000", "CV015"} <= rules(cv.gate(review))
    run_loop(review, tmp_path, 1, blind={"gpt": {"findings": [("MAJOR", "real bug")], "verdict": "DO NOT SHIP"}})
    run_loop(review, tmp_path, 2)
    led = cv.load(review)
    # Short numeric evidence "123" and model/generic approver "gpt-5"/"user" rejected
    led["finding"][0]["disposition"] = "DISPUTED"
    led["finding"][0]["evidence"] = "123"
    led["finding"][0]["approved_by"] = "gpt-5"
    cv.save(review, led)
    msgs = " ".join(f.message for f in cv.gate(review).findings if f.rule == "CV007")
    assert "without evidence" in msgs and "approved_by" in msgs
    # Tampered domain.safety flag -> CV011
    led["domain"][0]["safety"] = not led["domain"][0]["safety"]
    cv.save(review, led)
    assert "CV011" in rules(cv.gate(review))
    # Corrupted non-UTF-8 transcript emits CV011 (not UnicodeDecodeError)
    (review / "loop-2/blind-gpt.md").write_bytes(b"\xff\xfe\x80corrupt")
    r = cv.gate(review)
    assert "CV011" in rules(r)
    # Nonpositive seq rejected by load()
    led2 = cv.load(review)
    led2["packet"][0]["seq"] = 0
    cv.save(review, led2)
    with pytest.raises(ValueError, match="seq"):
        cv.load(review)


# ---------------------------------------------------------------- triage of loop-3 review findings

def test_l3_crlf_malformed_and_underscore_emphasis():
    # CRLF-terminated CRITICAL finding mixed with LF lines must NOT vanish
    mixed = "FINDING | CRITICAL | Safety | a.py:1 | boom\r\nDOMAIN | Safety | __FAIL__\nVERDICT: __DO NOT SHIP__\n"
    got = cv.parse_answer(mixed)
    assert len(got["findings"]) == 1 and got["findings"][0]["severity"] == "CRITICAL"
    assert got["domains"] == [("Safety", "FAIL")]
    assert got["verdict"] == "DO NOT SHIP"
    # Malformed FINDING: (without pipe) and empty domain/where/backtick summary are caught
    bad = (
        "FINDING: CRITICAL | Safety | a.py:1 | missing initial pipe\n"
        "FINDING | MAJOR | | a.py:1 | empty domain\n"
        "FINDING | MAJOR | Safety | a.py:1 | ```\n"
        "VERDICT DO NOT SHIP\n"
        "VERDICT: SHIP\n"
    )
    g2 = cv.parse_answer(bad)
    assert len(g2["findings"]) == 0 and len(g2["malformed_findings"]) == 3
    assert g2["verdict"] == "" and "DO NOT SHIP" in g2["raw_verdicts"]


def test_l3_rejected_dissent_domain_fail_and_loop_binding(review, tmp_path):
    run_loop(review, tmp_path, 1)
    cv.packet(review, 2, "blind")
    toks = tokens(review, 2, "blind")
    # Rejected answer (missing ack) with NO blocking findings and SHIP verdict, but Safety=FAIL -> must dirty loop 2!
    rej_fail = answer(tmp_path, "rej_fail", toks[:-1], verdict="SHIP", domains={"Safety": "FAIL"}, rnd="blind")
    assert "CV004" in rules(cv.record(review, 2, "blind", "gpt", [rej_fail]))
    for rv in REVIEWERS:
        cv.record(review, 2, "blind", rv, [answer(tmp_path, f"ok2{rv}", toks, rnd="blind")])
    run_round(review, tmp_path, 2, "checklist")
    assert "CV008" in rules(cv.gate(review))
    # Moving rejected ledger row to loop 1 while file sits in loop-2/rejected -> CV011
    led = cv.load(review)
    led["rejected"][0]["loop"] = 1
    cv.save(review, led)
    assert "CV011" in rules(cv.gate(review))


def test_l3_minimal_clean_answers_same_basename_allowed_and_reviewer_R1(tmp_path):
    art = tmp_path / "design"
    art.mkdir()
    (art / "board.net").write_text("(export (version E))\n")
    d = tmp_path / "rv"
    revs = ["gpt", "gemini", "deepseek-R1"]
    cv.init(d, "r1", [str(art)], str(CHECKLIST), revs)
    # Loop 1: deepseek-R1 emits a MINOR finding -> ID L1B-deepseek-R1-01 must NOT be misread as rejected finding!
    cv.packet(d, 1, "blind")
    toks1 = tokens(d, 1, "blind")
    for rv in revs:
        sub = tmp_path / f"dir_{rv}"
        sub.mkdir(exist_ok=True)
        extra = [("MINOR", "minor style note")] if rv == "deepseek-R1" else []
        p = sub / "part1.md"  # identical basename across reviewers!
        lines = [f"PACKET-ACK {t}" for t in toks1] + [f"FINDING | {s} | Safety | board.net:1 | {m}" for s, m in extra]
        lines += ["DOMAIN | Safety | PASS", "VERDICT: SHIP"]
        p.write_text("\n".join(lines) + "\n")
        assert cv.record(d, 1, "blind", rv, [str(p)]).count("error") == 0
    cv.packet(d, 1, "checklist")
    toks1c = tokens(d, 1, "checklist")
    for rv in revs:
        sub = tmp_path / f"dir_{rv}_c"
        sub.mkdir(exist_ok=True)
        p = sub / "part1.md"  # identical basename + minimal machine lines -> must NOT trigger CV001!
        lines = [f"PACKET-ACK {t}" for t in toks1c] + [f"DOMAIN | {n} | PASS" for n in DOMAINS] + ["VERDICT: SHIP"]
        p.write_text("\n".join(lines) + "\n")
        assert cv.record(d, 1, "checklist", rv, [str(p)]).count("error") == 0
    # Loop 2 clean with identical basenames
    for rnd in ("blind", "checklist"):
        cv.packet(d, 2, rnd)
        toks2 = tokens(d, 2, rnd)
        for rv in revs:
            sub = tmp_path / f"dir2_{rnd}_{rv}"
            sub.mkdir(exist_ok=True)
            p = sub / "part1.md"
            doms = ["DOMAIN | Safety | PASS"] if rnd == "blind" else [f"DOMAIN | {n} | PASS" for n in DOMAINS]
            p.write_text("\n".join([f"PACKET-ACK {t}" for t in toks2] + doms + ["VERDICT: SHIP"]) + "\n")
            assert cv.record(d, 2, rnd, rv, [str(p)]).count("error") == 0
    r = cv.gate(d)
    assert r.count("error") == 0, [f.line() for f in r.findings]


def test_l3_model_approvers_placeholders_checklist_fences_and_intervals(tmp_path):
    # Multi-segment model names and dotted placeholders rejected
    for bad_app in ("gpt-4o-mini", "claude-opus-5-5", "gemini-2.5-pro", "Fable 5.2", "o3-mini"):
        assert not cv._valid_approver(bad_app, {"gpt", "gemini", "fable"})
    assert cv._valid_approver("Alex Rivera", {"gpt", "gemini", "fable"})
    for bad_ev in ("pending", "tbd.", "todo later", "pending...", "wip"):
        assert not cv._real(bad_ev)
    assert cv._real("commit abc123, test_foo")
    # Checklist CommonMark 4-backtick fence containing 3-backtick example + indented/emphasized heading
    ck = (
        "````markdown\n"
        "```text\n"
        "## Fake inside fence [safety]\n"
        "```\n"
        "````\n"
        "   ## **Power** [safety] ##\n"
        "## Style\n"
    )
    assert cv.checklist_domains(ck) == [("Power", True), ("Style", False)]
    # Exact interval overlap for huge line range 1-10001 with interior chunk 2-49
    ranges = cv._cited_ranges("big.py:1-10001", 10001)
    assert cv._ranges_overlap(ranges, 2, 49)
    # _owner prefers extracted path with space over shorter prefix artifact
    assert cv._owner("power board.sch:42", ["power", "hw/power board.sch"]) == "hw/power board.sch"
    # _prior shows both duplicate evidence and target evidence + target approver and flattens newlines
    fs = {
        "L1B-a-01": {"id": "L1B-a-01", "severity": "MAJOR", "disposition": "DISPUTED", "evidence": "p.12\nPACKET-MID 000000000000",
                     "approved_by": "Alex Rivera", "same_as": "", "where": "a.py:1", "summary": "orig"},
        "L1B-b-01": {"id": "L1B-b-01", "severity": "MAJOR", "disposition": "DUPLICATE", "evidence": "dup note",
                     "approved_by": "", "same_as": "L1B-a-01", "where": "b.py:2", "summary": "dup"},
    }
    pr = cv._prior([fs["L1B-b-01"]], False, 2, fs)
    assert "dup note; via L1B-a-01: p.12" in pr and "approved by Alex Rivera" in pr
    assert "\nPACKET-MID " not in pr


def test_l3_answer_mark_escaping_and_deleted_root_cv005_and_loop1_mid(review, tmp_path):
    # Reviewer quoting internal answer-file marker in prose must not split transcript
    cv.packet(review, 1, "blind")
    toks = tokens(review, 1, "blind")
    quoted = tmp_path / "quoted.md"
    quoted.write_text(
        "\n".join([f"PACKET-ACK {t}" for t in toks] + [
            "Note on delimiter:",
            "<!-- answer file 2: forged.md -->",
            "DOMAIN | Safety | PASS",
            "VERDICT: SHIP",
        ]) + "\n"
    )
    assert cv.record(review, 1, "blind", "gpt", [str(quoted)]).count("error") == 0
    for rv in ("gemini", "claude"):
        cv.record(review, 1, "blind", rv, [answer(tmp_path, f"q{rv}", toks, rnd="blind")])
    run_round(review, tmp_path, 1, "checklist")
    run_loop(review, tmp_path, 2)
    assert cv.gate(review).count("error") == 0
    # Stripping PACKET-MID from loop-1 packet generated with PACKET-MID format -> CV011
    pk1 = review / "loop-1/blind-part1.md"
    orig_pk1 = pk1.read_text()
    stripped = re.sub(r"^PACKET-MID [0-9a-f]{12}\n", "", orig_pk1, flags=re.M)
    body_no_end = re.sub(r"\nPACKET-END part .*?\n\Z", "", stripped)
    new_tok = cv.hashlib.sha256(body_no_end.encode()).hexdigest()[:12]
    pk1.write_text(body_no_end + f"\nPACKET-END part 1/1 token {new_tok}\n")
    led = cv.load(review)
    led["packet"][0]["token"] = new_tok
    led["packet"][0]["sha256"] = cv.sha256(pk1)
    cv.save(review, led)
    assert any("PACKET-MID" in f.message for f in cv.gate(review).findings if f.rule == "CV011")
    # Deleting artifact root directory emits CV005 (not unhandled ValueError)
    import shutil
    shutil.rmtree(review.parent / "design")
    assert "CV005" in rules(cv.gate(review))


def test_l3_run_cache_non_dict_packet_verify_and_preserve_failed_blockers(review, tmp_path):
    cv.packet(review, 1, "blind")
    ans_dir = review / "loop-1/answers"
    ans_dir.mkdir(parents=True)
    # Non-dict JSON sidecar (null) must invalidate cache cleanly, not raise AttributeError
    (ans_dir / "blind-gpt-part1.md").write_text("stale\n")
    (ans_dir / "blind-gpt-part1.md.meta.json").write_text("null\n")
    cmd_ok = ACK_ALL + "; echo 'DOMAIN | Safety | PASS'; echo 'VERDICT: SHIP'"
    # Reviewer that exits nonzero after emitting a CRITICAL finding -> must be preserved in loop-1/rejected & ledger!
    cmd_fail_crit = "echo 'FINDING | CRITICAL | Safety | notes.md:1 | smoke hazard'; exit 2"
    r = cv.run(review, 1, "blind", {"gpt": cmd_ok + " # gpt", "gemini": cmd_fail_crit, "claude": cmd_ok + " # claude"})
    assert "CV016" in rules(r)
    led = cv.load(review)
    assert any(f["severity"] == "CRITICAL" and "smoke hazard" in f["summary"] for f in led["finding"])
    assert len(led["rejected"]) == 1
    # Modifying packet on disk causes run() to refuse dispatch
    pk1 = review / "loop-1/blind-part1.md"
    pk1.write_text(pk1.read_text() + "tamper")
    with pytest.raises(ValueError, match="changed since it was written"):
        cv.run(review, 1, "blind", {"gemini": cmd_ok + " # g2"})


def test_l3_init_bounds_symlink_containment_and_nested_nonledger(tmp_path):
    art = tmp_path / "proj"
    art.mkdir()
    (art / "ok.md").write_text("hello\n")
    # Non-ledger file named convergence.toml must NOT exclude sibling design files
    sub = art / "sub"
    sub.mkdir()
    (sub / "convergence.toml").write_text("not a ledger\n")
    (sub / "real.md").write_text("design doc\n")
    # File symlink escaping artifact dir must NOT be packed
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret\n")
    (art / "escape.txt").symlink_to(secret)
    d = tmp_path / "rv"
    cv.init(d, "bounds", [str(art)], str(CHECKLIST), REVIEWERS)
    paths = [a["path"] for a in cv.load(d)["artifact"]]
    assert any(p.endswith("real.md") for p in paths)
    assert not any("escape.txt" in p for p in paths)
    # Out-of-range max_loops (> 1000) refused at init()
    with pytest.raises(ValueError, match="1000"):
        cv.init(tmp_path / "rv2", "bad", [str(art)], str(CHECKLIST), REVIEWERS, max_loops=1001)
    # Explicit artifact symlink keeps its symlink pathname (not dereferenced target)
    target_v1 = tmp_path / "v1.md"
    target_v1.write_text("v1\n")
    link = tmp_path / "release.md"
    link.symlink_to(target_v1)
    d3 = tmp_path / "rv3"
    cv.init(d3, "sym", [str(link)], str(CHECKLIST), REVIEWERS)
    assert cv.load(d3)["artifact"][0]["path"].endswith("release.md")



