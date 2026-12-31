"""A model of the expire timers on one host: processes, groups, states and signals.

:class:`TimerTable` answers the commands otto uses on timers (the scan, the
group listing, ``kill`` and the launch line) from processes it keeps, and runs
a timer's clear one command at a time through a callback, so a test can stop
it anywhere. Nothing here waits: a test names the host command before or after
which something happens. Any fake host can hold one and pass its commands
through :meth:`TimerTable.play` and :meth:`TimerTable.answer`.

What it keeps from a real host: a timer leads its own process group, whose one
other member is its ``sleep`` and then the command of its clear that is
running; a stopped timer that comes due fires when it is continued; a killed
one never fires; a clear stops at the first command that fails; and ``kill``
exits 1 when one of several groups is gone, although it signalled the rest. The
scan prints how old each process is by :data:`otto.host.daemon.clock`. Time that
passes fires nothing: a timer comes due when a test says so.
"""

import asyncio
import re
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import pytest

from otto.host import daemon
from otto.host.daemon import PS_FAILED, etime_seconds, group_listing
from otto.link import hostio
from otto.link.commands import selector_clear_script, timer_argv, whole_clear_script
from otto.link.netem import NetEmImpairer
from otto.link.params import Selector
from otto.link.sentinel import IMPAIR_PS_COMMAND, timer_sentinel
from otto.result import CommandResult, Results, Status

_KILL_RE = re.compile(r"kill -(?P<signal>STOP|CONT|KILL) --(?P<groups>(?: -\d+)+)$")
_IF_RE = re.compile(r"if (?P<condition>.*); then (?P<then>.*); fi$")
_LOOKS = ("q=", "case ", "printf ", "[ ")
"""How the steps of a clear begin that only read, or judge what was read."""
_READ_STEP_RE = re.compile(r"q=\$\((?P<command>.+?)(?: 2>&1)?\)")
_LONGEST = 10**9
"""The oldest that a seeded timer can be; an older one only prints its age."""

_CHILD = 100_000
"""Added to a seeded timer's pid for its child's."""
_PS_PID = 77
"""The pid of the ``ps`` that lists the processes."""


@dataclass
class VirtualClock:
    """The time ``otto.host.daemon``'s waits see: only their own sleeps move it."""

    now: float = 0.0
    sleeps: list[float] = field(default_factory=list)

    def __call__(self) -> float:
        """Return the time, as ``otto.host.daemon.clock`` does."""
        return self.now


def install_clock(monkeypatch: pytest.MonkeyPatch) -> VirtualClock:
    """Put every timer wait and kill settle on a :class:`VirtualClock`."""
    clock = VirtualClock()

    async def no_wait(seconds: float) -> None:
        clock.now += seconds
        clock.sleeps.append(seconds)

    monkeypatch.setattr(daemon, "sleep", no_wait)
    monkeypatch.setattr(daemon, "clock", clock)
    return clock


def never_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """Have otto ask for a listing once, for tests whose interrupted one never gets whole.

    One interrupted answer then stands for all that otto gets while it asks again, which
    ``test_whole_listing.py`` is about.
    """
    monkeypatch.setattr(hostio, "LISTING_TIMEOUT", 0.0)


def catch_force_exit_hooks(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], None]]:
    """Return the list that holds every hook registered for a forced exit while it is."""
    hooks: list[Callable[[], None]] = []

    def register(hook: Callable[[], None]) -> Callable[[], None]:
        hooks.append(hook)
        return lambda: hooks.remove(hook)

    monkeypatch.setattr("otto.lifecycle.register_force_exit_hook", register)
    return hooks


@dataclass
class Proc:
    """One process as ``ps`` shows it."""

    pid: int
    group: int
    args: str
    stat: str = "S"
    started: float = field(default_factory=lambda: daemon.clock())  # noqa: PLW0108 — the clock installed by then
    """When it began, on the clock of :mod:`otto.host.daemon`."""

    age: str = ""
    """What the scan prints for its age in place of the real one."""

    def etime(self) -> str:
        """Return its age as ``ps`` prints it, in whole seconds."""
        hours, rest = divmod(int(daemon.clock() - self.started), 3600)
        return self.age or f"{hours:02}:{rest // 60:02}:{rest % 60:02}"


@dataclass
class _Timer:
    """One timer's clear, and how far it is."""

    group: int
    steps: list[str]
    step: int = 0
    due: bool = False
    hold: bool = False
    """It is standing before ``steps[step]`` and runs on only when continued."""


def timer_line(
    pid: int,
    link_id: str,
    netdev: str,
    selector: Selector | None = None,
    *,
    band: int = 4,
    expire: int = 600,
) -> str:
    """Return the scan's line for a timer exactly as otto starts it, for :meth:`TimerTable.seed`."""
    imp = NetEmImpairer()
    script = (
        whole_clear_script(imp, netdev)
        if selector is None
        else selector_clear_script(imp, netdev, band=band, selector=selector)
    )
    _bash, dash_c, body = timer_argv(script, expire)
    return f"{pid:>7} 05:00 {timer_sentinel(link_id, netdev, selector)} {dash_c} {body}\n"


def read_in(step: str) -> str | None:
    """Return the command whose output *step* of a clear keeps in ``q``, if it is such a one."""
    found = _READ_STEP_RE.fullmatch(step)
    return None if found is None else found["command"]


def stops(script: str) -> list[tuple[str, int]]:
    """Return every place in *script* where a timer can be held, for :meth:`TimerTable.fire`."""
    steps = clear_steps(script)
    return [(step, steps[:at].count(step) + 1) for at, step in enumerate(steps)]


def clear_steps(script: str) -> list[str]:
    """Return the commands of a clear *script*, an ``if`` as its test and then its body."""
    steps: list[str] = []
    for part in script.split(" && "):
        found = _IF_RE.match(part)
        if found is None:
            steps.append(part)
        else:
            steps += [f"if {found['condition']}", found["then"]]
    return steps


@dataclass
class _Hook:
    text: str
    action: Callable[[], None]


@dataclass
class TimerTable:
    """The timers of one host, and what is to go wrong with them."""

    clear: Callable[[str], bool] = lambda _command: True
    """Runs one step of a clear on the host; false when the clear ends there, because the kernel
    rejects the command or a look at the tree shows another one."""

    clearing: int = 0
    """The group whose clear is running a command: each timer is a shell of its own."""

    leafless: Callable[[str], bool] = lambda _test: True
    """What the test before a clear's root delete says, given that test."""

    procs: list[Proc] = field(default_factory=list)
    cleared: list[str] = field(default_factory=list)
    """Every command the timers' clears ran that changes something."""

    signals: list[str] = field(default_factory=list)
    """Every ``kill`` line sent."""

    count: int = 0
    """How many commands the host was sent."""

    ps_fails: bool = False
    down: bool = False
    """The host answers nothing any more."""

    refused: set[str] = field(default_factory=set)
    """Signals whose ``kill`` is rejected as a whole: it reaches no process."""

    deaf: dict[str, set[int]] = field(default_factory=dict)
    """Signal -> groups it does not reach."""

    lag: dict[int, int] = field(default_factory=dict)
    """Group -> how many listings its continued clear is still seen running in."""

    uneven: dict[int, int] = field(default_factory=dict)
    """Group -> how many listings its child is still seen running in after its shell stopped."""

    lost: str | None = None
    """The next command containing this takes effect, and otto's session dies before its answer."""

    launch_hidden: int = 0
    """How many listings pass before a launched timer is listed; negative: never."""

    before: list[_Hook] = field(default_factory=list)
    after: list[_Hook] = field(default_factory=list)
    others: list[tuple[str, Callable[[], Awaitable[object]]]] = field(default_factory=list)
    before_nth: dict[int, Callable[[], None]] = field(default_factory=dict)
    after_nth: dict[int, Callable[[], None]] = field(default_factory=dict)

    _timers: dict[int, _Timer] = field(default_factory=dict)
    _hidden: list[tuple[Proc, Proc]] = field(default_factory=list)
    _next_pid: int = 9000

    # -- the test's side ------------------------------------------------------

    def seed(self, ps_text: str) -> None:
        """Start the timers a scan's text lists: ``pid age tag -c sleep n && script`` lines."""
        for line in ps_text.splitlines():
            pid, age, args = line.split(maxsplit=2)
            self._start(int(pid), int(pid) + _CHILD, args)
            for proc in (p for p in self.procs if p.group == int(pid)):
                seconds = etime_seconds(age)
                counted = seconds is not None and seconds <= _LONGEST
                proc.age = "" if counted else age
                proc.started = daemon.clock() - (seconds if counted else 0)

    def when(self, text: str, action: Callable[[], None], *, after: bool = False) -> None:
        """Run *action* once, before (or *after*) the next host command containing *text*."""
        (self.after if after else self.before).append(_Hook(text, action))

    def meanwhile(self, text: str, work: Callable[[], Awaitable[object]]) -> None:
        """Do *work* once, as another otto would, before the next command containing *text*.

        That command waits until it is done, or for good when it never is.
        """
        self.others.append((text, work))

    def newest(self) -> int:
        """Return the group of the timer launched last."""
        return self._next_pid - 2

    def fire(self, group: int, *, hold_at: str | None = None, nth: int = 1) -> None:
        """Let the timer *group* come due: it clears now, or once continued when it is stopped.

        With *hold_at* it stands before the *nth* command of its clear that
        contains this text until it is continued: a timer otto finds in the
        middle of its clear. A clear that ends before it is not held.
        """
        timer = self._timers.get(group)
        if timer is None:
            return
        if self.stopped(group):
            timer.due = True
            return
        there = [at for at, step in enumerate(timer.steps) if hold_at and hold_at in step]
        assert hold_at is None or len(there) >= nth, f"no {hold_at!r} in {timer.steps}"
        self._run(timer, hold_at=None if hold_at is None else there[nth - 1])

    def comes_due(self, group: int) -> None:
        """Move the clock to the end of the timer *group*'s sleep, and let it come due.

        A test that needs an expiry then asserts what is left of the tree.
        """
        clock = daemon.clock
        assert isinstance(clock, VirtualClock), "the test did not install the clock"
        clock.now = max(clock.now, self.ends_at(group))
        self.fire(group)

    def sleep_of(self, group: int) -> int:
        """Return how many seconds the timer *group* sleeps."""
        [sleep] = [p for p in self.procs if p.group == group and p.pid != group]
        return int(sleep.args.removeprefix("sleep "))

    def ends_at(self, group: int) -> float:
        """Return when the timer *group* comes due."""
        [shell] = [p for p in self.procs if p.pid == group]
        return shell.started + self.sleep_of(group)

    def alive(self) -> list[int]:
        """Return the groups that still have a process."""
        return sorted({p.group for p in self.procs})

    def stopped(self, group: int) -> bool:
        """Whether *group* has a stopped process."""
        return any(p.stat == "T" for p in self.procs if p.group == group)

    def running(self) -> list[int]:
        """Return the groups that have a process, none of them stopped."""
        return [group for group in self.alive() if not self.stopped(group)]

    def signalled(self, group: int) -> bool:
        """Whether any signal was ever addressed to *group*."""
        return any(f"-{group}" in line.split() for line in self.signals)

    # -- the host's side ------------------------------------------------------

    async def play(self, command: str, answer: Callable[[], CommandResult]) -> CommandResult:
        """Run one host command: the hooks before it, *answer*, the hooks after it.

        The loop turns once on either side, so a hook that cancels a task
        lands before the command took effect, or after it did.
        """
        self.count += 1
        nth = self.count
        for other in [one for one in self.others if one[0] in command]:
            self.others.remove(other)
            await other[1]()
        self._hooks(self.before, command)
        self.before_nth.pop(nth, lambda: None)()
        await asyncio.sleep(0)
        self._reach()
        result = answer()
        if self.lost is not None and self.lost in command:
            # What a shell session returns when it died in the middle of a command.
            self.lost = None
            result = CommandResult(
                status=Status.Error, output="connection lost", command=command, retcode=-1
            )
        self._hooks(self.after, command)
        self.after_nth.pop(nth, lambda: None)()
        await asyncio.sleep(0)
        self._reach()  # the host may have gone before its reply was read
        return result

    def answer(self, command: str) -> CommandResult | None:
        """Return the answer to a command about timers; ``None`` for any other command."""
        if command == IMPAIR_PS_COMMAND:
            return _ok(command, PS_FAILED if self.ps_fails else self._scan())
        if command == group_listing():
            self._tick()
            return _ok(command, PS_FAILED if self.ps_fails else self._groups())
        kill = _KILL_RE.match(command)
        if kill is not None:
            return self._kill(command, kill["signal"], [int(g[1:]) for g in kill["groups"].split()])
        if "exec -a" in command:
            self._launch(command)
            return _ok(command)
        return None

    def _reach(self) -> None:
        if self.down:
            raise ConnectionError("the host went away")

    @staticmethod
    def _hooks(hooks: list[_Hook], command: str) -> None:
        for hook in [h for h in hooks if h.text in command]:
            hooks.remove(hook)
            hook.action()

    def _scan(self) -> str:
        return "".join(
            f"{p.pid:>7} {p.etime():>8} {p.args}\n"
            for p in self.procs
            if " otto-impair:" in f" {p.args}"
        )

    def _groups(self) -> str:
        """List every process, and like the real one always the ``ps`` itself."""
        own = Proc(_PS_PID, _PS_PID, group_listing().split("||")[0].removeprefix("{ ").strip(), "R")
        procs = [*self.procs, own]
        return "".join(f"{p.pid:>7} {p.group:>7} {p.stat:<4} {p.args}\n" for p in procs)

    def _start(self, leader: int, child: int, args: str, *, hidden: bool = False) -> None:
        sleep, _and, script = args.split(" -c ", 1)[1].partition(" && ")
        pair = (Proc(leader, leader, args), Proc(child, leader, sleep))
        self._timers[leader] = _Timer(leader, clear_steps(script) if script else [])
        if hidden:
            self._hidden.append(pair)
        else:
            self.procs += pair

    def _launch(self, command: str) -> None:
        """Start the timer a launch line describes, as ``exec -a`` leaves it."""
        words = shlex.split(command)
        if "_" not in words:
            words = shlex.split(words[2])
        at = words.index("_")
        sentinel, _bash, dash_c, script = words[at + 1 : at + 5]
        pid, self._next_pid = self._next_pid, self._next_pid + 2
        self._start(pid, pid + 1, f"{sentinel} {dash_c} {script}", hidden=self.launch_hidden != 0)

    def _tick(self) -> None:
        """One listing goes by: a slow stop, a slow clear and a slow launch get on."""
        for group in [g for g in self.uneven if self.stopped(g)]:
            self.uneven[group] -= 1
            if self.uneven[group] <= 0:
                del self.uneven[group]
                self._set_stat(group, "T")
        for group in [g for g, left in self.lag.items() if left >= 0]:
            timer = self._timers.get(group)
            if timer is None or self.stopped(group) or not (timer.due or timer.hold):
                continue
            self.lag[group] -= 1
            if self.lag[group] < 0:
                self._run(timer)
        if self._hidden:
            self.launch_hidden -= 1
            if self.launch_hidden == 0:
                self.show_launched()

    def show_launched(self) -> None:
        """List every launched timer that was hidden so far."""
        for pair in self._hidden:
            self.procs += pair
        self._hidden.clear()

    def _kill(self, command: str, signal: str, groups: list[int]) -> CommandResult:
        self.signals.append(command)
        if signal in self.refused:
            return CommandResult(status=Status.Failed, output="", command=command, retcode=1)
        there = self.alive()
        for group in groups:
            if group in there and group not in self.deaf.get(signal, set()):
                self._signal(signal, group)
        gone = [group for group in groups if group not in there]
        if gone:
            said = f"kill: sending signal to -{gone[0]} failed: No such process"
            return CommandResult(status=Status.Failed, output=said, command=command, retcode=1)
        return _ok(command)

    def _signal(self, signal: str, group: int) -> None:
        if signal == "KILL":
            self.end(group)
            return
        self._set_stat(group, "T" if signal == "STOP" else "S")
        timer = self._timers.get(group)
        if signal == "CONT" and timer is not None and (timer.due or timer.hold):
            if self.lag.get(group, -1) >= 0:
                return
            self._run(timer)

    def _set_stat(self, group: int, stat: str) -> None:
        for proc in self.procs:
            if proc.group == group and (proc.pid == group or group not in self.uneven):
                proc.stat = stat

    def _run(self, timer: _Timer, *, hold_at: int | None = None) -> None:
        """Run *timer*'s clear from where it is, to its end or to just before *hold_at*."""
        timer.hold = False
        while timer.step < len(timer.steps):
            command = timer.steps[timer.step]
            if timer.step == hold_at:
                timer.hold = True
                doing = read_in(command) or command.removeprefix("if ! ").partition(" | ")[0]
                self._child(timer.group, doing)
                return
            timer.step += 1
            if command.startswith("if "):
                if not self.leafless(command):
                    break
                continue
            if not command.startswith(_LOOKS):
                self.cleared.append(command)
            self.clearing = timer.group
            if not self.clear(command):
                break
        self.end(timer.group)

    def _child(self, group: int, args: str) -> None:
        self.procs = [p for p in self.procs if p.group != group or p.pid == group]
        self.procs.append(Proc(group + _CHILD + 1, group, args))

    def end(self, group: int) -> None:
        """Take *group* off the host, whatever it was doing."""
        self.procs = [p for p in self.procs if p.group != group]
        self._timers.pop(group, None)


def _ok(command: str, output: str = "") -> CommandResult:
    return CommandResult(status=Status.Success, output=output, command=command)


@dataclass
class TimerHost:
    """A host with timers and no interface: what :mod:`otto.link.timers` alone needs."""

    id: str = "test1"
    current_user: str = "vagrant"
    timers: TimerTable = field(default_factory=TimerTable)
    commands: list[str] = field(default_factory=list)

    def _answer(self, command: str) -> CommandResult:
        found = self.timers.answer(command)
        assert found is not None, f"unexpected command {command!r}"
        return found

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        self.commands.append(cmd)
        return await self.timers.play(cmd, lambda: self._answer(cmd))

    async def run(self, cmd: str, sudo: bool = False, **_: object) -> Results:
        self.commands.append(cmd)
        return Results.collect(items=[await self.timers.play(cmd, lambda: self._answer(cmd))])
