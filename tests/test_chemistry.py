from hypothesis import given, strategies as st

from custom_components.chargekeeper.chemistry import TESLA_WMIS, Chemistry, detect, parse_vin

from .conftest import TESSI_VIN

VIN_CHARS = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"
vin_tail = st.text(alphabet=VIN_CHARS, min_size=1, max_size=1)


def vin(wmi: str, middle: str, battery: str, rest: str) -> str:
    return f"{wmi}{middle}{battery}{rest}"


def test_tessi_is_lfp() -> None:
    parsed = parse_vin(TESSI_VIN)

    assert parsed is not None
    assert detect(parsed) is Chemistry.LFP


@given(
    wmi=st.sampled_from(sorted(TESLA_WMIS)),
    middle=st.text(alphabet=VIN_CHARS, min_size=3, max_size=3),
    rest=st.text(alphabet=VIN_CHARS, min_size=10, max_size=10),
)
def test_a_tesla_with_f_at_position_7_is_lfp(wmi: str, middle: str, rest: str) -> None:
    parsed = parse_vin(vin(wmi, middle, "F", rest))

    assert parsed is not None
    assert detect(parsed) is Chemistry.LFP


@given(
    wmi=st.sampled_from(sorted(TESLA_WMIS)),
    middle=st.text(alphabet=VIN_CHARS, min_size=3, max_size=3),
    battery=vin_tail.filter(lambda c: c != "F"),
    rest=st.text(alphabet=VIN_CHARS, min_size=10, max_size=10),
)
def test_any_other_tesla_code_asks_the_owner(wmi: str, middle: str, battery: str, rest: str) -> None:
    parsed = parse_vin(vin(wmi, middle, battery, rest))

    assert parsed is not None
    assert detect(parsed) is None


@given(st.text(alphabet=VIN_CHARS, min_size=17, max_size=17).filter(lambda v: v[:3] not in TESLA_WMIS))
def test_other_makes_ask_the_owner(text: str) -> None:
    parsed = parse_vin(text)

    assert parsed is not None
    assert detect(parsed) is None


@given(st.text(alphabet=VIN_CHARS, min_size=17, max_size=17))
def test_parse_ignores_case_and_spaces(text: str) -> None:
    assert parse_vin(f"  {text.lower()} ") == text


@given(st.text().filter(lambda t: len(t.strip()) != 17))
def test_anything_but_17_characters_is_not_a_vin(text: str) -> None:
    assert parse_vin(text) is None


@given(st.text(alphabet=VIN_CHARS, min_size=16, max_size=16), st.sampled_from("IOQ"), st.integers(0, 16))
def test_i_o_and_q_are_never_in_a_vin(text: str, letter: str, at: int) -> None:
    assert parse_vin(text[:at] + letter + text[at:]) is None
