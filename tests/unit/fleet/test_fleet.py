"""Tests for otto.fleet — all_hosts and host utility functions."""

import re
from unittest.mock import AsyncMock, patch

import pytest

from otto.config.scope import EmptySelectionError
from otto.context import OttoContext, reset_context, set_context
from otto.fleet import (
    all_hosts,
    do_for_all_hosts,
    get_host,
    run_on_all_hosts,
)
from otto.host import EmbeddedHost, UnixHost
from otto.host.factory import create_host_from_dict
from otto.host.options import RebootOptions, SshOptions, TelnetOptions, UserlandOptions
from otto.labs.loader import Lab
from otto.result import CommandResult, Results
from otto.utils import Status
from tests._fixtures.labdata import element_for
from tests.conftest import host_data, make_host


@pytest.fixture
def three_hosts():
    """Set up an OttoContext with three hosts: test1, test2, test3."""
    hosts = {
        "test1": make_host("test1"),
        "test2": make_host("test2"),
        "test3": make_host("test3"),
    }
    lab = Lab(name="test_lab")
    lab.hosts = hosts
    ctx = OttoContext(lab=lab)
    token = set_context(ctx)
    yield hosts
    reset_context(token)


@pytest.fixture
def three_hosts_plus_local(three_hosts):
    """Append the built-in ``local`` host the way ``load_lab`` injects it (last)."""
    from otto.context import get_context
    from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID, make_builtin_local_host

    lab = get_context().lab
    lab.add_host(make_builtin_local_host())
    return {**three_hosts, BUILTIN_LOCAL_HOST_ID: lab.hosts[BUILTIN_LOCAL_HOST_ID]}


class TestFleetExcludesBuiltinLocal:
    """The fleet generators exclude the runner's built-in ``local`` host.

    The built-in host exists for TARGETED use (``get_host("local")``,
    ``otto host local <verb>``); it is not a lab SUT. Fleet iteration
    including it made every deploy-to-all-hosts suite operate on the otto
    runner itself — the coverage e2e placed ``test_clamp`` on ``hosts[-1]``
    (= ``local``), whose .gcda the fetcher then (correctly) refused to
    fetch, yielding zero system hits for clamp lines.
    """

    def test_all_hosts_excludes_local_by_default(self, three_hosts_plus_local):
        ids = {h.id for h in all_hosts()}
        assert ids == {"test1", "test2", "test3"}

    def test_all_hosts_include_local_opt_in(self, three_hosts_plus_local):
        ids = {h.id for h in all_hosts(include_local=True)}
        assert "local" in ids

    def test_pattern_matching_local_still_excluded_by_default(self, three_hosts_plus_local):
        # The coverage suite's ^[^.]+$ fleet regex matches "local"; the type
        # exclusion must win regardless of pattern.
        ids = {h.id for h in all_hosts(pattern=re.compile(r"^[^.]+$"))}
        assert "local" not in ids

    @pytest.mark.asyncio
    async def test_do_for_all_hosts_excludes_local(self, three_hosts_plus_local):
        async def _id(host):
            return host.id

        results = await do_for_all_hosts(_id)
        assert set(results) == {"test1", "test2", "test3"}

    def test_get_host_still_resolves_local(self, three_hosts_plus_local):
        assert get_host("local").id == "local"


class TestAllHosts:
    def test_no_pattern_yields_all(self, three_hosts):
        """Default (None) returns every host."""
        result = list(all_hosts())
        assert len(result) == 3

    def test_pattern_matches_subset(self, three_hosts):
        """A pattern that fullmatches some host IDs filters correctly."""
        pat = re.compile(r"test2.*")
        result = list(all_hosts(pattern=pat))
        assert len(result) == 1
        assert result[0].id == "test2"

    def test_pattern_matches_multiple(self, three_hosts):
        """A pattern fullmatching multiple hosts returns all matches."""
        pat = re.compile(r"(test1|test3).*")
        result = list(all_hosts(pattern=pat))
        ids = {h.id for h in result}
        assert ids == {"test1", "test3"}

    def test_pattern_matching_no_host_raises_rather_than_yielding_nothing(self, three_hosts):
        """D6: a selection that would be empty fails loud, naming what to type instead."""
        pat = re.compile(r"nonexistent")
        with pytest.raises(EmptySelectionError, match="nonexistent"):
            list(all_hosts(pattern=pat, allow_empty=False))

    def test_pattern_uses_fullmatch_not_search(self, three_hosts):
        """``pattern.fullmatch`` is used, so a partial match selects nothing (D6).

        ``test`` matched all three under the old ``search`` semantics — that
        is exactly the widening D6 removes — and ``test.*`` is how the same
        intent is written now.
        """
        with pytest.raises(EmptySelectionError):
            list(all_hosts(pattern=re.compile(r"test"), allow_empty=False))
        assert len(list(all_hosts(pattern=re.compile(r"test.*")))) == 3


class TestSelectionHiddenByMembershipFlags:
    """A pattern that MATCHED, whose every match a membership flag then removed.

    The D6 guard counts fullmatches against the base set, so this cell used to
    slip past it and hand the caller the silently empty walk D6 exists to
    abolish: the pattern was right, the hosts were there, and the only thing
    that emptied the sweep was a default the caller never typed. It is the
    harder failure to diagnose of the two — "matched nothing" at least sends
    you to your regex — so the error has to say which flag did it.
    """

    def test_pattern_matching_only_local_raises_naming_include_local(self, three_hosts_plus_local):
        with pytest.raises(EmptySelectionError) as excinfo:
            list(all_hosts(pattern=re.compile(r"local"), allow_empty=False))
        assert excinfo.value.excluded_by == ["include_local"]
        assert "include_local=True" in str(excinfo.value)

    def test_the_named_flag_is_the_one_that_makes_the_same_pattern_work(
        self, three_hosts_plus_local
    ):
        """The message is actionable, not just accurate: doing what it says works."""
        ids = [h.id for h in all_hosts(pattern=re.compile(r"local"), include_local=True)]
        assert ids == ["local"]

    def test_hidden_message_is_not_the_matched_nothing_message(self, three_hosts_plus_local):
        """The two cells read differently — the fix for each is a different edit.

        ``fullmatches none`` sends the reader to the regex; the hidden-by-flag
        text must not, because the regex is already correct.
        """
        with pytest.raises(EmptySelectionError) as hidden:
            list(all_hosts(pattern=re.compile(r"local"), allow_empty=False))
        with pytest.raises(EmptySelectionError) as nothing:
            list(all_hosts(pattern=re.compile(r"nonexistent"), allow_empty=False))
        assert "fullmatches none" in str(nothing.value)
        assert "fullmatches none" not in str(hidden.value)
        assert hidden.value.matched_size == 1
        assert nothing.value.excluded_by == []

    def test_one_surviving_match_is_not_a_raise(self, three_hosts_plus_local):
        """A pattern that also matches a fleet host walks it — the flag hid only ``local``."""
        ids = {h.id for h in all_hosts(pattern=re.compile(r"local|test1"))}
        assert ids == {"test1"}

    def test_pattern_matching_only_containers_raises_naming_include_containers(self, three_hosts):
        from otto.context import get_context
        from otto.host.docker_host import DockerContainerHost

        lab = get_context().lab
        lab.add_host(
            DockerContainerHost(
                parent=lab.hosts["test1"],
                container_id="cid-api",
                project="r1",
                service="api",
                compose_project="otto-r1",
            )
        )
        pat = re.compile(r".*\.r1\.api")
        with pytest.raises(EmptySelectionError) as excinfo:
            list(all_hosts(pattern=pat, allow_empty=False))
        assert excinfo.value.excluded_by == ["include_containers"]
        assert "include_containers=True" in str(excinfo.value)
        assert {h.id for h in all_hosts(pattern=pat, include_containers=True)} == {"test1.r1.api"}
        cli = excinfo.value.cli_message()
        assert "this command does not walk container hosts" in cli
        assert "The regex is correct" in cli
        assert "include_containers" not in cli
        assert "=True" not in cli


class TestSelectionMessageForACliUser:
    """A CLI user has no keyword argument to pass, so the CLI wording names none.

    ``str(exc)`` keeps the library advice (``include_local=True``) — a Python
    caller of ``otto.fleet`` can follow it. ``cli_message()`` is what an otto
    command prints: the command does not walk those hosts, and the remedy —
    for a container, the regex is right and ``otto host <id> <verb>`` reaches
    one directly; for ``local``, name a lab host instead.
    """

    def test_local_only_match_reads_as_the_command_not_walking_local(self, three_hosts_plus_local):
        with pytest.raises(EmptySelectionError) as excinfo:
            list(all_hosts(pattern=re.compile(r"local"), allow_empty=False))
        cli = excinfo.value.cli_message()
        assert "pattern 'local' fullmatches 1 of the 4 host(s)" in cli
        assert "this command does not walk the built-in 'local' host" in cli
        assert "include_local" not in cli
        assert "=True" not in cli
        # The library wording is unchanged: a Python caller can pass the flag.
        assert "include_local=True" in str(excinfo.value)

    def test_a_hidden_local_is_remedied_by_naming_a_lab_host(self):
        """For ``local`` the regex IS what to change: no walk that holds it out reaches it.

        ``otto host local <verb>`` runs a verb on this machine and collects or
        monitors nothing, so neither "do not widen it" nor that pointer applies.
        """
        cli = EmptySelectionError(
            "local", base_size=4, excluded_by=["include_local"], matched_size=1
        ).cli_message()
        assert "name a lab host in the pattern instead" in cli
        assert "do not widen" not in cli
        assert "otto host" not in cli

    def test_both_flags_join_in_sorted_flag_order(self):
        exc = EmptySelectionError(
            "x.*", base_size=5, excluded_by=["include_local", "include_containers"], matched_size=2
        )
        cli = exc.cli_message()
        assert "does not walk container hosts or the built-in 'local' host" in cli
        assert "name a lab host in the pattern instead" in cli
        assert "To reach a container directly, use 'otto host <id> <verb>'" in cli
        assert "do not widen" not in cli

    def test_walker_names_who_did_not_walk_the_hosts(self):
        """A path a library caller reaches too names the walk, not "this command"."""
        exc = EmptySelectionError(
            "local", base_size=4, excluded_by=["include_local"], matched_size=1
        )
        cli = exc.cli_message(walker="coverage")
        assert "but coverage does not walk the built-in 'local' host" in cli
        assert "this command" not in cli

    def test_a_plain_no_match_is_already_cli_actionable(self, three_hosts):
        with pytest.raises(EmptySelectionError) as excinfo:
            list(all_hosts(pattern=re.compile(r"nonexistent"), allow_empty=False))
        assert excinfo.value.cli_message() == str(excinfo.value)

    def test_selection_message_renders_the_error_itself(self):
        from otto.config.scope import selection_message

        exc = EmptySelectionError(
            "local", base_size=4, excluded_by=["include_local"], matched_size=1
        )
        assert selection_message(exc) == exc.cli_message()

    def test_selection_message_reaches_through_a_wrapping_cause(self):
        """A wrapper's own prefix survives; only the wrapped library text is swapped."""
        from otto.config.scope import selection_message

        cause = EmptySelectionError(
            "local", base_size=4, excluded_by=["include_local"], matched_size=1
        )
        wrapped = ValueError(f"nothing to clean: {cause}")
        wrapped.__cause__ = cause  # what `raise ... from cause` sets
        text = selection_message(wrapped)
        assert text == f"nothing to clean: {cause.cli_message()}"
        coverage = selection_message(wrapped, walker="coverage")
        assert coverage == f"nothing to clean: {cause.cli_message(walker='coverage')}"

    def test_selection_message_is_none_for_any_other_error(self):
        from otto.config.scope import selection_message

        assert selection_message(ValueError("x")) is None
        wrapped = ValueError("wrapped")
        wrapped.__cause__ = KeyError("k")
        assert selection_message(wrapped) is None


@pytest.fixture
def mixed_lab():
    """OttoContext containing one UnixHost (test1) and one EmbeddedHost (zephyr37_fat)."""
    unix = make_host("test1")
    embedded = create_host_from_dict(host_data("zephyr37_fat"), element=element_for("zephyr37_fat"))
    hosts = {unix.id: unix, embedded.id: embedded}
    lab = Lab(name="mixed_lab")
    lab.hosts = hosts
    ctx = OttoContext(lab=lab)
    token = set_context(ctx)
    yield hosts
    reset_context(token)


class TestAllHostsMixed:
    """all_hosts() must yield both UnixHost and EmbeddedHost entries."""

    def test_yields_both_unix_and_embedded(self, mixed_lab):
        result = list(all_hosts())
        kinds = {type(h).__name__ for h in result}
        assert kinds == {"UnixHost", "ZephyrHost"}
        assert len(result) == 2

    def test_ssh_options_override_skipped_for_embedded(self, mixed_lab):
        """Passing SSH-only overrides must not crash on an EmbeddedHost.

        EmbeddedHost carries only ``telnet_options`` (no SSH/SFTP/SCP/FTP/NC
        fields), so override keys that don't apply are silently dropped
        rather than raising from dataclasses.replace.
        """
        override = SshOptions(port=2222)
        result = list(all_hosts(ssh_options=override))
        by_id = {h.id: h for h in result}
        assert isinstance(by_id["test1"], UnixHost)
        assert by_id["test1"].ssh_options is override
        assert isinstance(by_id["zephyr37-fat"], EmbeddedHost)
        # No mutation, no crash — embedded host is yielded as-is.

    def test_telnet_options_override_applied_to_both(self, mixed_lab):
        """telnet_options is a valid field on both host types and is applied."""
        override = TelnetOptions(login=False)
        result = list(all_hosts(telnet_options=override))
        for h in result:
            assert h.telnet_options is override


# ---------------------------------------------------------------------------
# Helpers for do_for_all_hosts / run_on_all_hosts tests
# ---------------------------------------------------------------------------


async def _echo_id(host) -> str:
    """Trivial async callable that returns the host's ID."""
    return host.id


async def _raise_for_test2(host) -> str:
    """Raises for the test2 host, returns ID otherwise."""
    if "test2" in host.id:
        raise RuntimeError("test2 error")
    return host.id


class TestDoForAllHosts:
    @pytest.mark.asyncio
    async def test_serial_calls_all(self, three_hosts):
        """Serial mode calls method on every host and returns a dict keyed by ID."""
        result = await do_for_all_hosts(_echo_id, concurrency=False)
        assert set(result.keys()) == {"test1", "test2", "test3"}
        for host_id, value in result.items():
            assert value == host_id

    @pytest.mark.asyncio
    async def test_concurrent_calls_all(self, three_hosts):
        """Concurrent mode returns the same results as serial."""
        result = await do_for_all_hosts(_echo_id, concurrency=True)
        assert set(result.keys()) == {"test1", "test2", "test3"}
        for host_id, value in result.items():
            assert value == host_id

    @pytest.mark.asyncio
    async def test_pattern_filters_hosts(self, three_hosts):
        """Only fullmatching hosts are included in the result."""
        pat = re.compile(r"test1.*")
        result = await do_for_all_hosts(_echo_id, pattern=pat)
        assert set(result.keys()) == {"test1"}

    @pytest.mark.asyncio
    async def test_serial_exception_captured(self, three_hosts):
        """In serial mode, a per-host exception is stored in the result."""
        result = await do_for_all_hosts(_raise_for_test2, concurrency=False)
        assert isinstance(result["test2"], RuntimeError)
        assert result["test1"] == "test1"
        assert result["test3"] == "test3"

    @pytest.mark.asyncio
    async def test_concurrent_exception_captured(self, three_hosts):
        """In concurrent mode, a per-host exception is stored in the result."""
        result = await do_for_all_hosts(_raise_for_test2, concurrency=True)
        assert isinstance(result["test2"], RuntimeError)
        assert result["test1"] == "test1"
        assert result["test3"] == "test3"

    @pytest.mark.asyncio
    async def test_args_and_kwargs_forwarded(self, three_hosts):
        """Positional and keyword arguments are forwarded to the method."""

        async def _method(host, cmd, timeout=None):
            return (host.id, cmd, timeout)

        result = await do_for_all_hosts(
            _method,
            "uname -a",
            concurrency=False,
            timeout=5.0,
        )
        for host_id, value in result.items():
            assert value == (host_id, "uname -a", 5.0)


class TestRunOnAllHosts:
    @pytest.mark.asyncio
    async def test_serial(self, three_hosts):
        """run_on_all_hosts delegates to run and returns a Results per host."""
        expected = Results.collect(
            items=[CommandResult(status=Status.Success, output="out", command="ls", retcode=0)]
        )
        with patch(
            "otto.host.unix_host.UnixHost.run",
            new_callable=AsyncMock,
            return_value=expected,
        ):
            result = await run_on_all_hosts("ls", concurrency=False)

        assert set(result.keys()) == {"test1", "test2", "test3"}
        for value in result.values():
            assert value == expected

    @pytest.mark.asyncio
    async def test_concurrent(self, three_hosts):
        """run_on_all_hosts works in concurrent mode."""
        expected = Results.collect(
            items=[CommandResult(status=Status.Success, output="out", command="ls", retcode=0)]
        )
        with patch(
            "otto.host.unix_host.UnixHost.run",
            new_callable=AsyncMock,
            return_value=expected,
        ):
            result = await run_on_all_hosts("ls", concurrency=True)

        assert set(result.keys()) == {"test1", "test2", "test3"}
        for value in result.values():
            assert value == expected

    @pytest.mark.asyncio
    async def test_pattern_filters(self, three_hosts):
        """run_on_all_hosts respects the pattern filter."""
        expected = Results.collect(
            items=[CommandResult(status=Status.Success, output="out", command="ls", retcode=0)]
        )
        with patch(
            "otto.host.unix_host.UnixHost.run",
            new_callable=AsyncMock,
            return_value=expected,
        ):
            result = await run_on_all_hosts(
                "ls",
                pattern=re.compile(r"test3.*"),
                concurrency=False,
            )

        assert set(result.keys()) == {"test3"}


class TestPerCallOptionOverrides:
    """Tests for the per-call ``*_options=`` kwargs on get_host / all_hosts.

    The override path must produce a *fresh* UnixHost via
    ``dataclasses.replace`` so ``__post_init__`` re-runs and the new
    ConnectionManager is constructed with the override options. Stored
    hosts must be untouched, and identity must be preserved when no
    overrides are passed.
    """

    def test_get_host_no_overrides_preserves_identity(self, three_hosts):
        """Without overrides, get_host returns the stored instance."""
        a = get_host("test1")
        b = get_host("test1")
        assert a is b
        assert a is three_hosts["test1"]

    def test_get_host_with_override_returns_copy(self, three_hosts):
        """With an override, get_host returns a fresh UnixHost copy."""
        original = three_hosts["test1"]
        override = SshOptions(port=9999, connect_timeout=5.0)
        host = get_host("test1", ssh_options=override)

        assert host is not original
        assert host.ssh_options is override

    def test_userland_options_are_overridable_per_call(self, three_hosts):
        """The device-facts table gets the same per-call layer as the protocol ones.

        ``docs/configuration/host-options.md`` tells a reader that
        ``userland_options`` "layers exactly like" its neighbours and, a few
        lines on, that per-call tuning means passing an ``*_options=`` keyword
        to ``get_host()`` / ``all_hosts()``. Left out of this signature the
        second half is false for it, and the failure is a silent
        ``TypeError``-free no-op only because the kwarg would not exist at all.

        The resolver is asserted as well as the field, and that is the half
        with teeth: the copy has to build its OWN resolver from the OVERRIDE
        table. A copy that carried the stored host's resolver across would
        show the new field and still elevate by the old answer.
        """
        original = three_hosts["test1"]
        override = UserlandOptions(elevation="su")
        host = get_host("test1", userland_options=override)

        assert host is not original
        assert host.userland_options is override
        assert host._userland() is not original._userland()
        assert host._userland()._options is override

    def test_reboot_options_are_overridable_per_call(self, three_hosts):
        override = RebootOptions(down_timeout=5)
        host = get_host("test1", reboot_options=override)

        assert host is not three_hosts["test1"]
        assert host.reboot_options is override

    def test_override_does_not_mutate_stored_host(self, three_hosts):
        """Stored host's options remain untouched after an override call."""
        original = three_hosts["test1"]
        original_options = original.ssh_options
        get_host("test1", ssh_options=SshOptions(port=12345))

        re_fetched = get_host("test1")
        assert re_fetched is original
        assert re_fetched.ssh_options is original_options

    def test_override_rebuilds_connection_manager(self, three_hosts):
        """``__post_init__`` re-runs, so the override host has a *fresh*
        ConnectionManager — proving options are wired in via construction
        rather than post-hoc field assignment.
        """
        original = three_hosts["test1"]
        override = SshOptions(port=9999)
        host = get_host("test1", ssh_options=override)

        assert host._connections is not original._connections

    def test_multiple_protocol_overrides_in_one_call(self, three_hosts):
        """Each provided ``*_options=`` kwarg replaces only its own field."""
        original = three_hosts["test1"]
        ssh_override = SshOptions(port=7777)
        telnet_override = TelnetOptions(cols=300)
        host = get_host(
            "test1",
            ssh_options=ssh_override,
            telnet_options=telnet_override,
        )

        assert host.ssh_options is ssh_override
        assert host.telnet_options is telnet_override
        # Other options fields fall through unchanged.
        assert host.sftp_options == original.sftp_options
        assert host.ftp_options == original.ftp_options

    def test_all_hosts_with_override_yields_copies(self, three_hosts):
        """all_hosts applies the override to every yielded host."""
        override = SshOptions(port=8888)
        yielded = list(all_hosts(ssh_options=override))

        assert len(yielded) == 3
        for h in yielded:
            assert h.ssh_options is override
            # The yielded host must not be the stored instance.
            assert h is not three_hosts[h.id]
        # Stored hosts must still have their original options.
        for stored in three_hosts.values():
            assert stored.ssh_options is not override

    def test_all_hosts_no_override_preserves_identity(self, three_hosts):
        """Without overrides, all_hosts yields the stored instances."""
        yielded = list(all_hosts())
        for h in yielded:
            assert h is three_hosts[h.id]

    def test_get_host_term_override_returns_validated_copy(self, three_hosts):
        # telnet is in the default unix menu [ssh, telnet]
        host = get_host("test1", term="telnet")
        assert host.term == "telnet"
        # the stored instance is untouched (insulation)
        from otto.fleet import get_lab

        assert get_lab().hosts["test1"].term == "ssh"

    def test_get_host_transfer_override_returns_validated_copy(self, three_hosts):
        # sftp is in the default unix menu [scp, sftp, ftp, nc]
        host = get_host("test1", transfer="sftp")
        assert host.transfer == "sftp"
        from otto.fleet import get_lab

        assert get_lab().hosts["test1"].transfer == "scp"

    def test_a_console_term_override_drops_a_resolved_nc_transfer(self):
        """``otto host --term console test2``: the host was resolved for its lab
        term with nc (first in its menu), which a single-client console
        refuses. The override falls through to the next kind in the menu, as
        resolving the console term from the lab would."""
        import dataclasses

        from otto.host.options import ConsoleOptions
        from otto.run_context import _apply_option_overrides

        host = make_host(
            "test2",
            valid_terms=["telnet", "ssh", "console"],
            valid_transfers=["nc", "scp", "sftp", "ftp"],
            term="telnet",
            transfer="nc",
            console_options=ConsoleOptions(server="test1", port=4001),
        )
        switched = _apply_option_overrides(host, term="console")
        assert (switched.term, switched.transfer) == ("console", "scp")
        # An explicit --transfer nc is still refused, not silently replaced,
        # as the ValueError override callers map (the CLI to --transfer).
        with pytest.raises(ValueError, match="transfer 'nc' cannot run on a console term"):
            _apply_option_overrides(host, term="console", transfer="nc")
        # Also when the host is already on the console term.
        on_console = _apply_option_overrides(host, term="console")
        with pytest.raises(ValueError, match="transfer 'nc' cannot run on a console term"):
            _apply_option_overrides(on_console, transfer="nc")
        # A menu with nothing but nc fails with the lab model's config message.
        nc_only = dataclasses.replace(host, valid_transfers=["nc"])
        with pytest.raises(ValueError, match="leaves a console term no transfer"):
            _apply_option_overrides(nc_only, term="console")

    def test_a_term_override_to_console_reselects_a_default_and_a_second_copy_keeps_it(self):
        from otto.host.capability import is_default_selection
        from otto.host.element import Element
        from otto.host.login_proxy import Cred
        from otto.host.options import ConsoleOptions
        from otto.host.os_profile import copy_host
        from otto.logger.mode import LogMode
        from otto.run_context import _apply_option_overrides

        host = UnixHost(
            ip="10.0.0.2",
            element=Element(name="test2"),
            log=LogMode.QUIET,
            creds=[Cred(login="u", password="p")],
            valid_terms=["ssh", "console"],
            valid_transfers=["nc", "shell"],
            console_options=ConsoleOptions(server="test1", port=4001),
        )
        assert host.transfer == "nc"
        on_console = _apply_option_overrides(host, term="console")
        assert on_console.transfer == "shell"
        assert is_default_selection(on_console.transfer)
        again = copy_host(on_console, shell_history=True)
        assert (again.term, again.transfer) == ("console", "shell")
        assert host.valid_transfers == on_console.valid_transfers == ["nc", "shell"]

    def test_term_override_out_of_menu_raises(self, three_hosts):
        # 'bogus' is not in valid_terms -> __post_init__ validate_choice fails loud
        with pytest.raises(ValueError, match="term menu"):
            get_host("test1", term="bogus")

    def test_term_override_rebuilds_connection_for_new_protocol(self, three_hosts):
        host = get_host("test1", term="telnet")
        # the connection was rebuilt for the new active term
        assert host._connections.term == "telnet"
