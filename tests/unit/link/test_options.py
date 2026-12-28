"""The impairment options as Python calls: what each spelling means, and each refusal."""

import math

import pytest

from otto.errors import InvalidOptionError, OttoError
from otto.link import (
    ImpairmentParams,
    ImpairRequest,
    Selector,
    impair_request,
    repair_selector,
)

NO_IMPAIRMENT = "impair needs at least one parameter option (--delay/--loss/--rate/...)."
TIMES = {"delay": "delay_ms", "jitter": "jitter_ms"}
PERCENTS = {
    "loss": "loss_pct",
    "corrupt": "corrupt_pct",
    "duplicate": "duplicate_pct",
    "reorder": "reorder_pct",
}


def _refusal(call, **options) -> str:
    """Return the message *call* refuses *options* with."""
    with pytest.raises(InvalidOptionError) as refused:
        call(**options)
    return str(refused.value)


def _not_a_time(option: str, shown: str) -> str:
    return f"--{option} {shown!r} is not a time value (bare number = ms; us/ms/s suffixes)"


def _not_a_percentage(option: str, shown: str) -> str:
    return f"--{option} {shown!r} is not a percentage (bare number = percent)"


def _no_unit(shown: str) -> str:
    return (
        f"--rate {shown!r} needs an explicit unit (kbit/mbit/gbit/...) — "
        "there is no natural default for bandwidth"
    )


def _not_a_port(shown: str) -> str:
    return f"port {shown!r} must be PORT or START:END (e.g. 5201 or 5000:5010)"


def test_every_option_as_text():
    assert impair_request(
        delay="50ms",
        jitter="500us",
        loss="2%",
        rate="10Mbit",
        corrupt="0.5",
        duplicate="1",
        reorder="25%",
        expire=60,
        port="5000:5010",
        proto="tcp",
        side="dst",
    ) == ImpairRequest(
        params=ImpairmentParams(
            delay_ms=50.0,
            jitter_ms=0.5,
            loss_pct=2.0,
            corrupt_pct=0.5,
            duplicate_pct=1.0,
            reorder_pct=25.0,
            rate="10mbit",
        ),
        selector=Selector(port=5000, end=5010, proto="tcp", side="dst"),
        expire=60,
    )


def test_what_is_not_given_is_absent():
    assert impair_request(loss="2") == ImpairRequest(
        params=ImpairmentParams(loss_pct=2.0), selector=None, expire=None
    )


@pytest.mark.parametrize(("option", "field"), [*TIMES.items(), *PERCENTS.items()])
@pytest.mark.parametrize("number", [5, 0.1, 0.00001, 1e-20, 100])
def test_a_number_counts_by_its_value(option, field, number):
    assert impair_request(**{option: number}).params == ImpairmentParams(**{field: float(number)})


def test_a_large_number_is_that_many_milliseconds():
    assert impair_request(delay=1e22).params == ImpairmentParams(delay_ms=1e22)


@pytest.mark.parametrize(("option", "field"), [*TIMES.items(), *PERCENTS.items()])
@pytest.mark.parametrize("zero", [0, 0.0, -0.0, "0"])
def test_a_zero_clears_that_impairment(option, field, zero):
    assert impair_request(**{option: zero}).params == ImpairmentParams(**{field: 0.0})


@pytest.mark.parametrize("zero", [0, 0.0, "0"])
def test_a_zero_rate_clears_the_rate(zero):
    assert impair_request(rate=zero).params == ImpairmentParams(rate="0")


@pytest.mark.parametrize(
    ("number", "shown"),
    [
        (-1, "-1"),
        (-0.5, "-0.5"),
        (math.nan, "NaN"),
        (math.inf, "Infinity"),
        (-math.inf, "-Infinity"),
        (True, "True"),
        (False, "False"),
    ],
)
def test_a_number_that_is_no_amount_is_refused(number, shown):
    for option in TIMES:
        assert _refusal(impair_request, **{option: number}) == _not_a_time(option, shown)
    for option in PERCENTS:
        assert _refusal(impair_request, **{option: number}) == _not_a_percentage(option, shown)
    assert _refusal(impair_request, rate=number) == _no_unit(shown)
    assert _refusal(impair_request, delay=1, port=number) == _not_a_port(shown)
    assert _refusal(repair_selector, port=number) == _not_a_port(shown)


def test_a_number_as_a_rate_is_refused_for_its_missing_unit():
    assert _refusal(impair_request, rate=10) == _no_unit("10")
    assert _refusal(impair_request, rate=1.5) == _no_unit("1.5")


def test_empty_text_is_refused_as_a_value():
    for option in TIMES:
        assert _refusal(impair_request, **{option: ""}) == _not_a_time(option, "")
    for option in PERCENTS:
        assert _refusal(impair_request, **{option: ""}) == _not_a_percentage(option, "")
    assert _refusal(impair_request, rate="") == _no_unit("")
    assert _refusal(impair_request, delay=1, port="") == _not_a_port("")
    assert _refusal(repair_selector, port="") == _not_a_port("")


def test_a_percentage_over_100_is_refused():
    assert _refusal(impair_request, loss=100.5) == "--loss 100.5 is over 100%"


@pytest.mark.parametrize(
    "options",
    [{}, {"expire": 60}, {"port": "80"}, {"port": "nope"}, {"proto": "tcp"}, {"expire": 0}],
)
def test_no_impairment_is_refused_before_the_selector_and_the_expiry(options):
    assert _refusal(impair_request, **options) == NO_IMPAIRMENT


# Every refusal of one option, in the order in which they are looked for.
WRONG = [
    ({"delay": "x"}, _not_a_time("delay", "x")),
    ({"jitter": "x"}, _not_a_time("jitter", "x")),
    ({"loss": "x"}, _not_a_percentage("loss", "x")),
    ({"corrupt": "x"}, _not_a_percentage("corrupt", "x")),
    ({"duplicate": "x"}, _not_a_percentage("duplicate", "x")),
    ({"reorder": "x"}, _not_a_percentage("reorder", "x")),
    ({"rate": "x"}, _no_unit("x")),
    ({"proto": "tcp"}, "--proto needs --port."),
    ({"side": "dst"}, "--side needs --port."),
    ({"expire": 0}, "--expire must be at least 1 second"),
]


@pytest.mark.parametrize("first", range(len(WRONG)))
def test_of_two_wrong_options_the_first_in_order_is_named(first):
    options, message = WRONG[first]
    for later, _ in WRONG[first:]:
        assert _refusal(impair_request, **{"delay": 1, **later, **options}) == message


@pytest.mark.parametrize("call", [impair_request, repair_selector])
@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"port": "5010:5000"}, "selector range 5010:5000 must satisfy START <= END <= 65535"),
        ({"port": 0}, "selector port 0 out of range 1-65535"),
        ({"port": 80, "proto": "icmp"}, "selector proto 'icmp' must be tcp or udp"),
        ({"port": 80, "side": "both"}, "selector side 'both' must be src or dst"),
        ({"proto": "tcp"}, "--proto needs --port."),
        ({"side": "dst"}, "--side needs --port."),
        ({"proto": "tcp", "side": "dst"}, "--proto needs --port."),
    ],
)
def test_the_selector_is_refused_with_the_same_message_by_both(call, options, message):
    given = {"delay": 1} if call is impair_request else {}
    assert _refusal(call, **given, **options) == message


def test_a_wrong_selector_is_named_before_a_wrong_expiry():
    assert _refusal(impair_request, delay=1, port="x", expire=0) == _not_a_port("x")


def test_what_depends_on_the_host_is_not_judged():
    """Jitter may join a delay that is already applied."""
    assert impair_request(jitter="5").params == ImpairmentParams(jitter_ms=5.0)


def test_repair_selector():
    assert repair_selector() is None
    assert repair_selector(port=53, proto="udp") == Selector(port=53, proto="udp")
    assert repair_selector(port="5000:5010", side="src") == Selector(
        port=5000, end=5010, side="src"
    )


def test_a_refusal_is_an_otto_error_and_a_value_error():
    with pytest.raises(OttoError):
        impair_request()
    with pytest.raises(ValueError, match="at least one parameter option"):
        impair_request()


@pytest.mark.parametrize("option", ["delay", "jitter"])
@pytest.mark.parametrize("value", [10**309, str(10**309), 1e306], ids=["int", "text", "float"])
def test_a_time_past_the_range_of_a_float_is_refused(option, value):
    assert _refusal(impair_request, **{option: value}) == f"--{option} is too large a number"


@pytest.mark.parametrize("expire", [True, 1.0, 1.9, math.nan, "5"])
def test_an_expiry_that_is_no_whole_number_is_refused(expire):
    assert _refusal(impair_request, delay=1, expire=expire) == (
        f"--expire {expire!r} is not a whole number of seconds"
    )


def test_one_second_is_the_shortest_expiry():
    assert impair_request(delay=1, expire=1).expire == 1
