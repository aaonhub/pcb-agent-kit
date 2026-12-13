"""Round-2 regression tests for the guide linter: dangerous text must not lint clean, safe text must."""
from pcbkit.checks import guide_lint
from tests.test_review_fixes import GUIDE


def lint(tmp_path, text):
    p = tmp_path / "guide.md"
    p.write_text(text)
    return {f.rule for f in guide_lint.run(str(p)).findings if f.severity in ("error", "warning")}


def swap(old, new):
    assert old in GUIDE
    return GUIDE.replace(old, new)


def test_base_guide_is_clean(tmp_path):
    assert lint(tmp_path, GUIDE) == set()


# B5.1 polarity must be affirmative; current limit must precede power-on
def test_negated_polarity_does_not_cover_battery(tmp_path):
    assert "GL011" in lint(tmp_path, GUIDE + "10. Do not check polarity. Connect the battery.\n")


def test_current_limit_after_power_on_fails(tmp_path):
    for tail in ("Set the current limit afterward.", "Set the current limit after powering on.", "Set the current limit later."):
        text = swap("8. Set the bench supply current limit to 50 mA and power on. Switch off at once if the current limit trips or a part gets hot.", f"8. Power on. {tail}")
        assert "GL009" in lint(tmp_path, text), tail


def test_current_limit_before_or_with_power_on_passes(tmp_path):
    for line in ("8. Set the current limit to 50 mA, then power on.", "8. Power on with a 50 mA current limit."):
        assert "GL009" not in lint(tmp_path, swap("8. Set the bench supply current limit to 50 mA and power on. Switch off at once if the current limit trips or a part gets hot.", line)), line


# B5.2 the connection action, not an incidental noun, positions the check
def test_plug_noun_before_polarity_is_fine(tmp_path):
    text = GUIDE + "10. Check the battery plug polarity with a DMM. Then connect the battery.\n"
    assert "GL011" not in lint(tmp_path, text)


def test_connect_then_check_polarity_still_fails(tmp_path):
    assert "GL011" in lint(tmp_path, GUIDE + "10. Connect the battery. Then check polarity with a DMM.\n")
    assert "GL011" in lint(tmp_path, GUIDE + "10. Connect the battery, then check polarity.\n")


# B5.3 GL008 / GL006
def test_gl008_measure_must_target_the_divider(tmp_path):
    for bad in ("6. Inspect the feedback divider. Measure the case width.",
                "6. Inspect the divider. Do not measure resistance."):
        assert "GL008" in lint(tmp_path, swap("6. Measure the feedback node to GND and to +3V3 with a meter.", bad) + "11. Power the buck regulator.\n"), bad


def test_gl008_good_forms_pass(tmp_path):
    for good in ("6. Measure the feedback divider resistance from FB to GND and to +3V3.", "6. Meter LDO_FB to GND and to +3V3, expect 17 kΩ."):
        assert "GL008" not in lint(tmp_path, swap("6. Measure the feedback node to GND and to +3V3 with a meter.", good) + "11. Power the buck regulator.\n"), good


MECH = "5b. Add shell stakes to J1.\n"


def test_mechanical_between_ground_and_other_cold_checks_fails(tmp_path):
    text = swap("6. Measure the feedback node", "6b. Add shell stakes to J1.\n6. Measure the feedback node")
    assert "GL006" in lint(tmp_path, text)
    text = swap("5. Short check: VBUS to GND and +3V3 to GND. Rail-to-rail: VBUS to +3V3.",
                "5. Short check: VBUS to GND and +3V3 to GND.\n5b. Add shell stakes to J1.\n6a. Rail-to-rail: VBUS to +3V3.")
    assert "GL006" in lint(tmp_path, text)


def test_mechanical_after_all_cold_checks_passes(tmp_path):
    text = swap("7. If a rail", "6b. Add shell stakes to J1, then re-check shorts.\n7. If a rail")
    assert "GL006" not in lint(tmp_path, text)


# B5.4 incidental matches
def test_negated_polarity_is_not_gl003(tmp_path):
    text = swap("3. Apply paste and place parts. Check polarity of D1.", "3. Apply paste and place parts. Do not check polarity.")
    assert "GL003" in lint(tmp_path, text)


COAT = "10. Apply conformal coating.\n"


def test_cleanliness_is_not_cleaning(tmp_path):
    assert "GL012" in lint(tmp_path, GUIDE + "10. Cleanliness matters.\n" + COAT)


def test_cleaning_needs_drying(tmp_path):
    assert "GL012" in lint(tmp_path, GUIDE + "10. Clean flux off with IPA.\n" + COAT)
    assert "GL012" not in lint(tmp_path, GUIDE + "10. Clean flux off with IPA and let it dry.\n" + COAT)
    assert "GL012" not in lint(tmp_path, GUIDE + "10. Clean flux off with IPA.\n11. Let the board dry for an hour.\n12. Apply conformal coating.\n")


REWORK = "10. Touch up the bad joint on U2.\n"


def test_repeat_the_photograph_is_not_a_recheck(tmp_path):
    assert "GL014" in lint(tmp_path, GUIDE + REWORK + "11. Repeat the photograph.\n")
    assert "GL014" in lint(tmp_path, GUIDE + "10. Touch up the bad joint, then reflow again.\n")


def test_real_recheck_passes(tmp_path):
    assert "GL014" not in lint(tmp_path, GUIDE + REWORK + "11. Re-measure every rail to GND.\n")
    assert "GL014" not in lint(tmp_path, GUIDE + "10. Touch up the bad joint, then re-run the short checks.\n")
    assert "GL014" not in lint(tmp_path, GUIDE + REWORK + "11. Repeat the short checks on the affected rails.\n")


def test_prose_under_a_heading_is_its_own_step(tmp_path):
    steps = guide_lint.split_steps("# Phase\nWear an ESD strap.\n\n## Next\n\nDo X.\n")
    assert steps == ["# Phase", "Wear an ESD strap.", "## Next", "Do X."]
    text = "# Wear an ESD strap\nWear an ESD strap.\n" + "\n".join(GUIDE.splitlines()[2:]) + "\n"
    assert "GL001" not in lint(tmp_path, text)


def test_fit_install_insert_battery_need_polarity(tmp_path):
    for v in ("Fit the real cell.", "Install the cell.", "Insert the battery.", "Attach the battery.", "Solder the battery leads."):
        assert "GL011" in lint(tmp_path, GUIDE + f"10. {v}\n"), v
    assert "GL011" not in lint(tmp_path, GUIDE + "10. Dry fit the case. No stress on the cell.\n")


# E1 step parsing
def test_column0_bullets_and_numbers_are_steps():
    assert guide_lint.split_steps("- one\n- two\n1. three\n   continued\n  - nested\n") == ["- one", "- two", "1. three\n   continued\n  - nested"]


# ---------------------------------------------------------------- batch 2
BRINGUP = """# Bring-up of a factory-built board
1. Photograph the board and record the serial.
2. Short check: VBUS to GND and +3V3 to GND. Rail-to-rail: VBUS to +3V3.
3. Measure the feedback node to GND and to +3V3 with a meter.
4. If a rail beeps, inject current with a thermal camera to find it.
5. Set the bench supply current limit to 50 mA and power on. Switch off if the current limit trips.
6. Record readings in the log.
"""


def test_bringup_only_guide_gets_no_assembly_errors(tmp_path):
    assert lint(tmp_path, BRINGUP) == set()
    assert not {"GL001", "GL003"} & lint(tmp_path, BRINGUP)


def test_bringup_only_guide_still_needs_cold_divider_check(tmp_path):
    text = BRINGUP.replace("3. Measure the feedback node to GND and to +3V3 with a meter.\n", "") + "7. The buck regulator powers the MCU.\n"
    assert "GL008" in lint(tmp_path, text)


def test_assembly_guide_still_needs_esd(tmp_path):
    assert "GL001" in lint(tmp_path, GUIDE.replace("1. Wear an ESD strap.\n", ""))


def test_review_ignores_generated_plan(tmp_path):
    from pcbkit import cli
    import argparse
    (tmp_path / "bringup-plan.md").write_text("# plan\n1. Power on.\n")
    (tmp_path / "review").mkdir()
    (tmp_path / "review" / "bringup-plan.md").write_text("# plan\n")
    (tmp_path / "x.net").write_text("(export (version D))")
    seen = []
    orig = guide_lint.run
    guide_lint.run = lambda p: seen.append(p) or orig(p)
    try:
        cli.cmd_review(argparse.Namespace(project=str(tmp_path), out=None, kicad=False))
    except Exception:
        pass
    finally:
        guide_lint.run = orig
    assert seen == []


def test_feedback_one_end_is_an_error(tmp_path):
    text = swap("6. Measure the feedback node to GND with a meter.".replace(" with a meter", " and to +3V3 with a meter"),
                "6. Measure the feedback node to GND with a meter.")
    assert "GL008" in lint(tmp_path, text)
    text = swap("6. Measure the feedback node to GND and to +3V3 with a meter.", "6. Measure the feedback node to +3V3 only.")
    assert "GL008" in lint(tmp_path, text)


def test_feedback_both_ends_pass(tmp_path):
    for good in ("6. Measure FB to GND and FB to the output.", "6. Measure both ends of the feedback divider."):
        assert "GL008" not in lint(tmp_path, swap("6. Measure the feedback node to GND and to +3V3 with a meter.", good)), good


BAT_OK = ("10. Check the BAT connector polarity with a DMM.\n"
          "11. Unplug USB and every charger input. Feed the battery connector from the bench supply at 3.7 V.\n")


def test_bench_supply_on_battery_needs_usb_off_and_polarity(tmp_path):
    assert "GL015" not in lint(tmp_path, GUIDE + BAT_OK)
    assert "GL015" in lint(tmp_path, GUIDE + "10. Check the BAT connector polarity.\n11. Feed the battery connector from the bench supply.\n")
    assert "GL015" in lint(tmp_path, GUIDE + "10. Unplug USB.\n11. Connect the bench supply to the battery connector.\n")
    assert "GL015" in lint(tmp_path, GUIDE + "10. Connect the bench supply to VBAT. Then unplug USB and check polarity.\n")


def test_bench_supply_on_vbus_is_not_gl015(tmp_path):
    assert "GL015" not in lint(tmp_path, GUIDE + "10. Connect the bench supply to VBUS and GND.\n")


def test_power_phase_needs_stop_condition(tmp_path):
    no_stop = GUIDE.replace(" Switch off at once if the current limit trips or a part gets hot.", "")
    assert "GL016" in lint(tmp_path, no_stop)
    assert "GL016" not in lint(tmp_path, GUIDE)
    assert "GL016" not in lint(tmp_path, no_stop + "10. Cut power and disconnect the supply if a rail is out of range.\n")
    assert "GL016" in lint(tmp_path, no_stop + "10. Do not cut power if the part gets hot.\n")


def test_assembly_only_guide_has_no_stop_rule(tmp_path):
    assert "GL016" not in lint(tmp_path, "1. Wear an ESD strap.\n2. Apply paste.\n3. Check polarity of D1.\n4. Reflow.\n")
