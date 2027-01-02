"""The report: structural table asserts, footnotes only with content, the pin only-and-differing."""

import json
from dataclasses import dataclass, field

import pytest
from rich.table import Table
from rich.text import Text

from otto.host.lab_record import host_record
from otto.host.options import TelnetOptions
from otto.host.os_profile import copy_host, register_host_class, register_os_profile
from otto.host.survey.engine import NcFailedStrategy, Survey
from otto.host.survey.login import ordinary_options
from otto.host.survey.report import (
    DriftRow,
    drift_rows,
    drift_table,
    footnote_lines,
    menu_pin,
    protocol_table,
    survey_contradictions,
    survey_pin,
    survey_pin_notes,
)
from otto.host.survey.verdict import UNKNOWN_STATES, ProtocolVerdict
from otto.host.unix_host import UnixHost
from otto.host.userland import Contradiction
from tests._fixtures.host_build import build_host

_NOP = "accepts_iac_nop"
_PREFERRED_NOTE = (
    "telnet_options: a product's [host_preferences] sets accepts_iac_nop for this host and wins "
    "over the lab entry: turn accepts_iac_nop off there, beside the port it is for, then run probe "
    "again without overrides, which shows what otto then uses"
)


def _v(protocol, port, state, *, kind="term", tier="login", detail=""):
    return ProtocolVerdict(
        protocol=protocol,
        kind=kind,
        port=port,
        state=state,
        tier=tier,
        vantage="controller",
        detail=detail,
    )


def _cells(table: Table, column: int) -> list[str]:
    """Structural read of the rendered rows."""
    return [str(c) for c in table.columns[column]._cells]


def _survey(**kw):
    s = Survey()
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def test_dead_states_are_disjoint_from_unknown_states():
    """`_DEAD` (declared-but-dead) must never overlap `UNKNOWN_STATES` (never drift)."""
    from otto.host.survey.report import _DEAD

    assert not (_DEAD & UNKNOWN_STATES)


def test_protocol_table_has_the_seven_columns_and_one_row_per_verdict():
    s = _survey(
        verdicts=[
            _v("ssh", 22, "closed", tier="dial"),
            _v("ssh", 2222, "supported", detail="login 'admin [ssh]': session opened"),
        ]
    )
    t = protocol_table(s)
    assert [c.header for c in t.columns] == [
        "protocol",
        "kind",
        "port",
        "state",
        "tier",
        "vantage",
        "detail",
    ]
    assert _cells(t, 2) == ["22", "2222"]
    assert _cells(t, 3) == ["closed", "supported"]
    assert t.box is not None
    assert t.box.__class__.__name__ == "Box"


def test_cells_are_text_so_brackets_survive():
    """Mutation: add_row with str cells and rich eats `[ssh]` as markup."""
    t = protocol_table(
        _survey(
            verdicts=[
                _v("ssh", 22, "login-failed", detail="login 'admin [ssh]': permission denied")
            ]
        )
    )
    cell = t.columns[6]._cells[0]
    assert isinstance(cell, Text)
    assert "[ssh]" in cell.plain


def test_footnotes_appear_only_with_content_and_in_order():
    assert footnote_lines(_survey()) == []
    s = _survey(
        not_applicable=["console", "tftp"],
        footnotes=["3 loopback-only listeners not shown"],
        other_listeners=["2323/tcp busybox"],
    )
    assert [t.plain for t in footnote_lines(s)] == [
        "not applicable to this family: console, tftp",
        "3 loopback-only listeners not shown",
        "other listeners: 2323/tcp busybox",
    ]


def test_drift_declared_but_dead_uses_the_declared_port_only_and_excludes_unknowns():
    """Mutation: count a `timeout` as dead and a slow host drifts."""
    s = _survey(
        verdicts=[
            _v("ssh", 22, "closed", tier="dial"),
            _v("ssh", 2222, "supported"),
            _v("telnet", 23, "timeout", tier="dial"),
            _v("ftp", 21, "supported", kind="transfer"),
        ],
        declared_ports={"ssh": 22, "telnet": 23, "ftp": 21},
        written_ports={"ssh": 22, "telnet": 23, "ftp": 21},
    )
    rows = drift_rows(["ssh", "telnet"], ["scp"], s)
    assert rows == [
        DriftRow(
            protocol="ssh",
            kind="term",
            drift="declared-but-dead",
            detail="closed on declared port 22",
        ),
        DriftRow(
            protocol="ftp",
            kind="transfer",
            drift="working-but-undeclared",
            detail="supported on 21",
        ),
    ]
    assert drift_table([]) is None
    assert [c.header for c in drift_table(rows).columns] == ["protocol", "kind", "drift", "detail"]


def test_the_pin_drops_a_dead_term_and_names_each_moved_port():
    s = _survey(
        verdicts=[
            _v("ssh", 2222, "supported"),
            _v("telnet", 23, "closed", tier="dial"),
            _v("scp", 2222, "supported", kind="transfer"),
            _v("snmp", 1161, "supported", kind="monitor"),
        ],
        declared_ports={"ssh": 22, "telnet": 23, "scp": 22, "snmp": 161},
        working_ports={"ssh": 2222, "snmp": 1161},
        supported=["scp", "snmp", "ssh"],
    )
    lines = menu_pin(["ssh", "telnet"], ["scp"], s)
    assert lines == [
        '"valid_terms": ["ssh"]',
        '"snmp": {"port": 1161}',
        '"ssh_options": {"port": 2222}',
    ]
    assert json.loads(lines[1].split(": ", 1)[1]) == {"port": 1161}


def test_no_pin_when_the_menus_and_ports_already_match():
    s = _survey(
        verdicts=[_v("ssh", 22, "supported")], declared_ports={"ssh": 22}, supported=["ssh"]
    )
    assert menu_pin(["ssh"], [], s) == []


def test_a_non_dialling_own_term_never_triggers_a_valid_terms_pin_by_itself():
    """console can never appear in the dialling subset the survey builds -- it has no port

    to dial -- so a pin built from the dialled terms alone always differed
    from the host's menu and pinned a removal. A non-dialling term is never
    read as dead, so it stays in the pinned menu and the menu is unchanged.
    """
    s = _survey(
        verdicts=[_v("ssh", 1, "supported"), _v("scp", 1, "supported", kind="transfer")],
        supported=["ssh", "scp"],
    )
    assert menu_pin(["ssh", "console"], ["scp"], s) == []


def test_a_menu_whose_only_non_dialling_entry_is_console_gets_no_valid_terms_pin():
    s = _survey(verdicts=[_v("telnet", 1, "supported")], supported=["telnet"])
    assert menu_pin(["telnet", "console"], [], s) == []


def test_valid_transfers_reads_each_rows_own_kind_not_supported_membership():
    """A stray ``console`` in ``survey.supported`` -- as the pre-fix resolver left it --

    must not read as a transfer just because ``console`` also happens to be
    a registered (embedded-only) TRANSFER backend name. ``menu_pin`` decides
    kind from each row's own ``kind``, never from ``TRANSFER_BACKENDS`` names
    intersected with ``supported``.
    """
    s = _survey(
        verdicts=[
            _v("console", 0, "supported", kind="term"),
            _v("scp", 22, "supported", kind="transfer"),
        ],
        supported=["console", "scp"],
    )
    assert menu_pin(["console"], ["scp"], s) == []


def test_a_valid_terms_pin_keeps_the_hosts_non_dialling_term():
    """A real change on the dialling side (telnet newly supported) still pins --

    and the pinned list keeps ``console`` rather than silently dropping it.
    The newly found term goes last: the host's own entries keep their places.
    """
    s = _survey(
        verdicts=[_v("ssh", 1, "supported"), _v("telnet", 1, "supported")],
        supported=["ssh", "telnet"],
    )
    assert menu_pin(["ssh", "console"], [], s) == ['"valid_terms": ["ssh", "console", "telnet"]']


def test_a_valid_terms_pin_keeps_a_non_dialling_term_first():
    """The first menu entry is the host's default term, so a pin must not move it.

    A host declaring ``["console", "ssh"]`` used to get ``["ssh", "telnet",
    "console"]``: pasting that pin changed the default term from console to ssh.
    """
    s = _survey(
        verdicts=[_v("ssh", 1, "supported"), _v("telnet", 1, "supported")],
        supported=["ssh", "telnet"],
    )
    assert menu_pin(["console", "ssh"], [], s) == ['"valid_terms": ["console", "ssh", "telnet"]']


def test_a_valid_terms_pin_appends_a_newly_found_term_after_the_declared_ones():
    """A dialling default is protected too: ssh found on a telnet-only host goes after telnet."""
    s = _survey(
        verdicts=[_v("ssh", 1, "supported"), _v("telnet", 1, "supported")],
        supported=["ssh", "telnet"],
    )
    assert menu_pin(["telnet"], [], s) == ['"valid_terms": ["telnet", "ssh"]']


def test_a_valid_terms_pin_drops_a_dead_term_and_keeps_the_rest_in_order():
    s = _survey(
        verdicts=[_v("ssh", 22, "closed", tier="dial"), _v("telnet", 23, "supported")],
        declared_ports={"ssh": 22, "telnet": 23},
        supported=["telnet"],
    )
    assert menu_pin(["telnet", "ssh", "console"], [], s) == ['"valid_terms": ["telnet", "console"]']


def test_a_declared_term_in_an_unknown_state_is_never_pinned_away():
    """An unknown is a question, not an answer: it never feeds the pin.

    telnet timing out on a host declaring ``["telnet", "ssh"]`` used to pin
    ``["ssh"]``: no drift row, yet pasting the pin dropped telnet and made
    ssh the default.
    """
    for state in sorted(UNKNOWN_STATES):
        s = _survey(
            verdicts=[_v("telnet", 23, state, tier="dial"), _v("ssh", 22, "supported")],
            declared_ports={"ssh": 22, "telnet": 23},
            supported=["ssh"],
        )
        assert drift_rows(["telnet", "ssh"], [], s) == []
        assert menu_pin(["telnet", "ssh"], [], s) == [], state


def test_a_term_found_beside_an_unknown_declared_one_is_appended_after_it():
    s = _survey(
        verdicts=[_v("telnet", 23, "timeout", tier="dial"), _v("ssh", 22, "supported")],
        declared_ports={"ssh": 22, "telnet": 23},
        supported=["ssh"],
    )
    assert menu_pin(["telnet"], [], s) == ['"valid_terms": ["telnet", "ssh"]']


def test_a_declared_transfer_the_survey_could_not_judge_is_never_pinned_away():
    """``not-checkable`` and no verdict at all are both "no evidence": the entry stays."""
    s = _survey(
        verdicts=[
            _v("ssh", 22, "supported"),
            _v("scp", 22, "not-checkable", kind="transfer"),
            _v("sftp", 22, "supported", kind="transfer"),
        ],
        declared_ports={"ssh": 22, "scp": 22, "sftp": 22, "nc": 9000},
        supported=["sftp", "ssh"],
    )
    assert menu_pin(["ssh"], ["scp", "nc", "sftp"], s) == []
    s.verdicts.append(_v("shell", 22, "supported", kind="transfer"))
    assert menu_pin(["ssh"], ["scp", "nc", "sftp"], s) == [
        '"valid_transfers": ["scp", "nc", "sftp", "shell"]'
    ]


def test_a_term_dead_on_its_declared_port_but_working_on_another_stays_in_the_menu():
    """The drift table calls it declared-but-dead; the pin moves its port, never drops it."""
    s = _survey(
        verdicts=[
            _v("telnet", 23, "supported"),
            _v("ssh", 22, "closed", tier="dial"),
            _v("ssh", 2222, "supported"),
        ],
        declared_ports={"ssh": 22, "telnet": 23},
        working_ports={"ssh": 2222},
        supported=["ssh", "telnet"],
    )
    assert menu_pin(["telnet", "ssh"], [], s) == ['"ssh_options": {"port": 2222}']


def test_a_valid_transfers_pin_keeps_the_hosts_order_and_appends_what_is_new():
    """``valid_transfers`` has the same first-entry-is-default rule as ``valid_terms``.

    The pin used to be sorted by name: ftp found on a host declaring
    ``["sftp", "scp"]`` pinned ``["ftp", "scp", "sftp"]`` and made ftp the default.
    """
    s = _survey(
        verdicts=[
            _v("ssh", 22, "supported"),
            _v("sftp", 22, "supported", kind="transfer"),
            _v("scp", 22, "supported", kind="transfer"),
            _v("ftp", 21, "supported", kind="transfer"),
        ],
        supported=["ftp", "scp", "sftp", "ssh"],
    )
    assert menu_pin(["ssh"], ["sftp", "scp"], s) == ['"valid_transfers": ["sftp", "scp", "ftp"]']


def test_a_valid_transfers_pin_drops_a_dead_transfer_and_keeps_the_rest_in_order():
    s = _survey(
        verdicts=[
            _v("ssh", 22, "supported"),
            _v("sftp", 22, "supported", kind="transfer"),
            _v("scp", 22, "service-mismatch", kind="transfer", tier="userland"),
            _v("ftp", 21, "supported", kind="transfer"),
        ],
        declared_ports={"ssh": 22, "sftp": 22, "scp": 22, "ftp": 21},
        supported=["ftp", "sftp", "ssh"],
    )
    assert menu_pin(["ssh"], ["sftp", "scp", "ftp"], s) == ['"valid_transfers": ["sftp", "ftp"]']


def _rungs(port, listener, failed=(), listener_left="", verifications=()):
    from otto.host.survey.engine import NcLadderResult, NcRungs, NcVerification

    return NcRungs(
        port=NcLadderResult(*port),
        listener=NcLadderResult(*listener),
        failed=[*failed],
        listener_left=listener_left,
        verifications=tuple(NcVerification(*v) for v in verifications),
    )


def test_the_pin_carries_both_measured_strategies_in_one_nc_fragment():
    s = _survey(nc_rungs=_rungs(("measured", "ss"), ("measured", "proc")))
    assert menu_pin([], [], s) == [
        '"nc_options": {"port_strategy": "ss", "listener_check": "proc"}'
    ]


def test_a_verified_declared_strategy_is_pinned_as_written_not_as_the_ladders_winner():
    s = _survey(
        nc_rungs=_rungs(
            ("measured", "ss"),
            ("measured", "ss"),
            verifications=[("port_strategy", "netstat", "verified", "")],
        )
    )
    assert menu_pin([], [], s) == [
        '"nc_options": {"port_strategy": "netstat", "listener_check": "ss"}'
    ]


def test_a_contradicted_declared_strategy_gives_way_to_the_ladders_winner():
    s = _survey(
        nc_rungs=_rungs(
            ("measured", "ss"),
            ("measured", "proc"),
            verifications=[
                ("port_strategy", "netstat", "contradicted", "netstat failed"),
                ("listener_check", "proc", "verified", ""),
            ],
        )
    )
    assert menu_pin([], [], s) == [
        '"nc_options": {"port_strategy": "ss", "listener_check": "proc"}'
    ]


def test_declared_strategies_that_all_stand_pin_nothing():
    """Every key would read as the entry already does: no fragment, whatever the ladders found."""
    s = _survey(
        nc_rungs=_rungs(
            ("measured", "ss"),
            ("measured", "ss"),
            verifications=[
                ("port_strategy", "netstat", "verified", ""),
                ("listener_check", "custom", "unchecked", "custom runs the entry's own command"),
            ],
        )
    )
    assert menu_pin([], [], s) == []


def test_a_moved_nc_port_and_the_measured_strategies_share_one_fragment():
    s = _survey(
        working_ports={"nc": 2222, "ssh": 2222},
        nc_rungs=_rungs(("measured", "netstat"), ("measured", "ss")),
    )
    assert menu_pin([], [], s) == [
        '"nc_options": {"port": 2222, "port_strategy": "netstat", "listener_check": "ss"}',
        '"ssh_options": {"port": 2222}',
    ]


def test_a_moved_nc_port_alone_keeps_todays_fragment():
    unmeasured = ("unmeasured", None, "the session is a console")
    s = _survey(working_ports={"nc": 2222}, nc_rungs=_rungs(unmeasured, unmeasured))
    assert menu_pin([], [], s) == ['"nc_options": {"port": 2222}']


def test_no_measured_strategy_and_no_moved_port_means_no_nc_fragment():
    unmeasured = ("unmeasured", None, "nc is not supported on this host")
    custom = ("listener_check", "custom", "unchecked", "custom is not measured")
    s = _survey(nc_rungs=_rungs(unmeasured, unmeasured, verifications=[custom]))
    assert menu_pin([], [], s) == []


def test_the_report_states_each_declared_failed_and_unmeasured_strategy():
    from otto.host.survey.report import survey_report

    s = _survey(
        nc_rungs=_rungs(
            ("measured", "netstat"),
            ("unmeasured", None, "the inventory found no TCP listener to ask about"),
            failed=[NcFailedStrategy("port", "ss", "ss: the tool is missing or failed")],
            verifications=[
                ("port_strategy", "custom", "unchecked", "custom is not measured"),
                ("listener_check", "proc", "contradicted", "did not see the listener"),
            ],
        )
    )
    rendered = [str(x) for x in survey_report(object(), s) if isinstance(x, Text)]
    assert rendered == [
        'nc port_strategy: "custom" is declared and was not measured: custom is not measured',
        'nc listener_check: "proc" is declared and does not work: did not see the listener',
        "nc listener_check: not measured: the inventory found no TCP listener to ask about",
        'nc strategy "ss" failed for port_strategy: ss: the tool is missing or failed',
    ]


def _nc_text(s) -> list[str]:
    from otto.host.survey.report import survey_report

    return [str(x) for x in survey_report(object(), s) if isinstance(x, Text)]


def test_two_ladders_unmeasured_for_one_reason_print_it_once():
    unmeasured = ("unmeasured", None, "nc is not supported on this host")
    s = _survey(nc_rungs=_rungs(unmeasured, unmeasured))
    assert _nc_text(s) == [
        "nc port_strategy, listener_check: not measured: nc is not supported on this host"
    ]


def test_two_ladders_unmeasured_for_different_reasons_print_a_line_each():
    s = _survey(
        nc_rungs=_rungs(("unmeasured", None, "one reason"), ("unmeasured", None, "another"))
    )
    assert _nc_text(s) == [
        "nc port_strategy: not measured: one reason",
        "nc listener_check: not measured: another",
    ]


def test_under_user_the_measured_strategies_are_printed_and_not_offered_as_a_pin():
    s = _survey(
        user="root",
        working_ports={"nc": 2222},
        nc_rungs=_rungs(("measured", "ss"), ("measured", "proc")),
    )
    assert menu_pin([], [], s) == ['"nc_options": {"port": 2222}']
    assert _nc_text(s) == [
        'nc port_strategy: "ss" works when measured as "root"',
        'nc listener_check: "proc" works when measured as "root"',
        (
            'nc: the strategies were measured as "root" and are not offered as a pin;'
            " run the probe without --user for one"
        ),
    ]


def test_a_verified_declared_strategy_says_so():
    s = _survey(
        nc_rungs=_rungs(
            ("measured", "ss"),
            ("measured", "ss"),
            verifications=[("port_strategy", "netstat", "verified", "")],
        )
    )
    assert _nc_text(s) == ['nc port_strategy: "netstat" is declared and works']


class _Menus:
    def __init__(self, terms, transfers):
        self.valid_terms, self.valid_transfers = terms, transfers


def test_working_but_undeclared_is_not_a_contradiction():
    s = _survey(
        verdicts=[_v("telnet", 23, "supported"), _v("ssh", 2222, "supported")],
        declared_ports={"telnet": 23, "ssh": 22},
        supported=["ssh", "telnet"],
        working_ports={"ssh": 2222},
    )
    host = _Menus(["telnet"], [])
    assert [r.drift for r in drift_rows(host.valid_terms, [], s)] == ["working-but-undeclared"]
    assert survey_contradictions(host, s) == []


def test_a_dead_declared_protocol_is_a_contradiction_unless_it_works_on_another_port():
    s = _survey(
        verdicts=[
            _v("ssh", 22, "closed"),
            _v("ssh", 2222, "supported"),
            _v("telnet", 23, "login-failed"),
            _v("ftp", 21, "closed", kind="transfer"),
        ],
        declared_ports={"ssh": 22, "telnet": 23, "ftp": 21},
        written_ports={"telnet": 23, "ftp": 21},
        written_menus=frozenset({"valid_terms", "valid_transfers"}),
        logins={"telnet": "admin"},
        supported=["ssh"],
        working_ports={"ssh": 2222},
    )
    host = _Menus(["ssh", "telnet"], ["ftp"])
    assert survey_contradictions(host, s) == [
        Contradiction(
            'telnet login "admin"', "", None, detail="login-failed on declared port 23", login=True
        ),
        Contradiction("valid_transfers", "ftp", None, detail="closed on declared port 21"),
    ]


def test_a_dead_entry_of_an_inherited_menu_drifts_and_pins_but_never_contradicts():
    """FR-b: a menu the entry never writes is no declaration (the ports' rule).

    The class default menus, with telnet and ftp closed on their inherited
    ports: drift rows and a pin, no contradiction, no exit 3.
    """
    s = _survey(
        verdicts=[
            _v("ssh", 22, "supported"),
            _v("telnet", 23, "closed", tier="dial"),
            _v("ftp", 21, "closed", kind="transfer", tier="dial"),
            _v("scp", 22, "supported", kind="transfer"),
        ],
        declared_ports={"ssh": 22, "telnet": 23, "ftp": 21},
        supported=["scp", "ssh"],
    )
    host = _Menus(["ssh", "telnet"], ["scp", "sftp", "ftp", "nc"])
    assert survey_contradictions(host, s) == []
    assert {r.protocol for r in drift_rows(host.valid_terms, host.valid_transfers, s)} == {
        "telnet",
        "ftp",
    }
    pinned = json.loads("{" + ",".join(menu_pin(host.valid_terms, host.valid_transfers, s)) + "}")
    assert pinned == {"valid_terms": ["ssh"], "valid_transfers": ["scp", "sftp", "nc"]}
    s.written_menus = frozenset({"valid_terms"})
    assert survey_contradictions(host, s) == [
        Contradiction("valid_terms", "telnet", None, detail="closed on inherited port 23")
    ]


def test_a_failed_login_is_about_the_login_and_never_drops_the_menu_entry():
    """FR-c: the login is what failed. Under ``--user`` it is another login's, so unjudged."""
    s = _survey(
        verdicts=[_v("ssh", 22, "login-failed", detail="login 'admin': permission denied")],
        declared_ports={"ssh": 22},
        written_ports={"ssh": 22},
        written_menus=frozenset({"valid_terms"}),
        logins={"ssh": "admin"},
    )
    host = _Menus(["ssh", "telnet"], [])
    (c,) = survey_contradictions(host, s)
    assert c == Contradiction(
        'ssh login "admin"', "", None, detail="login-failed on declared port 22", login=True
    )
    assert c.warning("dut") == (
        'host dut: ssh login "admin" does not work on this host (login-failed on declared port 22)'
    )
    advice = c.unpinned() or ""
    assert "Its row in the protocols table says why" in advice
    assert "if that is the cred, correct it in" in advice
    assert not any(m.startswith('"valid_terms"') for m in menu_pin(host.valid_terms, [], s))
    s.user = "bob"
    assert survey_contradictions(host, s) == []


def _paste(entry: dict, pin: list[str]) -> dict:
    return {**entry, **json.loads("{" + ",".join(pin) + "}")}


def test_a_menu_with_every_entry_dead_is_left_out_of_the_pin_and_said_why():
    """FR-d: never an empty list; the entry keeps its own, and pasting still builds."""
    from otto.host.survey.report import menu_pins

    s = _survey(
        verdicts=[_v("ssh", 22, "closed", tier="dial"), _v("telnet", 23, "closed", tier="dial")],
        declared_ports={"ssh": 22, "telnet": 23},
        written_ports={"ssh": 22, "telnet": 23},
        written_menus=frozenset({"valid_terms"}),
    )
    entry = {"ip": "10.0.0.1", "valid_terms": ["ssh", "telnet"]}
    pin = menu_pin(["ssh", "telnet"], [], s, written=entry)
    assert not any(m.startswith('"valid_terms"') for m in pin)
    terms, _transfers = menu_pins(["ssh", "telnet"], [], s, written=entry)
    assert terms.value is None
    # Quoted verbatim in docs/cli/host/capabilities/protocols.md.
    assert terms.note == (
        'valid_terms is left as written: none of ["ssh", "telnet"] works on this host and '
        "nothing was found working in its place, so a pinned list would be empty, which the "
        "host cannot load. Fix it by hand."
    )
    assert build_host(_paste(entry, pin)).valid_terms == ["ssh", "telnet"]


def test_an_inherited_menu_with_every_entry_dead_is_not_called_written():
    """The entry writes no menu, so the note never says "left as written" (fix round 2)."""
    from otto.host.survey.report import menu_pins

    s = _survey(
        verdicts=[_v("ssh", 22, "closed", tier="dial"), _v("telnet", 23, "closed", tier="dial")],
        declared_ports={"ssh": 22, "telnet": 23},
    )
    terms, _transfers = menu_pins(["ssh", "telnet"], [], s, written={})
    assert terms.value is None
    assert terms.note == (
        'valid_terms is not pinned: none of ["ssh", "telnet"], the list this host inherits, '
        "works on this host and nothing was found working in its place, so a pinned list would "
        "be empty, which the host cannot load."
    )


@pytest.mark.parametrize(
    ("key", "menu"), [("term", "valid_terms"), ("transfer", "valid_transfers")]
)
def test_a_written_selection_stays_in_its_pinned_menu_so_the_paste_builds(key, menu):
    """FR-d: dropping the entry's own ``term``/``transfer`` from its list refuses to load."""
    from otto.host.survey.report import menu_pins

    if key == "term":
        verdicts = [_v("ssh", 22, "closed", tier="dial"), _v("telnet", 23, "supported")]
        declared, live, dead = ["ssh", "telnet"], "telnet", "ssh"
        entry = {"ip": "10.0.0.1", "valid_terms": declared, "term": dead}
        args = (declared, [])
    else:
        verdicts = [
            _v("ssh", 22, "supported"),
            _v("ftp", 21, "closed", kind="transfer", tier="dial"),
            _v("scp", 22, "supported", kind="transfer"),
        ]
        declared, live, dead = ["scp", "ftp"], "scp", "ftp"
        entry = {"ip": "10.0.0.1", "valid_transfers": declared, "transfer": dead}
        args = ([], declared)
    s = _survey(
        verdicts=verdicts,
        declared_ports={"ssh": 22, "telnet": 23, "ftp": 21},
        written_ports={"ssh": 22, "telnet": 23, "ftp": 21},
        supported=sorted({v.protocol for v in verdicts if v.state == "supported"}),
    )
    decided = {m.menu: m for m in menu_pins(*args, s, written=entry)}[menu]
    assert dead in (decided.value or [])
    assert live in (decided.value or [])
    assert f"selects it as {key}" in decided.note
    host = build_host(_paste(entry, menu_pin(*args, s, written=entry)))
    assert getattr(host, key) == dead


def test_a_written_null_override_survives_the_pasted_fragment():
    """A13: a ``null`` the entry writes overrides a profile's value; the pin keeps it."""
    s = _survey(
        verdicts=[_v("ssh", 22, "closed", tier="dial"), _v("ssh", 2222, "supported")],
        declared_ports={"ssh": 22},
        working_ports={"ssh": 2222},
        supported=["ssh"],
    )
    written = {"ssh_options": {"port": 22, "client_keys": None}}
    assert menu_pin(["ssh"], [], s, written=written) == [
        '"ssh_options": {"port": 2222, "client_keys": null}'
    ]


@pytest.mark.parametrize(
    ("written", "profile", "preferred", "pinned"),
    [
        ({"port": 23, "accepts_iac_nop": True}, None, None, {"port": 2323, _NOP: False}),
        ({"port": 23, "accepts_iac_nop": True}, None, False, {"port": 2323, _NOP: False}),
        ({"port": 23}, True, None, {"port": 2323, _NOP: False}),
        ({"port": 23}, True, False, {"port": 2323, _NOP: False}),
        ({"port": 23}, None, True, {"port": 2323, _NOP: False}),
        ({"port": 23}, True, True, {"port": 2323, _NOP: False}),
        ({"port": 23}, None, False, {"port": 2323}),
        (None, True, None, {"port": 2323, _NOP: False}),
        ({"accepts_iac_nop": False}, True, None, {"port": 2323, _NOP: False}),
        ({"port": 23}, None, None, {"port": 2323}),
        (None, None, None, {"port": 2323}),
    ],
    ids=[
        "written",
        "written-and-preferred-off",
        "profile-beside-table",
        "profile-hidden-by-a-preference",
        "preferred",
        "profile-and-preferred",
        "preferred-off",
        "profile",
        "written-off",
        "off",
        "nothing",
    ],
)
def test_a_pinned_telnet_port_does_not_take_accepts_iac_nop_along(
    written, profile, preferred, pinned
):
    """The server at the new port was not measured, so the pasted entry has it off.

    Also where the product whose preference hid it is not loaded. Nothing is
    added to a pin where it was off anyway. A preference that has it on still
    wins over the pasted ``false``: that, and only that, is said under the pin.
    """
    register_os_profile(
        "pin-nop",
        base="unix",
        defaults={} if profile is None else {"telnet_options": {_NOP: profile}},
    )
    entry = {"ip": "10.0.0.1", "os_type": "pin-nop"}
    if written is not None:
        entry["telnet_options"] = written
    preferences = {} if preferred is None else {".*": {"telnet_options": {_NOP: preferred}}}
    host = build_host(entry, preferences=preferences)
    s = _survey(
        verdicts=[_v("telnet", 23, "closed", tier="dial"), _v("telnet", 2323, "supported")],
        declared_ports={"telnet": 23},
        working_ports={"telnet": 2323},
        supported=["telnet"],
    )
    pin = survey_pin(host, s, written=host_record(host))
    assert json.loads("{" + ",".join(m for m in pin if "telnet_options" in m) + "}") == {
        "telnet_options": pinned
    }
    pasted = build_host(_paste(entry, pin)).telnet_options
    assert (pasted.port, pasted.accepts_iac_nop) == (2323, False)
    still_preferred = build_host(_paste(entry, pin), preferences=preferences).telnet_options
    assert still_preferred.accepts_iac_nop is (preferred is True)
    assert survey_pin_notes(host, s) == ([_PREFERRED_NOTE] if preferred else [])


@pytest.mark.parametrize(("preferred", "on"), [("true", True), ("false", False)])
def test_a_preference_is_read_as_the_host_is_built_from_it(preferred, on):
    """A caller of ``host_context`` may pass a string, which is validated to a bool."""
    preferences = {".*": {"telnet_options": {_NOP: preferred}}}
    host = build_host({"ip": "10.0.0.1"}, preferences=preferences)
    assert host.telnet_options.accepts_iac_nop is on
    s = _survey(declared_ports={"telnet": 23}, working_ports={"telnet": 2323})
    assert survey_pin_notes(host, s) == ([_PREFERRED_NOTE] if on else [])


def test_a_caller_hides_nothing_that_a_preference_keeps_on():
    """``get_host(..., telnet_options=...)`` is this caller's, not the next run's."""
    entry = {"ip": "10.0.0.1", "telnet_options": {"port": 23}}
    host = build_host(entry, preferences={".*": {"telnet_options": {_NOP: True}}})
    host = copy_host(host, telnet_options=TelnetOptions())
    s = _survey(declared_ports={"telnet": 23}, working_ports={"telnet": 2323})
    pin = survey_pin(host, s, written=host_record(host))
    assert '"telnet_options": {"port": 2323, "accepts_iac_nop": false}' in pin
    assert survey_pin_notes(host, s) == [_PREFERRED_NOTE]


@pytest.mark.parametrize("written", [None, {"port": 23}], ids=["no-table", "only-the-port"])
def test_a_class_default_counts_only_where_no_table_is_written(written):
    """An entry that writes only the port has the value off, whatever its host class says.

    So the pin turns off what the class has on, and adds nothing where the
    entry's table already hid it. Pasted, the value is off in both cases.
    """

    @dataclass(eq=False, slots=True)
    class FastTelnetHost(UnixHost):
        telnet_options: TelnetOptions = field(
            default_factory=lambda: TelnetOptions(accepts_iac_nop=True)
        )

    register_host_class("t-fast-telnet", FastTelnetHost)
    register_os_profile("t-fast-telnet", base="t-fast-telnet")
    entry = {"ip": "10.0.0.1", "os_type": "t-fast-telnet"}
    if written is not None:
        entry["telnet_options"] = written
    host = build_host(entry)
    assert host.telnet_options.accepts_iac_nop is (written is None)
    s = _survey(
        verdicts=[_v("telnet", 23, "closed", tier="dial"), _v("telnet", 2323, "supported")],
        declared_ports={"telnet": 23},
        working_ports={"telnet": 2323},
        supported=["telnet"],
    )
    pin = survey_pin(host, s, written=host_record(host))
    off = {_NOP: False} if written is None else {}
    assert json.loads("{" + ",".join(m for m in pin if "telnet_options" in m) + "}") == {
        "telnet_options": {"port": 2323, **off}
    }
    pasted = build_host(_paste(entry, pin)).telnet_options
    assert (pasted.port, pasted.accepts_iac_nop) == (2323, False)


@pytest.mark.parametrize(
    "preferred",
    [{}, {"cols": 99}, {"port": 2424}, {_NOP: False}, {_NOP: "true"}],
    ids=str,
)
@pytest.mark.parametrize("profile", [{}, {"port": 2525}], ids=str)
@pytest.mark.parametrize("written", [None, {"port": 23}, {_NOP: True}], ids=str)
@pytest.mark.parametrize("os_type", ["unix", "t-fast-telnet"])
def test_an_ordinary_run_is_what_the_host_would_be_without_the_caller(
    os_type, written, profile, preferred
):
    """Read from the layers below the caller's, it equals the host that is built from them."""

    @dataclass(eq=False, slots=True)
    class FastTelnetHost(UnixHost):
        telnet_options: TelnetOptions = field(
            default_factory=lambda: TelnetOptions(port=2323, accepts_iac_nop=True)
        )

    register_host_class("t-fast-telnet", FastTelnetHost)
    register_os_profile(
        "t-usual", base=os_type, defaults={"telnet_options": profile} if profile else {}
    )
    entry = {"ip": "10.0.0.1", "os_type": "t-usual"}
    if written is not None:
        entry["telnet_options"] = written
    host = build_host(entry, preferences={".*": {"telnet_options": preferred}})
    built = {name: getattr(host.telnet_options, name) for name in ("port", _NOP)}
    for given in (TelnetOptions(port=1), TelnetOptions(port=1, accepts_iac_nop=True)):
        now = copy_host(host, telnet_options=given)
        assert ordinary_options(now, "telnet_options") == built


def test_a_written_accepts_iac_nop_is_pinned_off_without_a_host():
    """``menu_pin`` may be given the written entry alone."""
    s = _survey(working_ports={"telnet": 2323})
    written = {"telnet_options": {"port": 23, _NOP: True}}
    assert menu_pin([], [], s, written=written) == [
        '"telnet_options": {"port": 2323, "accepts_iac_nop": false}'
    ]


def test_an_unchecked_or_verified_declared_strategy_is_not_a_contradiction():
    s = _survey(
        nc_rungs=_rungs(
            ("unmeasured", None, "x"),
            ("measured", "ss"),
            verifications=[
                ("port_strategy", "netstat", "unchecked", "no answer"),
                ("listener_check", "proc", "contradicted", "did not see the listener"),
            ],
        )
    )
    assert survey_contradictions(_Menus([], []), s) == [
        Contradiction("nc_options.listener_check", "proc", "ss", detail="did not see the listener")
    ]


def test_an_unconfirmed_listener_end_prints_one_line_last():
    from otto.host.survey.engine import _nc_listener_left

    left = _nc_listener_left(9100)
    s = _survey(
        nc_rungs=_rungs(
            ("measured", "ss"),
            ("unmeasured", None, "the survey budget ran out before it ran"),
            failed=[NcFailedStrategy("port", "ss", "ss: the tool is missing or failed")],
            listener_left=left,
        )
    )
    lines = _nc_text(s)
    assert [ln for ln in lines if ln.startswith("nc: ")] == [f"nc: {left}"]
    assert lines[-1] == f"nc: {left}"
    assert left.startswith("otto could not confirm the listener it opened on :9100 ended.")
    assert "No lifetime cap could be installed" in left


def test_a_confirmed_end_prints_nothing_more():
    s = _survey(nc_rungs=_rungs(("measured", "ss"), ("measured", "ss")))
    assert _nc_text(s) == []


def test_terminal_mapping_lines_name_each_term_and_what_was_observed():
    from otto.host.survey.report import survey_report, terminal_mapping_lines

    s = _survey(terminal_mappings={"ssh": "onlcr", "console": "unmeasured"})
    assert [str(t) for t in terminal_mapping_lines(s)] == [
        "terminal mapping (ssh): onlcr",
        "terminal mapping (console): unmeasured",
    ]
    rendered = [str(x) for x in survey_report(object(), s) if isinstance(x, Text)]
    assert "terminal mapping (ssh): onlcr" in rendered


def test_no_session_means_no_terminal_mapping_line():
    from otto.host.survey.report import terminal_mapping_lines

    assert terminal_mapping_lines(_survey()) == []


@pytest.mark.parametrize(
    "declared", [["shell", "scp"], ["scp", "sftp"]], ids=["with-shell", "without-shell"]
)
def test_the_suggested_valid_transfers_line_builds_a_busybox_profile_host(declared):
    s = _survey(
        verdicts=[
            _v("ssh", 22, "supported"),
            *[_v(n, 22, "supported", kind="transfer") for n in declared if n != "shell"],
            _v("ftp", 21, "supported", kind="transfer"),
        ],
        supported=["ftp", "scp", "sftp", "ssh"],
    )
    (line,) = [ln for ln in menu_pin(["ssh"], declared, s) if ln.startswith('"valid_transfers": ')]
    suggested = json.loads("{" + line + "}")["valid_transfers"]
    host = build_host({"os_type": "busybox", "ip": "10.0.0.1", "valid_transfers": suggested})
    assert host.transfer == suggested[0]
    assert host.valid_transfers == suggested


def test_the_survey_pin_has_no_assignment_syntax():
    """Every member parses inside one JSON object, and nothing is written as ``name = value``."""
    s = _survey(
        verdicts=[
            _v("ssh", 2222, "supported"),
            _v("telnet", 23, "closed", tier="dial"),
            _v("scp", 2222, "supported", kind="transfer"),
        ],
        declared_ports={"ssh": 22, "telnet": 23, "scp": 22},
        working_ports={"ssh": 2222},
        supported=["scp", "ssh"],
        nc_rungs=_rungs(("measured", "ss"), ("measured", "proc")),
    )
    lines = menu_pin(["ssh", "telnet"], [], s)
    assert lines, "nothing to pin -- the parse below would pass vacuously"
    assert not [ln for ln in lines if " = " in ln], lines
    parsed = json.loads("{" + ",".join(lines) + "}")
    assert set(parsed) == {"valid_terms", "valid_transfers", "ssh_options", "nc_options"}


def test_a_fragment_keeps_every_key_the_entry_writes():
    """Pasting a fragment replaces the entry's table, so the keys it does not change ride along."""
    s = _survey(
        working_ports={"nc": 2222},
        nc_rungs=_rungs(
            ("measured", "ss"),
            ("measured", "proc"),
            verifications=[("port_strategy", "custom", "unchecked", "custom is not measured")],
        ),
    )
    written = {
        "nc_options": {
            "port": 9000,
            "port_strategy": "custom",
            "port_cmd": "my-scan",
            "exec_name": "nc",
        }
    }
    (line,) = menu_pin([], [], s, written=written)
    assert json.loads("{" + line + "}") == {
        "nc_options": {
            "port": 2222,
            "port_strategy": "custom",
            "port_cmd": "my-scan",
            "exec_name": "nc",
            "listener_check": "proc",
        }
    }


def test_a_contradicted_strategy_with_nothing_measured_is_dropped_from_the_fragment():
    """The declared value cannot work and nothing replaces it: the key goes, the rest stays."""
    unmeasured = ("unmeasured", None, "the budget ran out")
    s = _survey(
        nc_rungs=_rungs(
            unmeasured,
            unmeasured,
            verifications=[("port_strategy", "netstat", "contradicted", "netstat failed")],
        )
    )
    written = {"nc_options": {"port_strategy": "netstat", "exec_name": "nc"}}
    assert menu_pin([], [], s, written=written) == ['"nc_options": {"exec_name": "nc"}']
    assert survey_contradictions(_Menus([], []), s) == [
        Contradiction("nc_options.port_strategy", "netstat", None, detail="netstat failed")
    ]


def test_a_declared_protocol_working_on_an_unwritten_other_port_drifts_without_contradicting():
    """The entry writes no port, so the default it inherits is no declaration to contradict."""
    s = _survey(
        verdicts=[_v("ssh", 22, "closed", tier="dial"), _v("ssh", 2222, "supported")],
        declared_ports={"ssh": 22},
        working_ports={"ssh": 2222},
        supported=["ssh"],
    )
    # One fact, one row: the inherited port 22 is never called declared.
    assert drift_rows(["ssh"], [], s) == [
        DriftRow(
            protocol="ssh",
            kind="term",
            drift="working-on-other-port",
            detail="supported on 2222; the entry writes no port, so it inherits 22",
        )
    ]
    assert survey_contradictions(_Menus(["ssh"], []), s) == []
    s.written_ports = {"ssh": 22}
    assert "working-on-other-port" not in [r.drift for r in drift_rows(["ssh"], [], s)]


def test_an_inherited_port_is_never_called_declared():
    s = _survey(verdicts=[_v("telnet", 23, "closed", tier="dial")], declared_ports={"telnet": 23})
    assert [r.detail for r in drift_rows(["telnet"], [], s)] == ["closed on inherited port 23"]
    s.written_ports = {"telnet": 23}
    assert [r.detail for r in drift_rows(["telnet"], [], s)] == ["closed on declared port 23"]


def test_a_console_term_whose_login_failed_is_not_a_dead_declared_term():
    s = _survey(verdicts=[_v("console", 0, "login-failed")], declared_ports={"console": 0})
    assert survey_contradictions(_Menus(["console"], []), s) == []
    assert menu_pin(["console"], [], s) == []
