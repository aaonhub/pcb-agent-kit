import pytest

from pcbkit import sexp
from pcbkit.values import chip_size, is_ground, looks_like_power, parse_value, rail_voltage, same_value


@pytest.mark.parametrize("text,value", [
    ("4k7", 4700), ("4.7k", 4700), ("5.1k", 5100), ("100k", 100e3), ("1M", 1e6), ("2R2", 2.2),
    ("0R", 0), ("100nF", 100e-9), ("10uF", 10e-6), ("10µF", 10e-6), ("4.7 kΩ", 4700), ("1m", 1e-3),
])
def test_parse_value(text, value):
    assert parse_value(text) == pytest.approx(value, rel=1e-9, abs=1e-15)


def test_same_value():
    assert same_value("4k7", "4.7k") is True
    assert same_value("10k", "100k") is False


def test_chip_size():
    assert chip_size("R_0402_1005Metric") == "0402"
    assert chip_size("C_0603_1608Metric") == "0603"


def test_net_classes():
    assert is_ground("GND") and is_ground("/AGND")
    assert looks_like_power("+3V3") and looks_like_power("VBUS")
    assert not looks_like_power("VBAT_ADC")
    assert rail_voltage("+3V3") == pytest.approx(3.3)
    assert rail_voltage("VBUS") == pytest.approx(5.0)


def test_sexp_roundtrip():
    tree = sexp.parse('(a (b 1 2) (c "x y") (b 3))')
    assert sexp.value(tree, "c") == "x y"
    assert len(list(sexp.children(tree, "b"))) == 2
    assert sexp.floats(sexp.child(tree, "b")) == [1.0, 2.0]


# ---- review fixes
def test_parse_value_is_anchored():
    assert parse_value("3V3") == pytest.approx(3.3)
    assert parse_value("3V9") == pytest.approx(3.9)
    assert same_value("3V3", "3V9") is False
    assert same_value("3V3", "3.3V") is True
    assert parse_value("10kfoo") is None and parse_value("") is None and parse_value(None) is None


@pytest.mark.parametrize("pn", ["1N4001", "1N4007", "2N7002", "2N3904", "1N5819"])
def test_part_numbers_are_not_values(pn):
    assert parse_value(pn) is None
    assert same_value(pn, "2.7nF") is None


def test_part_numbers_never_equal():
    assert same_value("1N4001", "1N4007") is None


def test_units_must_agree():
    assert same_value("10uF", "10uH") is False
    assert same_value("10uF", "10uF") is True
    assert same_value("10k", "10kΩ") is True and same_value("10k", "10kohm") is True
    assert same_value("5V", "5A") is False
    assert same_value("1MHz", "1MF") is False
    assert same_value("10uF", "10u") is True


@pytest.mark.parametrize("text,value", [
    ("10,000", 10000), ("1,234,567", 1234567), ("4,7k", 4700), ("2,2", 2.2), ("10,00", 10.0),
])
def test_commas(text, value):
    assert parse_value(text) == pytest.approx(value)


@pytest.mark.parametrize("text,value", [
    ("R050", 0.05), ("R47", 0.47), (".1uF", 1e-7), ("1meg", 1e6), ("1MEG", 1e6), ("1M", 1e6),
    ("1m", 1e-3), ("2M2", 2.2e6), ("0R05", 0.05),
])
def test_rkm_forms(text, value):
    assert parse_value(text) == pytest.approx(value)


def test_voltage_rating_compared():
    assert same_value("10uF 6.3V", "10uF 50V") is False
    assert same_value("10uF 50V", "10uF 50V") is True
    assert same_value("10uF 50V", "10uF") is True
    assert same_value("10uF/16V", "10uF 25V") is False
    assert same_value("10uF 6V3", "10uF 6.3V") is True
    assert same_value("10uF 50V X7R", "10uF 50V") is True


def test_negative_rails():
    assert rail_voltage("-5V") == pytest.approx(-5.0)
    assert rail_voltage("-12V") == pytest.approx(-12.0)
    assert rail_voltage("/analog/-5V") == pytest.approx(-5.0)
    assert rail_voltage("NEG5V") == pytest.approx(-5.0)
    assert rail_voltage("V-5") == pytest.approx(-5.0)
    assert rail_voltage("+5V") == pytest.approx(5.0)
    assert rail_voltage("+3V3") == pytest.approx(3.3)
    assert rail_voltage("GND") is None


# ---- review round: precision RKM, units, ratings, non-finite numbers
@pytest.mark.parametrize("text,value", [("4k700", 4700), ("1R000", 1), ("0R050", 0.05), ("1M000", 1e6), ("10,000Ω", 10000),
                                        ("10,000", 10000), ("1kohm", 1000), ("1kω", 1000), ("10kR", 10e3)])
def test_precision_rkm_thousands_and_ohm_units(text, value):
    assert parse_value(text) == pytest.approx(value)


@pytest.mark.parametrize("text", ["1N4001", "2N7002", "1N5819", "1n4148"])
def test_part_numbers_are_still_not_values(text):
    assert parse_value(text) is None


def test_precision_rkm_case_is_kept():
    assert parse_value("1M000") == 1e6 and parse_value("1m000") is None
    assert same_value("1M000", "1m000") is None  # not 'equal because both lower-case to the same text'


def test_ohm_spellings_are_one_unit():
    assert same_value("1kΩ", "1kohm") is True and same_value("1kΩ", "1kΩ") is True
    assert same_value("1kω", "1k ohms") is True and same_value("1kΩ", "1kF") is False


@pytest.mark.parametrize("a,b,expected", [
    ("10uF 6.3 V", "10uF 50 V", False), ("10uF 6.3 V", "10uF 6.3V", True), ("10uF 6,3V", "10uF 6.3V", True),
    ("10uF 6,3V", "10uF 50V", False), ("10uF 6.3V", "10uF", True),
])
def test_voltage_rating_with_space_and_decimal_comma(a, b, expected):
    assert same_value(a, b) is expected


def test_unit_must_fit_the_component_class():
    assert same_value("10u", "10uH", cls="C") is False and same_value("10u", "10uF", cls="L") is False
    assert same_value("10u", "10uF", cls="C") is True and same_value("10u", "10uH", cls="L") is True
    assert same_value("1k", "1kΩ", cls="R") is True and same_value("1k", "1kF", cls="R") is False


def test_non_finite_numbers_do_not_parse():
    assert parse_value("1" * 400) is None
    assert parse_value("1" * 400 + "k") is None
    assert same_value("1k", "1k", rel=float("nan")) is True
    assert same_value("1k", "2k", rel=float("inf")) is not None


# ---- round 2: joined tokens, RKM units, trailing fields, chip size, net names
def test_thousands_with_unit_and_space():  # item 1
    assert parse_value("1,000 Ω") == 1000 and parse_value("10,000pF") == pytest.approx(10000e-12)
    assert same_value("1Ω", "1,000 Ω") is False and same_value("1k", "1,000 Ω") is True


@pytest.mark.parametrize("text,value", [("0R005", 0.005), ("0R010", 0.01), ("0R050", 0.05), ("4K990", 4990), ("10mR", 0.01)])
def test_precision_rkm_milliohm(text, value):  # item 2
    assert parse_value(text) == pytest.approx(value)


def test_r_notation_carries_the_ohm_unit():  # item 2
    assert same_value("R050", "50mF") is False and same_value("1R0", "1uF") is False
    assert same_value("R050", "0.05Ω") is True and parse_value("1N4001") is None and parse_value("1N5819") is None


@pytest.mark.parametrize("text,value", [("10k, 1%", 10e3), ("10uF, 16V", 10e-6), ("10uF,16V", 10e-6), ("600R@100MHz", 600),
                                        ("4,7k", 4700), ("10,000", 10000)])
def test_trailing_fields_are_ignored(text, value):  # item 3
    assert parse_value(text) == pytest.approx(value)
    assert same_value("10uF, 16V", "10uF 50V") is False and same_value("10uF, 16V", "10uF 16V") is True


def test_chip_size_metric_with_space_and_case():  # item 4
    assert chip_size("0603 Metric") == "0201" and chip_size("0603metric") == "0201" and chip_size("R_0402_1005Metric") == "0402"


def test_ground_names():  # item 8
    for n in ("SHIELD", "USB_SHIELD", "AVSS", "DVSS", "PVSS", "CHASSIS", "EARTH", "/Sub/AGND"):
        assert is_ground(n), n
    for n in ("VGND", "VIRTUAL_GND", "GND_SENSE", "AGND_SNS", "PE", "FG"):
        assert not is_ground(n), n


def test_more_power_names():  # items 9 and 11
    for n in ("B+", "BAT+", "BATT+", "PACK+", "CELL+", "MCU_3V3", "PERI_5V", "AVCC", "PVCC", "PVDD", "VCORE",
              "V-5", "-5V", "NEG5V", "-V5", "VNEG", "VEE"):
        assert looks_like_power(n), n
    assert rail_voltage("BAT+") is None and rail_voltage("MCU_3V3") == pytest.approx(3.3)
    for n in ("-V5", "NEG5V", "V-5", "-5V"):
        assert rail_voltage(n) == pytest.approx(-5), n
    assert rail_voltage("VEE") is None and rail_voltage("VNEG") is None


@pytest.mark.parametrize("name", ["BAT_NTC", "BAT_TS", "BAT_CHG", "PWR_BTN", "PWR_ON", "PWR_LED", "VBAT_FAULT", "BAT_TEMP"])
def test_signal_suffix_is_not_a_rail(name):  # item 10
    assert not looks_like_power(name) and rail_voltage(name) is None
    assert rail_voltage("VBAT") is None and looks_like_power("VBAT")
