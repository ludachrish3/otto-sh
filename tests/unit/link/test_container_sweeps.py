"""What the listing of a lab, its sweep and its status do about containers."""

import asyncio
import contextvars
from types import SimpleNamespace
from typing import Any

import pytest

from otto.errors import OttoError
from otto.host.element import Element
from otto.host.errors import (
    PasswordRefusedError,
    UnsupportedOnUserlandError,
    UnsupportedOptionError,
)
from otto.link.manage import RepairAllReport, UnaccountedSite, repair_all, unaccounted_sites
from otto.link.model import Way
from otto.link.turns import turns_of_containers
from otto.project import orchestrator
from otto.project.state import Cleanliness, CleanlinessItem
from tests._fixtures.fleet import DoubleLab
from tests.conftest import active_context

from ._container_model import Bed, Container, run, while_it_waits
from ._link_shared import UNMARKED
from ._timer_host import VirtualClock, install_clock
from ._wired_host import Wired

SWEEP = "clear it with 'otto link repair --all'"


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> VirtualClock:
    return install_clock(monkeypatch)


class _Shop:
    """A docker host with the containers ``web`` and ``db``, and a lab of them."""

    def __init__(self, cls: type[Wired] = Wired, **fields: Any) -> None:
        self.bed = Bed(cls=cls, fields={"docker_capable": True, **fields})
        self.web, self.db = self.bed.one, self.bed.docker.add("db", "front")
        self.hosts = [self.bed.parent, self.bed.host, self.bed.container("db")]

    @property
    def lab(self) -> Any:
        return DoubleLab({host.id: host for host in self.hosts})

    def impair(self, **options: Any) -> None:
        """Impair both containers, and forget what docker was asked."""
        for host in self.hosts[1:]:
            run(host.impair(**{"delay": "50ms", **options}))
        self.bed.docker.asked_docker.clear()
        self.bed.docker.entered.clear()

    def undeclare(self, one: Container) -> None:
        """Take the container host of *one* out of the lab."""
        self.hosts = [h for h in self.hosts if h.id != f"test1.store.{one.service}"]

    def listed(self, *, enter: bool = True) -> list[UnaccountedSite]:
        return run(unaccounted_sites(self.lab, [], enter_containers=enter))

    def said(self) -> list[str]:
        return [site.describe() for site in self.listed()]

    def sweep(self) -> RepairAllReport:
        return run(repair_all(lab=self.lab))

    @property
    def _ctx(self) -> Any:
        return SimpleNamespace(unscoped=SimpleNamespace(lab=self.lab))

    def _alone(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Leave the impairments of this lab as all that the entry points read."""
        monkeypatch.setattr(orchestrator, "_lab", lambda: (self._ctx, []))
        for other in ("_project_items", "_toolchain_items", "_tunnel_items"):

            async def nothing(*_args: Any) -> list[CleanlinessItem]:
                return []

            monkeypatch.setattr(orchestrator, other, nothing)

    def status(self, monkeypatch: pytest.MonkeyPatch) -> list[CleanlinessItem]:
        """Return the rows of ``otto run status --full``, through its own entry point."""
        self._alone(monkeypatch)
        return run(orchestrator.cleanliness()).items

    def is_clean(self, monkeypatch: pytest.MonkeyPatch) -> bool:
        """Return the answer of the check that a converge asks, through its own entry point."""
        self._alone(monkeypatch)
        return run(orchestrator.is_clean())

    def rows_that_cleanup_reads(self) -> list[CleanlinessItem]:
        """Return the rows that :func:`is_clean` reads, as it asks for them."""
        return run(orchestrator._impairment_items(self._ctx))


####################
#  Containers that run
####################


def test_declared_containers_are_listed_and_repaired() -> None:
    shop = _Shop()
    shop.impair()
    both = "out: delay 50ms  in: delay 50ms"
    assert shop.said() == [
        f"test1.store.web/eth0: {both}: {SWEEP}",
        f"test1.store.db/eth0: {both}: {SWEEP}",
    ]
    assert len(shop.bed.docker.asked_docker) == 1
    shop.bed.docker.asked_docker.clear()
    report = shop.sweep()
    assert report.interfaces == [
        f"test1.store.{name}/eth0{way.mark}" for name in ("web", "db") for way in Way
    ]
    assert report.failures == report.skipped == []
    assert len(shop.bed.docker.asked_docker) == 1
    assert shop.web.net.is_clean
    assert shop.db.net.is_clean
    assert shop.bed.docker.untouched
    assert shop.said() == []


def test_a_docker_host_without_containers_of_the_lab_is_not_asked() -> None:
    shop = _Shop()
    shop.hosts = shop.hosts[:1]
    assert shop.said() == []
    assert shop.sweep().failures == []
    assert shop.bed.docker.asked_docker == []
    assert shop.bed.docker.entered == []


def test_a_container_that_does_not_run_is_skipped_and_not_started() -> None:
    shop = _Shop()
    shop.impair()
    shop.bed.docker.stop(shop.web)
    assert [site.host_id for site in shop.listed()] == ["test1.store.db"]
    assert shop.sweep().interfaces == ["test1.store.db/eth0", "test1.store.db/eth0 (in)"]
    assert not shop.web.running


@pytest.mark.parametrize("mode", ["host", "container:abc"])
def test_the_network_of_another_host_is_not_read_twice(mode: str) -> None:
    shop = _Shop()
    shop.web.mode = mode
    shop.sweep()
    shop.listed()
    assert {file for file, _text in shop.bed.docker.entered} == {shop.db.net.file}


@pytest.mark.parametrize("fact", [{"_shares_one_line": lambda: True}, {"has_bash": False}])
def test_neither_a_console_nor_a_missing_bash_keeps_a_sweep_out(fact: dict[str, Any]) -> None:
    shop = _Shop()
    shop.impair()
    [(name, value)] = fact.items()
    setattr(shop.bed.parent, name, value)
    assert all(SWEEP in line for line in shop.said())
    assert len(shop.sweep().interfaces) == 4
    assert shop.web.net.is_clean
    assert shop.db.net.is_clean


def test_a_sweep_reads_first_and_changes_only_what_there_is_to_clear() -> None:
    shop = _Shop()
    run(shop.hosts[1].impair(delay="50ms"))
    for one in (shop.web, shop.db):
        one.net.commands.clear()
        one.net.sudo_commands.clear()
    assert len(shop.sweep().interfaces) == 2
    assert shop.db.net.commands, "it was read"
    assert shop.db.net.sudo_commands == [], "there was nothing to clear"
    first = shop.web.net.commands.index(shop.web.net.sudo_commands[0])
    assert any("qdisc show" in cmd for cmd in shop.web.net.commands[:first])


@pytest.mark.parametrize("impaired", [True, False])
def test_a_login_that_may_only_read_fails_only_what_there_is_to_clear(impaired: bool) -> None:
    shop = _Shop()
    if impaired:
        shop.impair()
    for change in (" del ", " replace ", " add "):
        shop.bed.docker.raises[change] = PasswordRefusedError("only for what reads")
    report = shop.sweep()
    assert report.interfaces == report.skipped == []
    assert {line.partition("/")[0] for line in report.failures} == (
        {"test1.store.web", "test1.store.db"} if impaired else set()
    )
    assert all("only for what reads" in line for line in report.failures)


def test_replicas_are_told_apart() -> None:
    shop = _Shop()
    twin = shop.bed.docker.add("web", "front")
    for one in (shop.web, twin):
        one.net.qdisc = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 7ms\n"
    named = [f"test1.store.web[{one.id[:12]}]" for one in (shop.web, twin)]
    assert sorted(site.host_id for site in shop.listed()) == named
    assert sorted(shop.sweep().interfaces) == [f"{name}/eth0" for name in named]
    assert twin.net.is_clean


def test_docker_that_cannot_say_does_not_end_the_sweep() -> None:
    shop = _Shop()
    shop.impair()
    other = Bed(fields={"element": Element(name="test9")})
    run(other.host.impair(delay="50ms"))
    shop.hosts += [other.parent, other.host]
    shop.bed.docker.docker_says = "Cannot connect to the Docker daemon"
    [unread, listed] = shop.listed()
    assert "test1 could not be fully read" in unread.describe()
    assert "Cannot connect" in unread.describe()
    assert "delay 50ms" in listed.describe()
    report = shop.sweep()
    [failure] = report.failures
    assert failure.startswith("test1: docker on test1 did not describe its containers")
    assert other.net.is_clean
    assert not shop.web.net.is_clean


NO_ENTRY = "sudo: a password is required"

_LETS_NOBODY_IN = [
    UnsupportedOnUserlandError("no way to become root"),
    UnsupportedOptionError(option="expects", host="test1", reason="its shell takes no password"),
]


def _entries_tried(shop: _Shop) -> int:
    return len([cmd for cmd in shop.bed.docker.commands if "nsenter" in cmd])


def test_a_login_that_may_enter_no_network_leaves_the_lab_clean(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Such a login has impaired no container, and a lab may use the docker host for links only."""
    shop = _Shop()
    shop.bed.docker.refuses_entry = NO_ENTRY
    shop.bed.docker.commands.clear()
    [said] = shop.said()
    assert _entries_tried(shop) == 1, "the docker host is asked once, not once per container"
    assert said.startswith("test1: its containers were not entered")
    assert "may not run nsenter as root" in said
    assert NO_ENTRY in said
    assert shop.is_clean(monkeypatch)

    shop.bed.docker.commands.clear()
    report = shop.sweep()
    assert _entries_tried(shop) == 1
    assert report.failures == report.interfaces == []
    [skipped] = report.skipped
    assert skipped.startswith("test1: its containers were not entered")
    assert "may not run nsenter as root" in skipped
    cleaned = run(orchestrator._reset_impairments(shop._ctx))
    assert cleaned.is_ok
    assert skipped in cleaned.msg


def test_the_replicas_of_a_container_are_not_asked_one_by_one() -> None:
    shop = _Shop()
    shop.bed.docker.add("web", "front")
    shop.bed.docker.refuses_entry = NO_ENTRY
    for ask in (shop.said, lambda: shop.sweep().skipped):
        shop.bed.docker.commands.clear()
        assert len(ask()) == _entries_tried(shop) == 1


@pytest.mark.parametrize("error", _LETS_NOBODY_IN, ids=lambda error: type(error).__name__)
def test_whatever_keeps_otto_out_of_every_network_is_one_remark(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop = _Shop()
    shop.bed.docker.raises["--net="] = error
    [said] = shop.said()
    assert said.startswith("test1: its containers were not entered")
    assert str(error) in said
    assert shop.is_clean(monkeypatch)
    report = shop.sweep()
    assert report.failures == []
    [skipped] = report.skipped
    assert str(error) in skipped


@pytest.mark.parametrize(
    "error",
    [
        *_LETS_NOBODY_IN,
        PasswordRefusedError("the password was refused"),
        OSError("the connection was reset"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_a_container_that_cannot_be_read_where_another_was_entered_is_a_failure(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The docker host lets otto in, so what is in this one is not known. The rest goes on."""
    shop = _Shop()
    shop.impair()
    shop.bed.docker.raises[f"--net={shop.db.net.file}"] = error
    said = shop.said()
    assert [line for line in said if "could not be fully read" in line] == [said[-1]]
    assert said[0].startswith("test1.store.web/eth0: out: delay")
    report = shop.sweep()
    assert [failure.partition(":")[0] for failure in report.failures] == ["test1.store.db"]
    assert shop.web.net.is_clean
    with pytest.raises(OttoError, match=r"test1\.store\.db"):
        shop.is_clean(monkeypatch)


def test_a_password_that_was_refused_leaves_the_containers_unread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It can have been right when otto impaired them. It is tried once, not once per container."""
    shop = _Shop()
    shop.impair()
    shop.bed.docker.raises["--net="] = PasswordRefusedError("the password was refused")
    shop.bed.docker.commands.clear()
    [said] = shop.said()
    assert _entries_tried(shop) == 1
    assert said.startswith("test1 could not be fully read")
    assert "the password was refused" in said
    with pytest.raises(OttoError, match="the password was refused"):
        shop.is_clean(monkeypatch)
    shop.bed.docker.commands.clear()
    report = shop.sweep()
    assert _entries_tried(shop) == 1
    assert report.skipped == report.interfaces == []
    [failure] = report.failures
    assert failure == "test1: the password was refused"


def test_a_first_container_that_cannot_be_read_does_not_end_the_rest() -> None:
    shop = _Shop()
    shop.impair()
    shop.bed.docker.raises[f"--net={shop.web.net.file}"] = OSError("the connection was reset")
    assert len([line for line in shop.said() if "could not be fully read" in line]) == 1
    report = shop.sweep()
    assert [failure.partition(":")[0] for failure in report.failures] == ["test1.store.web"]
    assert shop.db.net.is_clean


def test_a_failed_question_to_a_docker_host_does_not_end_the_rest() -> None:
    shop = _Shop()
    shop.impair()
    shop.bed.docker.raises["docker ps"] = UnsupportedOnUserlandError("no such thing there")
    assert any("no such thing there" in line for line in shop.said())
    assert any("no such thing there" in failure for failure in shop.sweep().failures)


def test_a_bug_ends_the_sweep() -> None:
    shop = _Shop()
    shop.impair()
    shop.bed.docker.raises["docker ps"] = TypeError("a bug")
    with pytest.raises(TypeError, match="a bug"):
        shop.listed()
    with pytest.raises(TypeError, match="a bug"):
        shop.sweep()


def test_a_sweep_asks_docker_once_it_has_the_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    """The container restarts while the sweep waits for a change of it, and is impaired again."""
    shop = _Shop()

    def restart() -> None:
        assert shop.bed.docker.asked_docker == []
        for one in (shop.web, shop.db):
            shop.bed.docker.restart(one)
            one.net.qdisc = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"

    async def sweep() -> None:
        await repair_all(lab=shop.lab)

    run(while_it_waits(monkeypatch, sweep, restart, shop.hosts[2]))
    assert len(shop.bed.docker.asked_docker) == 1
    assert shop.web.net.is_clean
    assert shop.db.net.is_clean


def test_a_listing_waits_for_no_turn() -> None:
    shop = _Shop()

    async def listed() -> None:
        async def other() -> None:
            await asyncio.wait_for(unaccounted_sites(shop.lab, []), 10)

        free = contextvars.Context()  # a task made in the turn would be let in
        async with turns_of_containers(*shop.hosts):
            await free.run(asyncio.ensure_future, other())

    run(listed())


def test_a_docker_host_that_is_not_marked_is_not_asked() -> None:
    shop = _Shop(netem_capable=False)
    assert shop.said() == []
    assert not shop.sweep().failures
    assert shop.bed.docker.timers.count == 0


def test_a_dry_run_asks_nobody() -> None:
    shop = _Shop()
    with active_context(dry_run=True):
        assert shop.said() == []
        assert not shop.sweep().failures
    assert shop.bed.docker.timers.count == 0


def test_a_tree_with_a_strange_part_is_left_and_said() -> None:
    shop = _Shop()
    run(shop.bed.host.impair(delay="50ms", port="80", direction="out"))
    shop.web.net.qdisc += "qdisc fq_codel 77: parent 6f74:1 limit 10240p\n"
    before = shop.web.net.qdisc
    [site] = shop.listed()
    assert "left alone because" in site.describe()
    assert not site.dirty
    report = shop.sweep()
    assert report.interfaces == report.failures == []
    assert "left alone because" in report.skipped[0]
    assert report.skipped_sites == report.skipped
    assert shop.web.net.qdisc == before


def test_a_device_of_ottos_that_the_sweep_keeps_is_not_called_dirty() -> None:
    """The listing asks of a device that serves no interface what the sweep asks."""
    shop = _Shop()
    for one in (shop.web, shop.db):
        one.net.rx.add("ottoifb77")
    shop.web.net.tree("ottoifb77").qdisc = UNMARKED
    kept, gone = sorted(shop.listed(), key=lambda site: site.host_id, reverse=True)
    assert (kept.host_id, gone.host_id) == ("test1.store.web", "test1.store.db")
    assert (kept.dirty, gone.dirty) == (False, True)
    shop.sweep()
    assert "ottoifb77" in shop.web.net.rx.ifbs
    assert "ottoifb77" not in shop.db.net.rx.ifbs


####################
#  otto run status
####################


def test_the_status_enters_nothing_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    shop = _Shop()
    shop.impair()
    [remark] = shop.status(monkeypatch)
    assert remark.name == "test1"
    assert "its containers were not entered" in remark.detail
    assert remark.state is Cleanliness.CLEAN
    assert shop.bed.docker.entered == shop.bed.docker.asked_docker == []


def test_a_row_of_a_host_that_could_not_be_read_keeps_its_name() -> None:
    """The one of an ordinary host is as ever; one of a container has the container's name."""
    shop = _Shop()
    shop.bed.docker.refused["tc qdisc show"] = 1
    shop.bed.docker.raises[f"--net={shop.web.net.file}"] = OSError("the connection was reset")
    unread = [
        row.name for row in shop.rows_that_cleanup_reads() if row.state is Cleanliness.UNKNOWN
    ]
    assert unread == ["test1/", "test1.store.web"]


def test_the_check_for_cleanliness_enters_the_containers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check that a converge asks enters them; the status does not."""
    shop = _Shop()
    assert shop.is_clean(monkeypatch)
    shop.impair()
    assert not shop.is_clean(monkeypatch)
    assert {row.state for row in shop.status(monkeypatch)} == {Cleanliness.CLEAN}
