from pcbkit.checks import guide_lint


def lint(tmp_path, text):
    p = tmp_path / "guide.md"
    p.write_text(text)
    return {f.rule for f in guide_lint.run(str(p)).findings if f.severity in ("error", "warning")}


BASE = """# Guide
1. Wear an ESD strap.
2. Bare board: meter VBUS to GND before paste.
3. Apply paste and place parts. Check polarity of D1.
4. Reflow.
5. Short check: VBUS to GND and +3V3 to GND. Rail-to-rail: VBUS to +3V3.
6. Measure the feedback node to GND and to +3V3.
7. If a rail beeps, inject current with a thermal camera to find it.
8. Set the bench supply current limit to 50 mA and power on. Switch off at once if the current limit trips or a part gets hot.
9. Record readings in the log.
"""


def test_base_is_clean(tmp_path):
    assert lint(tmp_path, BASE) == set()


def test_power_before_short_check(tmp_path):
    text = BASE.replace("5. Short check", "5. Power on first. Short check")
    assert "GL005" in lint(tmp_path, text) or "GL009" in lint(tmp_path, text)


def test_negated_battery_is_not_an_action(tmp_path):
    text = BASE + "10. Do not connect the battery yet.\n"
    assert "GL011" not in lint(tmp_path, text)


def test_battery_connect_without_polarity(tmp_path):
    text = BASE + "10. Connect the LiPo battery.\n"
    assert "GL011" in lint(tmp_path, text)


def test_battery_connect_with_polarity(tmp_path):
    text = BASE + "10. Check the JST polarity with a meter (red = +), then connect the LiPo battery.\n"
    assert "GL011" not in lint(tmp_path, text)


def test_stakes_before_short_check(tmp_path):
    text = BASE.replace("4. Reflow.", "4. Reflow.\n5. Solder the USB-C shell stakes.").replace("5. Short", "6. Short")
    assert "GL006" in lint(tmp_path, text)


def test_coating_without_clean(tmp_path):
    assert "GL012" in lint(tmp_path, BASE + "10. Apply conformal coating.\n")
    assert "GL012" not in lint(tmp_path, BASE + "10. Clean flux with IPA, let it dry, then apply conformal coating.\n")


def test_passing_mentions_are_not_actions(tmp_path):
    # "rework" inside a logging step and "under coating" in a handling note are not rework or coating steps.
    text = BASE.replace("1. Wear an ESD strap.", "1. Wear an ESD strap. Skin oil causes corrosion under coating.")
    text = text.replace("9. Record readings in the log.", "9. **Log and feed back.** Record readings, rework and bodges.")
    text += "10. **Conformal coating last.** Clean flux with IPA and dry the board first.\n"
    assert lint(tmp_path, text) == set()


def test_rework_lead_without_recheck(tmp_path):
    assert "GL014" in lint(tmp_path, BASE + "10. Touch up any bad joints.\n")
    assert "GL014" not in lint(tmp_path, BASE + "10. Touch up any bad joints.\n11. Repeat the short check.\n")


def test_shipped_guides_are_clean():
    from conftest import ROOT
    for rel in ("docs/bringup-standard.md", "examples/demo-board/good/assembly-guide.md"):
        r = guide_lint.run(str(ROOT / rel))
        assert [f.rule for f in r.findings if f.severity in ("error", "warning")] == [], rel
    # The unfilled template must fail ONLY on GL018 (unreplaced placeholders), proving its gates/order are clean
    # and that an unfilled template cannot lint clean before safety numbers are filled in.
    r = guide_lint.run(str(ROOT / "templates/assembly-guide.md"))
    assert [f.rule for f in r.findings if f.severity in ("error", "warning")] == ["GL018"]
