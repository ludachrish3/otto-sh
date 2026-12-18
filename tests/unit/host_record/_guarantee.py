"""The record read against the guarantee for a named user: the calls that break it today.

A pure reading of one scenario's record (:func:`reading_of`). Every row is read once per
run (live, and dry where the row has one) and gets exactly one verdict:

* **break**: the record shows otto doing what the guarantee rules out; one :class:`Break`
  per kind found (a key of :data:`BREAKS`), the row counted once;
* **open**: root's result for a ``put`` onto a file that exists, left for the maintainer;
* **undecided**: the record cannot decide a clause the row needs, with the reason;
* **met**: every clause the row reaches holds, with what showed it.

It reads only what the record holds: the steps (who each ran as, what was typed), the
outcome, the scenario's facts (``users``, ``term``, ``elevation``) and each kind's facts
(``creds``: the protocols a credential of that account is declared for; ``via``: a chain's
accounts; ``accepts``: whether the world lets the account in, per protocol and for ``su``;
``login``: the host's login). A clause that needs a fact the record leaves out (container
kinds, the custom proxy's ``su``) is undecided with that reason.

A refused outcome, live or dry, is read through ``_classify``'s entry for it. Every rule
that reads otto's own words is in :data:`TEXT_RULES`, and every rule that reads text a
step holds is in :data:`STEP_TEXT`: a test fails when one of them matches no row, so a
reworded message is a red test naming the rule.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import _classify, _outcome
from ._breaks import (
    AWAITING_AN_ENDING,
    BASELINE,
    BREAKS,
    BY_MEANS,
    BY_TODAY,
    BY_USERS,
    CARRIAGE_STEPS,
    CHANGE_KINDS,
    CHANNEL_ACCOUNT,
    DEFAULT_DEST_DIR,
    DRY,
    END_ORDER,
    ENDINGS_AWAITING_A_RULING,
    ENDS,
    HANDLE_VERBS,
    KIND_ENDS,
    LIVE,
    MISSING_MEANS,
    NAMED,
    NATIVE_CARRIERS,
    NEW_WORK_STEPS,
    NOTHING_CHECKED,
    ON_A_HANDLE,
    OPEN_TOO,
    OPENING_STEPS,
    OUTSIDE_MOUNT,
    REFUSED_CREDENTIAL,
    RELATIVE,
    REOPENING_STEPS,
    ROOT,
    STEP_TEXT,
    TEXT_RULES,
    TRANSFER_VERBS,
    UNSEEN_PARTS,
    Break,
    BreakEntry,
    Met,
    NotApplicable,
    Open,
    Reading,
    Undecided,
    ends_of,
    kind_of_change,
    on_handle,
    options_of,
    part_of,
    relative_of,
)
from ._ledger import HarnessFault
from ._record import row_key

__all__ = [
    "AWAITING_AN_ENDING",
    "BASELINE",
    "BREAKS",
    "CARRIAGE_STEPS",
    "CHANGE_KINDS",
    "CHANNEL_ACCOUNT",
    "DEFAULT_DEST_DIR",
    "DRY",
    "ENDINGS_AWAITING_A_RULING",
    "ENDS",
    "END_ORDER",
    "HANDLE_VERBS",
    "KIND_ENDS",
    "LIVE",
    "MISSING_MEANS",
    "NAMED",
    "NATIVE_CARRIERS",
    "NEW_WORK_STEPS",
    "NOTHING_CHECKED",
    "ON_A_HANDLE",
    "OPENING_STEPS",
    "OPEN_TOO",
    "OUTSIDE_MOUNT",
    "REFUSED_CREDENTIAL",
    "RELATIVE",
    "REOPENING_STEPS",
    "ROOT",
    "STEP_TEXT",
    "TEXT_RULES",
    "TRANSFER_VERBS",
    "UNSEEN_PARTS",
    "Break",
    "BreakEntry",
    "Carriage",
    "Met",
    "Moment",
    "NotApplicable",
    "Open",
    "Reading",
    "Undecided",
    "breaks_of",
    "ends_of",
    "history_steps",
    "kind_of_change",
    "on_handle",
    "options_of",
    "part_of",
    "reading_of",
    "relative_of",
]
"""The reading's public names, the tables' among them (from :mod:`._breaks`)."""

# -- the scenario's and the call's facts ----------------------------------------------------


@dataclass(frozen=True)
class Moment:
    """One step of a walk (:meth:`_Reader.walk`)."""

    step: dict[str, Any]
    before: str | None
    """The account the step's channel was at before it; ``None`` where nothing said so yet."""
    target: str | None
    """The account the step switches to (made, refused or typed), if any."""
    took: bool
    """The switch took: a ``switched`` step, or a typed one a ``switched`` follows."""
    after: str | None = None
    """The account the step leaves its channel at (``CHANNEL_ACCOUNT``), ``None`` where it
    says nothing of it."""


@dataclass(frozen=True)
class Carriage:
    """One step that carries a payload (:meth:`_Reader.carriage`)."""

    step: dict[str, Any]
    direction: str
    """``put`` or ``get``."""
    account: str | None
    """Who carried it; ``None`` where the record does not say."""
    path: str


@dataclass(frozen=True)
class _User:
    account: str | None
    facts: dict[str, Any]
    """The kind's facts as the record states them; empty where it states none."""


@dataclass(frozen=True)
class _Call:
    key: str
    verb: str
    varied: str
    user: _User
    """Who the work is for."""
    named: str
    """``call``, ``block``, ``class`` or ``none``."""
    supplied: bool
    """The caller gave a password (to the verb or to the block)."""
    on_handle: bool
    """The call is on a handle the caller holds (a named session, a borrowed application shell)."""


class _Reader:
    def __init__(self, record: dict[str, Any], steps: dict[str, Any]) -> None:
        self.record = record
        self.steps = steps
        about = record["scenario"]
        self.id = about["id"]
        self.family = about["family"]
        self.term = about.get("term")
        self.users = about.get("users", True)
        self.elevation = about.get("elevation")
        self.kinds = {k["kind"]: k for k in about["kinds"]}
        login = next((k for k in about["kinds"] if k.get("login")), None)
        self.login = _User(login["account"], login) if login else _User(None, {})
        cls = next(
            (k for k in about["kinds"] if k["variant"] == "base" and k["account"] is not None), None
        )
        self.class_user = _User(cls["account"], cls) if cls else _User(None, {})
        root = next(
            (k for k in about["kinds"] if k["account"] == ROOT and k["variant"] == "base"), None
        )
        self.root = _User(ROOT, root or {})
        self.out = Reading()
        self.by_key = {self.key(row): row for row in record["calls"]}

    # -- small reads ----------------------------------------------------------------------

    @staticmethod
    def key(row: dict[str, Any]) -> str:
        return row_key(row)

    def outside(self, part: Any) -> list[dict[str, Any]]:
        if not part or "outside" not in part:
            return []
        return [self.steps[i] for i in self.record["sequences"][part["outside"]]]

    def user_named(self, account: str) -> _User:
        """The base kind for *account*, as the scenario declares it."""
        facts = next(
            (
                k
                for k in self.record["scenario"]["kinds"]
                if k["account"] == account and k["variant"] == "base"
            ),
            None,
        )
        if facts is None:
            raise HarnessFault(f"{self.id}: a switch to {account!r}, whom no kind declares")
        return _User(account, facts)

    def user_of(self, kind: str | None) -> _User:
        if kind is None or kind not in self.kinds:
            return _User(None, {})
        facts = self.kinds[kind]
        return _User(facts["account"], facts)

    def call(self, row: dict[str, Any]) -> _Call:
        """The call's facts, whom its work is for read from the row's own ``for``."""
        about = row["for"]
        named = NAMED.get(about["named"], "call")
        if about["named"] == "none" and about["block"] is not None:
            named = "block"
        account = about["user"]
        if row["kind"] is not None and named == "call":
            user = self.user_of(row["kind"])
        else:
            user = self.account(account)
        return _Call(
            key=self.key(row),
            verb=row["verb"],
            varied=row["varied"],
            user=user,
            named=named,
            supplied=about["supplied"] is not None,
            on_handle=on_handle(row),
        )

    def account(self, account: str | None) -> _User:
        """*account*'s base kind as the scenario declares it; no facts where none is declared
        (a container's users, the host's login on a host that states none)."""
        facts = next(
            (
                k
                for k in self.record["scenario"]["kinds"]
                if k["account"] == account and k["variant"] == "base"
            ),
            {},
        )
        return _User(account, facts)

    def walk(self, seq: list[dict[str, Any]]) -> list[Moment]:
        """Each step of *seq* with the account its channel was at before it, the account it
        switches to (if any) and whether that switch took: the one walk over a sequence.

        A channel's account follows :data:`CHANNEL_ACCOUNT`. A typed switch took where a
        ``switched`` to its target
        follows on the same channel; a ``switched`` step took; a refused one did not."""
        at: dict[str, str] = {}
        out = []
        for n, step in enumerate(seq):
            channel = step["channel"]
            target = self.switch_target(step)
            took = False
            if step["step"] == "switched":
                took = True
            elif step["step"] == "typed" and target is not None:
                took = any(
                    s["step"] == "switched" and s["to"] == target and s["channel"] == channel
                    for s in seq[n + 1 :]
                )
            after = step.get("to") if step["step"] in ("switched", "returned") else None
            after = after or step.get("as")
            out.append(Moment(step, at.get(channel), target, took, after))
            if after is not None:
                at[channel] = after
        return out

    def left_as(self, seq: list[dict[str, Any]], channel: str) -> str | None:
        """The account *channel* was at when *seq* ended: what a later call reusing it finds."""
        at = None
        for moment in self.walk(seq):
            if moment.step["channel"] == channel and moment.after is not None:
                at = moment.after
        return at

    def switch_target(self, step: dict[str, Any]) -> str | None:
        """The account a step switches to (made, refused or typed as ``su - U``): one place."""
        if step["step"] in ("switched", "switch-refused"):
            return step["to"]
        if step["step"] == "typed":
            found = self.text("su-to", str(step.get("line") or step.get("command") or ""))
            return (found.group(1) or ROOT) if found else None  # a bare ``su -`` is root
        return None

    def carriage(self, seq: list[dict[str, Any]]) -> list[Carriage]:
        """Every step of *seq* that carries a payload, as the step's own ``carries`` states it,
        with the account that carried it: the one place carriage is read.

        The account is the step's own ``as``: a carriage that states none is a fault of the
        record, never guessed."""
        out = []
        for step in seq:
            carries = step.get("carries")
            if carries is None:
                continue
            if not step.get("as"):
                raise HarnessFault(f"{self.id}: a {step['step']} step carries with no account")
            out.append(Carriage(step, carries["direction"], step["as"], carries["path"]))
        return out

    def text(self, name: str, value: str) -> re.Match[str] | None:
        found = re.search(STEP_TEXT[name], value)
        if found:
            self.out.rules.add(name)
        return found

    def error_rule(self, error: dict[str, str]) -> str | None:
        for name, (part, text) in TEXT_RULES.items():
            value = error.get(part, "")
            if value == text if part == "type" else text in value:
                self.out.rules.add(name)
                return name
        return None

    # -- what the facts say about a user --------------------------------------------------

    def direct(self, user: _User) -> bool | None:
        """A credential of the user's is declared for the term with no chain; ``None``: unstated."""
        if "creds" not in user.facts or self.term is None:
            return None
        return self.term in user.facts["creds"] and not user.facts.get("via")

    def accepted(self, user: _User) -> bool | None:
        return user.facts.get("accepts", {}).get(self.term)

    def reaches_root(self) -> bool | None:
        """Whether the host's login can become root with what the lab declares and the world
        accepts, as the record's host facts state it; ``None`` where they do not.

        The one read of the fact. It is computed on the setup's base variant only: a kind
        whose own credential changes the answer (``root-credential-accepted`` on a host that
        can then reach root by ``su``) is not described by it, and no verdict reads it for
        such a kind's rows today. A verdict that comes to need it there must not use this."""
        fact = self.record["scenario"].get("reaches_root")
        return None if fact is None else bool(fact["can"])

    def root_fact(self, key: str) -> bool:
        """:meth:`reaches_root` where an ending needs it: an unstated fact is a fault, never
        read as "cannot"."""
        can = self.reaches_root()
        if can is None:
            raise HarnessFault(f"{key}: {ROOT_UNSTATED}, and its ending needs it")
        return can

    def elevation_fact(self, key: str) -> list[str]:
        """The scenario's ``elevation`` where a rule needs it: an unstated one is a fault,
        never read as "none". A rule that may meet a scenario stating none (a container)
        checks :attr:`elevation` for presence first."""
        if self.elevation is None:
            raise HarnessFault(f"{key}: the record states no elevation, and the rule needs it")
        return self.elevation

    def own_login(self, user: _User) -> bool:
        """*user* has a declared login of its own that the host accepts: a declared one whose
        acceptance the record leaves out is a fault, never read as refused."""
        if not self.direct(user):
            return False
        accepted = self.accepted(user)
        if accepted is None:
            raise HarnessFault(f"{user.account}: a declared login with no stated acceptance")
        return accepted

    def has_no_means(self, user: _User, supplied: bool) -> bool:
        """No means to *user* exists on this setup: no accepted login of its own, no chain, no
        password supplied with the call, no chain or credential of its own for ``su`` where
        the host has ``su``, and the login cannot reach root to switch to it."""
        if "creds" not in user.facts:
            return False  # the setup states no means for it (a container's users): not "none"
        if self.own_login(user) or supplied:
            return False
        su = "su" in self.elevation_fact(user.account)
        if su and (user.facts.get("via") or user.facts.get("accepts", {}).get("su")):
            return False  # a chain of su, or its own password for su, where su exists
        return not self.root_fact(user.account)

    def carrier_of(self, user: _User) -> str | None:
        """The account a native carrier (``scp``, ``sftp``) gets in as for *user*: the user
        where its own login is accepted, else the first account of the user's chain, else
        the first of the host's login's (a proxied login), else the login.

        A stated limit: where neither has a chain the design names the protocol's default
        account; the first account of the user's own chain stands in for it, and the two
        coincide in every scenario the record holds."""
        if self.own_login(user):
            return user.account
        if self.login.account is None:
            raise HarnessFault(f"{user.account}: the record states no login to carry as")
        chain = user.facts.get("via") or self.login.facts.get("via") or [self.login.account]
        return chain[0]

    def sudo_lets(self, user: _User) -> bool:
        """``sudo`` runs work as root for *user*: the scenario's ``elevation`` states the
        sudoers rule of the host's login alone, so it lets the login where sudo asks nothing,
        or asks and the login's own password is one ``sudo`` accepts.

        A stated limit: "only the login is in sudoers" is a fact of the stand-in world
        (its sudoers holds the login alone), not of the record. A per-account sudoers fact
        in the scenario's kinds (whether sudoers lets each account, and whether it asks)
        would replace it."""
        elevation = self.elevation_fact(user.account)
        if "passwords" not in self.record["scenario"]:
            raise HarnessFault(f"{user.account}: the record states no passwords for sudo")
        if user.account != self.login.account:
            return False
        if "sudo-no-password" in elevation:
            return True
        own = self.record["scenario"]["passwords"].values()
        return "sudo" in elevation and any(
            p.get("owner") == user.account
            and p.get("source") == "credential"
            and p.get("accepts", {}).get("sudo")
            for p in own
        )

    def no_credential(self, user: _User) -> bool:
        return "creds" in user.facts and self.term not in user.facts["creds"]

    # -- one row run --------------------------------------------------------------------

    def read(self) -> Reading:
        refused = [
            (_classify.entry_for(r, _classify.TABLE), r)
            for r in _classify.refusals_of(self.record, self.family)
        ]
        entries = {(r.row, r.run): e for e, r in refused}
        for row in self.record["calls"]:
            for run in (LIVE, DRY):
                part = row.get(run)
                if part is None:
                    continue
                _Verdict(self, self.call(row), run, part, entries.get((self.key(row), run))).judge()
        return self.out


class _Verdict:
    """One row run: its findings, then its one verdict."""

    def __init__(
        self,
        reader: _Reader,
        call: _Call,
        run: str,
        part: dict[str, Any],
        entry: "_classify.Entry | None",
    ) -> None:
        self.r = reader
        self.c = call
        self.run = run
        self.outcome = reader.record["outcomes"][part["outcome"]]
        self.status = self.outcome["outcome"]
        self.seq = reader.outside(part)
        self.entry = entry
        self.kinds: dict[str, str] = {}
        self.issues: dict[str, int | None] = {}
        self.not_applicable = ""
        self.open: str | None = None
        self.undecided: tuple[int, str] | None = None
        self.met = ""

    def brk(self, kind: str, evidence: str) -> None:
        self.kinds.setdefault(kind, evidence)

    def undecide(self, part: int, reason: str) -> None:
        if self.undecided is None:
            self.undecided = (part, reason)

    def judge(self) -> None:
        self.findings()
        r, c = self.r, self.c
        r.out.read += 1
        if (
            self.status == _outcome.COMPLETED
            and not (self.kinds or self.not_applicable)
            and self.open is None
            and self.undecided is None
        ):
            self.completed()
        if self.kinds:
            also = f"; and {OPEN_TOO}: {self.open}" if self.open is not None else ""
            awaits = self.awaits_a_ruling()
            ends = "" if awaits else self.ending()
            for kind, evidence in self.kinds.items():
                r.out.breaks.append(
                    Break(
                        r.id,
                        c.key,
                        self.run,
                        part_of(kind),
                        kind,
                        evidence + also,
                        self.status,
                        ends,
                        self.issues.get(kind, BREAKS.get(kind, BreakEntry("", 0)).issue),
                        awaits,
                    )
                )
        elif self.not_applicable:
            r.out.not_applicable.append(NotApplicable(r.id, c.key, self.run, self.not_applicable))
        elif self.open is not None:
            r.out.open.append(Open(r.id, c.key, self.run, self.open))
        elif self.undecided is not None:
            r.out.undecided.append(Undecided(r.id, c.key, self.run, *self.undecided))
        else:
            r.out.met.append(Met(r.id, c.key, self.run, self.met or self.status))

    def completed(self) -> None:
        """A completed call is met only on the outcome's own checks: each file is what was
        asked (its check agrees), each command's output agrees and it ran as the user the work
        is for. A mismatch no kind explains is undecided; no check at all is said so."""
        mismatch = self.mismatch()
        if mismatch is not None:
            self.undecide(5, f"completed, but the record's check says: {mismatch}")
        elif self.outcome.get("files") or self.ran():
            self.met = self.met or "completed, and the record's checks agree"
        else:
            self.met = ""
            self.undecide(5, NOTHING_CHECKED)

    def ran(self) -> list[dict[str, Any]]:
        entries = self.outcome.get("commands", []) + self.outcome.get("lines", [])
        return entries[:1] if self.c.verb == "login" else entries

    def mismatch(self) -> str | None:
        """The first check of the outcome that does not agree, in its own words."""
        for file in self.outcome.get("files", []):
            if file.get("check") != "agrees":
                return f"{file.get('path')}: {file.get('check')}"
        expected = ROOT if self.varies("sudo") else self.c.user.account
        for entry in self.ran():
            for field_ in ("status", "output"):
                if entry.get(field_) not in (None, "agrees"):
                    return f"{entry.get('command')!r}: {field_} {entry[field_]}"
            if self.r.users and expected is not None and entry.get("ran_as") != expected:
                return f"{entry.get('command')!r} ran as {entry.get('ran_as')}, not {expected}"
        return None

    @property
    def row(self) -> dict[str, Any]:
        return self.r.by_key[self.c.key]

    def options(self) -> set[str]:
        """The options the row varies, as its ``varied`` states them: the one reading of it."""
        return set(options_of(self.row))

    def varies(self, token: str) -> bool:
        return token in self.options()

    def ending(self) -> str:
        """How this row run ends once every break it shows is fixed: decided once.

        The row run's own facts first: a user whose own declared login the host refuses ends
        at that refusal; a put onto another account's file as a user other than root ends at
        the host's denial of the write; a missing means any kind found ends at a refusal
        naming it; a user to whom no means exists on this setup
        (:meth:`_Reader.has_no_means`) ends refused. Then each kind's own ending, the first
        in :data:`END_ORDER`."""
        r, c = self.r, self.c
        if not c.on_handle and r.direct(c.user) and r.accepted(c.user) is False:
            return "fails at the login"
        if r.users and c.named != "none" and r.has_no_means(c.user, c.supplied):
            return "refused"
        if (
            c.verb == "put"
            and self.row.get("backend") in NATIVE_CARRIERS
            and r.carrier_of(c.user) != c.user.account
            and not r.root_fact(c.key)
        ):
            return "refused"
        if self.varies("sudo") and r.elevation is not None:
            if any(
                s["step"] in ("sudo-refused", "switch-refused") and s.get("why") == "password"
                for s in self.today_seq()
            ):
                return "same result"
            if not r.elevation_fact(c.key) or not r.sudo_lets(self.elevating()):
                return "refused"
        if self.varies("onto-other") and c.user.account != ROOT:
            return "fails at the write"
        found = {self.kind_ending(kind) for kind in self.kinds}
        return next(end for end in END_ORDER if end in found)

    def elevating(self) -> _User:
        """Who elevates for a ``sudo`` row: the user by part 1 (the named user, else the
        login)."""
        return self.c.user if self.c.named != "none" else self.r.login

    def today_live(self) -> tuple[str, list[dict[str, Any]]]:
        """Today's status and steps the ending reads: a dry run contacts nothing, so a dry
        row run's ending is its live twin's, read from the live run."""
        if self.run == DRY and LIVE in self.row:
            part = self.row[LIVE]
            return self.r.record["outcomes"][part["outcome"]]["outcome"], self.r.outside(part)
        return self.status, self.seq

    def today_seq(self) -> list[dict[str, Any]]:
        return self.today_live()[1]

    def awaits_a_ruling(self) -> bool:
        """The ending of this row run waits on the maintainer: a ``login`` naming a user to
        whom no means exists where the host has ``su``, or an ftp transfer naming a user whose
        own ftp credential the host refuses."""
        r, c = self.r, self.c
        if r.direct(c.user) and r.accepted(c.user) is False:
            return False  # its own login is refused: it ends there under either ruling
        if (
            c.verb == "login"
            and c.named == "call"
            and r.users
            and r.elevation is not None
            and "su" in r.elevation
            and r.has_no_means(c.user, c.supplied)
        ):
            return True
        return (
            self.row.get("backend") == "ftp"
            and c.named != "none"
            and "ftp" in c.user.facts.get("creds", [])
            and c.user.facts.get("accepts", {}).get("ftp") is False
        )

    def kind_ending(self, kind: str) -> str:
        """How this row run ends once *kind* is fixed, read alone."""
        r, c = self.r, self.c
        rule = KIND_ENDS.get(kind)
        if rule is None:
            raise HarnessFault(f"{c.key}: no ending for the kind {kind!r}")
        if rule in ENDS:
            return rule
        if rule.startswith(BY_TODAY):
            completed = self.today_live()[0] == _outcome.COMPLETED
            return rule.removeprefix(BY_TODAY + ": ") if completed else "works"
        if rule == BY_USERS:
            return "refused" if not r.users and c.named != "none" else "works"
        if rule == BY_MEANS:
            return "refused" if r.has_no_means(c.user, c.supplied) else "works"
        raise HarnessFault(f"{c.key}: the ending rule {rule!r} is not read")

    # -- findings ---------------------------------------------------------------------

    def findings(self) -> None:
        if self.status == _outcome.NO_SUCH_OPTION:
            self.not_applicable = "the verb has no such option"
            return
        if self.status == _outcome.HARNESS_FAULT:
            self.undecide(5, "a harness fault")
            return
        if self.status in (_outcome.DECLINED, _outcome.SETUP_DECLINED):
            self.not_applicable = "a dry run declined, contacting nothing"
            return
        if self.status == _outcome.ASKED:
            self.undecide(5, "a dry run asked the host: not a clause of the guarantee")
            return
        self.already_the_user()
        self.own_login()
        self.refused_login()
        if self.c.verb in TRANSFER_VERBS:
            self.transfer()
        else:
            self.command()
        if "error" in self.outcome:
            self.error(self.outcome["error"])
        elif self.status == _outcome.FAILED and self.open is None:
            self.failed()

    def failed(self) -> None:
        """A failed result with no error: met only where the record shows why it may fail."""
        files = self.outcome.get("files", [])
        if (
            self.varies("onto-other")
            and files
            and all(str(f.get("now", "")).startswith("unchanged") for f in files)
        ):
            self.met = "the host denied the final write and nothing changed"
        elif self.refused_credential():
            self.met = "the host refused a declared credential and the call ended there"
        elif self.missing_sudo_right() or self.supplied_password_unused():
            pass
        elif not self.r.users and self.unsupported_option():
            self.undecide(
                5,
                f"{AWAITING_A_RULING}: a failed result on an option this kind of host may not "
                "support, and no ruling says the option may fail there",
            )
        elif self.outcome.get("timed_out") and any(
            s["step"] in REFUSED_CREDENTIAL for s in self.seq
        ):
            # Reached only where no refusal is of an account the plan names, or the refused
            # account was reached after it: the call did not end at a refusal of its own, so
            # its hang is not the refused-credential kind's to read.
            self.undecide(
                2,
                "the host refused a credential, otto opened a fresh channel and the call hung "
                "until it timed out: a hang after a refusal leans toward the call not ending "
                "there, but the record does not show its end",
            )
        else:
            self.undecide(
                5,
                "a failed result with no error and no step showing the host refusing: the record "
                "does not show whether the guarantee supports the call",
            )

    def failed_switch(self) -> _User | None:
        """The user of the first ``su - X`` typed in this call that never became ``switched``
        on its channel: what failed first decides the kind, not the call's user."""
        for m in self.r.walk(self.seq):
            if m.step["step"] == "typed" and m.target is not None and not m.took:
                return (
                    self.c.user if m.target == self.c.user.account else self.r.user_named(m.target)
                )
        return None

    def unsupported_option(self) -> bool:
        """The row varies an option and no user: the maintainer's ruling on options applies."""
        options = self.options() - {ON_A_HANDLE, OUTSIDE_MOUNT}
        return bool(options - {BASELINE}) and self.c.named == "none"

    def missing_sudo_right(self) -> bool:
        """sudo said a means is missing (``MISSING_MEANS``) and otto did not say so: a break."""
        why = next(
            (
                s["why"]
                for s in self.seq
                if s["step"] == "sudo-refused" and s.get("why") in MISSING_MEANS
            ),
            None,
        )
        if why is None:
            return False
        self.brk("sudo-right-missing-not-told-from-a-wrong-password", f"sudo refused: {why}")
        return True

    def supplied_password_unused(self) -> bool:
        """Inside a block given a password whose own switch took, a later ``su - U`` was typed
        and not answered after it was typed: the block's password did not reach that operation.

        Where the block's own switch never took (no ``switched`` to U on the channel it was
        first typed on), this is never the finding: that is the missing-means or refused path."""
        c = self.c
        if c.named != "block" or not c.supplied:
            return False
        user = c.user.account
        moments = self.r.walk(self.seq)
        typed = [
            (n, m.step)
            for n, m in enumerate(moments)
            if m.step["step"] == "typed" and m.target == user
        ]
        if not typed or not moments[typed[0][0]].took:
            return False
        for n, step in typed:
            answered = False
            for later in self.seq[n + 1 :]:
                if later["channel"] != step["channel"]:
                    continue
                if later["step"] == "typed":
                    break
                if later["step"] in ("prompt-answered", "switched"):
                    answered = True
                    break
            if not answered:
                self.brk(
                    "as-user-password-not-used-by-every-operation",
                    f"su - {user} typed on {step['channel']} and not answered after it",
                )
                return True
        return False

    def refused_credential(self) -> bool:
        """The host refused a credential for the account the plan names, and nothing after it
        reaches that account another way. Where the call did not end there, that is read too
        (:meth:`refusal_not_ended`)."""
        self.refusal_not_ended()
        return self.unreached_refusal() is not None

    def unreached_refusal(
        self, *, switch_only: bool = False
    ) -> "tuple[dict[str, Any], list[dict[str, Any]]] | None":
        """The first refusal of a credential the plan names that the call does not get past,
        with the steps after it (only a refused switch where *switch_only*); ``None`` where
        there is none."""

        def eligible(step: dict[str, Any]) -> bool:
            if switch_only and step["step"] == "ssh-refused":
                return False
            return self.refuses_the_plan(step)

        at = first_unreached_refusal(self.r, self.seq, eligible)
        return None if at is None else (self.seq[at], self.seq[at + 1 :])

    def refusal_not_ended(self) -> None:
        """A failed call whose sudo or su credential was refused did not end at the refusal:
        it timed out or started new work. Read on its own, whatever else the row shows; a
        refused login is not read here (it has its own kind)."""
        found = self.unreached_refusal(switch_only=True)
        if found is not None:
            self.waited_after_refusal(*found)

    def refuses_the_plan(self, step: dict[str, Any]) -> bool:
        """*step* is the host refusing a credential for an account the call's plan names."""
        if step["step"] not in REFUSED_CREDENTIAL:
            return False
        why = REFUSED_CREDENTIAL[step["step"]]
        if why is not None and step.get("why") != why:
            return False
        if step["step"] == "ssh-refused":
            return step["account"] == self.c.user.account
        plan = {self.c.user.account} | ({ROOT} if self.varies("sudo") else set())
        return step["step"] != "switch-refused" or step["to"] in plan

    def waited_after_refusal(self, refused: dict[str, Any], after: list[dict[str, Any]]) -> None:
        """After *refused*, the call timed out or started new work: each found on its own."""
        found = []
        if self.outcome.get("timed_out"):
            found.append("the call timed out")
        work = [
            s["step"]
            for i, s in enumerate(after)
            if s["step"] in NEW_WORK_STEPS or (s["step"] == "typed" and not unwinds(after, i))
        ]
        if work:
            found.append(f"then {', '.join(dict.fromkeys(work))}")
        if found:
            self.brk(
                "refused-credential-waits-for-the-timeout",
                f"{refused['step']} ({refused.get('why', 'refused')}) on {refused['channel']}; "
                + "; ".join(found),
            )

    def already_the_user(self) -> None:
        """Work to become the account the session already is."""
        for m in self.r.walk(self.seq):
            if m.target is not None and m.before == m.target:
                self.brk(
                    "switches-to-the-user-it-already-is",
                    f"{m.step['step']} to {m.target} on {m.step['channel']}, already {m.target}",
                )
                return

    def own_login(self) -> None:
        """A user whose own credential the server accepts is logged in as.

        One question of the steps: did the work run on a connection opened as U (in this call
        or reused from the pool), with no switch to U typed or made on another account's channel
        before it. Inside ``as_user()`` this holds for every verb the block carries. That no
        login as U appears in the call's own steps is no evidence by itself: a pooled login is
        reused without one."""
        c = self.c
        block = c.named == "block"
        if (
            c.on_handle
            or self.run == DRY
            or not self.seq
            or not (
                block
                or (c.named == "call" and c.verb in ("run", "exec", "app_shell", "put", "get"))
            )
        ):
            return
        direct, accepted = self.r.direct(c.user), self.r.accepted(c.user)
        if not direct or not accepted:
            return
        user = c.user.account
        if self.r.term == "console":
            if any(self.r.switch_target(s) == user for s in self.seq):
                self.met = (
                    "a console line serves one client and otto's own session holds it: a "
                    "transition on that line is the way in"
                )
            else:
                self.met = "on a console the work ran on otto's own line, with no switch"
            return
        found = self.switch_elsewhere(self.seq, user)
        if found is not None:
            self.brk(
                "switch-typed-where-the-user-can-log-in",
                f"a switch to {user} on {found[1]}'s channel {found[0]}",
            )
            return
        reused = self.reused_channels()
        if not reused:
            return
        if not any(s.get("as") == user for s in self.seq if s["channel"] in reused):
            return
        for key, steps in history_steps(self.r.record, self.r.steps, self.r.by_key[c.key]):
            found = self.switch_elsewhere(steps, user)
            if found is not None and self.r.left_as(steps, found[0]) == user:
                self.brk(
                    "switch-typed-where-the-user-can-log-in",
                    f"the pooled session this call reused as {user} was left by {key}, which "
                    f"switched to {user} on {found[1]}'s channel",
                )
                return

    def switch_elsewhere(
        self, seq: list[dict[str, Any]], user: str | None
    ) -> tuple[str, str] | None:
        """``(channel, account)`` where a switch to *user* was typed or made on a channel held by
        another account, in *seq*; ``None`` if none was: the one place this is decided."""
        for m in self.r.walk(seq):
            if (
                m.step["step"] != "switch-refused"
                and m.target == user
                and m.before not in (None, user)
            ):
                return m.step["channel"], m.before
        return None

    def reused_channels(self) -> set[str]:
        """Channels the work used that this call did not open: a pooled session reused."""
        opened = {s["channel"] for s in self.seq if s["step"] in OPENING_STEPS}
        return {
            s["channel"]
            for s in self.seq
            if "as" in s and s["channel"] not in opened and s["channel"].split(".")[0] not in opened
        }

    def refused_login(self) -> None:
        """It fails closed: a declared login the server refuses ends the call."""
        c = self.c
        if self.run == DRY or c.on_handle or c.verb == "login":
            return
        if not (self.r.direct(c.user) and self.r.accepted(c.user) is False):
            return
        refused = next(
            (
                n
                for n, s in enumerate(self.seq)
                if s["step"] == "ssh-refused" and s["account"] == c.user.account
            ),
            None,
        )
        later = (
            [
                s
                for s in self.seq[refused + 1 :]
                if s["step"] in ("ssh-connect", "elevated", "switched")
            ]
            if refused is not None
            else []
        )
        if later:
            self.brk(
                "refused-login-does-not-end-the-call",
                f"ssh login as {c.user.account} refused, then {later[0]['step']}",
            )
        elif self.status == _outcome.COMPLETED:
            self.brk(
                "refused-login-does-not-end-the-call",
                f"the server refuses {c.user.account}'s login; the call completed another way",
            )
        elif (
            refused is None
            and c.verb in ("run", "exec", "app_shell")
            and any(
                s["step"] != "switch-refused" and self.r.switch_target(s) == c.user.account
                for s in self.seq
            )
        ):
            self.brk(
                "declared-login-not-tried",
                f"no login as {c.user.account} tried; the call failed after a switch",
            )

    def command(self) -> None:
        """Who a command, a session, an application shell and a login ran as."""
        c, r = self.c, self.r
        if not r.users:
            return  # an embedded host has no users: a step's account is the device's one identity
        ran = [
            e.get("ran_as")
            for e in self.outcome.get("commands", []) + self.outcome.get("lines", [])
        ]
        if c.verb == "login":
            ran = ran[:1]  # after the first line a person may have left the shell (``exit``)
        if not ran:
            return
        sudo = self.varies("sudo")
        expected = ROOT if sudo else c.user.account
        passed = [s for s in self.seq if s["step"] == "docker-exec"]
        with_u = [s for s in passed if r.text("docker-user", s.get("command", ""))]
        if expected is None:
            if with_u:
                self.brk("work-without-user-not-for-login", "a -u passed with no user named")
            else:
                self.met = "no -u passed; the image decides the user"
            return
        wrong = [a for a in ran if a != expected]
        if not wrong:
            return
        evidence = f"ran as {wrong[0]}, the guarantee names {expected}"
        if sudo:
            self.brk("sudo-runs-part-of-the-command-unelevated", evidence)
        elif c.verb == "login" and c.named == "block":
            self.brk("login-ignores-as-user", evidence)
        elif c.named == "none":
            self.brk("work-without-user-not-for-login", evidence)
        else:
            self.brk("command-not-as-user", evidence)

    def transfer(self) -> None:
        """Who a put or a get is done as, how it is reached, and where its file lands."""
        c, r = self.c, self.r
        user = c.user.account
        if c.user.facts.get("via"):
            for m in self.r.walk(self.seq):
                if m.step["step"] == "switched" and m.target == user and m.before == ROOT:
                    self.brk(
                        "transfer-goes-through-root-not-the-chain",
                        f"switched to {user} from root on {m.step['channel']}",
                    )
                    break
        if (
            self.varies("onto-other")
            and user == ROOT
            and c.verb == "put"
            and self.status in (_outcome.COMPLETED, _outcome.FAILED)
        ):
            self.open = f"root onto a file that exists: {self.status}"
            return
        by = {"none": "work-without-user-not-for-login", "block": "transfer-ignores-as-user"}
        for file in self.outcome.get("files", []):
            owner = file.get("owner")
            if c.verb != "put" or owner is None or user is None:
                continue
            if self.varies("onto-other"):
                if str(file.get("now", "")).startswith("changed"):
                    self.brk("put-not-written-as-user", f"replaced: {file['now']}")
                continue
            if owner != user:
                self.brk(
                    by.get(c.named, "put-not-written-as-user"),
                    f"{file['path']} owned by {owner}, not {user}",
                )
        if c.named in by and user is not None and r.users:
            self.carriers(by[c.named], user)
        if c.verb == "get" and user is not None:
            for carried in r.carriage(self.seq):
                if carried.direction != "get":
                    continue
                if r.text("stage", carried.path):
                    continue
                if carried.account != user:
                    self.brk(
                        by.get(c.named, "get-read-as-another-account"),
                        f"{carried.step['step']} read {carried.path} as {carried.account}, "
                        f"not {user}",
                    )
                    break
        self.relative()
        if (
            self.status in (_outcome.REFUSED, _outcome.FAILED_AFTER_ATTEMPT)
            and "error" in self.outcome
        ):
            carried = self.r.carriage(self.seq)
            if carried and self.is_refusal(self.outcome["error"]):
                self.brk(
                    "refused-after-the-payload-was-carried", f"{carried[0].step['step']} first"
                )

    def carriers(self, kind: str, user: str) -> None:
        """Who carried the payload, read from the carriage step itself, completed or failed."""
        for carried in self.r.carriage(self.seq):
            if self.r.text("stage", carried.path):
                continue
            if carried.account != user:
                self.brk(
                    kind,
                    f"{carried.step['step']} carried {carried.path} as {carried.account}, "
                    f"not {user}",
                )
                return

    def relative(self) -> None:
        """Paths: a relative get reads where the same host's relative put writes."""
        c, r = self.c, self.r
        row = r.by_key[c.key]
        how = relative_of(row)
        if c.verb != "get" or how is None or self.run == DRY:
            return
        if not r.users:
            for step in self.seq:
                if step["step"] == "device-fs-read" and r.text("bare-name", step["command"]):
                    self.brk(
                        "relative-get-resolves-against-the-device-root",
                        f"typed {step['command']!r}; a relative put writes under the mount",
                    )
                    return
            return
        if how != DEFAULT_DEST_DIR:
            return
        if self.status != _outcome.COMPLETED:
            self.undecide(4, "the relative get failed: the record does not show where it read")
            return
        for file in self.outcome.get("files", []):
            found = r.text("fetched-elsewhere", str(file.get("check", "")))
            if found:
                self.brk(
                    "relative-get-not-under-default-dest-dir",
                    f"fetched {found.group(1)}, not {file.get('path')} under default_dest_dir",
                )
                return

    def is_refusal(self, error: dict[str, str]) -> bool:
        """A refusal of the guarantee's kind: a classified refused outcome, or one of the two
        refusals otto raises only after it has asked the host (a stage it would not cross,
        root it could not reach). Those two end ``failed-after-attempt``, never ``refused``,
        so the classification table, which holds refused outcomes, has no entry for them."""
        return self.entry is not None or self.r.error_rule(error) in (
            "staging-refused",
            "cannot-reach-root",
        )

    # -- an error -----------------------------------------------------------------------

    def classified(self, error: dict[str, str]) -> "_classify.Entry | None":
        if self.entry is not None:
            return self.entry
        refusal = _classify.Refusal(
            self.r.id,
            self.r.family,
            self.c.key,
            self.run,
            error["type"],
            _classify.key_of(error["message"]),
        )
        return _classify.find(refusal, _classify.TABLE)

    def error(self, error: dict[str, str]) -> None:
        if self.kinds:
            # Another finding already reads the row; a refused switch credential it shows
            # is still read on its own evidence.
            self.refusal_not_ended()
            return
        entry = self.classified(error)
        if entry is not None and self.by_entry(entry):
            return
        rule = self.r.error_rule(error)
        if rule is not None and self.by_rule(rule, error):
            return
        if self.refused_credential():
            self.met = "the host refused a declared credential and the call ended there"
            return
        if self.missing_sudo_right() or self.supplied_password_unused():
            return
        if entry is not None:
            self.undecide(5, f"an unclassified refusal: {entry.note}")
        else:
            self.undecide(
                5,
                f"an error after asking the host ({error['type']}): the record shows the error, "
                "not whether the guarantee supports the call",
            )

    def by_entry(self, entry: "_classify.Entry") -> bool:
        c = self.c
        if entry.cls in (_classify.RULED, _classify.CANNOT):
            self.met = f"the guarantee's own refusal ({entry.cls})"
            return True
        if entry.cls == _classify.NOT_BUILT:
            self.brk("verb-not-built-on-this-kind-of-host", f"not built: {entry.what}")
            self.issues["verb-not-built-on-this-kind-of-host"] = entry.issue
            return True
        if c.verb == "login" and c.named == "call":
            self.brk("login-user-refused-as-a-direct-login", entry.message[:120])
            return True
        if entry.change:
            self.brk(kind_of_change(entry.change), entry.message[:120])
            return True
        if not (
            (not self.r.users and self.status == _outcome.REFUSED) or self.unsupported_option()
        ):
            return False
        if entry.cls == _classify.UNCLASSIFIED:
            self.undecide(5, f"{AWAITING_A_RULING}: {entry.note or entry.cite}")
        else:
            self.met = "a host with no users refuses the user option before anything is done"
        return True

    def through_root(self, message: str) -> None:
        """otto said root cannot be reached for this user: judged on the host's fact, not on
        otto's word. Where the login reaches root the user is to be reached through it (a
        break); where it does not, the refusal naming what is missing is the promise."""
        can = self.r.reaches_root()
        if can is None:
            self.undecide(2, ROOT_UNSTATED)
        elif can:
            self.brk("no-credential-user-not-reached-through-root", message[:120])
        else:
            self.met = NO_ROOT_MET

    def no_elevation(self) -> None:
        """otto said the host provides no elevation mechanism: judged on the host's fact."""
        can = self.r.reaches_root()
        if can is None:
            self.undecide(2, ROOT_UNSTATED)
        elif can:
            self.undecide(
                2,
                "otto says the host provides no elevation mechanism where the host's facts say "
                "its login reaches root",
            )
        else:
            self.met = NO_ROOT_MET

    def by_rule(self, rule: str, error: dict[str, str]) -> bool:
        c, r = self.c, self.r
        user = c.user.account
        message = error["message"]
        if rule == "container-user-fixed":
            self.brk("container-session-refuses-a-switch", message[:120])
        elif rule == "staging-refused":
            self.brk("as-user-transfer-for-another-user-fails", message[:120])
        elif rule == "no-password-for-via":
            if c.verb == "login" and c.user.facts.get("via"):
                self.brk("login-replays-a-chain-without-its-password", message[:120])
            else:
                return False
        elif rule == "cannot-reach-root":
            if user == r.login.account:
                self.brk(
                    "switches-to-the-user-it-already-is", f"{user} is the login: {message[:80]}"
                )
            elif c.user.facts.get("via"):
                self.brk("transfer-goes-through-root-not-the-chain", message[:120])
            elif r.direct(c.user) and r.accepted(c.user):
                return False
            else:
                self.through_root(message)
        elif rule == "no-password-for-switch":
            if c.named == "block" and c.supplied:
                self.brk("as-user-password-not-used-by-every-operation", message[:120])
            elif user == r.login.account or not (r.no_credential(c.user) or user == ROOT):
                return False
            else:
                self.through_root(message)
        elif rule in ("transition-did-not-take", "sudo-turned-it-down"):
            if self.refused_credential():
                self.met = "the host refused a declared credential and the call ended there"
            elif self.missing_sudo_right() or self.supplied_password_unused():
                pass
            elif rule == "transition-did-not-take" and (
                (target := self.failed_switch()) is not None
                and r.direct(target)
                and r.accepted(target)
                and not c.on_handle
            ):
                self.brk(
                    "switch-typed-where-the-user-can-log-in",
                    f"a switch to {target.account}, whose login the server accepts, failed: "
                    f"{message[:40]}",
                )
            elif (
                rule == "transition-did-not-take"
                and r.elevation is not None
                and "su" not in r.elevation
            ):
                self.brk("su-missing-blamed-on-a-password", message[:120])
            else:
                return False
        elif rule == "not-on-these-sessions" and not r.users and c.verb in ("app_shell", "handle"):
            self.brk("user-option-fails-after-an-attempt", message[:120])
        elif rule == "no-elevation-mechanism":
            self.no_elevation()
        else:
            return False
        return True


def history_steps(
    record: dict[str, Any], steps: dict[str, Any], row: dict[str, Any]
) -> list[tuple[str, list[dict[str, Any]]]]:
    """The earlier calls of *row*'s history, each with its own recorded steps: the one place
    they are found.

    The record keeps only each history call's id and outcome under the row, not the steps it
    took in this row's generation; those steps are read from that call's own row (same id,
    same backend, else the same id with no backend), which the generation makes the same way
    on the same kind of host."""
    by_key = {row_key(r): r for r in record["calls"]}
    out = []
    for earlier in (row.get(LIVE) or {}).get("history", []):
        key = row_key({"id": earlier["id"], "backend": row.get("backend")})
        other = by_key.get(key) or by_key.get(earlier["id"])
        if other is None or other.get(LIVE) is None or "outside" not in other[LIVE]:
            raise HarnessFault(f"{row_key(row)}: its history call {key} has no recorded run")
        out.append(
            (row_key(other), [steps[i] for i in record["sequences"][other[LIVE]["outside"]]])
        )
    return out


ROOT_UNSTATED = "the record does not state whether the host's login reaches root"
NO_ROOT_MET = (
    "the host's login cannot reach root, and the refusal names what is missing, as the promise asks"
)
AWAITING_A_RULING = "awaiting a ruling on this refusal"
"""The reason a refusal no ruling, limitation or open issue settles is undecided."""


def refused_target(step: dict[str, Any]) -> str:
    """The account a refused step would have brought the call to: ``sudo`` elevates to root."""
    if step["step"] == "ssh-refused":
        return step["account"]
    if step["step"] == "switch-refused":
        return step["to"]
    return ROOT


def reaches(step: dict[str, Any]) -> str | None:
    """The account *step* brings the call to: a login, a switch or an elevation."""
    if step["step"] not in REOPENING_STEPS:
        return None
    return step.get("account") if step["step"] == "ssh-connect" else step.get("to")


def first_unreached_refusal(
    reader: "_Reader", seq: list[dict[str, Any]], eligible: "Callable[[dict[str, Any]], bool]"
) -> int | None:
    """Where in *seq* the first *eligible* refusal is that the call does not get past: no
    later step reaches the refused account, and the channel was not already that account
    (the work goes on as it). ``None`` where there is none."""
    for n, step in enumerate(seq):
        if not eligible(step):
            continue
        target = refused_target(step)
        if any(reaches(s) == target for s in seq[n + 1 :]):
            continue
        if reader.left_as(seq[:n], step["channel"]) == target:
            continue
        return n
    return None


def unwinds(after: list[dict[str, Any]], at: int) -> bool:
    """The typed step *at* leaves a switch otto made: the next step on its channel returns."""
    channel = after[at]["channel"]
    following = next((s for s in after[at + 1 :] if s["channel"] == channel), None)
    return following is not None and following["step"] == "returned"


def reading_of(record: dict[str, Any], steps: dict[str, Any]) -> Reading:
    """Every row run of one scenario's whole record, each with its one verdict."""
    return _Reader(record, steps).read()


def breaks_of(record: dict[str, Any], steps: dict[str, Any]) -> list[Break]:
    """The calls of *record* that break the guarantee."""
    return reading_of(record, steps).breaks
