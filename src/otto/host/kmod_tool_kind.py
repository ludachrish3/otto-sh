"""
The built-in ``kmod`` DEV-TOOL kind, and its ``kmodcov`` subtype.

A kernel module a project places on a host as tooling rather than as software
under test: a tracer, a test driver, or — the subtype — the otto_kmodcov
coverage library. The kernel's module loader drives the verbs, exactly as
for the ``kmod`` PRODUCT kind (:mod:`otto.host.kmod_kind`): ``install`` is
:meth:`~otto.host.unix_host.UnixHost.load`, ``uninstall`` is
:meth:`~otto.host.unix_host.UnixHost.unload`, ``is_installed`` reads
:meth:`~otto.host.unix_host.UnixHost.lsmod`. What differs is the lifecycle a
dev tool has: installed by ``install-tools`` before any product, removed by
``uninstall-tools`` or by ``cleanup`` after every product, never part of the
product ``is_installed`` answer — and no coverage of its own, so none of the
product kind's coverage params exist here.

``kmodcov`` fixes the module name to ``otto_kmodcov`` and adds the library's
interface check: a built ``.ko`` reports ``<otto version>+kmodcov<n>`` through
``MODULE_VERSION`` (:mod:`otto.kmodcov`), and one whose ``n`` is not in
``otto.kmodcov.formats.KMODCOV_INTERFACE_READ_VERSIONS`` is refused — at lab
load when the file exists, and again at ``install``, before it is ever loaded. Lab load also
refuses both ways the binding can fail: a host matching two kmodcov entries (a
host has one kernel and holds one otto_kmodcov), and a host whose
``coverage = "module"`` product matches none. Which product needs the
library, and how it is loaded on demand, is the product kind's side
(:mod:`otto.host.kmod_kind`).
"""

import shlex
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple

from typing_extensions import Self, override

from ..declared import DeclaredEntry, entry_origin
from ..result import Result
from ..utils import Status, anchor_path
from .dev_tool import DevTool
from .product import (
    SUDO_ASSUMED,
    ProductPlan,
    elevates,
    override_note,
    planned_final_path,
    planned_stage_dir,
    resolve_entry_stage_dir,
    stage_artifact,
    stage_dir_key,
    stage_dir_of_plan,
    stage_lines,
    staged_path,
    sudo_line_when,
)
from .shell_kind import (
    entry_label,
    install_dir_param,
    refuse_unknown_params,
    replaces_kind_stage,
    stage_dir_param,
    str_param,
    subclass_field_names,
    subclass_fields,
)

if TYPE_CHECKING:
    from .host import Host

KMODCOV_MODULE_NAME = "otto_kmodcov"
"""What ``/proc/modules`` shows for the library; the ``kmodcov`` kind fixes it."""

_VALID = "artifact, stage_dir, install_dir, module_name, params"
_VALID_KMODCOV = "artifact, stage_dir, install_dir, params, source"
MODULE_VERBS = ("load", "unload", "lsmod", "insmod")
"""The verbs a host must carry to hold a kernel module (the kmod product and tool check them)."""


def insmod_command(path: PurePosixPath | Path | str, params: str) -> str:
    """Return the ``insmod`` line for the staged module at *path*, *params* appended verbatim.

    The one place the line is spelled: :meth:`~otto.host.unix_host.UnixHost.insmod`
    runs it and :func:`insmod_plan_line` prints it.
    """
    from .shell_quote import path_operand  # function-local: off the host import path

    params = params.strip()
    return f"insmod {path_operand(path)}{f' {params}' if params else ''}"


def insmod_plan_line(path: str, params: str, *, elevated: bool) -> str:
    """Return the plan's line for ``host.insmod(path, params=...)``.

    *elevated* is whether it runs under ``sudo`` (``elevates``).
    """
    return sudo_line_when(insmod_command(path, params), elevated=elevated)


async def insmod_staged(item: Any, host: Any, params: str) -> Result:
    """Run ``insmod`` on *item*'s file at its final path (:func:`staged_path`), keeping it there.

    The one install of the kmod product and the kmod dev tool: staging
    (``stage_artifact``) already put the ``.ko`` in
    its ``install_dir`` or ``stage_dir``, and nothing is removed afterwards.
    """
    return await host.insmod(await staged_path(item, host), params=params, name=item.module_name)


class StagingAndInsmod(NamedTuple):
    """The kmod plan's staging lines and its ``insmod`` line (:func:`staging_and_insmod_lines`)."""

    stage: list[str]
    """The stage lines; empty when the item's class replaced ``stage``."""
    insmod: str
    """The ``insmod`` line, naming the file's final path."""


def staging_and_insmod_lines(
    item: Any, host: Any, *, directory: str, params: str, elevated: bool
) -> StagingAndInsmod:
    """Return the plan's stage lines and its ``insmod`` line for *item*'s ``.ko`` on *host*.

    :func:`insmod_staged`'s preview: *directory* is the planned stage directory, and the
    ``insmod`` names ``planned_final_path``. A ``stage`` the item's class
    replaced over its kind's (:func:`~otto.host.shell_kind.replaces_kind_stage`)
    is not previewed, as ``shell_plan`` drops it: no
    stage lines.
    """
    stage = (
        []
        if replaces_kind_stage(item)
        else stage_lines(
            host=host,
            local=item.artifact,
            directory=directory,
            install_dir=item.install_dir,
            elevated=elevated,
        )
    )
    return StagingAndInsmod(
        stage, insmod_plan_line(planned_final_path(item, host), params, elevated=elevated)
    )


async def module_resident(host: Any, module_name: str) -> bool:
    """Resident when ``lsmod`` SUCCEEDS and lists *module_name*; a failed read is not-installed.

    The one answer for the kmod product and the kmod dev tool, whose
    ``is_installed`` both ask here.
    """
    listing = await host.lsmod()
    return listing.is_ok and module_name in listing.value


async def unload_module(host: Any, module_name: str) -> Result:
    """``rmmod`` through the host's own verb: the kmod product's and the dev tool's uninstall."""
    return await host.unload(module_name)


def _residency_gap(module_name: str, host_id: str, *, as_library: bool) -> str:
    """Return the gap line for the residency ``install`` reads, standalone or as a library."""
    resident = f"whether {module_name} is already resident on {host_id} (cat /proc/modules): "
    if as_library:
        return resident + "the library is loaded only when it is not"
    return resident + "install skips a resident module, uninstall runs rmmod only for one"


def library_plan(tool: "KmodTool", plan: ProductPlan, host: Any) -> ProductPlan:
    """Return how a consuming product's plan embeds *tool*'s own *plan* on *host*.

    *plan* is the tool's public plan, so the lines a subclass adds in its own
    ``plan`` are embedded too. As a library the tool is loaded only when it is
    not already resident and is never unloaded by the product: the uninstall
    lines go with their override note, the residency gap says so, and the
    sudo gap is left to the product's own line. Its install lines are the
    tool's stage lines (the library's ``PUT`` and any move into its
    ``install_dir``) then its own install lines, and its refusal is the
    tool's. The residency and sudo gaps are matched as these exact
    lines, so a subclass that rewords them keeps its own wording.
    """
    host_id = getattr(host, "id", "?")
    standalone = _residency_gap(tool.module_name, host_id, as_library=False)
    library = _residency_gap(tool.module_name, host_id, as_library=True)
    dropped = {SUDO_ASSUMED.format(host=host_id), override_note(tool, "uninstall", plan)}
    return ProductPlan(
        install=[*plan.stage, *plan.install],
        unchecked=[
            library if line == standalone else line
            for line in plan.unchecked
            if line not in dropped
        ],
        install_refused=plan.install_refused,
    )


def unload_line(module_name: str, *, elevated: bool) -> str:
    """Return the line :meth:`~otto.host.unix_host.UnixHost.unload` makes for a resident module.

    ``unload`` normalises ``-`` to ``_`` before it quotes the name, and so does this.
    """
    command = f"rmmod {shlex.quote(module_name.replace('-', '_'))}"
    return sudo_line_when(command, elevated=elevated)


@dataclass(kw_only=True)
class KmodTool(DevTool):
    """A ``kind = "kmod"`` dev tool's runtime form."""

    takes_install_dir: ClassVar[bool] = True

    name: str
    artifact: Path
    install_dir: Path | None = None
    """Absolute directory the staged ``.ko`` is moved into; ``None`` leaves it in ``stage_dir``."""

    module_name: str = ""
    """What ``/proc/modules`` shows: the artifact stem with ``-`` → ``_`` unless declared."""

    params: str = ""
    """``insmod`` parameters, verbatim (no placeholders: a dev tool has no cov_dir)."""

    owner: str | None = None

    stage_dir: Path = field(default_factory=Path)
    """Directory the ``.ko`` is staged into before ``insmod``, in the host's
    path domain; empty means the host's ``default_dest_dir``. The same field,
    the same rule and the same resolution as a product's
    :attr:`~otto.host.product.Product.stage_dir`; the file stays where
    ``insmod`` ran it."""

    @property
    @override
    def stages_artifact(self) -> bool:
        """``stage`` puts the ``.ko`` at ``<stage_dir>/<basename>`` before the ``insmod``, so True.

        Inherited by :class:`KmodcovTool`, which stages the identical way.
        Without it the per-host collision check would skip every kernel-module
        dev tool, which is exactly the case a ``.ko`` basename shared with a
        product would overwrite.
        """
        return True

    async def resolved_stage_dir(self, host: "Host") -> Path:
        """Resolve :attr:`stage_dir` against *host*, absolutely.

        Delegates to :func:`~otto.host.product.resolve_entry_stage_dir`, the one
        implementation the product side uses too, so a dev tool and a product
        can never disagree about where a staged artifact lands — and, like
        the product side, what it returns is handed straight to ``host.load``
        and never resolved again.
        """
        return await resolve_entry_stage_dir(
            self, self.stage_dir, host, who=f"dev tool {self.name!r}"
        )

    def stage_key(self, *, host: "Host") -> str:
        """:attr:`stage_dir` as a lab-load key (:func:`~otto.host.product.stage_dir_key`)."""
        return stage_dir_key(self.stage_dir, host, who=f"dev tool {self.name!r}")

    def planned_stage_dir(self, host: "Host") -> str | None:
        """Return the stage directory the kind's plan names on *host*, or ``None`` when refused.

        :meth:`ArtifactProduct.planned_stage_dir
        <otto.host.product.ArtifactProduct.planned_stage_dir>`, for a kernel-module dev tool.
        It is this tool's directory string; the module function
        :func:`~otto.host.product.planned_stage_dir` is the internal resolver.
        """
        return stage_dir_of_plan(stage_dir=self.stage_dir, host=host, who=f"dev tool {self.name!r}")

    @classmethod
    def from_entry(cls, entry: DeclaredEntry, host: "Host") -> Self:
        """Build *cls* from a ``[[dev_tools]]`` entry's keys: the ``kmod`` dev-tool kind's parsing.

        Refuses a host without the module verbs. A subclass's own dataclass
        fields are keys of the same name (:func:`~otto.host.shell_kind.subclass_fields`).

        A subclass rarely overrides this; one that does calls
        ``super().from_entry(entry, host)`` to keep the kind's parsing and returns
        that instance. *entry* is read-only (never mutate ``entry.params``), and the
        fields a subclass adds with ``@dataclass`` are already read here.
        """
        _require_module_verbs(entry, host)
        params = dict(entry.params)
        artifact = _artifact_param(entry, params)
        stage_dir = stage_dir_param(entry, params)
        install_dir = install_dir_param(entry, params)
        module_name = str_param(entry, params, "module_name") or ""
        insmod_params = _params_param(entry, params)
        extra = subclass_fields(entry, cls, KmodTool, params)
        refuse_unknown_params(
            entry,
            params,
            entry_label(entry),
            ", ".join([_VALID, *subclass_field_names(cls, KmodTool)]),
        )
        return cls(
            name=entry.name,
            artifact=artifact,
            module_name=module_name,
            params=insmod_params,
            stage_dir=stage_dir,
            install_dir=install_dir,
            **extra,
        )

    def __post_init__(self) -> None:
        if not self.module_name:
            self.module_name = self.artifact.stem.replace("-", "_")

    @override
    async def stage(self, host: "Host") -> Result:
        """Put the ``.ko`` in its stage directory, then move it to ``install_dir`` if set."""
        return await stage_artifact(self, host, who=f"dev tool {self.name!r}")

    @override
    async def install(self, host: "Host") -> Result:
        """Load the module; a module of this name already resident is left in place.

        The ``.ko`` was staged by :meth:`stage` and is never removed.
        Idempotent, mirroring :meth:`~otto.host.unix_host.UnixHost.unload`:
        ``install-tools`` asked for twice, or a run whose ``cleanup`` never
        got to unload it, would otherwise reach an ``insmod`` that fails with
        ``File exists``. Under a dry run ``lsmod`` declines, so residency
        reads as false and the load's own decline is what gets announced.
        """
        if await self.is_installed(host):
            return Result(status=Status.Success)
        return await insmod_staged(self, host, self.params)

    @override
    async def uninstall(self, host: "Host") -> Result:
        return await unload_module(host, self.module_name)

    @override
    async def is_installed(self, host: "Host") -> bool:
        return await module_resident(host, self.module_name)

    @override
    def plan(self, host: "Host") -> ProductPlan:
        """Plan the load and the unload.

        A product's plan embeds this one as a library through :func:`library_plan`.
        """
        host_id = getattr(host, "id", "?")
        elevated = elevates(host)
        unchecked = [
            _residency_gap(self.module_name, host_id, as_library=False),
            *([SUDO_ASSUMED.format(host=host_id)] if elevated else []),
        ]
        unload = [unload_line(self.module_name, elevated=elevated)]
        where = planned_stage_dir(
            stage_dir=self.stage_dir, host=host, who=f"dev tool {self.name!r}"
        )
        if where.refusal is not None:
            # The refusal is the install's: rmmod needs no stage dir, so the
            # unload uninstall really runs is still planned.
            return ProductPlan(
                uninstall=unload, unchecked=[where.refusal, *unchecked], install_refused=True
            )
        stage, insmod = staging_and_insmod_lines(
            self, host, directory=where.directory, params=self.params, elevated=elevated
        )
        plan = ProductPlan(
            stage=stage,
            install=[insmod],
            uninstall=unload,
            unchecked=unchecked,
        )
        if where.unchecked is not None:
            plan.unchecked.insert(0, where.unchecked)
        return plan


def _require_module_verbs(entry: DeclaredEntry, host: Any) -> None:
    missing = [v for v in MODULE_VERBS if not callable(getattr(host, v, None))]
    if missing:
        raise ValueError(
            f"{entry_origin(entry)} {entry.name!r}: {entry_label(entry)} matched host "
            f"{getattr(host, 'id', '?')}, which has no {'/'.join(MODULE_VERBS)} — only Unix "
            "hosts can carry a kernel module"
        )


def _artifact_param(entry: DeclaredEntry, params: dict[str, Any]) -> Path:
    artifact = str_param(entry, params, "artifact", required=True)
    assert artifact is not None  # noqa: S101 — required=True raises above when missing
    if not artifact.endswith(".ko"):
        raise ValueError(
            f"{entry_origin(entry)} {entry.name!r}: 'artifact' must be a .ko, got {artifact!r}"
        )
    return anchor_path(Path(artifact), entry.base_dir)


def _params_param(entry: DeclaredEntry, params: dict[str, Any]) -> str:
    raw = str_param(entry, params, "params") or ""
    if "{" in raw or "}" in raw:
        raise ValueError(
            f"{entry_origin(entry)} {entry.name!r}: 'params' takes no placeholders "
            "(a dev tool has no "
            f"cov_dir), got {raw!r}"
        )
    return raw


def _kmod_tool_kind(entry: DeclaredEntry, host: "Host") -> KmodTool:
    """Build the ``kmod`` dev-tool kind (:meth:`KmodTool.from_entry`)."""
    return KmodTool.from_entry(entry, host)


@dataclass(kw_only=True)
class KmodcovTool(KmodTool):
    """A ``kind = "kmodcov"`` dev tool: the otto_kmodcov library built for one kernel."""

    source: Path | None = None
    """The vendored sources this build came from (for the drift advisory); optional."""

    def __post_init__(self) -> None:
        self.module_name = KMODCOV_MODULE_NAME

    @classmethod
    @override
    def from_entry(cls, entry: DeclaredEntry, host: "Host") -> Self:
        """Build *cls* from a ``[[dev_tools]]`` entry's keys: the ``kmodcov`` kind's parsing.

        Its keys differ from ``kmod``'s (no ``module_name``; ``source``). The
        interface check runs now when the ``.ko`` exists, on the built object,
        so a subclass is checked as the kind is.

        A subclass rarely overrides this; one that does calls
        ``super().from_entry(entry, host)`` to keep the kind's parsing and returns
        that instance. *entry* is read-only (never mutate ``entry.params``), and the
        fields a subclass adds with ``@dataclass`` are already read here.
        """
        _require_module_verbs(entry, host)
        params = dict(entry.params)
        artifact = _artifact_param(entry, params)
        stage_dir = stage_dir_param(entry, params)
        install_dir = install_dir_param(entry, params)
        insmod_params = _params_param(entry, params)
        if "cov_dir=" in insmod_params:
            raise ValueError(
                f"{entry_origin(entry)} {entry.name!r}: 'params' must not set cov_dir — that is a "
                "consumer's parameter, which otto passes to the product's own insmod"
            )
        source = str_param(entry, params, "source")
        extra = subclass_fields(entry, cls, KmodcovTool, params)
        refuse_unknown_params(
            entry,
            params,
            entry_label(entry),
            ", ".join([_VALID_KMODCOV, *subclass_field_names(cls, KmodcovTool)]),
        )
        tool = cls(
            name=entry.name,
            artifact=artifact,
            params=insmod_params,
            stage_dir=stage_dir,
            install_dir=install_dir,
            source=anchor_path(Path(source), entry.base_dir) if source else None,
            **extra,
        )
        if tool.artifact.is_file():
            problem = interface_problem(tool)
            if problem is not None:
                raise ValueError(f"{entry_origin(entry)} {problem}")
        return tool

    @override
    async def stage(self, host: "Host") -> Result:
        """Refuse a wrong-interface artifact before anything is sent, then stage it."""
        problem = interface_problem(self)
        if problem is not None:
            return Result(status=Status.Error, msg=problem)
        return await super().stage(host)

    @override
    async def install(self, host: "Host") -> Result:
        """Refuse a wrong-interface artifact, then load it unless it is already resident.

        The interface check runs FIRST, before the base class's residency
        short-circuit: a ``.ko`` this otto cannot drive is refused whether or
        not a module of that name happens to be loaded.
        """
        problem = interface_problem(self)
        if problem is not None:
            return Result(status=Status.Error, msg=problem)
        return await super().install(host)

    @override
    def plan(self, host: "Host") -> ProductPlan:
        """Plan as a :class:`KmodTool`, plus the interface check ``install`` runs first."""
        plan = super().plan(host)
        plan.unchecked.append(
            f"the interface check of {self.artifact} (modinfo MODULE_VERSION): a .ko this otto "
            "cannot drive is refused before anything is sent"
        )
        return plan


def interface_problem(tool: KmodcovTool) -> str | None:
    """Why *tool*'s ``.ko`` cannot be loaded by this otto, or ``None`` when it can.

    Absent file: "not built"; no ``MODULE_VERSION``: not an otto_kmodcov built
    from an export; a ``MODULE_VERSION`` carrying no ``+kmodcov<n>`` suffix: said
    in words, never as "kmodcovNone"; another interface number: the number. Every
    mismatch ends in the re-export remedy, which names the vendored directory
    only when the entry declares one — the artifact's parent is the BUILD
    directory, and advising an export into it would put sources where the
    ``.ko`` lands.
    """
    from ..kmodcov.formats import KMODCOV_INTERFACE_READ_VERSIONS
    from ..kmodcov.library import interface_of, modinfo_version

    if not tool.artifact.is_file():
        return f"{tool.name}: {tool.artifact} is not built (no such file)"
    version = modinfo_version(tool.artifact)
    if version is None:
        return (
            f"{tool.name}: {tool.artifact} carries no MODULE_VERSION — not an otto_kmodcov built "
            "from exported sources?"
        )
    found = interface_of(version)
    if found in KMODCOV_INTERFACE_READ_VERSIONS:
        return None
    reports = (
        f"reports {version}, which carries no kmodcov interface number"
        if found is None
        else f"reports {version} (interface kmodcov{found})"
    )
    remedy = (
        f"re-export the library with `otto cov kmodcov export {tool.source}` and rebuild"
        if tool.source is not None
        else "re-export the vendored library (declare `source` on the entry to have it named "
        "here) and rebuild"
    )
    drives = " or ".join(f"kmodcov{n}" for n in KMODCOV_INTERFACE_READ_VERSIONS)
    return (
        f"{tool.name}: {tool.artifact} {reports}, but this otto drives interface "
        f"{drives} — {remedy}"
    )


def kmodcov_tool_for(host: Any) -> KmodcovTool | None:
    """Find the kmodcov dev tool attached to *host*, or ``None`` (two are refused at lab load)."""
    for tool in getattr(host, "dev_tools", []):
        if isinstance(tool, KmodcovTool):
            return tool
    return None


def check_kmodcov_bindings(host: Any) -> None:
    """Refuse a host whose kmodcov binding cannot hold, on either side.

    Two rules: a host matching TWO kmodcov entries is refused — one kernel, one
    otto_kmodcov — and a host carrying a ``coverage = "module"`` kernel-module
    product but NO kmodcov entry is refused too, since that product's ``install``
    has no library to load.

    Called at the ingest chokepoint (:func:`otto.host.factory.apply_providers`)
    after the dev tools are attached.
    """
    from .kmod_kind import KmodProduct  # function-local: kmod_kind imports this module

    tools = [t for t in getattr(host, "dev_tools", []) if isinstance(t, KmodcovTool)]
    if len(tools) > 1:
        names = ", ".join(repr(t.name) for t in tools)
        raise ValueError(
            f"host {getattr(host, 'id', '?')}: {len(tools)} dev-tool entries of kind "
            f"'kmodcov' match it ({names}); a host runs one kernel and holds one otto_kmodcov — "
            "narrow their `match`es so exactly one applies"
        )
    needy = [
        p
        for p in getattr(host, "products", [])
        if isinstance(p, KmodProduct) and p.coverage == "module"
    ]
    if needy and not tools:
        names = ", ".join(repr(p.name) for p in needy)
        raise ValueError(
            f"products {names}: coverage 'module' on host {getattr(host, 'id', '?')} "
            "needs otto_kmodcov, and no dev-tool entry of kind 'kmodcov' matches that host — "
            "declare one naming the .ko built for its kernel (see the kernel-modules docs page)"
        )


def _kmodcov_tool_kind(entry: DeclaredEntry, host: "Host") -> KmodcovTool:
    """Build the ``kmodcov`` dev-tool kind (:meth:`KmodcovTool.from_entry`)."""
    return KmodcovTool.from_entry(entry, host)
