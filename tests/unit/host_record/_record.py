"""What a call asked of the outside world, as named steps, and the file a scenario's record is.

A step is one thing a double was asked ("connected over ssh as alice", "typed
`su - bob`"). Its name comes from a closed set, :data:`STEP_NAMES`, which each
module that records steps extends with :func:`register_steps` from a function
it is told to run, never at import.

Random parts (markers, ``sudo`` prompt nonces, staging names, ports, object
addresses) are replaced on entry by ``<R0>``, ``<R1>``... in the order each
channel first shows them within a call, and every named secret by
``<cred:NAME>``, so two runs write the same bytes and no record holds a
password.
"""

import hashlib
import json
import re
from collections.abc import Iterable
from typing import Any

from otto.host.session import _APP_SHELL_PREFIX

from ._ledger import HarnessFault, Ledger

STEP_NAMES: frozenset[str] = frozenset()
"""Every step name a recorder accepts."""


def register_steps(*names: str) -> None:
    """Add *names* to :data:`STEP_NAMES`."""
    global STEP_NAMES  # noqa: PLW0603 -- the one closed set, grown by its owners
    STEP_NAMES = STEP_NAMES | frozenset(names)


PUT = "put"
"""A carriage's direction: the bytes are written on the host."""
GET = "get"
"""A carriage's direction: the bytes are read from the host."""


def carries(path: str, direction: str) -> dict[str, dict[str, str]]:
    """The one shape of a carriage step's payload: ``carries: {path, direction}``, the path as
    the double knows it and :data:`PUT` or :data:`GET`. Only a step that carries states it."""
    if direction not in (PUT, GET):
        raise ValueError(f"a carriage goes {PUT!r} or {GET!r}, not {direction!r}")
    return {"carries": {"path": path, "direction": direction}}


def register_core_steps() -> None:
    """The steps the core's doubles and shell model record."""
    register_steps(
        "ssh-connect",
        "ssh-refused",
        "ssh-close",
        "channel-open",
        "opened-with",
        "channel-close",
        "channel-write-refused",
        "channel-signal",
        "channel-exit",
        "handshake",
        "resync",
        "typed",
        "ran",
        "prompt",
        "prompt-answered",
        "switched",
        "switch-refused",
        "returned",
        "userland-probe",
        "userland-probed",
        "ended-in-foreground",
        "ended-while-asking",
        "call-ended-in-frame",
        "program-started",
        "program-command",
        "program-quit",
    )


SYMBOL_PATTERNS: list[re.Pattern[str]] = [
    re.compile(re.escape(_APP_SHELL_PREFIX) + r"[a-z0-9_]+?_[0-9a-f]{6}__"),
    re.compile(r"__OTTO_[A-Za-z0-9]+(?=_)"),
    re.compile(r"otto-sudo-[A-Za-z0-9]+"),
    re.compile(r"(?<![0-9A-Za-z])0x[0-9a-fA-F]{6,}(?![0-9A-Za-z])"),
    re.compile(r"(?<![0-9a-f])[0-9a-f]{16,64}(?![0-9a-f])"),
]
"""Random parts, replaced by symbols. One pattern per kind of random name.

The first is the session an ``AppShell`` names for itself: the product's prefix,
its class name, six hex of a uuid (``otto.host.app_shell``).
"""


NOTE_NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
"""What a note's name may be."""


class _Symbols:
    """One call's symbols, numbered in first-seen order."""

    def __init__(self) -> None:
        self.seen: dict[str, str] = {}

    def sub(self, text: str) -> str:
        for pattern in SYMBOL_PATTERNS:
            text = pattern.sub(self._symbol, text)
        return text

    def _symbol(self, match: re.Match[str]) -> str:
        token = match.group(0)
        if token not in self.seen:
            self.seen[token] = f"<R{len(self.seen)}>"
        return self.seen[token]


class Recorder:
    """The steps (outside) and notes (internal) of one call."""

    def __init__(self, ledger: Ledger) -> None:
        self.ledger = ledger
        self.outside: list[dict[str, Any]] = []
        self.internal: list[dict[str, Any]] = []
        self.ran: list[dict[str, Any]] = []
        """Each command the shell model ran, in order, with who it ran as."""
        self.shells: list[Any] = []
        """Every shell model of the call, so its end can see a frame still open."""
        self._secrets: dict[str, str] = {}
        self._given: dict[str, str] = {}

    def name_secret(self, secret: str, credential: str, *, given: str = "lab") -> None:
        """Write *secret* as ``<cred:credential>`` wherever it would appear.

        *given*: who hands otto the secret when no credential holds it (``"lab"``: the
        world's own; ``"call"``); read by ``_generate.password_facts``.
        """
        if secret in self._secrets and self._secrets[secret] != credential:
            raise self.ledger.fault(
                "secrets", f"one password named both {self._secrets[secret]!r} and {credential!r}"
            )
        self._secrets[secret] = credential
        self._given[secret] = given

    def secret_named(self, name: str) -> tuple[str, str] | None:
        """The secret now named *name* and who gave it, or ``None`` (``"unnamed"``)."""
        for secret, credential in self._secrets.items():
            if credential == name:
                return secret, self._given[secret]
        return None

    def credential_of(self, secret: str | None) -> str | None:
        """The name of the credential *secret* is, ``"unnamed"`` for one never named."""
        if secret is None:
            return None
        return self._secrets.get(secret, "unnamed")

    def clean(self, value: object) -> Any:
        """*value* as plain data with every named secret written ``<cred:NAME>``.

        Random parts stay as they are until :func:`symbolised` numbers them
        over the whole finished call.
        """
        if isinstance(value, str):
            for secret in sorted(self._secrets, key=len, reverse=True):
                value = value.replace(secret, f"<cred:{self._secrets[secret]}>")
            return value
        if isinstance(value, (list, tuple)):
            return [self.clean(item) for item in value]
        if isinstance(value, dict):
            return {k: self.clean(v) for k, v in value.items()}
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return self.clean(repr(value))

    def frames_left_open(self) -> None:
        """Record each open channel whose framed command is still running as the call ends.

        Not a fault: otto returned with a program still in a frame's
        foreground (or still asking), and the record says so.
        """
        for shell in self.shells:
            if shell.mark_left_open():
                self.step("call-ended-in-frame", channel=shell.channel, **{"as": shell.user})

    def step(self, name: str, /, *, channel: str, **fields: object) -> dict[str, Any]:
        """Record that a double was asked *name* on *channel*; the row, for a double that
        learns what it carried only after (an ftp data connection, :meth:`carried`)."""
        if name not in STEP_NAMES:
            raise self.ledger.fault("recorder", f"unregistered step {name!r}")
        row = {"step": name, "channel": channel}
        row.update(self.clean(fields))
        self.outside.append(row)
        return row

    def carried(self, row: dict[str, Any], path: str, direction: str) -> None:
        """State on *row*, already recorded, what it carried (:func:`carries`), once."""
        if "carries" in row:
            raise self.ledger.fault("recorder", f"{row['step']} carried twice")
        row.update(self.clean(carries(path, direction)))

    def note(self, name: str, /, **fields: object) -> None:
        """Record *name* as seen inside otto, apart from the outside steps.

        *name* is kebab-case: it becomes part of an id (``note-<name>.<hash>``).
        """
        if not NOTE_NAME.fullmatch(name):
            raise self.ledger.fault("recorder", f"a note name must be kebab-case: {name!r}")
        row = {"note": name}
        row.update(self.clean(fields))
        self.internal.append(row)

    def mark(self) -> tuple[int, int, int]:
        """Where the steps, notes and commands run stand now, for :meth:`since`."""
        return len(self.outside), len(self.internal), len(self.ran)

    def ran_since(self, mark: tuple[int, int, int]) -> list[dict[str, Any]]:
        """The commands the shell model ran after *mark*."""
        return self.ran[mark[2] :]

    def since(self, mark: tuple[int, int, int]) -> tuple[list[dict], list[dict]]:
        """The steps and notes recorded after *mark*, the outside grouped per channel."""
        return per_channel(group_probes(self.outside[mark[0] :])), self.internal[mark[1] :]


def group_probes(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each run of userland probes on one channel as one user as a ``userland-probed`` step.

    A run ends at any other step on its channel or a probe as another user: probes after
    a switch are a run of their own, placed after the switch.
    """
    out: list[dict[str, Any]] = []
    folded: dict[str | None, dict[str, Any]] = {}
    for step in steps:
        channel = step.get("channel")
        if step["step"] != "userland-probe":
            folded.pop(channel, None)
            out.append(step)
            continue
        run = folded.get(channel)
        if run is None or run["as"] != step["as"]:
            run = {"step": "userland-probed", "channel": channel, "as": step["as"], "probes": 0}
            folded[channel] = run
            out.append(run)
        run["probes"] += 1
    return out


SYMBOL_ORDER = ("outside", "cleanup", "internal", "history", "outcome")
"""The order a finished call's parts are read in when its symbols are numbered."""


def symbolised(part: dict[str, Any]) -> dict[str, Any]:
    """*part* with every random name replaced, one symbol per name across the whole call.

    Numbered at the end, in :data:`SYMBOL_ORDER` and, within a part, in the
    canonical per-channel order of its steps and the sorted order of each
    step's keys, so interleaved channels give the same bytes.
    """
    symbols = _Symbols()

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return symbols.sub(value)
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, dict):
            return {key: walk(value[key]) for key in sorted(value)}
        return value

    keys = [k for k in SYMBOL_ORDER if k in part] + sorted(k for k in part if k not in SYMBOL_ORDER)
    return {key: walk(part[key]) for key in keys}


def _channel_key(channel: str) -> list[object]:
    """``c2.ch10`` after ``c2.ch9``: numbers compare as numbers."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", channel)]


def per_channel(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*steps* ordered by channel name, each channel's own order kept.

    By name, not by first appearance, so two channels that interleave
    differently on two runs give the same order.
    """
    return sorted(steps, key=lambda step: _channel_key(step["channel"]))


def _compact(value: object) -> str:
    """*value* as one line of JSON, keys sorted: what an id hashes and a record line holds."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_id(prefix: str, obj: object) -> str:
    """A short id that is the same for equal content on every run."""
    return prefix + hashlib.sha256(_compact(obj).encode()).hexdigest()[:10]


def step_id(step: dict[str, Any]) -> str:
    """A step's (or a note's) id in the shared steps table: its name, a dot, a content hash.

    ``ssh-connect.3fa9c1d2``; a note's is ``note-<name>.<hash>``. So a list of
    ids reads as the order of what happened.
    """
    name = step["step"] if "step" in step else f"note-{step['note']}"
    return f"{name}.{hashlib.sha256(_compact(step).encode()).hexdigest()[:8]}"


SEQUENCE_PARTS = ("outside", "cleanup", "internal")
"""The parts of a call that are lists of steps or notes, stored as sequence ids."""


def record_file(scenario: dict[str, Any], calls: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """The record of one scenario, each fact stored once.

    * ``steps``: every step and note the scenario's calls hold, by
      :func:`step_id`; on disk this part goes to the shared steps table.
    * ``sequences``: each distinct list of step ids, by id (``q...``).
    * ``outcomes``: each distinct outcome, by id (``o...``).
    * ``calls``: one row per call; in each of its ``live`` and ``dry`` parts
      ``outside``, ``cleanup`` and ``internal`` are sequence ids and
      ``outcome`` an outcome id. ``history`` stays inline.
    """
    steps: dict[str, dict[str, Any]] = {}
    sequences: dict[str, list[str]] = {}
    outcomes: dict[str, dict[str, Any]] = {}

    def sequence(rows: list[dict[str, Any]]) -> str:
        ids = []
        for row in rows:
            key = step_id(row)
            if key in steps and steps[key] != row:
                raise HarnessFault(f"step id {key} names two different steps")
            steps[key] = row
            ids.append(key)
        key = content_id("q", ids)
        if sequences.setdefault(key, ids) != ids:
            raise HarnessFault(f"sequence id {key} names two different sequences")
        return key

    stored = []
    for given in calls:
        call = dict(given)
        for run in ("live", "dry"):
            if call.get(run) is None:
                continue
            part = dict(call[run])
            for key in SEQUENCE_PARTS:
                if key in part:
                    part[key] = sequence(part[key])
            outcome_key = content_id("o", part["outcome"])
            if outcomes.setdefault(outcome_key, part["outcome"]) != part["outcome"]:
                raise HarnessFault(f"outcome id {outcome_key} names two different outcomes")
            part["outcome"] = outcome_key
            call[run] = part
        stored.append(call)
    return {
        "scenario": scenario,
        "steps": steps,
        "sequences": sequences,
        "outcomes": outcomes,
        "calls": stored,
    }


def key_of(call_id: str, backend: str | None) -> str:
    """The one spelling of a row's key: the call id, with ``@<backend>`` for a per-backend call."""
    return call_id if backend is None else f"{call_id}@{backend}"


def row_key(row: dict[str, Any]) -> str:
    """A row's key in its record (:func:`key_of`)."""
    return key_of(row["id"], row.get("backend"))


def outcome_of(
    record: dict[str, Any], call_id: str, run: str = "live", backend: str | None = None
) -> dict[str, Any]:
    """The outcome of *call_id*'s *run* (on *backend*, for a per-backend call) in *record*."""
    key = key_of(call_id, backend)
    row = next(c for c in record["calls"] if row_key(c) == key)
    return record["outcomes"][row[run]["outcome"]]


def canonical(obj: dict[str, Any]) -> str:
    """*obj* as the record's files hold it: the one serialiser of the record.

    One entry of each top-level table (a step, a sequence, an outcome, a call
    row) per line, each a compact line with sorted keys, and a trailing newline.
    Valid JSON for plain ``json.load``, byte-stable, and a change to one step or
    call is a one-line diff.
    """
    compact = _compact

    out = ["{"]
    keys = sorted(obj)
    for n, key in enumerate(keys):
        value = obj[key]
        tail = "," if n < len(keys) - 1 else ""
        if isinstance(value, dict) and value:
            out.append(f"{compact(key)}: {{")
            entries = sorted(value)
            out.extend(
                f"{compact(k)}: {compact(value[k])}{',' if m < len(entries) - 1 else ''}"
                for m, k in enumerate(entries)
            )
            out.append("}" + tail)
        elif isinstance(value, list) and value:
            out.append(f"{compact(key)}: [")
            out.extend(
                f"{compact(v)}{',' if m < len(value) - 1 else ''}" for m, v in enumerate(value)
            )
            out.append("]" + tail)
        else:
            out.append(f"{compact(key)}: {compact(value)}{tail}")
    out.append("}")
    return "\n".join(out) + "\n"
