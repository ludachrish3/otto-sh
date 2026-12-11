"""The fleet walks' ``filter=`` host predicate, and the walks' one set of selection options.

``all_hosts``, ``do_for_all_hosts`` and ``run_on_all_hosts`` share one set of
selection keywords (``otto.run_context.WALK_SELECTION``) in all three spellings
(``otto.fleet``, ``OttoContext``, ``ProjectContextView``). Selection is decided
once, in :meth:`OttoContext.all_hosts`; these tests pin the predicate's place in
that rule and keep the nine signatures from drifting apart.
"""

import inspect
import re
from unittest.mock import AsyncMock, patch

import pytest

from otto import fleet
from otto.config.scope import EmptySelectionError
from otto.context import OttoContext, get_context, reset_context, set_context
from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID, make_builtin_local_host
from otto.host.options import SshOptions
from otto.labs.loader import Lab
from otto.result import CommandResult, Results
from otto.run_context import WALK_SELECTION, ProjectContextView
from otto.utils import Status
from tests.conftest import make_host


@pytest.fixture
def lab_hosts():
    """A context over test1, test2, test3 and the built-in ``local`` host."""
    hosts = {name: make_host(name) for name in ("test1", "test2", "test3")}
    lab = Lab(name="test_lab")
    lab.hosts = hosts
    lab.add_host(make_builtin_local_host())
    token = set_context(OttoContext(lab=lab))
    yield lab.hosts
    reset_context(token)


@pytest.fixture
def three_hosts_only():
    """A context over test1, test2, test3 and no built-in ``local`` host."""
    lab = Lab(name="test_lab")
    lab.hosts = {name: make_host(name) for name in ("test1", "test2", "test3")}
    token = set_context(OttoContext(lab=lab))
    yield lab.hosts
    reset_context(token)


def _ids(hosts) -> list[str]:
    return [h.id for h in hosts]


def _is_wanted(host) -> bool:
    return host.id in {"test1", "test2"}


class TestFilterSelects:
    def test_filter_narrows_the_walk(self, lab_hosts):
        assert _ids(fleet.all_hosts(filter=_is_wanted)) == ["test1", "test2"]

    def test_pattern_and_filter_both_apply(self, lab_hosts):
        walked = fleet.all_hosts(pattern=re.compile(r"test(1|3)"), filter=_is_wanted)
        assert _ids(walked) == ["test1"]

    def test_filter_runs_after_the_membership_flags(self, lab_hosts):
        """The predicate sees exactly the hosts the walk would otherwise yield."""
        seen: list[str] = []

        def record(host) -> bool:
            seen.append(host.id)
            return True

        list(fleet.all_hosts(filter=record))
        assert seen == ["test1", "test2", "test3"]
        seen.clear()
        list(fleet.all_hosts(filter=record, include_local=True))
        assert seen == ["test1", "test2", "test3", BUILTIN_LOCAL_HOST_ID]
        seen.clear()
        list(fleet.all_hosts(pattern=re.compile(r"test(1|2)"), filter=record))
        assert seen == ["test1", "test2"]

    def test_filter_cannot_widen_past_the_flags(self, lab_hosts):
        walked = fleet.all_hosts(filter=lambda h: h.id == BUILTIN_LOCAL_HOST_ID, include_local=True)
        assert _ids(walked) == [BUILTIN_LOCAL_HOST_ID]

    def test_predicate_sees_the_object_the_walk_yields(self, lab_hosts):
        override = SshOptions(port=2222)
        seen: list[object] = []

        def record(host) -> bool:
            seen.append(host)
            return True

        yielded = list(fleet.all_hosts(filter=record, ssh_options=override))
        assert len(seen) == len(yielded) == 3
        assert all(a is b for a, b in zip(seen, yielded, strict=True))
        assert all(h.ssh_options is override for h in yielded)

    def test_predicate_called_once_per_host_before_the_first_yield_when_refusing(self, lab_hosts):
        calls: list[str] = []

        def record(host) -> bool:
            calls.append(host.id)
            return True

        walk = fleet.all_hosts(filter=record, allow_empty=False)
        first = next(walk)
        assert first.id == "test1"
        assert calls == ["test1", "test2", "test3"]
        list(walk)
        assert calls == ["test1", "test2", "test3"]

    def test_predicate_is_called_lazily_by_default(self, lab_hosts):
        calls: list[str] = []

        def record(host) -> bool:
            calls.append(host.id)
            return True

        walk = fleet.all_hosts(filter=record)
        assert next(walk).id == "test1"
        assert calls == ["test1"]
        list(walk)
        assert calls == ["test1", "test2", "test3"]

    def test_predicate_exception_propagates_unchanged(self, lab_hosts):
        class BoomError(Exception):
            pass

        def explode(host) -> bool:
            raise BoomError(host.id)

        with pytest.raises(BoomError, match="test1"):
            list(fleet.all_hosts(filter=explode))


class TestEmptySelectionYieldsNothing:
    """By default an empty selection is an empty walk, in all three spellings."""

    @pytest.mark.parametrize(
        "selection",
        [
            {"pattern": re.compile("nothing")},
            {"pattern": re.compile("local")},
            {"filter": lambda h: False},
            {"pattern": re.compile("test(1|2)"), "filter": lambda h: False},
        ],
        ids=["no-match", "held-out-by-flags", "filter-rejects", "pattern-and-filter"],
    )
    @pytest.mark.asyncio
    async def test_every_spelling_yields_nothing(self, lab_hosts, selection):
        assert list(fleet.all_hosts(**selection)) == []
        with patch.object(
            type(lab_hosts["test1"]), "run", new=AsyncMock(return_value=None), create=True
        ):
            assert await fleet.do_for_all_hosts("run", "x", **selection) == {}
            assert await fleet.run_on_all_hosts("x", **selection) == {}
        ctx = get_context()
        assert list(ctx.all_hosts(**selection)) == []
        assert await ctx.do_for_all_hosts("run", "x", **selection) == {}
        assert await ctx.run_on_all_hosts("x", **selection) == {}
        view = ctx.for_project(name="p")
        assert list(view.all_hosts(**selection)) == []
        assert await view.do_for_all_hosts("run", "x", **selection) == {}
        assert await view.run_on_all_hosts("x", **selection) == {}

    @pytest.mark.parametrize(
        "selection",
        [
            {"pattern": re.compile("nothing")},
            {"pattern": re.compile("local")},
            {"filter": lambda h: False},
        ],
        ids=["no-match", "held-out-by-flags", "filter-rejects"],
    )
    @pytest.mark.asyncio
    async def test_allow_empty_false_restores_the_refusal_in_every_spelling(
        self, lab_hosts, selection
    ):
        ctx = get_context()
        with pytest.raises(EmptySelectionError):
            list(fleet.all_hosts(allow_empty=False, **selection))
        with pytest.raises(EmptySelectionError):
            list(ctx.all_hosts(allow_empty=False, **selection))
        with pytest.raises(EmptySelectionError):
            await fleet.do_for_all_hosts("run", "x", allow_empty=False, **selection)
        with pytest.raises(EmptySelectionError):
            await ctx.run_on_all_hosts("x", allow_empty=False, **selection)
        view = ctx.for_project(name="p")
        with pytest.raises(EmptySelectionError):
            list(view.all_hosts(allow_empty=False, **selection))
        with pytest.raises(EmptySelectionError):
            await view.do_for_all_hosts("run", "x", allow_empty=False, **selection)
        with pytest.raises(EmptySelectionError):
            await view.run_on_all_hosts("x", allow_empty=False, **selection)


class TestFilterRejectingEverything:
    def test_raises_empty_selection_naming_the_function(self, lab_hosts):
        def no_gpu(host) -> bool:
            return False

        with pytest.raises(EmptySelectionError) as excinfo:
            list(fleet.all_hosts(allow_empty=False, filter=no_gpu))
        err = excinfo.value
        assert err.rejected_by is no_gpu
        assert err.pattern is None
        assert err.excluded_by == []
        assert err.base_size == 4
        assert err.matched_size == 3
        message = str(err)
        assert "'no_gpu'" in message
        assert "rejected all 3 host(s)" in message
        assert "filter function" in message
        assert "0x" not in message
        # local was in the base set and the flag held it out before the filter.
        assert "what the include_containers / include_local flags left of the 4 host(s)" in message

    def test_a_walk_of_the_whole_fleet_names_no_flag(self, three_hosts_only):
        with pytest.raises(EmptySelectionError) as excinfo:
            list(fleet.all_hosts(allow_empty=False, filter=lambda h: False))
        message = str(excinfo.value)
        assert "every one of the 3 host(s) this run may walk" in message
        assert "include_" not in message

    def test_a_lambda_is_called_the_filter(self, lab_hosts):
        with pytest.raises(EmptySelectionError) as excinfo:
            list(fleet.all_hosts(allow_empty=False, filter=lambda h: False))
        message = str(excinfo.value)
        assert "<lambda>" not in message
        assert message.startswith("the filter rejected all 3 host(s)")

    def test_names_the_pattern_when_one_was_given(self, lab_hosts):
        with pytest.raises(EmptySelectionError) as excinfo:
            list(
                fleet.all_hosts(
                    allow_empty=False, pattern=re.compile(r"test(1|2)"), filter=lambda h: False
                )
            )
        err = excinfo.value
        assert err.pattern == "test(1|2)"
        assert err.matched_size == 2
        assert "rejected all 2 host(s)" in str(err)
        assert "what pattern 'test(1|2)' left of the 4 host(s)" in str(err)
        assert "include_" not in str(err)
        with pytest.raises(EmptySelectionError) as both:
            list(
                fleet.all_hosts(
                    allow_empty=False, pattern=re.compile(r"test1|local"), filter=lambda h: False
                )
            )
        assert "pattern 'test1|local' and the include_containers / include_local flags" in str(
            both.value
        )

    def test_the_pattern_is_blamed_first(self, lab_hosts):
        """When nothing reaches the filter, the earlier rules keep their errors."""
        with pytest.raises(EmptySelectionError) as excinfo:
            list(
                fleet.all_hosts(
                    allow_empty=False, pattern=re.compile(r"nothing"), filter=lambda h: False
                )
            )
        assert excinfo.value.rejected_by is None
        assert "fullmatches none" in str(excinfo.value)
        with pytest.raises(EmptySelectionError) as hidden:
            list(
                fleet.all_hosts(
                    allow_empty=False, pattern=re.compile(r"local"), filter=lambda h: False
                )
            )
        assert hidden.value.excluded_by == ["include_local"]
        assert hidden.value.rejected_by is None

    def test_an_empty_walk_is_not_the_filters_fault(self):
        token = set_context(OttoContext(lab=Lab(name="empty")))
        try:
            assert list(fleet.all_hosts(filter=lambda h: False)) == []
        finally:
            reset_context(token)

    def test_cli_message_is_the_message(self, lab_hosts):
        with pytest.raises(EmptySelectionError) as excinfo:
            list(fleet.all_hosts(allow_empty=False, filter=lambda h: False))
        assert excinfo.value.cli_message() == str(excinfo.value)

    def test_existing_constructions_keep_working(self):
        plain = EmptySelectionError("x", base_size=2)
        assert (plain.pattern, plain.base_size, plain.excluded_by, plain.rejected_by) == (
            "x",
            2,
            [],
            None,
        )
        hidden = EmptySelectionError(
            "x", base_size=2, excluded_by=["include_local"], matched_size=1
        )
        assert hidden.matched_size == 1
        assert hidden.rejected_by is None
        assert "include_local=True" in str(hidden)


def _nine_walks():
    ctx = OttoContext
    view = ProjectContextView
    return {
        "fleet.all_hosts": fleet.all_hosts,
        "fleet.do_for_all_hosts": fleet.do_for_all_hosts,
        "fleet.run_on_all_hosts": fleet.run_on_all_hosts,
        "OttoContext.all_hosts": ctx.all_hosts,
        "OttoContext.do_for_all_hosts": ctx.do_for_all_hosts,
        "OttoContext.run_on_all_hosts": ctx.run_on_all_hosts,
        "ProjectContextView.all_hosts": view.all_hosts,
        "ProjectContextView.do_for_all_hosts": view.do_for_all_hosts,
        "ProjectContextView.run_on_all_hosts": view.run_on_all_hosts,
    }


def test_walk_selection_names_the_five_options():
    assert WALK_SELECTION == (
        "pattern",
        "filter",
        "include_containers",
        "include_local",
        "allow_empty",
    )


@pytest.mark.parametrize("name", list(_nine_walks()))
def test_every_walk_accepts_the_selection_options_with_one_set_of_defaults(name):
    """A walk that forgets an option, or defaults it differently, fails here."""
    reference = inspect.signature(OttoContext.all_hosts).parameters
    params = inspect.signature(_nine_walks()[name]).parameters
    for option in WALK_SELECTION:
        assert option in params, f"{name} does not accept {option}="
        assert params[option].kind is inspect.Parameter.KEYWORD_ONLY, name
        assert params[option].default == reference[option].default, (name, option)


def _keyword_only(function) -> dict[str, object]:
    return {
        name: param.default
        for name, param in inspect.signature(function).parameters.items()
        if param.kind is inspect.Parameter.KEYWORD_ONLY
    }


# The keyword-only differences between a walk's three spellings, each with its
# reason. Anything else that one spelling takes and another lacks fails below.
_ALLOWED_DIFFERENCES = {
    # The internal seam ProjectContextView supplies; never a call-site knob.
    ("OttoContext", "all_hosts"): ({"_scope_owner"}, set()),
    ("OttoContext", "do_for_all_hosts"): ({"_scope_owner"}, set()),
    ("OttoContext", "run_on_all_hosts"): ({"_scope_owner"}, set()),
    # The view stamps owner= on the method (with_owner says whether), and its
    # dispatch knobs travel to the context through **kwargs unchanged.
    ("ProjectContextView", "do_for_all_hosts"): ({"with_owner"}, {"concurrency"}),
    ("ProjectContextView", "run_on_all_hosts"): (set(), {"concurrency", "timeout"}),
}


@pytest.mark.parametrize("walk", ["all_hosts", "do_for_all_hosts", "run_on_all_hosts"])
def test_a_walks_three_spellings_take_the_same_keywords(walk):
    """A keyword one spelling gains and the others lack fails here, not in a user's code."""
    reference = _keyword_only(getattr(fleet, walk))
    for spelling, owner in (
        ("OttoContext", OttoContext),
        ("ProjectContextView", ProjectContextView),
    ):
        params = _keyword_only(getattr(owner, walk))
        extra, missing = _ALLOWED_DIFFERENCES.get((spelling, walk), (set(), set()))
        assert set(params) - set(reference) == extra, (spelling, walk)
        assert set(reference) - set(params) == missing, (spelling, walk)
        for name in set(params) & set(reference):
            assert params[name] == reference[name], (spelling, walk, name)


@pytest.mark.asyncio
async def test_a_view_walk_takes_what_it_took_before(lab_hosts):
    """Commands reach the view positionally or as cmds=, as before the options were spelled out."""
    ran = Results.collect(
        items=[CommandResult(status=Status.Success, output="", command="true", retcode=0)]
    )
    view = get_context().for_project(name="any")
    with patch("otto.host.unix_host.UnixHost.run", new_callable=AsyncMock, return_value=ran):
        positional = await view.run_on_all_hosts("true")
        keyword = await view.run_on_all_hosts(cmds="true")
        both = await view.run_on_all_hosts(["true"], concurrency=False, timeout=5.0)
    assert list(positional) == list(keyword) == list(both) == ["test1", "test2", "test3"]
    assert _ids(view.all_hosts()) == ["test1", "test2", "test3"]


@pytest.mark.asyncio
async def test_the_three_walks_reach_the_same_hosts_for_one_selection(lab_hosts):
    selection = {
        "pattern": re.compile(r"test.*|local"),
        "filter": lambda h: h.id != "test2",
        "include_containers": False,
        "include_local": True,
    }
    expected = ["test1", "test3", BUILTIN_LOCAL_HOST_ID]

    async def echo(host, **_owner):  # the project view supplies owner=
        return host.id

    ran = Results.collect(
        items=[CommandResult(status=Status.Success, output="", command="true", retcode=0)]
    )
    ctx = get_context()
    view = ctx.for_project(name="any")
    for walker in (fleet, ctx, view):
        assert _ids(walker.all_hosts(**selection)) == expected
        assert list(await walker.do_for_all_hosts(echo, **selection)) == expected
        with (
            patch("otto.host.unix_host.UnixHost.run", new_callable=AsyncMock, return_value=ran),
            patch("otto.host.local_host.LocalHost.run", new_callable=AsyncMock, return_value=ran),
        ):
            assert list(await walker.run_on_all_hosts("true", **selection)) == expected


@pytest.mark.asyncio
async def test_run_on_all_hosts_include_local(lab_hosts):
    ran = Results.collect(
        items=[CommandResult(status=Status.Success, output="", command="true", retcode=0)]
    )
    with (
        patch("otto.host.unix_host.UnixHost.run", new_callable=AsyncMock, return_value=ran),
        patch("otto.host.local_host.LocalHost.run", new_callable=AsyncMock, return_value=ran),
    ):
        without = await fleet.run_on_all_hosts("true")
        with_local = await fleet.run_on_all_hosts("true", include_local=True)
    assert BUILTIN_LOCAL_HOST_ID not in without
    assert BUILTIN_LOCAL_HOST_ID in with_local
