"""
Posix remote file-management mixin.

Mimics the unix CLI (``test``/``ls``/``mkdir``/``rm``/``cp``/``mv``/``cat``)
over the host's shell via :func:`~otto.host.host.exec_own` (on a unix
host's single-client ``console`` term, one command at a time on the default
session). These manage
files *already on / between locations on* the host — complementary to
``put``/``get`` (which move files local↔remote). Shared by the posix-shell hosts
(:class:`~otto.host.unix_host.UnixHost`,
:class:`~otto.host.local_host.LocalHost`,
:class:`~otto.host.docker_host.DockerContainerHost`).

These are a *family capability*, not part of the universal ``Host`` Protocol —
an embedded host implements only the subset its filesystem supports.

``read_file``/``write_file`` are the two that need more than a shell: both move
their payload through the device's own ``base64``, and a userland that has no
such applet can run neither. :func:`refuse_if_base64_is_absent` is what this
module does about that — it refuses those two up front on a device measured to
have no ``base64``, rather than letting the device's ``not found`` come back
attributed to the file the caller named. The other operations here need nothing
but a shell.
"""

import base64
import binascii
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from ..logger.mode import LogMode
from ..result import Result
from ..utils import Arg, Status, cli_exposed
from .host import exec_own, is_dry_run, refuse_declined_fact, refuse_unanswered_fact
from .userland import Userland, UserlandHost, refuse_if_gapped

if TYPE_CHECKING:
    from .recursive_transfer import RemoteListing


async def refuse_if_base64_is_absent(
    userland: "Userland | None", *, host: str = "", attempted: str = ""
) -> None:
    """Refuse a file op whose codec this device was measured not to have.

    **The gap registry's third product call site.** Everything otto knows about
    this failure lives in the ``file-ops-base64`` record in
    :data:`~otto.host.userland.GAPS`; this function supplies the only thing a
    record cannot — whether THIS host is one the measurement covers — and hands
    the raise back to :func:`~otto.host.userland.refuse_if_gapped` so the
    message is the record's and not a second, drifting copy of it. Downgrading
    that record to ``untested`` stops the refusal: the CALLER decides this host
    is in the measured class, the TABLE decides whether that class is refused at
    all.

    WHAT IT KEYS ON: a :attr:`~otto.host.userland.Userland.base64_flag` of
    ``"absent"`` which
    :meth:`~otto.host.userland.Userland.is_settled` confirms was DECLARED in the
    host's ``userland_options`` or MEASURED on the device itself. Both halves are
    load-bearing:

    * ``"absent"`` is ALSO the value a capability holds when its probes could
      not be ASKED (``_UNASKABLE_DEFAULTS``), and a refusal built on that would
      turn a refused probe round — an sshd at its ``MaxSessions`` ceiling is
      the usual cause — into a verdict that the device has no ``base64``. That
      is the expensive direction, and the same asymmetry
      :func:`~otto.host.userland.refuse_if_gapped` applies to an ``untested``
      record: "we could not ask" must not become "does not work". Such a host
      is left to attempt the operation exactly as it did before this guard
      existed.
    * a host with no resolver AT ALL (``userland is None``) is likewise not
      refused. That is :class:`~otto.host.local_host.LocalHost` and
      :class:`~otto.host.docker_host.DockerContainerHost`, which never acquire
      one, so nothing has been measured about their userland either.

    **THIS PREDICATE COSTS A RESOLUTION, and that is a real change of cost.**
    It is the opposite of the call the first two call sites made, and the
    difference is the point rather than an inconsistency:
    :func:`otto.host.session.refuse_if_typed_line_would_be_cut` and
    :func:`otto.host.daemon.refuse_if_launch_wrapper_needs_bash` both key on a
    DECLARED fact and both explicitly refuse to read a probe, because both sit
    on paths where a resolution would be paid per command. There is no declared
    base64 fact to key on here: ``has_bash`` is unrelated, and
    ``otto.host.os_profile``'s ``busybox`` profile deliberately carries NO
    ``userland_options``, on the stated ground that a declaration skips the
    probe and a wrong guess would then be unfixable from the device. So the
    device is the only honest source. What that costs, stated rather than
    discovered:

    * on a healthy host, one probe round on the FIRST call — cached on the host
      object (``UnixHost._userland``), and ``resolve()`` is idempotent once
      everything is settled, so every later ``read_file``/``write_file`` on that
      host adds one lock acquisition and nothing on the wire;
    * on a host that refuses probes, up to ``_RESOLVE_BUDGET_S`` (30s) on the
      first call where today it spends none. The repeat IS bounded:
      ``_RETRY_COOLDOWN_S`` (60s) allows one attempt per window however many
      times the caller asks, which is what keeps a loop of ``read_file`` calls
      from paying 30s each (pinned, for the resolution machinery itself, by
      ``test_a_wedged_host_is_not_amplified_by_the_fan_out`` in
      ``tests/unit/host/test_userland.py``);
    * an operator who does not want to pay it can pin all six capabilities in
      ``userland_options`` — ``otto host <id> probe``
      (:meth:`~otto.host.userland.UserlandHost.probe`) prints them in exactly
      that form — at which point the round issues nothing.

    That trade is affordable HERE for reasons that are about these two methods
    specifically: they are coarse-grained, user-facing, already multi-round-trip
    operations, and nothing inside otto uses them as a primitive. The only
    caller under ``src/otto/`` is the generic ``@cli_exposed`` dispatcher
    (``otto.cli.expose``, one ``getattr(host, verb)`` call per CLI invocation);
    the only other mention is
    :class:`~otto.host.embedded_host.EmbeddedHost`, which overrides both to
    refuse. So there is no internal loop for the first call's cost to multiply
    through — unlike ``run()`` or ``exec()``, where a per-call resolution is
    what the first two guards refused to pay.

    :meth:`~otto.host.userland.Userland.resolve` swallows a probe that cannot
    run rather than raising (see ``Userland._probe``), so this guard adds no new
    failure mode of its own: on an unreachable host the operation goes on to
    fail with the transport's own error, as it does today.

    Args:
        userland: the host's resolver, from its ``_userland()`` hook. ``None``
            when the host has none.
        host: the host's id. Decorates the message; changes no verdict.
        attempted: what the caller was doing, in its own words — the record
            covers a class of userland and cannot know which of the two methods
            was called or on what path.

    Raises:
        ~otto.host.errors.UnsupportedOnUserlandError: this host settled
            ``base64_flag`` on ``"absent"`` and the ``file-ops-base64`` record
            is ``measured-broken``. Never raised for a host that resolved a
            usable flag, for one whose probes went unanswered, or while that
            record says anything else.
    """
    if userland is None:
        return
    await userland.resolve()
    if not userland.is_settled(name="base64_flag") or userland.base64_flag != "absent":
        return
    refuse_if_gapped("file-ops-base64", host=host, attempted=attempted)


class PosixFileOps(UserlandHost):
    """Mixin: unix-CLI-style remote file management for posix-shell hosts.

    Inherits the ``_userland()`` hook (see
    :class:`~otto.host.userland.UserlandHost`) because two of these methods —
    :meth:`read_file` and :meth:`write_file` — are built on a device applet
    whose presence only the device can answer for. The rest need nothing but a
    shell.
    """

    __slots__ = ()

    @staticmethod
    def _q(path: "str | Path") -> str:
        """Quote *path* with :func:`~otto.host.shell_quote.path_operand`.

        Only so the quoting module is imported when a file verb first runs
        (every host imports this module); the decision is ``path_operand``'s.
        """
        from .shell_quote import path_operand

        return path_operand(path)

    @cli_exposed(output_dir=False, help_="Check whether path exists on the host (`test -e`).")
    async def exists(self, path: "str | Path") -> bool:
        """Return True when *path* exists on the host (``test -e``).

        Raises:
            ~otto.result.CommandNotRunError: under a dry run, which asked the
                device nothing — see :func:`~otto.host.host.refuse_declined_fact`.
                ``False`` would be a fabricated absence.
            ~otto.host.errors.HostUnreachableError: the command timed out or
                its session died, so the host gave no answer — see
                :func:`~otto.host.host.refuse_unanswered_fact`.
        """
        result = await exec_own(self, f"test -e {self._q(path)}")
        refuse_declined_fact(result, asked=f"exists({str(path)!r})")
        refuse_unanswered_fact(
            result, host=str(getattr(self, "id", "")), asked=f"exists({str(path)!r})"
        )
        return result.status.is_ok

    @cli_exposed(
        output_dir=False,
        help_="List entry names in path (`ls -1`); `--all` includes dotfiles (`-A`).",
    )
    async def ls(
        self,
        path: "Annotated[str | Path, Arg()]" = ".",
        *,
        all: bool = False,  # noqa: A002 — CLI-exposed param name, maps to --all flag
    ) -> list[str]:
        """List entry names in *path* (``ls -1``; *all* adds ``-A`` for dotfiles).

        Raises:
            ~otto.result.CommandNotRunError: under a dry run — see
                :func:`~otto.host.host.refuse_declined_fact`. The empty list is
                reserved for a real ``ls`` that failed, and a dry run must not
                be able to spell an empty directory.
            ~otto.host.errors.HostUnreachableError: the command timed out or
                its session died, so the host gave no answer — see
                :func:`~otto.host.host.refuse_unanswered_fact`.
        """
        flags = "-1A" if all else "-1"
        result = await exec_own(self, f"ls {flags} {self._q(path)}")
        refuse_declined_fact(result, asked=f"ls({str(path)!r})")
        refuse_unanswered_fact(
            result, host=str(getattr(self, "id", "")), asked=f"ls({str(path)!r})"
        )
        if not result.status.is_ok:
            return []
        return [line for line in result.output.splitlines() if line]

    @cli_exposed(
        output_dir=False,
        help_="Expand pattern on the host with its POSIX shell and list the matching paths.",
    )
    async def glob(self, pattern: "Annotated[str, Arg()]") -> list[str]:
        """Expand *pattern* on the host via its POSIX shell; return matching paths.

        The shell does the expansion (``for p in <pattern>``), so every glob
        dialect question has the host's own answer, and transfer backends
        only ever see concrete paths. *pattern* is deliberately NOT quoted —
        quoting is what would stop expansion; it comes from project-controlled
        configuration, the same trust domain as every ``exec`` argument. An
        unmatched pattern stays literal in POSIX sh and the ``-e`` guard
        drops it: empty list, not an error (zero logs is success).

        Raises:
            ~otto.result.CommandNotRunError: under a dry run — an empty list
                would be a fabricated absence.
            ~otto.host.errors.HostUnreachableError: the command timed out or
                its session died, so the host gave no answer — see
                :func:`~otto.host.host.refuse_unanswered_fact`.
        """
        result = await exec_own(
            self, f'for p in {pattern}; do if [ -e "$p" ]; then printf \'%s\\n\' "$p"; fi; done'
        )
        # `if`/`fi`, NOT `[ -e ] &&`: with `&&`, a non-matching final iteration
        # (e.g. a broken symlink sorting last) makes the LOOP's exit status
        # non-zero, and the non-ok branch below would discard matches already
        # printed — a deterministic fabricated absence. A POSIX `if` with no
        # `else` exits 0 on a false condition, so non-ok keeps meaning "the
        # command itself failed". Pinned by a red-first test injecting a
        # dangling entry that sorts last among real matches.
        refuse_declined_fact(result, asked=f"glob({pattern!r})")
        refuse_unanswered_fact(
            result, host=str(getattr(self, "id", "")), asked=f"glob({pattern!r})"
        )
        if not result.status.is_ok:
            return []
        return [line for line in result.output.splitlines() if line]

    @cli_exposed(
        help_=(
            "Create directory path with `mkdir -p`, so missing parents are created; "
            "`--no-parents` drops the `-p`."
        )
    )
    async def mkdir(self, path: "str | Path", *, parents: bool = True) -> Result:
        """Create directory *path* (``mkdir``; *parents* adds ``-p``)."""
        flag = "-p " if parents else ""
        result = await exec_own(self, f"mkdir {flag}{self._q(path)}")
        return Result(status=result.status, msg=result.output)

    async def _walk_remote(self, path: "str | Path") -> "RemoteListing":
        """Enumerate the tree at *path* on the host in one exec of the host's own ``sh``.

        See :mod:`otto.host.recursive_transfer` for the script and the
        newline rule.

        Raises:
            ~otto.result.CommandNotRunError: under a dry run — a fabricated
                empty tree would read as "nothing to transfer".
            ~otto.host.recursive_transfer.ListingError: the listing command
                failed, or the tree holds a name a line-oriented listing
                cannot carry.
        """
        from .recursive_transfer import ListingError, parse_listing, walk_script

        result = await exec_own(self, walk_script(self._q(path)))
        refuse_declined_fact(result, asked=f"walk({str(path)!r})")
        if not result.status.is_ok:
            raise ListingError(f"{path}: tree listing failed: {result.output}")
        return parse_listing(result.output, Path(path))

    async def _mkdir_all(self, paths: "list[Path]", *, user: str | None = None) -> Result:
        """Create every directory in *paths* (``mkdir -p``) in ONE command; ``Success`` for none.

        *user* threads straight to :meth:`~otto.host.host.BaseHost.exec` —
        ``None`` means the connection's own identity, exactly as *user*
        means there. :class:`~otto.host.docker_host.DockerContainerHost`
        overrides the default to run as ``root``.

        A recursive ``put`` passes the *user* it was given, so the skeleton
        is owned by whoever lands the files. That inherits ``exec``'s own
        rule: on ssh and telnet ``exec(user=...)`` runs on a pooled session
        that is *user* (their own ssh login, or a switch to them); on a
        console, on the default session switched to them.
        """
        if not paths:
            return Result(status=Status.Success)
        cmd = "mkdir -p " + " ".join(self._q(p) for p in paths)
        result = await exec_own(self, cmd, user=user)
        return Result(status=result.status, msg=result.output)

    @cli_exposed(help_="Remove path (`rm`); `--recursive` adds `-r`, `--force` adds `-f`.")
    async def rm(
        self, path: "str | Path", *, recursive: bool = False, force: bool = False
    ) -> Result:
        """Remove *path* (``rm``; *recursive* → ``-r``, *force* → ``-f``)."""
        flags = "".join(f for f, on in (("r", recursive), ("f", force)) if on)
        opt = f"-{flags} " if flags else ""
        result = await exec_own(self, f"rm {opt}{self._q(path)}")
        return Result(status=result.status, msg=result.output)

    @cli_exposed(help_="Copy src to dst on the host (`cp`); `--recursive` adds `-r`.")
    async def cp(self, src: "str | Path", dst: "str | Path", *, recursive: bool = False) -> Result:
        """Copy *src* to *dst* on the host (``cp``; *recursive* → ``-r``)."""
        opt = "-r " if recursive else ""
        result = await exec_own(self, f"cp {opt}{self._q(src)} {self._q(dst)}")
        return Result(status=result.status, msg=result.output)

    @cli_exposed(help_="Move or rename src to dst on the host (`mv`).")
    async def mv(self, src: "str | Path", dst: "str | Path") -> Result:
        """Move/rename *src* to *dst* on the host (``mv``)."""
        result = await exec_own(self, f"mv {self._q(src)} {self._q(dst)}")
        return Result(status=result.status, msg=result.output)

    @cli_exposed(output_dir=False, help_="Print the text contents of path.")
    async def read_file(self, path: "str | Path") -> str:
        """Return the text contents of *path*.

        Reads via ``base64`` — the exact inverse of :meth:`write_file`'s base64
        transport — so content round-trips byte-exact regardless of trailing
        newlines, trailing whitespace, or shell metacharacters (``exec``'s
        per-line ``rstrip``/rejoin would otherwise corrupt them).

        The device's ``base64`` wraps its output (measured: this machine's
        coreutils ``base64``, like BusyBox's, wraps at 76 columns by default),
        so the raw command output always contains newlines. Those are
        stripped locally before decoding — the base64 alphabet
        (``[A-Za-z0-9+/=]``) never contains whitespace, so flattening it out
        is lossless regardless of how the wrapping happened. Decoding then
        uses ``base64.b64decode(..., validate=True)`` rather than the stdlib
        default (``validate=False``): the default does not IGNORE bytes
        outside the alphabet, it silently DISCARDS them, so any
        contamination beyond the wrapping newlines the flatten step already
        accounts for — a login banner fragment, a stray warning line, a
        short or partial read — would decode without complaint.
        ``validate=True`` turns that into a loud failure instead, at the
        cost of requiring the flatten step to run first (bare wrapping
        newlines are themselves outside the alphabet and would otherwise be
        rejected as contamination).

        Be precise about what ``validate=True`` buys: it detects that the
        stream was corrupted, not that a corrupted stream decodes to WRONG
        bytes. Measured directly (see
        ``test_read_file_raises_on_a_stray_non_alphabet_byte_mid_stream``):
        injecting one stray non-alphabet byte into an otherwise-valid
        encoded string and decoding it with the stdlib default recovers the
        ORIGINAL bytes exactly — the discard removes the intruder and
        leaves a valid string, so that specific corruption is invisible
        under the default, not wrong-looking. A truncated or
        partially-read stream is the case that actually yields wrong bytes;
        this method still cannot distinguish that from a genuine short file,
        since both look like well-formed, complete base64.

        The codec is fixed, so a device with no ``base64`` is REFUSED here
        rather than asked — see :func:`refuse_if_base64_is_absent`, which is
        also where the resolution that predicate costs is argued. The
        refusal replaces the most misleading failure this method had: the
        device answers ``base64: not found``, the command is non-ok, and
        the :class:`FileNotFoundError` below then names the caller's path,
        sending them to look for a file that is present.

        Raises:
            ~otto.host.errors.UnsupportedOnUserlandError: this host was
                measured to have no ``base64`` at all. Nothing is sent.
            FileNotFoundError: the remote command itself failed (missing
                path, permissions) — nothing came back to decode.
            ValueError: the command succeeded but its output, once wrapping
                was flattened out, was not valid base64. This is a
                transport or content problem, not a missing file, and
                reporting it as :class:`FileNotFoundError` would send a
                caller looking for the wrong thing.
        """
        await refuse_if_base64_is_absent(
            self._userland(),
            host=str(getattr(self, "id", "")),
            attempted=(
                f"read_file({str(path)!r}), which reads the file by encoding it on the "
                f"device with `base64 <path>` and decoding the output locally"
            ),
        )
        result = await exec_own(self, f"base64 {self._q(path)}")
        if not result.status.is_ok:
            raise FileNotFoundError(f"read_file({path!r}) failed: {result.output}")
        flattened = "".join(result.output.split())
        try:
            decoded = base64.b64decode(flattened, validate=True)
        except binascii.Error as exc:
            raise ValueError(
                f"read_file({path!r}): device output was not valid base64 once "
                f"wrapping was flattened ({exc}); the stream may be truncated or "
                f"contaminated by something other than ordinary line-wrapping"
            ) from exc
        return decoded.decode()

    @cli_exposed(
        dry_run_preview=True,
        help_="Write data to path, replacing the file; `--append` adds to the end instead.",
    )
    async def write_file(self, path: "str | Path", *, data: str, append: bool = False) -> Result:
        """Write *data* to *path* (overwrite, or append).

        The payload is base64-encoded on the wire, so arbitrary content
        (newlines, quotes, shell metacharacters) is transferred safely. Sent
        with ``log=LogMode.QUIET`` so large bodies stay out of the console
        (still recorded in verbose.log).

        **A dry run announces the write without carrying the payload.**
        The encoded body IS the command string here, so the ``[DRY RUN]`` echo
        of that command was the file's contents on the console — and once
        ``_dry_run_result`` learned to honour ``QUIET``, suppressing it left an
        operator with nothing at all. Both are wrong: SUPPRESS THE PAYLOAD,
        NEVER THE ANNOUNCEMENT. A dry run whose output is empty is not a safe
        dry run, it is a useless one. So this returns above the encoding with a
        banner in ``BaseHost._dry_run_transfer``'s shape —
        the action (``WRITE`` vs ``APPEND``, which is what changes the
        outcome), the byte count (cheap, and says the body is non-empty), and
        the destination. Never the body, at any mode. The decomposition into
        "announcement" and "payload" is known only here, which is why this
        branch lives in the caller and not in ``_dry_run_result``.

        **The status is ``NotRun``, not ``Skipped``** (Chris's ruling,
        2026-08-15, overriding the implementation plan). ``Skipped.is_ok`` is
        ``True``, so a library caller writing
        ``if (await host.write_file(...)).is_ok:`` was told the file had been
        written by a dry run that wrote nothing — the same fabrication the
        contract exists to remove, one layer above the enum name the sweep
        keyed on. A plain :class:`~otto.result.Result` and not a
        :class:`~otto.result.NotRunResult`: ``value`` is legitimately ``None``
        here (a write measures nothing), and a raising ``value`` would only
        move the explosion onto the renderer, which reads it to print. The
        announcement survives the change because the renderer prints ``msg``
        on the ``NotRun`` path.

        The decode spelling is fixed, so a device with no ``base64`` is
        REFUSED before anything is sent — see
        :func:`refuse_if_base64_is_absent`. Refusing rather than emitting
        matters more on this side than on
        :meth:`read_file`'s, because the command otto would emit is
        DESTRUCTIVE on exactly the device that cannot run it: the shell
        opens ``> <path>`` before it resolves ``base64``, so an overwriting
        write to an existing file left it at zero bytes and returned a
        non-ok :class:`~otto.result.Result` (measured on the BusyBox 1.16.1
        artifact — see the record's ``measured_on``). ``append=True`` builds
        ``>>``, which does not truncate, and is refused on the same terms
        anyway: it would still write nothing.

        Raises:
            ~otto.host.errors.UnsupportedOnUserlandError: this host was
                measured to have no ``base64`` at all. Nothing is sent, so
                *path* is left exactly as it was found.
        """
        await refuse_if_base64_is_absent(
            self._userland(),
            host=str(getattr(self, "id", "")),
            attempted=(
                f"write_file({str(path)!r}, append={append}), which sends the payload "
                f"base64-encoded and decodes it on the device with `base64 -d`"
            ),
        )
        body = data.encode()
        if is_dry_run():
            action = "APPEND" if append else "WRITE"
            banner = f"[DRY RUN] {action}: {len(body)} bytes -> {path}"
            self._log_command(banner)  # ty: ignore[missing-attribute]
            return Result(status=Status.NotRun, msg=banner)
        encoded = base64.b64encode(body).decode()
        redirect = ">>" if append else ">"
        cmd = f"echo {encoded} | base64 -d {redirect} {self._q(path)}"
        result = await exec_own(self, cmd, log=LogMode.QUIET)
        return Result(status=result.status, msg=result.output)
