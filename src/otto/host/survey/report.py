"""The report: three Rich tables and the survey's pin members, in the spec's order.

Every cell and footnote is a ``Text`` so ``[ftp]`` in a cred identity is
printed, not parsed as markup. The pin members stay plain text: copy-paste
integrity beats prettiness. ``probe`` prints them inside its one pin block
(:func:`otto.host.userland.host_pin`), after the userland's own members.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from rich import box
from rich.table import Table
from rich.text import Text

from ..transfer.nc_scripts import LADDER_OPTION, LISTENER_OPTION, PORT_OPTION
from ..userland import Contradiction, pin_member, pin_table, pinned_value, withheld_lines
from .engine import dialling_terms, port_table
from .login import (
    NOOP_OPTION,
    OF_THE_DECLARED_PORT,
    kept_on_by_a_preference,
    on_at_the_declared_port,
    turned_in_the_product,
)

if TYPE_CHECKING:
    from ..host import BaseHost
    from .engine import NcFailedStrategy, NcLadderResult, NcVerification, Survey

_DEAD = frozenset({"login-failed", "service-mismatch", "closed"})
_LOGIN_FAILED = "login-failed"
"""The dead state that is about the LOGIN, not the protocol: the service answered and
the login did not complete. It drifts, and is a contradiction about the login
(:func:`survey_contradictions`), but it is never evidence to drop a menu entry."""
_COLUMNS = ["protocol", "kind", "port", "state", "tier", "vantage", "detail"]
_ID_COLUMNS = frozenset({"protocol", "vantage"})
"""The identifier columns of :data:`_COLUMNS`: a protocol name, and ``controller`` or a
hop's host id. They fold rather than end in "…" (``otto.console.id_column``)."""


@dataclass(frozen=True, slots=True)
class DriftRow:
    """One row of the drift table: a protocol whose declaration and the survey disagree.

    A dead declared protocol, a working one no menu names, or a declared one
    working on a port the entry does not write.
    """

    protocol: str
    kind: str
    drift: Literal["declared-but-dead", "working-but-undeclared", "working-on-other-port"]
    detail: str
    state: str = field(default="", compare=False)
    """The dead row's verdict state, for ``declared-but-dead``; empty otherwise."""


def protocol_table(survey: "Survey") -> Table:
    """Build the ``protocols`` table: one row per verdict, in survey order."""
    from ...console import id_column, literal_cell

    table = Table(title="protocols", box=box.ROUNDED)
    for name in _COLUMNS:
        if name in _ID_COLUMNS:
            id_column(table, name)
        else:
            table.add_column(name)
    for v in survey.verdicts:
        table.add_row(
            literal_cell(v.protocol),
            Text(v.kind),
            Text(str(v.port) if v.port else "—"),
            Text(v.state),
            Text(v.tier),
            literal_cell(v.vantage),
            Text(v.detail),
        )
    return table


def footnote_lines(survey: "Survey") -> list[Text]:
    """Build the footnote lines, each only when its source list is non-empty."""
    lines: list[Text] = []
    if survey.not_applicable:
        lines.append(Text(f"not applicable to this family: {', '.join(survey.not_applicable)}"))
    lines.extend(Text(f) for f in survey.footnotes)
    if survey.other_listeners:
        lines.append(Text(f"other listeners: {', '.join(survey.other_listeners)}"))
    return lines


def terminal_mapping_lines(survey: "Survey") -> list[Text]:
    """One ``terminal mapping (<term>): <mapping>`` line per term a shell session opened on.

    What the handshake observed, and nothing more: never a cause, never a pin
    (see :mod:`otto.host.terminal_mapping`).
    """
    return [
        Text(f"terminal mapping ({term}): {mapping}")
        for term, mapping in survey.terminal_mappings.items()
    ]


_SHADOW_REMEDY = (
    "otto's own commands run it; rename it, put a wrapper on PATH, or log in as a plain account"
)


def own_command_lines(survey: "Survey") -> list[Text]:
    """Say what the survey found about otto's own commands, and from which vantage.

    One line for the alias self-test and one for the function report, each
    naming the vantage it ran from, which is all it certifies. ``not
    checked`` carries its reason and never reads as ``passed``. Then one line
    per shell function that shadows a utility otto runs, with the remedy.
    """
    got = survey.own_commands
    if got is None:
        return []

    def said(state: str, detail: str) -> str:
        return f"{state}: {detail}" if detail else state

    lines = [
        Text(f"own commands ({got.vantage}): aliases {said(got.aliases, got.aliases_detail)}"),
        Text(
            f"own commands ({got.vantage}): shadowing functions"
            f" {said(got.functions, got.functions_detail)}"
        ),
    ]
    lines.extend(Text(f"function shadows {name}: {_SHADOW_REMEDY}") for name in got.shadowed)
    return lines


def _kind_of(protocol: str) -> str:
    return "term" if protocol in dialling_terms() else "transfer"


def _declared_but_dead(declared: set[str], survey: "Survey") -> list[DriftRow]:
    """Protocols in the menus whose row on their own port answered dead.

    Only a port the entry writes (``Survey.written_ports``) is called
    declared; one the host merely inherits is called inherited. A protocol on
    an inherited port that the survey found working on another port is not
    dead: its one row is :func:`_working_on_other_port`'s, or, for one that
    rides a term's port (the embedded console transfer), its term's.
    """
    rows: list[DriftRow] = []
    for proto in sorted(declared):
        port = survey.declared_ports.get(proto)
        row = next((v for v in survey.verdicts if v.protocol == proto and v.port == port), None)
        if row is None or row.state not in _DEAD:
            continue
        written = proto in survey.written_ports
        if not written and (proto in survey.working_ports or proto in survey.supported):
            continue
        detail = f"{row.state} on {'declared' if written else 'inherited'} port {port}"
        rows.append(DriftRow(proto, _kind_of(proto), "declared-but-dead", detail, row.state))
    return rows


def _working_but_undeclared(declared: set[str], survey: "Survey") -> list[DriftRow]:
    """Protocols with a ``supported`` verdict (any port) absent from the menus."""
    rows: list[DriftRow] = []
    supported_protocols = {v.protocol for v in survey.verdicts if v.state == "supported"}
    for proto in sorted(supported_protocols):
        if proto in declared or proto == "snmp":
            continue
        ports = sorted(
            {v.port for v in survey.verdicts if v.protocol == proto and v.state == "supported"}
        )
        detail = f"supported on {', '.join(map(str, ports))}"
        rows.append(DriftRow(proto, _kind_of(proto), "working-but-undeclared", detail))
    return rows


def _working_on_other_port(declared: set[str], survey: "Survey") -> list[DriftRow]:
    """Menu protocols found working on one other port, where the entry writes no port.

    The port's version of working-but-undeclared: the entry inherits a
    default it never declared, so this is drift, never a contradiction. A
    port the entry writes is a contradiction instead
    (:func:`survey_contradictions`), and a protocol no menu names already has
    its working-but-undeclared row.
    """
    rows: list[DriftRow] = []
    for proto, port in sorted(survey.working_ports.items()):
        if proto not in declared or proto in survey.written_ports:
            continue
        inherited = survey.declared_ports.get(proto)
        detail = f"supported on {port}; the entry writes no port, so it inherits {inherited}"
        rows.append(DriftRow(proto, _kind_of(proto), "working-on-other-port", detail))
    return rows


def drift_rows(
    host_terms: list[str], host_transfers: list[str], survey: "Survey"
) -> list[DriftRow]:
    """Compute the drift rows.

    Every kind -- declared-but-dead, working-but-undeclared and
    working-on-other-port -- is merged and sorted together by ``(kind,
    protocol)``, not declared-but-dead first.
    """
    declared = set(host_terms) | set(host_transfers)
    rows = (
        _declared_but_dead(declared, survey)
        + _working_but_undeclared(declared, survey)
        + _working_on_other_port(declared, survey)
    )
    return sorted(rows, key=lambda r: (r.kind, r.protocol))


def drift_table(rows: list[DriftRow]) -> "Table | None":
    """Build the ``drift`` table, or ``None`` when there are no rows to show."""
    if not rows:
        return None
    from ...console import id_column, literal_cell

    table = Table(title="drift", box=box.ROUNDED)
    id_column(table, "protocol")
    for name in ("kind", "drift", "detail"):
        table.add_column(name)
    for r in rows:
        table.add_row(literal_cell(r.protocol), Text(r.kind), Text(r.drift), Text(r.detail))
    return table


@dataclass(frozen=True, slots=True)
class MenuPin:
    """What the pin does with one menu: the list it writes, or nothing, and why when it says so."""

    menu: str
    value: "list[str] | None"
    """The menu to pin; ``None`` leaves the member out, so the entry keeps its own."""
    note: str = ""
    """One line under the pin when the menu is not simply what the evidence says."""


def _pinned_menu(
    menu: str,
    declared: list[str],
    working: list[str],
    dead: set[str],
    *,
    selection: "str | None",
    written: bool = True,
) -> MenuPin:
    """Decide the menu to pin: the host's own order, less what is dead, plus what is new.

    The one place the pin's menu is decided. The first entry of
    ``valid_terms`` and of ``valid_transfers`` is the default when no
    ``term``/``transfer`` field and no ``[host_preferences]`` selector picks
    another, so a pin never moves an entry the host declared. A ``declared``
    entry leaves the menu only on evidence: it is ``dead`` (its
    declared-port row answered dead) and the survey found it ``working``
    nowhere else. An entry in an unknown state, or with no verdict at all,
    stays in its place. A ``working`` entry the host did not declare is
    appended after them.

    The pinned menu must still build the host when pasted:

    - the entry's written *selection* (``term`` / ``transfer``) is never
      dropped, since a pin outside its list refuses to load; a note says so;
    - a menu is never empty, which refuses to load too: when every entry
      would go and nothing works in its place, the member is left out and
      a note says why, worded for a menu the entry writes (*written*) or one it
      inherits.
    """
    kept = [n for n in declared if n in working or n not in dead or n == selection]
    pinned = kept + [n for n in working if n not in declared]
    if not pinned:
        if not declared:
            return MenuPin(menu, None)
        empty = (
            "works on this host and nothing was found working in its place, so a pinned list "
            "would be empty, which the host cannot load"
        )
        if written:
            note = (
                f"{menu} is left as written: none of {json.dumps(declared)} {empty}. "
                "Fix it by hand."
            )
        else:
            note = (
                f"{menu} is not pinned: none of {json.dumps(declared)}, the list this host "
                f"inherits, {empty}."
            )
        return MenuPin(menu, None, note)
    if selection is not None and selection in dead and selection not in working:
        pin_field = "term" if menu == "valid_terms" else "transfer"
        return MenuPin(
            menu,
            pinned,
            f"{menu} keeps {json.dumps(selection)}, which does not work on this host: the "
            f"entry selects it as {pin_field}, and a {pin_field} outside its list cannot load. "
            f"Change {pin_field} by hand to drop it.",
        )
    return MenuPin(menu, pinned)


def _dead_names(menu: list[str], survey: "Survey") -> set[str]:
    """Return the entries of ``menu`` the survey shows dead: declared-but-dead, login aside.

    A failed login is about the login, not the protocol (:data:`_LOGIN_FAILED`).
    """
    return {r.protocol for r in _declared_but_dead(set(menu), survey) if r.state != _LOGIN_FAILED}


def _judged_terms(host_terms: list[str]) -> list[str]:
    """Return the host's terms the survey can judge dead: the dialling ones, in menu order.

    A non-dialling term (e.g. console) has no port on the host's own address
    to survey, so it is never read as dead: neither the pin drops it nor
    :func:`survey_contradictions` names it, even when its own login failed.
    The one place that rule is decided.
    """
    dialling = dialling_terms()
    return [n for n in host_terms if n in dialling]


def menu_pins(
    host_terms: list[str],
    host_transfers: list[str],
    survey: "Survey",
    *,
    written: "Mapping[str, Any] | None" = None,
) -> list[MenuPin]:
    """Decide both menus' pins (:func:`_pinned_menu`): ``valid_terms``, then ``valid_transfers``.

    *written* is the host's :func:`~otto.host.lab_record.host_record`: its
    written ``term`` and ``transfer`` are the selections a pin keeps.
    """
    written = written or {}
    supported = set(survey.supported)
    terms = [n for n in dialling_terms() if n in supported]
    host_dialling_terms = _judged_terms(host_terms)
    # Built from the supported verdict rows whose own `kind` is "transfer",
    # never from a name test over those rows: "console" is both a
    # non-dialling TERM (a unix console-term host carries a supported
    # own-session row named "console", kind "term") and a REGISTERED
    # TRANSFER backend (embedded-only), so `v.protocol in
    # TRANSFER_BACKENDS.names()` would read that term row as a transfer and
    # fire a false valid_transfers pin. `_kind_of` has the same flaw: it
    # reads "transfer" for anything that is not a DIALLING term. Each row's
    # own `kind` was set once, correctly, when its Candidate was built.
    transfers = sorted(
        {v.protocol for v in survey.verdicts if v.state == "supported" and v.kind == "transfer"}
    )

    def selection(key: str) -> "str | None":
        value = written.get(key)
        return value if isinstance(value, str) else None

    return [
        _pinned_menu(
            "valid_terms",
            host_terms,
            terms,
            _dead_names(host_dialling_terms, survey),
            selection=selection("term"),
            written="valid_terms" in survey.written_menus,
        ),
        _pinned_menu(
            "valid_transfers",
            host_transfers,
            transfers,
            _dead_names(host_transfers, survey),
            selection=selection("transfer"),
            written="valid_transfers" in survey.written_menus,
        ),
    ]


def menu_pin(
    host_terms: list[str],
    host_transfers: list[str],
    survey: "Survey",
    *,
    written: "Mapping[str, Any] | None" = None,
    host: "BaseHost | None" = None,
) -> list[str]:
    """Build the survey's pin members: differing menu lists, then one options fragment per protocol.

    Each is one JSON member (:func:`~otto.host.userland.pin_member`) of the host's entry, never
    an assignment. Only a menu the survey has evidence to change is emitted,
    as :func:`menu_pins` decides it. A fragment holds
    the protocol's moved ``port``; the ``nc_options`` one also holds
    ``port_strategy`` and ``listener_check`` for each netcat strategy the
    survey measured, and drops a declared one that failed with nothing
    measured in its place. Every fragment carries the keys *written* (the
    host's :func:`~otto.host.lab_record.host_record`) has for its table
    (:func:`~otto.host.userland.pin_table`). What *written* or *host*
    has on for the declared port only is written as off beside a moved port
    (:func:`_off_at_a_moved_port`), and so is a measured one that is wrong
    (``NoopCheck.pin``).
    """
    written = written or {}
    declared = {"valid_terms": host_terms, "valid_transfers": host_transfers}
    lines: list[str] = [
        pin_member(m.menu, m.value)
        for m in menu_pins(host_terms, host_transfers, survey, written=written)
        if m.value is not None and m.value != declared[m.menu]
    ]
    changes: dict[str, dict[str, object]] = {
        proto: {"port": port, **_off_at_a_moved_port(port_table(proto), written, host)}
        for proto, port in survey.working_ports.items()
    }
    strategies = _measured_nc_strategies(survey)
    if strategies:
        changes.setdefault("nc", {}).update(strategies)
    if survey.noop is not None and survey.noop.pin:
        changes.setdefault(survey.noop.term, {}).update(survey.noop.pin)
    for proto in sorted(changes):
        key = port_table(proto)
        lines.append(pin_member(key, pin_table(written.get(key), changes[proto])))
    return lines


def _off_at_a_moved_port(
    key: str, written: "Mapping[str, Any]", host: "BaseHost | None"
) -> dict[str, object]:
    """Return what the pin turns off in table *key* because its port moves.

    Each of :data:`~otto.host.survey.login.OF_THE_DECLARED_PORT` that the entry
    writes as on, or that is on for *host*
    (:func:`~otto.host.survey.login.on_at_the_declared_port`): a pasted port
    alone would keep it on for a server nobody measured. Nothing where it is
    off anyway.
    """
    entry, on = written.get(key), on_at_the_declared_port(host, key)
    return {
        name: False
        for name in OF_THE_DECLARED_PORT
        if name in on or (isinstance(entry, dict) and entry.get(name))
    }


def _nc_ladders(survey: "Survey") -> "list[tuple[str, NcLadderResult]]":
    """Each netcat ladder's option name with what the survey found, in the option's order."""
    rungs = survey.nc_rungs
    if rungs is None:
        return []
    return [(PORT_OPTION, rungs.port), (LISTENER_OPTION, rungs.listener)]


def _measured_nc_strategies(survey: "Survey") -> dict[str, object]:
    """Return the ``nc_options`` strategy keys to pin; none when they would change nothing.

    A declared strategy that works, or that was not checked, is pinned as
    written; a contradicted one gives way to the ladder's measured strategy
    (:func:`~otto.host.userland.pinned_value`), or maps to ``None`` -- dropped
    from the fragment -- when the ladder measured none. An option nothing
    declares takes the ladder's strategy. Pasting the fragment replaces the
    entry's ``nc_options`` as a whole, so a declared value it keeps is written
    in it, and when every key would read as the entry already does, there is
    nothing to pin.

    None under ``--user``: the strategies were measured as that user, and the
    fragment applies to every login of the host, with no fall-through.
    """
    rungs = survey.nc_rungs
    if survey.user is not None or rungs is None:
        return {}
    declared = {v.option: v for v in rungs.verifications}
    pinned: dict[str, object] = {}
    for opt, got in _nc_ladders(survey):
        v = declared.get(opt)
        measured = got.rung if got.state == "measured" else None
        if v is not None:
            pinned[opt] = pinned_value(state=v.state, declared=v.declared, measured=measured)
        elif measured is not None:
            pinned[opt] = measured
    if pinned == {v.option: v.declared for v in rungs.verifications}:
        return {}
    return pinned


def _verification_line(v: "NcVerification") -> str:
    """Say what running a declared netcat strategy itself showed."""
    said = f"nc {v.option}: {json.dumps(v.declared)} is declared"
    if v.state == "verified":
        return f"{said} and works"
    if v.state == "contradicted":
        return f"{said} and does not work: {v.note}"
    return f"{said} and was not measured: {v.note}"


def nc_strategy_lines(survey: "Survey") -> list[Text]:
    """One line per netcat strategy declared, not measured, or failed on the way.

    Each declared strategy says first what running it showed. A measured
    strategy prints no line here: it is in the pin. Under ``--user`` it is
    not, so it prints its line, and one more says why it is not offered as a
    pin. Two ladders not measured for one reason share a line. When the probe
    could not confirm its own listener ended and no lifetime cap ends it,
    that line is last.
    """
    ladders = _nc_ladders(survey)
    unmeasured = [got for _opt, got in ladders if got.state == "unmeasured"]
    if ladders and len(unmeasured) == len(ladders) and len({u.note for u in unmeasured}) == 1:
        ladders = [(", ".join(opt for opt, _got in ladders), unmeasured[0])]
    rungs = survey.nc_rungs
    lines = [] if rungs is None else [Text(_verification_line(v)) for v in rungs.verifications]
    measured_as = survey.user
    for opt, got in ladders:
        if got.state == "unmeasured":
            lines.append(Text(f"nc {opt}: not measured: {got.note}"))
        elif measured_as is not None:
            said = f"{json.dumps(got.rung)} works when measured as {json.dumps(measured_as)}"
            lines.append(Text(f"nc {opt}: {said}"))
    if measured_as is not None and any(got.state == "measured" for _opt, got in ladders):
        lines.append(
            Text(
                f"nc: the strategies were measured as {json.dumps(measured_as)} and are not"
                " offered as a pin; run the probe without --user for one"
            )
        )
    if rungs is not None:
        lines.extend(Text(_failed_strategy_line(f)) for f in rungs.failed)
        if rungs.listener_left:
            lines.append(Text(f"nc: {rungs.listener_left}"))
    return lines


def _failed_strategy_line(f: "NcFailedStrategy") -> str:
    """Return the one line that names a failed netcat strategy, its option and its reason."""
    option = LADDER_OPTION[f.ladder]
    return f"nc strategy {json.dumps(f.strategy)} failed for {option}: {f.reason}"


def _menus(host: "BaseHost") -> "tuple[list[str], list[str]]":
    """Return *host*'s declared ``valid_terms`` and ``valid_transfers``; empty where it has none."""
    return list(getattr(host, "valid_terms", [])), list(getattr(host, "valid_transfers", []))


def survey_pin(host: "BaseHost", survey: "Survey", *, written: "Mapping[str, Any]") -> list[str]:
    """Return *host*'s survey pin members (:func:`menu_pin` over its own menus)."""
    terms, transfers = _menus(host)
    return menu_pin(terms, transfers, survey, written=written, host=host)


def survey_pin_notes(host: "BaseHost", survey: "Survey") -> list[str]:
    """Return one note for each value a moved port turns off and a product's preference keeps on.

    ``[host_preferences]`` win over the lab entry, so the pasted ``false`` alone
    would not keep the value off for the server at the new port.
    """
    return [
        f"{key}: {turned_in_the_product(host, key, on=False)}"
        for key in map(port_table, sorted(survey.working_ports))
        if kept_on_by_a_preference(host, key)
    ]


def survey_menu_pins(
    host: "BaseHost", survey: "Survey", *, written: "Mapping[str, Any]"
) -> list[MenuPin]:
    """Return *host*'s two menu decisions (:func:`menu_pins` over its own menus)."""
    terms, transfers = _menus(host)
    return menu_pins(terms, transfers, survey, written=written)


def _login_attribute(protocol: str, login: "str | None") -> str:
    """Name a protocol's login as a contradiction's attribute: ``ssh login "admin"``."""
    return f"{protocol} login" if login is None else f"{protocol} login {json.dumps(login)}"


def survey_contradictions(host: "BaseHost", survey: "Survey") -> list[Contradiction]:
    """Return every declared value the survey shows cannot work on *host*.

    In this order:

    - each protocol in the menus that is ``declared-but-dead`` (from
      :func:`drift_rows`) and that the survey found working on no other port:
      - a failed login is about the LOGIN: ``<proto> login "<user>"``, with
        nothing measured and the drift row's detail as why; under ``--user``
        it is another login's, so it is not judged;
      - any other dead entry is about its menu, and only when the lab entry
        WRITES that menu (``Survey.written_menus``): a class default or an
        OS profile's menu, which the entry inherits, is never declared, the
        rule the ports follow;
      a non-dialling term is never judged dead (:func:`_judged_terms`);
    - each port the lab entry writes (``Survey.written_ports``) where the
      survey found its protocol working on exactly one other port, the
      ``working_ports`` the pin moves it to; a default port the entry merely
      inherits is never a contradiction;
    - each declared netcat strategy that failed when run on its own, with the
      strategy the ladder measured in its place (``None`` when none);
    - an ``accepts_iac_nop`` the entry writes as on where a word was changed.

    A protocol working but undeclared is drift, never a contradiction.
    """
    terms, transfers = _menus(host)
    terms = _judged_terms(terms)
    found: list[Contradiction] = []
    for row in drift_rows(terms, transfers, survey):
        if row.drift != "declared-but-dead" or row.protocol in survey.supported:
            continue
        if row.state == _LOGIN_FAILED:
            if survey.user is None:
                attribute = _login_attribute(row.protocol, survey.logins.get(row.protocol))
                found.append(Contradiction(attribute, "", None, detail=row.detail, login=True))
            continue
        menu = "valid_terms" if row.protocol in terms else "valid_transfers"
        if menu in survey.written_menus:
            found.append(Contradiction(menu, row.protocol, None, detail=row.detail))
    for proto, port in sorted(survey.written_ports.items()):
        moved = survey.working_ports.get(proto)
        if moved is not None and moved != port:
            found.append(Contradiction(f"{port_table(proto)}.port", str(port), str(moved)))
    ladders = dict(_nc_ladders(survey))
    for v in survey.nc_rungs.verifications if survey.nc_rungs is not None else ():
        if v.state == "contradicted":
            got = ladders[v.option]
            measured = got.rung if got.state == "measured" else None
            found.append(
                Contradiction(f"nc_options.{v.option}", v.declared, measured, detail=v.note)
            )
    if (noop := survey.noop) and noop.by_the_entry and noop.answer.intact is False:
        found.append(Contradiction(f"{port_table(noop.term)}.{NOOP_OPTION}", True, False))
    return found


def noop_lines(host: "BaseHost", survey: "Survey") -> "list[str | Text]":
    """Say what was read on this run's connection, and what to change where that is not what is set.

    A setting to paste is a line of its own, as plain ``str``, so the terminal
    never wraps it. It stands apart from the pin: it was seen, not proved.
    """
    if (noop := survey.noop) is None:
        return []
    key, intact = port_table(noop.term), noop.answer.intact
    if intact is None:
        return [Text(f"{key}.{NOOP_OPTION}: not measured: {noop.answer.reason}")]
    said = (
        f"{key}.{NOOP_OPTION}: on port {noop.server['port']} a word with telnet's no-operation "
        f"command in it {'arrived intact' if intact else 'was changed'}; "
        f"the setting is {'on' if noop.on else 'off'}"
    )
    if intact == noop.on:
        return [Text(said)]
    if noop.pin:
        return [Text(f"{said}. Turn it off: the pin below does")]
    if noop.by_a_product:
        return [Text(f"{said}; {turned_in_the_product(host, key, on=intact)}")]
    member = pin_member(key, pin_table(survey.record.get(key), {**noop.server, NOOP_OPTION: True}))
    entry = getattr(getattr(host, "lab_entry", None), "entry", {})
    return [
        Text(f"{said}. For faster commands, paste this into the host's lab entry:"),
        member,
        Text("Seen, not proved: turn it off again if commands arrive damaged."),
        *(Text(line) for line in withheld_lines(entry, survey.record, [member])),
    ]


def survey_report(host: "BaseHost", survey: "Survey") -> "list[str | Table | Text]":
    """Lay out the protocol section of ``otto host <id> probe``, in the spec's order.

    No pin: the survey's members (:func:`survey_pin`) go in ``probe``'s one
    pin block.
    """
    out: "list[str | Table | Text]" = [
        protocol_table(survey),
        *footnote_lines(survey),
        *nc_strategy_lines(survey),
        *terminal_mapping_lines(survey),
        *noop_lines(host, survey),
        *own_command_lines(survey),
    ]
    terms, transfers = _menus(host)
    drift = drift_table(drift_rows(terms, transfers, survey))
    if drift is not None:
        out.append(drift)
    return out
