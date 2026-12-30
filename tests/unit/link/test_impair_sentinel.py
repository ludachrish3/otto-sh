"""otto-impair sentinel codec + ps-scan parsing (mirrors tunnel sentinel style)."""

from otto.link.model import Way
from otto.link.params import Selector
from otto.link.sentinel import (
    IMPAIR_PS_COMMAND,
    ImpairTimer,
    encode_impair_sentinel,
    encode_impair_sentinel_v3,
    parse_impair_ps,
    parse_impair_sentinel,
    parse_impair_timer,
    timer_sentinel,
)


class TestCodec:
    def test_v1_roundtrip(self) -> None:
        token = encode_impair_sentinel("lnk-abc123", "eth1.100")
        assert token == "otto-impair:v1:lnk-abc123:eth1.100"
        assert parse_impair_sentinel(token) == ("lnk-abc123", "eth1.100", None)

    def test_percent_encoding_of_separator(self) -> None:
        token = encode_impair_sentinel("name:with:colons", "eth1")
        assert parse_impair_sentinel(token) == ("name:with:colons", "eth1", None)
        token2 = encode_impair_sentinel_v3("name:with:colons", "eth1", Selector(port=80))
        assert parse_impair_sentinel(token2) == ("name:with:colons", "eth1", Selector(port=80))

    def test_reject_foreign_and_malformed(self) -> None:
        assert parse_impair_sentinel("otto-tunnel:v1:x:y") is None
        assert parse_impair_sentinel("otto-impair:v3:a:b:1:tcp") is None
        assert parse_impair_sentinel("otto-impair:v1:onlyone") is None
        assert parse_impair_sentinel("otto-impair:v2:a:b:notaport:tcp") is None
        assert parse_impair_sentinel("otto-impair:v2:a:b:80:icmp") is None
        assert parse_impair_sentinel("otto-impair:v2:a:b:0:tcp") is None


class TestPsScan:
    def test_ps_command_uses_separate_eo_flags(self) -> None:
        # procps-ng 3.3.10 mis-parses the comma-joined form (#2b lesson)
        assert "-eo pid= -eo etime= -eo args=" in IMPAIR_PS_COMMAND
        assert "grep -a -e ' otto-impair:'" in IMPAIR_PS_COMMAND

    def test_parse_ps_extracts_both_versions(self) -> None:
        v1 = encode_impair_sentinel("lnk-abc123", "eth1.100")
        v2 = encode_impair_sentinel_v3("lnk-abc123", "eth1.100", Selector(port=5201, proto="tcp"))
        text = "\n".join(
            [
                f"  4242 05:00 {v1} -c sleep 30 && tc qdisc del dev eth1.100 root",
                f"  4243 06:00 {v2} -c sleep 30 && tc filter del ...",
                "  4244 05:00 otto-impair:v1:mangled",
                "  10 01:00 socat TCP4-LISTEN:5000 STDIO",
                "garbage",
            ]
        )
        assert parse_impair_ps(text) == [
            ImpairTimer(4242, "lnk-abc123", "eth1.100", None),
            ImpairTimer(4243, "lnk-abc123", "eth1.100", Selector(port=5201, proto="tcp")),
        ]


class TestWireGolden:
    def test_ps_command_golden(self):
        # `\grep` bypasses the interactive-shell color alias that blinds the
        # scan on telnet-term hosts — see TestPsScanCommand in
        # tests/unit/host/test_daemon.py for the full story. The second pattern
        # keeps the mark of a `ps` that failed, which is not "no timer".
        assert IMPAIR_PS_COMMAND == (
            "{ ps -ww -eo pid= -eo etime= -eo args= 2>/dev/null"
            " || ps -eo pid= -eo etime= -eo args= 2>/dev/null || echo @ps-failed; }"
            " | \\grep -a -e ' otto-impair:' -e '^@ps-failed$'"
            " || [ $? -eq 1 ] || echo @ps-failed"
        )

    def test_encode_produces_the_exact_v1_bytes(self):
        assert encode_impair_sentinel("lnk-1", "eth0.100") == "otto-impair:v1:lnk-1:eth0.100"
        assert encode_impair_sentinel("a:b", "e/th") == "otto-impair:v1:a%3Ab:e%2Fth"


class TestV3:
    def test_range_and_side_roundtrip(self) -> None:
        sel = Selector(port=5000, proto="tcp", end=5010, side="dst")
        token = encode_impair_sentinel_v3("lnk-abc123", "eth1.100", sel)
        assert token == "otto-impair:v3:lnk-abc123:eth1.100:5000:5010:tcp:dst"
        assert parse_impair_sentinel(token) == ("lnk-abc123", "eth1.100", sel)

    def test_single_port_both_everything_has_empty_segments(self) -> None:
        token = encode_impair_sentinel_v3("lnk-abc123", "eth1.100", Selector(port=53))
        assert token == "otto-impair:v3:lnk-abc123:eth1.100:53:::"
        assert parse_impair_sentinel(token) == ("lnk-abc123", "eth1.100", Selector(port=53))

    def test_exact_bytes_with_percent_encoding(self) -> None:
        assert (
            encode_impair_sentinel_v3("a:b", "e/th", Selector(port=5201, proto="udp"))
            == "otto-impair:v3:a%3Ab:e%2Fth:5201::udp:"
        )

    def test_v2_tokens_from_older_otto_still_decode(self) -> None:
        assert parse_impair_sentinel("otto-impair:v2:lnk-abc123:eth1.100:5201:tcp") == (
            "lnk-abc123",
            "eth1.100",
            Selector(port=5201, proto="tcp"),
        )
        assert parse_impair_sentinel("otto-impair:v2:lnk-abc123:eth1.100:53:") == (
            "lnk-abc123",
            "eth1.100",
            Selector(port=53),
        )

    def test_malformed_v3_is_not_ours(self) -> None:
        assert parse_impair_sentinel("otto-impair:v3:a:b:x::tcp:") is None
        assert parse_impair_sentinel("otto-impair:v3:a:b:5010:5000:tcp:") is None
        assert parse_impair_sentinel("otto-impair:v3:a:b:80::tcp:both") is None
        assert parse_impair_sentinel("otto-impair:v3:a:b:80::tcp") is None  # 5 segments
        assert parse_impair_sentinel("otto-impair:v4:a:b:80::tcp:") is None


class TestV4:
    """What an interface receives: the way comes first, and an empty port is the whole site."""

    def test_both_shapes_round_trip(self) -> None:
        sel = Selector(port=5000, proto="tcp", end=5010, side="dst")
        for selector, said in ((None, ":::"), (sel, "5000:5010:tcp:dst")):
            token = timer_sentinel("a:b", "eth1.100", selector, Way.IN)
            assert token == f"otto-impair:v4:in:a%3Ab:eth1.100:{said}"
            assert parse_impair_timer(7, token) == ImpairTimer(
                7, "a:b", "eth1.100", selector, Way.IN
            )

    def test_what_an_interface_sends_keeps_its_versions(self) -> None:
        assert timer_sentinel("lnk", "eth1", None) == "otto-impair:v1:lnk:eth1"
        assert timer_sentinel("lnk", "eth1", Selector(port=80)) == "otto-impair:v3:lnk:eth1:80:::"
        for token in ("otto-impair:v1:lnk:eth1", "otto-impair:v3:lnk:eth1:80:::"):
            timer = parse_impair_timer(7, token)
            assert timer is not None
            assert timer.way is Way.OUT

    def test_malformed_v4_is_not_ours(self) -> None:
        for token in (
            "otto-impair:v4:up:lnk:eth1::::",
            "otto-impair:v4:in:lnk:eth1:::",
            "otto-impair:v4:in:lnk:eth1::5010:tcp:",
            "otto-impair:v4:in:lnk:eth1:x:::",
        ):
            assert parse_impair_timer(7, token) is None, token


def test_a_scan_keeps_the_age() -> None:
    """How long a timer has run is no part of which timer it is."""
    token = encode_impair_sentinel("lnk", "eth1")
    young, old, unreadable = parse_impair_ps(
        "".join(f"  42 {age} {token} -c sleep 30 && true\n" for age in ("00:07", "01:02:03", "?"))
    )
    assert [t.age_seconds for t in (young, old, unreadable)] == [7, 3723, None]
    assert young == old == unreadable == ImpairTimer(42, "lnk", "eth1", None)
    assert len({young, old, unreadable}) == 1
