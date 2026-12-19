"""
The built-in ``kmod`` kind — a Linux kernel module as a product.

The kernel's module loader drives the verbs: ``install`` is
:meth:`~otto.host.unix_host.UnixHost.insmod` on the file ``stage`` put there, ``is_installed``
reads :meth:`~otto.host.unix_host.UnixHost.lsmod`, ``uninstall`` is
:meth:`~otto.host.unix_host.UnixHost.unload`. Coverage comes one of three ways,
chosen per entry by ``coverage``:

``none``
    no counters of its own; the hooks are the defaults.
``module``
    the module links against ``otto_kmodcov`` (``src/otto/kmodcov/``), declared on
    its host as a ``kmodcov`` dev tool (:mod:`otto.host.kmod_tool_kind`) that
    ``install`` loads on demand when it is not already resident: otto then
    passes ``cov_dir=<cov_dir>`` to ``insmod``, ``prepare_coverage`` asks the
    library to dump through its sysfs control file while the module is loaded
    (an unloaded module already dumped at exit), and ``reset_coverage`` zeroes
    it there.
``kernel``
    the kernel itself has ``CONFIG_GCOV_KERNEL``: counters live under
    ``/sys/kernel/debug/gcov/`` and ``prepare_coverage`` copies the module's
    subtree (``gcov_path``) into ``cov_dir``. ``reset_coverage`` writes each
    entry while the module is loaded, and on kernels older than 4.7 also
    once it is unloaded. From 4.7 writing an unloaded module's entry removes
    the entry from inside its own write and the kernel waits for that write
    forever, so there ``reset_coverage`` writes the global ``reset`` instead,
    which clears every gcov counter on the host, and warns that it did.
    With the gcov root present but no ``gcov_path`` the reset has nothing to
    clear and succeeds without a write; with no gcov root it fails.

    Limits of the ``kernel`` reset: the per-file write covers every ``.gcda``
    under ``gcov_path``, so that tree must hold only this module's objects (a
    second module built there and unloaded is written too, and on 4.7+ that
    write never returns); a module unloaded by something else between the
    ``lsmod`` read and the write has the same effect; the global reset also
    clears the kept counters of another ``kernel``-method product that has not
    been fetched; and a dry run that cannot read residency announces the
    per-file writes.

Every method lands files in the ``GCOV_PREFIX=<cov_dir>`` layout with no
strip, so the fetcher, the run tree and the report see a user-space product.
The kernel writes as root, so the deletes run under sudo. Products only.
"""

import logging
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from typing_extensions import Self, override

from ..declared import DeclaredEntry, entry_origin
from ..result import Result
from ..utils import Status, anchor_path
from .kmod_tool_kind import (
    MODULE_VERBS,
    insmod_staged,
    kmodcov_tool_for,
    library_plan,
    module_resident,
    staging_and_insmod_lines,
    unload_line,
    unload_module,
)
from .product import (
    SUDO_ASSUMED,
    ArtifactProduct,
    ProductPlan,
    cov_dir_of,
    elevates,
    plan_of,
    planned_stage_dir,
    stage_artifact,
)
from .shell_kind import (
    coverage_params,
    entry_label,
    install_dir_param,
    placeholder_values,
    refuse_unknown_params,
    stage_dir_param,
    str_param,
    subclass_field_names,
    subclass_fields,
    substitute_placeholders,
)
from .shell_quote import path_operand

if TYPE_CHECKING:
    from .host import Host

logger = logging.getLogger(__name__)

KMODCOV_SYSFS_ROOT = "/sys/module"
"""Under which ``otto_kmodcov`` exposes ``<module>/kmodcov/dump`` and ``<module>/kmodcov/reset``.

sysfs, a child of the module's own directory: no ``CONFIG_DEBUG_FS`` is needed.
"""

KERNEL_GCOV_DEBUGFS = "/sys/kernel/debug/gcov"
"""The in-kernel gcov tree (``CONFIG_GCOV_KERNEL``); ``gcov_path`` lives under it."""

NOTHING_TO_CLEAR = "otto-kmod-nothing-to-clear"
"""Printed by the kernel reset script when the gcov root exists but ``gcov_path`` does not."""

FIRST_BLOCKING_UNLOADED_WRITE = (4, 7)
"""The first kernel release where writing an unloaded module's gcov entry never returns.

The write removes the entry (``gcov_seq_write`` -> ``remove_node`` ->
``debugfs_remove``), and from 4.7 ``debugfs_remove`` waits for the entry's
active writers, the caller among them, to finish.
"""

COVERAGE_METHODS = ("none", "module", "kernel")
"""The three ``coverage`` values a ``kmod`` product accepts."""

_VALID = (
    "artifact, stage_dir, install_dir, module_name, params, coverage, gcov_path, cov_dir, "
    "instrumented, debug_log_globs"
)
_PARAMS_HINTS = {
    "gcov_prefix_strip": "a kmod's counters keep their full path: otto_kmodcov writes "
    "cov_dir plus the path the build baked in, and no strip applies"
}
"""Why a kmod has no strip: one wording for ``params`` and :attr:`KmodProduct.gcov_prefix_strip`.

A kmod has no ``build_root``, so :func:`~otto.host.shell_kind.placeholder_values`
gives ``{gcov_prefix_strip}`` no value and ``params`` refuses it with this hint."""


@dataclass(kw_only=True)
class KmodProduct(ArtifactProduct):
    """A ``kind = "kmod"`` entry's runtime form."""

    takes_install_dir: ClassVar[bool] = True
    """A kmod entry may name an ``install_dir``; its staging move is wired with the kind."""

    cov_dir_root_owned: ClassVar[bool] = True
    """The kernel writes the counters as root, whatever the ``coverage`` method."""

    module_name: str = ""
    """What ``/proc/modules`` shows: the artifact stem with ``-`` → ``_`` unless declared."""

    params: str = ""
    """``insmod`` parameters, placeholders already expanded."""

    coverage: str = "none"
    """One of :data:`COVERAGE_METHODS`."""

    gcov_path: str | None = None
    """``coverage = "kernel"`` only: this module's subtree under :data:`KERNEL_GCOV_DEBUGFS`."""

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.module_name:
            self.module_name = self.artifact.stem.replace("-", "_")

    @classmethod
    def from_entry(cls, entry: DeclaredEntry, host: "Host") -> Self:
        """Build *cls* from a ``[[products]]`` entry's keys: the ``kmod`` kind's parsing.

        Refuses a host without the module verbs. A subclass's own dataclass
        fields are keys of the same name (:func:`~otto.host.shell_kind.subclass_fields`).

        A subclass rarely overrides this; one that does calls
        ``super().from_entry(entry, host)`` to keep the kind's parsing and returns
        that instance. *entry* is read-only (never mutate ``entry.params``), and the
        fields a subclass adds with ``@dataclass`` are already read here.
        """
        who = entry_label(entry)
        missing = [v for v in MODULE_VERBS if not callable(getattr(host, v, None))]
        if missing:
            raise ValueError(
                f"{entry_origin(entry)} {entry.name!r}: {who} matched host "
                f"{getattr(host, 'id', '?')}, "
                f"which has no {'/'.join(MODULE_VERBS)} — only Unix hosts can carry a kernel module"
            )
        params = dict(entry.params)
        artifact = str_param(entry, params, "artifact", required=True)
        assert artifact is not None  # noqa: S101 — required=True raises above when missing
        if not artifact.endswith(".ko"):
            raise ValueError(
                f"{entry_origin(entry)} {entry.name!r}: 'artifact' must be a .ko, got {artifact!r}"
            )
        stage_dir = stage_dir_param(entry, params)
        install_dir = install_dir_param(entry, params)
        module_name = str_param(entry, params, "module_name")
        insmod_params = str_param(entry, params, "params") or ""
        coverage = str_param(entry, params, "coverage") or "none"
        if coverage not in COVERAGE_METHODS:
            valid = ", ".join(COVERAGE_METHODS)
            raise ValueError(
                f"{entry_origin(entry)} {entry.name!r}: 'coverage' must be one of {valid}, "
                f"got {coverage!r}"
            )
        gcov_path = str_param(entry, params, "gcov_path")
        if coverage == "kernel":
            if not gcov_path:
                raise ValueError(
                    f"{entry_origin(entry)} {entry.name!r}: 'gcov_path' is required with "
                    "coverage 'kernel'"
                )
            if not gcov_path.startswith(KERNEL_GCOV_DEBUGFS + "/"):
                raise ValueError(
                    f"{entry_origin(entry)} {entry.name!r}: 'gcov_path' must be under "
                    f"{KERNEL_GCOV_DEBUGFS}/, got {gcov_path!r}"
                )
        elif gcov_path is not None:
            raise ValueError(
                f"{entry_origin(entry)} {entry.name!r}: 'gcov_path' only applies "
                "with coverage 'kernel'"
            )
        if coverage == "module" and "cov_dir=" in insmod_params:
            raise ValueError(
                f"{entry_origin(entry)} {entry.name!r}: 'params' must not set cov_dir — "
                "otto passes the "
                "entry's cov_dir"
            )
        cov = coverage_params(entry, params)
        extra = subclass_fields(entry, cls, KmodProduct, params)
        refuse_unknown_params(
            entry, params, who, ", ".join([_VALID, *subclass_field_names(cls, KmodProduct)])
        )
        values = placeholder_values(entry, cov.cov_dir, None)
        expanded = (
            substitute_placeholders(entry, "params", insmod_params, values, hints=_PARAMS_HINTS)
            or ""
        )
        return cls(
            artifact=anchor_path(Path(artifact), entry.base_dir),
            name=entry.name,
            stage_dir=stage_dir,
            install_dir=install_dir,
            cov_dir=cov.cov_dir,
            debug_log_globs=cov.debug_log_globs,
            instrumented_override=cov.instrumented,
            module_name=module_name or "",
            params=expanded,
            coverage=coverage,
            gcov_path=gcov_path,
            **extra,
        )

    @property
    @override
    def gcov_prefix_strip(self) -> int:
        """Always raise, since a kmod never strips (``_PARAMS_HINTS``), whatever its ``build_root``.

        Raises:
            ValueError: always, naming the product.
        """
        raise ValueError(f"product {self.name!r} is a kmod: {_PARAMS_HINTS['gcov_prefix_strip']}")

    @override
    async def stage(self, host: "Host") -> Result:
        """Put the ``.ko`` in its stage directory, then move it to ``install_dir`` if set."""
        return await stage_artifact(self, host, who=f"product {self.name!r}")

    @override
    async def install(self, host: "Host") -> Result:
        params = self.params
        if self.coverage == "module":
            # A real error stops here; a NotRun does NOT. The session merely
            # declined the library's insmod, and the consumer's own line
            # below must still be announced (and declined in turn) — a dry
            # run exists to show the whole plan, and that second decline is
            # what carries the NotRun back as the overall result.
            library = await self._ensure_library(host)
            if not library.is_ok and library.status is not Status.NotRun:
                return library
            # UnixHost.insmod appends `params` to the insmod line UNQUOTED, so
            # the cov_dir=<cov_dir> token is quoted as ONE argument here — a
            # cov_dir containing whitespace would otherwise split in two.
            gcov_dir_arg = shlex.quote(f"cov_dir={cov_dir_of(self)}")
            params = f"{params} {gcov_dir_arg}".strip()
        result = await insmod_staged(self, host, params)
        if self.coverage == "module" and not result.is_ok and result.status is not Status.NotRun:
            # The library is in (or was already): this is the CONSUMER's own
            # insmod failing, so the message says so and names the library's
            # state — otherwise a `vermagic`/`Unknown symbol` line reads like
            # otto_kmodcov never loaded.
            return Result(
                status=Status.Error,
                msg=f"{self.name}: {result.msg} ({await self._kmodcov_context(host)})",
            )
        return result

    async def _ensure_library(self, host: Any) -> Result:
        """Load the host's otto_kmodcov dev tool when it is not resident; the consumer needs it.

        The tool's own ``install`` runs the interface check first. A decline
        (``NotRun``, a dry run) comes back as-is, like every other hook here,
        and the caller lets the consumer's own ``insmod`` be announced after
        it rather than treating the decline as a stop. ``install-tools``
        before this costs nothing: a resident library is left alone.
        ``cleanup`` removes it after the products.

        The load ANNOUNCES itself at INFO once whenever the library is not
        already resident — under a dry run that announcement is all that
        happens, as everywhere else in this file. The run's verbose.log is
        where a lane reads the line back.
        """
        tool = kmodcov_tool_for(host)
        if tool is None:
            return Result(
                status=Status.Error,
                msg=f"{self.name}: coverage 'module' needs otto_kmodcov on host "
                f"{getattr(host, 'id', '?')}, and no dev-tool entry of kind 'kmodcov' "
                "matches that host",
            )
        # The tool's own install short-circuits on a resident library too,
        # so this pre-check is redundant for correctness — it is kept because
        # it keeps the interface read (a modinfo parse of the .ko) off the
        # hot path, and because it is what decides whether the INFO line
        # below is said at all.
        if await tool.is_installed(host):
            return Result(status=Status.Success)
        logger.info(f"{getattr(host, 'id', '?')}: {self.name}: loading otto_kmodcov ({tool.name})")
        # The library is staged here, in the consumer's install, not in the stage layer.
        result = await tool.stage(host)
        if result.is_ok:
            result = await tool.install(host)
        if result.status is Status.NotRun or result.is_ok:
            return result
        return Result(
            status=Status.Error,
            msg=f"{self.name}: loading otto_kmodcov ({tool.name}) failed: {result.msg}",
        )

    async def _kmodcov_context(self, host: Any) -> str:
        """Name the host's kmodcov tool and whether the library is resident, for an error.

        ERROR PATHS ONLY: it costs an extra ``lsmod``, which a hook that
        succeeded must never pay. Residency is stated rather than asked —
        the answer is one read away, and the reader has neither the host nor
        the tool name in hand.
        """
        tool = kmodcov_tool_for(host)
        if tool is None:
            return "otto_kmodcov: no kmodcov dev tool declared for this host"
        resident = "resident" if await tool.is_installed(host) else "not resident"
        return f"otto_kmodcov: {tool.name!r} dev tool, {resident}"

    @override
    async def uninstall(self, host: "Host") -> Result:
        return await unload_module(host, self.module_name)

    @override
    async def is_installed(self, host: "Host") -> bool:
        return await module_resident(host, self.module_name)

    @override
    def plan(self, host: "Host") -> ProductPlan:
        """Plan the load and the unload; ``coverage = "module"`` puts the library's load first.

        A host with no kmodcov tool refuses the install, so that plan has no load lines. The
        library is embedded with its install only: cleanup, not this product, unloads it.

        A refused install still plans its unload: ``rmmod`` needs no stage dir and no
        library, and :meth:`uninstall` runs it all the same.
        """
        host_id = getattr(host, "id", "?")
        elevated = elevates(host)
        params = self.params
        unload = [unload_line(self.module_name, elevated=elevated)]
        unload_gaps = [
            (
                f"whether {self.module_name} is resident on {host_id} (cat /proc/modules): "
                "uninstall runs rmmod only then"
            ),
            *([SUDO_ASSUMED.format(host=host_id)] if elevated else []),
        ]
        where = planned_stage_dir(stage_dir=self.stage_dir, host=host, who=f"product {self.name!r}")
        if where.refusal is not None:
            return ProductPlan(
                uninstall=unload, unchecked=[where.refusal, *unload_gaps], install_refused=True
            )
        if self.coverage == "module":
            # The same one-argument quoting install() applies.
            params = f"{params} {shlex.quote(f'cov_dir={cov_dir_of(self)}')}".strip()
        # stage() runs whatever the library does, so the preview shows it on every path.
        stage, insmod = staging_and_insmod_lines(
            self, host, directory=where.directory, params=params, elevated=elevated
        )
        plan = ProductPlan(stage=stage)
        if self.coverage == "module":
            tool = kmodcov_tool_for(host)
            if tool is None:
                refused = (
                    f"coverage 'module' needs otto_kmodcov on host {host_id}, and no "
                    "dev-tool entry of kind 'kmodcov' matches that host: "
                    "the install is refused"
                )
                return ProductPlan(
                    stage=stage,
                    uninstall=unload,
                    unchecked=[refused, *unload_gaps],
                    install_refused=True,
                )
            library = library_plan(tool, plan_of(tool, host), host)
            plan.install_refused = library.install_refused
            plan.install += library.install
            plan.unchecked += library.unchecked
        if not plan.install_refused:
            # install() stops at a refused library: the consumer's own load never runs.
            plan.install.append(insmod)
        plan.uninstall = unload
        plan.unchecked += unload_gaps
        if where.unchecked is not None:
            plan.unchecked.insert(0, where.unchecked)
        return plan

    # ── hooks ────────────────────────────────────────────────────────────────
    # Their failure messages never name the product: the fetcher's warning and
    # every clean report already prefix host and product.

    @override
    async def prepare_coverage(self, host: "Host") -> Result:
        if self.coverage == "module":
            return await self._prepare_module(host)
        if self.coverage == "kernel":
            return await self._prepare_kernel(host)
        return await super().prepare_coverage(host)

    @override
    async def reset_coverage(self, host: "Host") -> Result:
        if self.coverage == "none":
            return await super().reset_coverage(host)
        if self.coverage == "module":
            loaded = await self._module_loaded(host)
            if loaded.status is Status.NotRun:
                # lsmod itself declined: residency is unknowable, so announce
                # the write a real run might issue too (declined in turn by
                # the same session) — the shared delete below closes it out.
                reset_file = path_operand(self._kmodcov_file("reset"))
                await self._run_sudo(host, f"echo 1 > {reset_file}")
            else:
                if not loaded.is_ok:
                    return loaded
                if loaded.value:
                    reset_file = path_operand(self._kmodcov_file("reset"))
                    zero = await self._run_sudo(host, f"echo 1 > {reset_file}")
                    if not zero.is_ok:
                        if zero.status is Status.NotRun:
                            return zero  # the session declined; nothing failed
                        return Result(
                            status=Status.Error,
                            msg=f"{zero.msg} ({await self._kmodcov_context(host)})",
                        )
        else:
            # One script tells the three states apart: the tree is there (write
            # it), only the gcov root is (nothing to clear: print the token and
            # succeed), or neither is (no kernel gcov or no debugfs: fail). The
            # `test -d` comes first for the same reason as in _prepare_kernel:
            # an empty `find` would exit 0 via the trailing loop's own status.
            gcov_path = self.gcov_path or ""
            action = _per_file_reset(gcov_path)
            loaded = await self._module_loaded(host)
            global_reset = False  # residency unknown (declined lsmod): announce the per-file writes
            if loaded.status is not Status.NotRun:
                if not loaded.is_ok:
                    return loaded
                if not loaded.value:
                    blocks = await self._unloaded_write_blocks(host)
                    if not blocks.is_ok:
                        return blocks  # declined (NotRun) or failed: no reset is guessed
                    if blocks.value:
                        action = f"echo 1 > {path_operand(f'{KERNEL_GCOV_DEBUGFS}/reset')}"
                        global_reset = True
            script = _kernel_reset_script(gcov_path, action)
            zero = await self._run_sudo(host, script)
            if not zero.is_ok and zero.status is not Status.NotRun:
                return self._kernel_gcov_error(zero)
            if zero.is_ok and NOTHING_TO_CLEAR in (zero.value or ""):
                logger.debug(
                    "%s has no gcov tree at %s: nothing to clear", self.module_name, self.gcov_path
                )
            elif zero.is_ok and global_reset:
                logger.warning(
                    "%s is not loaded, and this kernel offers no safe way to clear an "
                    "unloaded module's gcov counters alone: every gcov counter on the host "
                    "was cleared (%s/reset)",
                    self.module_name,
                    KERNEL_GCOV_DEBUGFS,
                )
            # A NotRun here (the session declining under --dry-run) falls
            # through to the shared delete below, which announces its own
            # command and carries the same NotRun back as the overall result.
        # The kernel wrote the files as root: the default delete, elevated
        # because the kind's cov_dir is root-owned (cov_dir_root_owned).
        return await super().reset_coverage(host)

    def _kmodcov_file(self, name: str) -> str:
        return f"{KMODCOV_SYSFS_ROOT}/{self.module_name}/kmodcov/{name}"

    def _kernel_gcov_error(self, result: Result) -> Result:
        """Build the friendly ``Error`` naming :attr:`gcov_path` for a failed kernel-gcov script.

        Called from both the read side (:meth:`_prepare_kernel`) and the write
        side (:meth:`reset_coverage`'s kernel arm), so the wording covers both.
        """
        return Result(
            status=Status.Error,
            msg=f"cannot read or write {self.gcov_path} — does this kernel have "
            f"CONFIG_GCOV_KERNEL, and is the module loaded or its data kept "
            f"(gcov_persist=1)? ({result.msg})",
        )

    async def _unloaded_write_blocks(self, host: Any) -> Result:
        """Whether writing an unloaded module's gcov entry blocks on *host*'s kernel.

        Reads ``uname -r``; ``value`` carries the answer. A declined read is
        ``Status.NotRun`` and a failed one ``Status.Error`` naming ``uname -r``'s
        own message, never a guess. A release read but not parsed counts as
        blocking, so the caller takes the path that always returns.
        """
        result = await host.run("uname -r")
        if result.status is Status.NotRun:
            return Result(status=Status.NotRun)
        if not result.is_ok:
            return Result(status=Status.Error, msg=f"uname -r failed: {result.only.output.strip()}")
        match = re.match(r"(\d+)\.(\d+)", result.only.output.strip())
        blocks = match is None or (int(match[1]), int(match[2])) >= FIRST_BLOCKING_UNLOADED_WRITE
        return Result(status=Status.Success, value=blocks)

    async def _module_loaded(self, host: Any) -> Result:
        """Read ``lsmod`` once; ``value`` carries whether this module is resident.

        Unlike :meth:`is_installed` (whose ``bool`` return cannot carry a
        decline), this is what the coverage hooks call: ``Status.NotRun`` on a
        declined read propagates as-is — the session already announced the
        decline — and a failed (non-declined) read becomes ``Status.Error``
        naming ``lsmod``'s own message, rather than being silently read as
        "not installed".
        """
        listing = await host.lsmod()
        if listing.status is Status.NotRun:
            return Result(status=Status.NotRun)
        if not listing.is_ok:
            return Result(status=Status.Error, msg=f"lsmod failed: {listing.msg}")
        return Result(status=Status.Success, value=self.module_name in listing.value)

    async def _run_sudo(self, host: Any, script: str) -> Result:
        """Run *script* under sudo through the host's shell session; a plain Result.

        A result whose status is ``Status.NotRun`` is the session declining
        the command under ``otto --dry-run`` — it is returned as-is
        (``Result(status=Status.NotRun)``), never mapped to ``Status.Error``, so both
        hooks propagate the decline and the remote fetcher
        (:mod:`otto.coverage.fetcher.remote`) treats it as a dry run rather
        than a failure.
        """
        from .privilege import run_sh_elevated  # function-local: off the host import path

        result = await run_sh_elevated(host, script)
        if result.status is Status.NotRun:
            return Result(status=Status.NotRun)
        output = result.only.output if hasattr(result, "only") else ""
        if result.is_ok:
            return Result(status=Status.Success, value=output)
        output = output.strip()
        return Result(status=Status.Error, msg=f"`{script}` failed: {output}")

    async def _prepare_module(self, host: Any) -> Result:
        loaded = await self._module_loaded(host)
        if loaded.status is not Status.NotRun:
            if not loaded.is_ok:
                return loaded
            if not loaded.value:
                # Unloaded: otto_kmodcov dumped at KMODCOV_EXIT(); the files are already there.
                return Result(status=Status.Success)
        # lsmod declined (dry run) or the module is loaded: announce the
        # sysfs write either way — a decline here becomes the session's own
        # [DRY RUN] line, and the overall result mirrors it (Status.NotRun).
        dump = self._kmodcov_file("dump")
        result = await self._run_sudo(host, f"echo 1 > {path_operand(dump)}")
        if result.status is Status.NotRun or result.is_ok:
            return result
        return Result(
            status=Status.Error,
            msg=f"cannot write {dump} — {await self._kmodcov_context(host)}; was the "
            f"module built with its consumer snippet? Or see dmesg: a dump that cannot read "
            f"the .gcda fails and keeps the file ({result.msg})",
        )

    async def _prepare_kernel(self, host: Any) -> Result:
        assert self.gcov_path is not None  # noqa: S101 — the builder requires it for this method
        rel = self.gcov_path[len(KERNEL_GCOV_DEBUGFS) + 1 :]
        cov_dir = cov_dir_of(self)
        # debugfs entries report size 0, so `cp` and `scp` fetch nothing; `cat`
        # reads them whole. The tree is kept relative to the gcov root, which
        # is the GCOV_PREFIX layout every other method produces. Guarded by
        # `test -d` first: an empty `find` (a missing gcov_path) would
        # otherwise exit 0 via the trailing `while` loop's own status —
        # nothing to iterate is not the same as "reached the path". Paths are
        # individually quoted (path_operand); the whole script is wrapped once
        # more in `sh -c` by run_sh_elevated (through _run_sudo).
        gcov_root = path_operand(KERNEL_GCOV_DEBUGFS)
        rel_q = path_operand(rel)
        dest = path_operand(cov_dir)
        script = (
            f'cd {gcov_root} && test -d {rel_q} && find {rel_q} -name "*.gcda" -type f | '
            f'while read -r f; do mkdir -p {dest}/"$(dirname "$f")" && '
            f'cat "$f" > {dest}/"$f" || exit 1; done'
        )
        result = await self._run_sudo(host, script)
        if result.status is Status.NotRun or result.is_ok:
            return result
        return self._kernel_gcov_error(result)


def _per_file_reset(gcov_path: str) -> str:
    """Return the shell that writes ``1`` to every ``.gcda`` under *gcov_path*, failing on any."""
    return (
        f'find {path_operand(gcov_path)} -name "*.gcda" -type f | '
        'while read -r f; do echo 1 > "$f" || exit 1; done'
    )


def _kernel_reset_script(gcov_path: str, action: str, gcov_root: str = KERNEL_GCOV_DEBUGFS) -> str:
    """Return the kernel reset: *action* on the tree, the token with only the root, else fail.

    *gcov_root* is the kernel's gcov tree; a test points it at a directory of its own.
    """
    return (
        f"if test -d {path_operand(gcov_path)}; then {action}; "
        f"elif test -d {path_operand(gcov_root)}; then echo {NOTHING_TO_CLEAR}; "
        "else exit 1; fi"
    )


def _kmod_kind(entry: DeclaredEntry, host: "Host") -> KmodProduct:
    """Build the ``kmod`` product kind (:meth:`KmodProduct.from_entry`)."""
    return KmodProduct.from_entry(entry, host)
