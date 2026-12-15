"""
The ``docker_compose`` product kind: a compose use-case as a product.

``install`` deploys the use-case on the product's host, which is its docker
parent (:func:`~otto.docker.deployment.deploy`: build, stage, ``up``, and a
receipt of the inputs); ``uninstall`` tears it down
(:func:`~otto.docker.deployment.teardown`). The kind restates none of the
deploy's decisions: the parent rule, the compose project name, the commands
and the staging paths all come from the deploy code it calls.

Two questions are kept apart. :meth:`DockerComposeProduct.is_installed` asks
whether the compose project has a service container on the parent, running
or not, so a partial or stopped stack still counts as there and is torn down
by ``uninstall``. :meth:`DockerComposeProduct.is_current` asks whether the
stack is healthy (at least one container running and every other one
exited with code 0, ``docker compose run`` one-offs ignored) AND the receipt
the last deploy left matches the inputs this machine holds now; a stack
that is installed but not current is deployed again by ``install``.

What a project's compose adapter adds, changes or names is outside the
receipt: an edit that only an adapter sees does not make the stack out of
date.

The kind writes no coverage counters (``uses_cov_dir`` is false) and brings
up lab hosts (``creates_hosts`` is true): the use-case's containers, which
other products may be installed on.
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from typing_extensions import Self, override

from ..declared import DeclaredEntry, entry_origin
from ..host.errors import HostCommandError, StagingRefusedError
from ..host.host import is_dry_run
from ..host.product import Product, ProductPlan
from ..host.shell_kind import (
    bool_param,
    entry_label,
    refuse_unknown_params,
    str_list_param,
    str_param,
    subclass_field_names,
    subclass_fields,
)
from ..result import CommandNotRunError, Result
from ..utils import Status, anchor_path
from .build import DockerImageConfigError
from .compose import stack_healthy, stack_present
from .deployment import (
    UseCaseSite,
    deploy,
    plan_use_case,
    teardown,
    use_case_site,
)
from .observe import DockerVerbError, compose_logs
from .receipt import local_receipt, read_receipt
from .resolve import UseCaseResolutionError

if TYPE_CHECKING:
    from ..host.host import Host

logger = logging.getLogger(__name__)

_VALID = "use_case, build, env_files"

_REFUSALS = (UseCaseResolutionError, DockerVerbError, StagingRefusedError, DockerImageConfigError)
"""What the deploy code raises when the configuration refuses, before any host is touched."""

_UNANSWERED = (OSError, HostCommandError, ValueError, *_REFUSALS)
"""What stops a read-only question (current? which logs?) from being answered.

``ValueError`` is the selection refusing a configuration, such as two
composes declaring different users for one service; ``install`` reports
that one itself, through ``deploy``."""

_FAILURES = (HostCommandError, OSError, *_REFUSALS)
"""What ``deploy`` and ``teardown`` raise for a deploy that could not be done or was refused."""


@dataclass(kw_only=True)
class DockerComposeProduct(Product):
    """A ``kind = "docker_compose"`` entry's runtime form."""

    uses_cov_dir: ClassVar[bool] = False
    """The stack's containers write no counters for otto to collect as this product's."""

    creates_hosts: ClassVar[bool] = True
    """Installing it brings up the use-case's container hosts."""

    name: str
    """The product's name."""

    use_case: str
    """The compose use-case deployed on the product's host."""

    build: bool = True
    """Build the participating projects' declared images before ``up``."""

    env_files: tuple[Path, ...] = ()
    """``K=V`` files merged into the deploy's env, anchored at the declaring project."""

    @classmethod
    def from_entry(cls, entry: DeclaredEntry, host: "Host") -> Self:
        """Build *cls* from a ``[[products]]`` entry's keys: the ``docker_compose`` kind's parsing.

        ``use_case`` is required; ``build`` (default true) and ``env_files``
        (a list of paths, a relative one anchored at the declaring project)
        are optional. A subclass's own dataclass fields are keys of the same
        name (:func:`~otto.host.shell_kind.subclass_fields`). Every other key,
        including the ones other kinds take (``artifact``, ``stage_dir``,
        ``cov_dir``, ...), is refused by name. *host* is not read: the deploy
        refuses a host that cannot be a docker parent.

        A subclass rarely overrides this; one that does calls
        ``super().from_entry(entry, host)`` and returns that instance.
        *entry* is read-only.
        """
        del host
        params = dict(entry.params)
        use_case = str_param(entry, params, "use_case", required=True)
        if not use_case:
            raise ValueError(f"{entry_origin(entry)} {entry.name!r}: 'use_case' must not be empty")
        build = bool_param(entry, params, "build")
        env_files = tuple(
            anchor_path(Path(p), entry.base_dir) for p in str_list_param(entry, params, "env_files")
        )
        extra = subclass_fields(entry, cls, DockerComposeProduct, params)
        refuse_unknown_params(
            entry,
            params,
            entry_label(entry),
            ", ".join([_VALID, *subclass_field_names(cls, DockerComposeProduct)]),
        )
        return cls(
            name=entry.name,
            use_case=use_case,
            build=True if build is None else build,
            env_files=env_files,
            **extra,
        )

    @staticmethod
    def _failure(error: Exception) -> Result:
        """Translate what ``deploy`` or ``teardown`` raised into the hook's result.

        A dry run's decline is ``NotRun``; every other listed failure is an
        ``Error`` carrying the exception's own text.
        """
        if isinstance(error, CommandNotRunError):
            return Result(status=Status.NotRun)
        return Result(status=Status.Error, msg=str(error))

    def _site(self, host: "Host") -> UseCaseSite:
        """Resolve the use-case on *host* as the deploy does (:func:`use_case_site`)."""
        return use_case_site(self.use_case, parent=host.id)

    @override
    def instrumented(self) -> bool | None:
        """Return ``False``: the kind has no build of its own to carry coverage."""
        return False

    @override
    async def stage(self, host: "Host") -> Result:
        """Do nothing: ``install`` stages the use-case's files as part of the deploy."""
        return Result(status=Status.Success)

    @override
    async def install(self, host: "Host") -> Result:
        """Deploy the use-case on *host* (:func:`~otto.docker.deployment.deploy`)."""
        try:
            await deploy(
                self.use_case,
                parent=host.id,
                build=self.build,
                env_files=self.env_files or None,
            )
        except (CommandNotRunError, *_FAILURES) as e:
            return self._failure(e)
        return Result(status=Status.Success)

    @override
    async def uninstall(self, host: "Host") -> Result:
        """Tear the use-case down on *host* (:func:`~otto.docker.deployment.teardown`).

        A ``down`` that failed is an ``Error`` carrying each failed command and its output.
        """
        try:
            report = await teardown(self.use_case, parent=host.id)
        except (CommandNotRunError, *_FAILURES) as e:
            return self._failure(e)
        if report.ok:
            return Result(status=Status.Success)
        failed = "; ".join(
            f"`{r.command}` on {host_id}: {r.output.strip()}"
            for host_id, results in report.failed.items()
            for r in results
        )
        return Result(
            status=Status.Error, msg=f"{self.name}: teardown of {self.use_case} failed: {failed}"
        )

    @override
    async def is_installed(self, host: "Host") -> bool:
        """Report whether the use-case's compose project has a service container on *host*.

        Running or not: a partial or stopped stack is installed, so
        ``uninstall`` still takes it down. A ``docker compose run`` one-off
        is not counted, here or by :meth:`is_current`: ``uninstall`` leaves
        an exited one-off where it is, as ``docker compose down`` does, so a
        project whose only container is a one-off is not installed. A use-case
        that does not resolve, a daemon that could not be read and a dry
        run are not installed.
        """
        try:
            site = self._site(host)
        except _REFUSALS:
            return False
        return await stack_present(site.parent, site.compose_project) is True

    @override
    async def is_current(self, host: "Host") -> bool:
        """Report whether the running stack was deployed from the inputs held here now.

        True when the stack is healthy (a container runs and every other one
        exited with code 0, :func:`~otto.docker.compose.stack_healthy`)
        AND the receipt the last deploy left matches the receipt of this
        product's inputs: always the compose and env inputs, and the images'
        build inputs too when the product builds. No receipt, a use-case
        that does not resolve or that the selection refuses, a receipt the
        parent will not hand back, or a local input that cannot be read is
        not current, with a WARNING naming why.
        """
        try:
            site = self._site(host)
            if await stack_healthy(site.parent, site.compose_project) is not True:
                return False
            got = await read_receipt(site.parent, site.compose_project)
            if got is None:
                return False
            want = local_receipt(
                self.use_case,
                parent=host.id,
                build=self.build,
                env_files=self.env_files or None,
            )
        except _UNANSWERED as e:
            logger.warning(f"{host.id}: {self.name}: cannot tell whether it is current: {e}")
            return False
        return got.deploy == want.deploy and (not self.build or got.build == want.build)

    @override
    def plan(self, host: "Host") -> ProductPlan:
        """Describe :meth:`install` and :meth:`uninstall` from the use-case's pure plan.

        The contract is :ref:`product-kind-plan` in
        :doc:`/extend/dry-run-contract`, with one stated exemption: the
        install's staging (directories, archives, probes, the receipt) is
        not listed line by line. ``install`` is the build commands then
        ``up``; ``uninstall`` is the ``down`` through the staged files.
        """
        try:
            planned = plan_use_case(
                self.use_case,
                parent=host.id,
                build=self.build,
                env_files=self.env_files or None,
            )
        except _REFUSALS as e:
            return ProductPlan(unchecked=[str(e)], install_refused=True)
        return ProductPlan(
            install=[*planned.build, planned.up],
            uninstall=[planned.down],
            unchecked=[
                *planned.unchecked,
                (
                    f"the files install stages on {planned.host_id} first (the build contexts, "
                    "the compose files and the env launcher)"
                ),
                "whether the running stack is current",
            ],
        )

    @override
    async def get_debug_logs(self, host: "Host", *, dest: Path) -> Result:
        """Haul the declared globs, plus each service's compose logs as ``<service>.log``.

        :meth:`~otto.host.host.BaseHost.uninstall` gathers product debug logs
        before any product's ``uninstall`` runs, so the stack is still up when
        this is asked. A stack that is already gone has no logs to collect:
        that is noted at INFO and is not a failure. A dry run collects nothing.
        """
        hauled = await super().get_debug_logs(host, dest=dest)
        if is_dry_run():
            return hauled
        try:
            site = self._site(host)
            services = site.services
        except _UNANSWERED as e:
            failure = self._failure(e)
            return hauled if not hauled.is_ok else failure
        if await stack_present(site.parent, site.compose_project) is False:
            logger.info(
                f"{host.id}: {self.name}: compose project {site.compose_project} is gone; "
                "no compose logs to collect"
            )
            return hauled
        failed: list[str] = []
        for service in services:
            report = await compose_logs(use_case=self.use_case, services=[service], parent=host.id)
            for output in report.hosts:
                if output.result.is_ok:
                    (dest / f"{service}.log").write_text(output.result.output)
                else:
                    failed.append(f"`{output.command}`: {output.result.output.strip()}")
        if failed and hauled.is_ok:
            return Result(
                status=Status.Error, msg=f"{self.name}: compose logs failed: {'; '.join(failed)}"
            )
        return hauled


def _docker_compose_kind(entry: DeclaredEntry, host: "Host") -> DockerComposeProduct:
    """Build the ``docker_compose`` product kind (:meth:`DockerComposeProduct.from_entry`)."""
    return DockerComposeProduct.from_entry(entry, host)
