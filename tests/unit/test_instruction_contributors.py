"""Who contributes an instruction, and which actions class a project's walk builds.

:func:`otto.instruction_catalog.registered_actions_class` is the one
``PROJECT_ACTIONS`` class choice, which :func:`otto.project.actions_for` falls
back from, and :func:`otto.instruction_catalog.contributing_projects` asks the
walk's own question of it: the body a project's registered class resolves by
MRO (``ProjectInstruction.body_for``). The listing, TAB and the walk's refusal
all read that one answer, so these tests assert whole answers.
"""

from otto import options
from otto.context import OttoContext
from otto.instruction_catalog import (
    InstructionAdmission,
    contributing_projects,
    instruction_admission,
    registered_actions_class,
)
from otto.instructions import instruction
from otto.labs.loader import Lab
from otto.pre_lab_scope import ADMIT_OWNER, ADMIT_WALK
from otto.project import InstallOptions, ProjectActions, actions_for, register_project_actions
from otto.registry import registering_project
from tests._fixtures.fake_project import fake_project


class _AActions(ProjectActions):
    @instruction()
    async def flash(self) -> None: ...


class _BActions(_AActions):
    """Inherits ``flash`` from ``a``'s class without redeclaring it."""


@options
class _CInstall(InstallOptions):
    """``c``'s ``install`` options, inheriting otto's as an override must."""


class _CActions(ProjectActions):
    """Overrides one of otto's seven, and declares nothing else."""

    @instruction(options=_CInstall)
    async def install(self, opts: _CInstall) -> None: ...


def _world():
    """Register ``a``, ``b`` (inheriting ``a``'s class), ``c`` (overrides install), ``lib``.

    ``d`` registers no class at all. ``lib`` owns a standalone instruction, ``burn``.
    """
    for name, cls in (("a", _AActions), ("b", _BActions), ("c", _CActions)):
        with registering_project(name):
            register_project_actions(cls)
    with registering_project("lib"):

        @instruction()
        async def burn() -> None: ...

    return [fake_project(n) for n in ("a", "b", "c", "d", "lib")]


def test_contributing_projects_follows_the_walk():
    projects = _world()

    assert contributing_projects("install", projects) == [None]
    assert contributing_projects("status", projects) == [None]
    assert contributing_projects("flash", projects) == ["a", "b"]
    assert contributing_projects("flash", list(reversed(projects))) == ["b", "a"]
    assert contributing_projects("burn", projects) == ["lib"]
    assert contributing_projects("no-such-instruction", projects) == []


def test_a_project_with_no_registered_class_contributes_nothing():
    _world()

    assert registered_actions_class("d") is None
    assert contributing_projects("flash", [fake_project("d")]) == []


def test_an_ownerless_standalone_instruction_is_otto_s():
    @instruction()
    async def loose() -> None: ...

    assert contributing_projects("loose", []) == [None]


def test_instruction_admission_names_the_kind_and_the_owners():
    projects = _world()

    assert instruction_admission("flash", projects) == InstructionAdmission(ADMIT_WALK, ["a", "b"])
    assert instruction_admission("install", projects) == InstructionAdmission(ADMIT_WALK, [None])
    assert instruction_admission("burn", projects) == InstructionAdmission(ADMIT_OWNER, ["lib"])
    assert type(instruction_admission("burn", projects)) is InstructionAdmission


def test_one_resolution_answers_both_the_contributors_and_the_admission():
    """``contributing_projects`` is ``instruction_admission``'s owners, name for name."""
    from otto.instruction_catalog import INSTRUCTIONS

    projects = _world()
    for name in INSTRUCTIONS.names():
        assert contributing_projects(name, projects) == instruction_admission(name, projects).owners


def test_otto_s_own_body_decides_its_options_and_its_contributors():
    """``first_party_body``: the options class and the ``[None]`` answer both read it."""
    from otto.instruction_catalog import PROJECT_INSTRUCTIONS

    _world()
    install = PROJECT_INSTRUCTIONS.get("install")
    body = install.first_party_body
    assert body is not None
    assert body.project is None
    assert install.first_party_options is body.options_cls
    flash = PROJECT_INSTRUCTIONS.get("flash")
    assert flash.first_party_body is None
    assert flash.first_party_options is None


def test_registered_actions_class_is_the_registered_class():
    _world()

    assert registered_actions_class("a") is _AActions
    assert registered_actions_class("b") is _BActions
    assert registered_actions_class("d") is None


def test_actions_for_uses_registered_actions_class(monkeypatch):
    """``actions_for`` builds what the one class choice names, else otto's own class."""

    class Chosen(ProjectActions):
        pass

    asked: "list[str]" = []

    def choose(name: str):
        asked.append(name)
        return Chosen if name == "a" else None

    monkeypatch.setattr("otto.project.actions.registered_actions_class", choose)
    ctx = OttoContext(lab=Lab(name="t"))

    assert type(actions_for(project=fake_project("a"), ctx=ctx)) is Chosen
    assert type(actions_for(project=fake_project("other"), ctx=ctx)) is ProjectActions
    assert asked == ["a", "other"]
