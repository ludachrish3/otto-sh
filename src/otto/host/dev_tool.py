"""
Development-tool lifecycle strategy for hosts.

A :class:`DevTool` is a unit of project-internal tooling deployed to a host —
debug probes, trace helpers, board-side scratch utilities. It is the
:class:`~otto.host.product.Product` shape *deliberately*: same ``ABC``, same
``name``/``owner``, same ``stage``/``install``/``uninstall``/``is_installed``,
same provider registry. Authoring knowledge transfers in both directions; a
project that can write a product can write a dev tool without learning a second
model.

What differs is the **lifecycle**, which is why this is a separate seam and a
separate list rather than a flag on :class:`~otto.host.product.Product`. Dev
tools are installed by ``install_tools(dev=True)`` and removed by ``cleanup()``,
and they are never part of ``is_installed()``'s answer — that question is about
the software under test. Sharing one list would make cleanup uninstall dev tools
as products and make a bare debug probe read as an installed product.

Dev tools are customized in project config or code, never lab data: a
``[[dev_tools]]`` entry in ``.otto/settings.toml`` declares the common cases
(see :mod:`otto.declared` and :func:`register_dev_tool_kind`), and a
:func:`register_dev_tool_provider` callback from a ``.otto`` init module
remains the code route for whatever the match table cannot express. A dev tool
is defined in data OR in code: a provider dev tool whose name a declared entry
holds is refused at ingest, naming both
(:func:`otto.host.product.defined_twice`). Lab data stays tooling-agnostic and
evolves independently of dev-tool code; declaring dev tools *in* lab data is
deliberately **not** supported.
"""

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from typing_extensions import Self, override

from ..declared import (
    KindBuilder,
    KindEntry,
    KindFactory,
    _check_resolved_kind_entry,
    _validate_kind_entry,
    declared_for_host,
)
from ..registry import Ref, Registry, Subscription, registration_boundary
from ..result import Result
from .product import (
    ProductPlan,
    _creates_stage_dir,
    declared_check,
    defined_twice,
    resolve_entry_stage_dir,
    run_declared_command,
    shell_plan,
    stage_artifact,
    stage_dir_key,
    stage_dir_of_plan,
    unplanned,
)

if TYPE_CHECKING:
    from ..declared import DeclaredEntry
    from .host import Host

__all__ = ["DevTool", "ShellTool", "register_dev_tool_kind", "register_dev_tool_provider"]

logger = logging.getLogger(__name__)


class DevTool(ABC):
    """A project-defined development tool deployed to a host (behavior contract).

    The :class:`~otto.host.product.Product` shape, deliberately: ``name``,
    ``owner``, ``stage``/``install``/``uninstall``/``is_installed``. Dev
    tools are internal per-board tooling (probes, helpers), installed by
    ``install_tools(dev=True)`` and removed by ``cleanup()`` — never part
    of ``is_installed()``'s product answer.
    """

    takes_install_dir: ClassVar[bool] = False
    """Whether a declared entry may name an ``install_dir``; ``True`` on the ``shell``
    and ``kmod`` tool classes (a ``class =`` subclass inherits it)."""

    @staticmethod
    def _moves_on(host: object) -> bool:
        """Whether *host* runs the ``mkdir``/``mv`` that moves the file into ``install_dir``.

        ``Product._moves_on``'s twin, which the declared build asks;
        ``_creates_stage_dir`` decides.
        """
        return _creates_stage_dir(host)

    install_dir: Path | None = None
    """Absolute directory the staged file is moved into, in the HOST's path domain;
    ``None`` leaves it in the stage directory."""

    name: str
    """Logical identity — used for logging, ``is_installed`` lookups, and dedup.
    Not a file path: a tool may be multi-file or installed from a package."""

    owner: str | None = None
    """Owning project's name, stamped at lab ingest from the registering-project
    marker (see :func:`otto.registry.registering_project`). ``None`` = attached
    outside any project's init import. Default per-project actions filter on this."""

    kind: str = "code"
    """The declared kind that built this tool (``"shell"``, ``"kmod"``, ...),
    stamped by :meth:`~otto.declared.KindBuilder.build`; ``"code"`` for a tool a
    provider constructed. Read by ``otto --list-tools``."""

    origin: str = "provider"
    """The origin of this tool, ``"declared"`` (a ``[[dev_tools]]`` entry) or
    ``"provider"`` (a :func:`register_dev_tool_provider` callback). Stamped at
    ingest; read by ``otto --list-tools``."""

    source_entry: "DeclaredEntry | None" = None
    """The ``[[dev_tools]]`` entry that built this tool, stamped by
    :meth:`~otto.declared.KindBuilder.build`; ``None`` for a provider tool.
    ``otto --list-tools`` uses it to tell which entries built somewhere."""

    @property
    def stages_artifact(self) -> bool:
        """Whether this tool puts a FILE at ``<stage_dir>/<artifact basename>``.

        The dev-tool half of
        :attr:`Product.stages_artifact <otto.host.product.Product.stages_artifact>`,
        and it must exist HERE rather than only on the concrete kinds: the
        per-host staging-collision check
        (:func:`otto.host.product.check_stage_collisions`) reads it off both
        seams, and a tool that simply lacked the attribute would be skipped
        silently — exempting the very thing the check is for. False on the
        base: a tool is free to install itself from a package feed and place
        no file at all.
        """
        return False

    @abstractmethod
    async def stage(self, host: "Host") -> Result:
        """Transfer/place this tool's artifacts onto *host* (no install).

        Return any :class:`~otto.result.Result` — a bare one, or the
        :class:`~otto.result.CommandResult` of the command that did the work,
        whose retcode and output then reach the CLI's exit code untouched.
        """
        ...

    @abstractmethod
    async def install(self, host: "Host") -> Result:
        """Install this tool's already-staged artifacts on *host*."""
        ...

    @abstractmethod
    async def uninstall(self, host: "Host") -> Result:
        """Remove this tool from *host*."""
        ...

    @abstractmethod
    async def is_installed(self, host: "Host") -> bool:
        """Return True when this tool is currently installed on *host*."""
        ...

    def plan(self, host: "Host") -> ProductPlan:
        """Describe what ``stage``, ``install`` and ``uninstall`` would do on *host*.

        Pure and synchronous: built from configuration and *host*'s declared
        attributes, never from a command. The base does not guess: empty step
        lists and one ``unchecked`` line naming this class, so a code-defined
        tool shows as an honest gap until its author describes it. The
        built-in kinds override this, and a unit test runs their real hooks
        against a recording host to keep the description equal to the deed.
        """
        del host  # the base describes the class, not the host
        return unplanned(obj=self)


@dataclass(kw_only=True)
class ShellTool(DevTool):
    """The ``shell`` dev-tool kind: one artifact staged with ``host.put``, three command strings.

    The dev-tool twin of :class:`~otto.host.product.ShellProduct`, with the
    same keys, defaults and plan, run through the same module functions; it
    has no coverage members, since a dev tool has no coverage. A
    ``kind = "shell"`` ``[[dev_tools]]`` entry builds this class; a
    ``class = "pkg.mod:Sub"`` entry naming a subclass builds that subclass
    from the same keys (:meth:`from_entry`).
    """

    takes_install_dir: ClassVar[bool] = True

    artifact: Path
    """Local path to the artifact file to stage onto the host."""

    name: str = ""
    """Logical name; defaults to ``artifact.name`` when left empty."""

    install_dir: Path | None = None
    """Absolute directory the staged file is moved into; ``None`` leaves it in ``stage_dir``."""

    stage_dir: Path = field(default_factory=Path)
    """Directory on the host the artifact is staged into; empty means the host's
    ``default_dest_dir``, then the login home -- the rule a product's
    :attr:`~otto.host.product.Product.stage_dir` follows."""

    install_cmd: str | None = None
    """The ``install`` command string; ``None`` = nothing to run."""

    uninstall_cmd: str | None = None
    """The ``uninstall`` command string; ``None`` = nothing to run."""

    check_cmd: str | None = None
    """The ``check`` command string; installed when it succeeds, ``None`` = never installed."""

    def __post_init__(self) -> None:
        if not self.name:
            self.name = self.artifact.name

    @classmethod
    def from_entry(cls, entry: "DeclaredEntry", host: "Host") -> Self:
        """Build *cls* from a ``[[dev_tools]]`` entry's keys: the ``shell`` kind's parsing.

        The one parsing :meth:`~otto.host.product.ShellProduct.from_entry`
        uses, without the product-only coverage keys, which it refuses.

        A subclass rarely overrides this; one that does calls
        ``super().from_entry(entry, host)`` to keep the kind's parsing and returns
        that instance. *entry* is read-only (never mutate ``entry.params``), and the
        fields a subclass adds with ``@dataclass`` are already read here.
        """
        from .shell_kind import shell_args  # function-local: shell_kind imports this module

        del host  # the shell kind reads nothing off the host
        return cls(**shell_args(entry, cls, ShellTool))

    @property
    @override
    def stages_artifact(self) -> bool:
        """Return True, since the artifact lands at ``<stage_dir>/<artifact basename>``."""
        return True

    async def resolved_stage_dir(self, host: "Host") -> Path:
        """Resolve :attr:`stage_dir` against *host*, absolutely.

        Through :func:`~otto.host.product.resolve_entry_stage_dir`, as a product does.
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
        <otto.host.product.ArtifactProduct.planned_stage_dir>`, for a dev tool.
        It is this tool's directory string; the module function
        :func:`~otto.host.product.planned_stage_dir` is the internal resolver.
        """
        return stage_dir_of_plan(stage_dir=self.stage_dir, host=host, who=f"dev tool {self.name!r}")

    @override
    async def stage(self, host: "Host") -> Result:
        """Transfer the artifact (``otto.host.product.stage_artifact``)."""
        return await stage_artifact(self, host, who=f"dev tool {self.name!r}")

    @override
    async def install(self, host: "Host") -> Result:
        """Run :attr:`install_cmd` on *host*; no command is a success."""
        return await run_declared_command(host, self.install_cmd)

    @override
    async def uninstall(self, host: "Host") -> Result:
        """Run :attr:`uninstall_cmd` on *host*; no command is a success."""
        return await run_declared_command(host, self.uninstall_cmd)

    @override
    async def is_installed(self, host: "Host") -> bool:
        """Run :attr:`check_cmd` on *host*: installed when it succeeds; no command is False."""
        return await declared_check(host, self.check_cmd)

    @override
    def plan(self, host: "Host") -> ProductPlan:
        """Plan the staging and the command strings (``otto.host.product.shell_plan``)."""
        return shell_plan(self, host, kind_cls=ShellTool, noun="dev tool")


DevToolProvider = Callable[["Host"], Iterable[DevTool] | None]
"""A function that, given a host, returns the dev tools it should carry.

Registered from a ``.otto`` init module via :func:`register_dev_tool_provider`
and run once per lab-ingested host. All tooling knowledge stays in project code;
lab data never names a dev tool."""

DEV_TOOL_PROVIDERS: "Subscription[DevToolProvider]" = Subscription(
    "dev tool provider", register_hint="otto.host.register_dev_tool_provider()"
)
"""The registered dev tool providers, in registration order, each with its registering project.

Separate from ``product.PRODUCT_PROVIDERS`` on purpose — each seam owns its
subscription, so a provider can never attach to the other seam's."""


def registered_dev_tool_providers() -> list[tuple[DevToolProvider, str | None]]:
    """Return a snapshot of the registered dev tool providers, in registration order.

    The twin of :func:`otto.host.product.registered_product_providers`: each item
    pairs the provider with the name of the project that registered it. A snapshot
    list built from the subscription.
    """
    return [(s.value, s.project) for s in DEV_TOOL_PROVIDERS.items()]


@registration_boundary
def register_dev_tool_provider(provider: DevToolProvider) -> None:
    """Register a function that decides which dev tools a host carries.

    Call from an init module listed in ``.otto/settings.toml`` — the same
    extension hook the other host strategies use. The provider runs once per
    lab-ingested host; inspect the host's tooling-agnostic attributes
    (``element.name``, ``element.id``, ``element.metadata``,
    ``element.resources``, ``os_type``, ``id``, ``ip``, ``source_lab``,
    ``metadata``)
    and return the dev tools that host should carry (or ``None``/``[]`` for
    none). Behavior lives in code; lab data stays tooling-agnostic.

    The registering project is captured **here**, not at ingest: this call runs
    inside that project's init import, whereas the provider runs long after,
    when the marker is gone.

    A returned instance must accept ``kind``, ``origin`` and ``owner``
    attribute assignment: ingest stamps all three on it.
    """
    DEV_TOOL_PROVIDERS.subscribe(value=provider)


DEV_TOOL_KINDS: "Registry[KindEntry[DevTool]]" = Registry(
    "dev tool kind",
    entry=KindEntry,
    register_hint="otto.host.dev_tool.register_dev_tool_kind()",
    validate=_validate_kind_entry,
    check_resolved=_check_resolved_kind_entry,
)
"""Named factories for settings-declared dev tools (spec 2026-09-01 §5-§6).

Separate from :data:`otto.host.product.PRODUCT_KINDS` on purpose — each
seam owns its registry, the same two-list reasoning as the providers.

The built-in kinds are registered below by :class:`~otto.registry.Ref`, so no
kind module is imported until a declared entry names it.
:data:`DEV_TOOL_KIND_BUILDER` builds the declared entries from it."""

DEV_TOOL_KIND_BUILDER: "KindBuilder[DevTool]" = KindBuilder(
    DEV_TOOL_KINDS,
    class_factory=Ref(target="otto.host.shell_kind:build_dev_tool_class"),
    class_resolver=Ref(target="otto.host.shell_kind:resolve_dev_tool_class"),
)
"""Builds the ``[[dev_tools]]`` entries a host matches, from :data:`DEV_TOOL_KINDS`."""


@registration_boundary
def register_dev_tool_kind(
    name: str,
    factory: "KindFactory[DevTool] | Ref",
    *,
    overwrite: bool = False,
    kind_class: "type[DevTool] | Ref | None" = None,
) -> None:
    """Register a dev tool *kind* — the code a ``[[dev_tools]]`` entry binds to.

    Call from an init module listed in ``.otto/settings.toml``, the same
    extension hook :func:`register_dev_tool_provider` uses. The factory
    receives the parsed :class:`~otto.declared.DeclaredEntry` (whose
    ``params`` carry every non-reserved TOML key) and the matched host, and
    returns the :class:`DevTool` to attach; it should validate its params and
    raise ``ValueError`` naming the entry on a bad one — a misdeclared entry
    fails ingest loudly, exactly as a misconfigured provider does.

    *factory* may be a :class:`~otto.registry.Ref` (``"module:function"``),
    imported and checked when a declared entry first names the kind.

    *kind_class* is the kind's :class:`DevTool` class, so a ``[[dev_tools]]``
    ``class =`` entry may subclass it, exactly as
    :func:`~otto.host.product.register_product_kind`'s *kind_class*.

    Raises
    ------
    TypeError
        If *factory* is not callable, or *kind_class* has no ``from_entry``
        classmethod (a ``Ref``'d one is checked once imported).
    """
    DEV_TOOL_KINDS.register(
        name=name, entry=KindEntry(factory, kind_class=kind_class), overwrite=overwrite
    )


def apply_declared_dev_tools(host: "Host") -> None:
    """Attach the settings-declared dev tools admitted for *host*.

    Called at the ingest chokepoint BEFORE :func:`apply_dev_tool_providers`:
    running first is what lets the provider loop enforce the one-definition
    rule: a provider instance whose name a declared entry holds is refused,
    naming both. Entry collection and the §5
    ``[project]`` gate live in :func:`otto.declared.declared_for_host`;
    matching, first-match-wins and owner stamping in
    :meth:`~otto.declared.KindBuilder.build`. A dev tool whose name the host
    already carries is skipped, the provider loop's identical guard.

    The §5 gate itself is not separate per seam here: both declared loops
    share the one implementation in :func:`otto.declared.declared_for_host`.
    What stays separate is :data:`DEV_TOOL_KINDS` and its target list — a
    declared entry built from this registry only ever lands on
    ``host.dev_tools``, never on ``host.products``, the same two-list
    reasoning as the provider registries.
    """
    seen = {t.name for t in host.dev_tools}
    for tool in DEV_TOOL_KIND_BUILDER.build(declared_for_host(host, "declared_dev_tools"), host):
        if tool.name in seen:
            logger.debug("declared dev tool: skipping duplicate %r on host %s", tool.name, host.id)
            continue
        host.dev_tools.append(tool)
        seen.add(tool.name)


def apply_dev_tool_providers(host: "Host") -> None:
    """Run every registered provider against *host*, attaching their dev tools.

    Called at the single lab-ingest chokepoint
    (:func:`otto.host.factory.create_host_from_dict`). Providers run in
    registration order and their results are concatenated onto
    ``host.dev_tools`` — never onto ``host.products``, so the tool lifecycle
    stays out of the product lifecycle's answers. A dev tool whose
    :attr:`DevTool.name` already appears on the host is skipped (deduplication
    guards two overlapping providers) — unless the holder is a declared entry,
    which is a refusal: a dev tool is defined in data OR in code
    (:func:`otto.host.product.defined_twice`). A provider that raises propagates — a
    misconfigured provider fails ingest loudly.

    Each attached dev tool is stamped with :attr:`DevTool.owner` — the project that
    registered the provider — unless the tool already names an owner, which lets
    one project hand a tool to another's ownership deliberately. It is also stamped
    ``kind = "code"`` and ``origin = "provider"``; a tool dropped because its
    name was taken goes to ``host.shadowed_dev_tools`` (see
    :func:`otto.host.product.apply_product_providers`).

    A provider is SKIPPED — not called — when its registering project's
    ``[project]`` declaration does not target the host
    (:func:`~otto.config.scope.host_targeted`, a container by its parent;
    spec §5), under the identical rule and the identical carve-outs
    :func:`otto.host.product.apply_product_providers` documents. Gated here in
    its own right, not inherited from that seam: the two registries are
    deliberately separate, so a gate present in one loop and absent from the
    other would leave a project free to hang debug tooling on any host it liked.
    """
    from ..config.scope import host_targeted  # function-scope: import-light seam
    from ..declared import (
        scope_for_project,
    )  # at call time: a patch of the owner reaches both seams

    seen = {t.name for t in host.dev_tools}
    for provider, provider_owner in registered_dev_tool_providers():
        if host.source_lab and not host_targeted(scope_for_project(provider_owner), host):
            logger.debug(
                "dev tool provider: project %r does not target host %s of lab %r — not run",
                provider_owner,
                host.id,
                host.source_lab,
            )
            continue
        for tool in provider(host) or ():
            if tool.owner is None:
                tool.owner = provider_owner
            tool.kind = "code"
            tool.origin = "provider"
            if tool.name in seen:
                holder = next((t for t in host.dev_tools if t.name == tool.name), None)
                if holder is not None and getattr(holder, "origin", "provider") == "declared":
                    raise ValueError(defined_twice("dev_tools", holder, provider, provider_owner))
                logger.debug(
                    "dev tool provider: skipping duplicate %r on host %s",
                    tool.name,
                    host.id,
                )
                host.shadowed_dev_tools.append((host.id, tool))
                continue
            host.dev_tools.append(tool)
            seen.add(tool.name)


def _register_builtin_kinds() -> None:
    """Register otto's built-in kinds by reference; no kind module is imported here."""
    for kind, module, factory, cls in [
        ("shell", "otto.host.shell_kind", "_shell_tool_kind", "otto.host.dev_tool:ShellTool"),
        (
            "kmod",
            "otto.host.kmod_tool_kind",
            "_kmod_tool_kind",
            "otto.host.kmod_tool_kind:KmodTool",
        ),
        (
            "kmodcov",
            "otto.host.kmod_tool_kind",
            "_kmodcov_tool_kind",
            "otto.host.kmod_tool_kind:KmodcovTool",
        ),
    ]:
        DEV_TOOL_KINDS.register(
            name=kind,
            entry=KindEntry(Ref(target=f"{module}:{factory}"), kind_class=Ref(target=cls)),
        )


_register_builtin_kinds()
