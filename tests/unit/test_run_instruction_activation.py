"""``otto.run_instruction`` refuses an inactive project's instruction before running anything."""

import pytest

from otto.context import OttoContext, try_get_context
from otto.instruction_catalog import STANDALONE_INSTRUCTIONS, InstructionEntry
from otto.instructions import run_instruction
from otto.labs.loader import Lab
from otto.registry import registering_project
from otto.session import InstructionInactiveError
from tests._fixtures.bootstrap_seam import fake_bootstrap_result, seed_scope_verdicts
from tests._fixtures.fake_project import fake_project

pytestmark = pytest.mark.asyncio


def _ctx(*, exclude: "tuple[str, ...]" = ()) -> OttoContext:
    ctx = OttoContext(
        lab=Lab(name="t"),
        exclude_projects=exclude,
        bootstrap=fake_bootstrap_result([fake_project("acme")]),
    )
    seed_scope_verdicts(ctx, {})
    return ctx


@pytest.fixture
def ran() -> "list[str]":
    """Register a throwaway acme-owned instruction; its handler appends to the list.

    Registry isolation is the root conftest's ``_isolate_registries``.
    """
    calls: list[str] = []

    async def blink() -> str:
        calls.append("blink")
        return "blinked"

    with registering_project("acme"):
        STANDALONE_INSTRUCTIONS.register(
            name="blink", entry=InstructionEntry(name="blink", handler=blink, module="m")
        )
    return calls


async def test_an_excluded_projects_instruction_is_refused_and_never_runs(ran):
    with pytest.raises(InstructionInactiveError) as exc:
        await run_instruction(_ctx(exclude=("acme",)), name="blink")
    assert exc.value.reason == "excluded"
    assert ran == []


async def test_the_same_instruction_runs_when_its_project_is_active(ran):
    assert await run_instruction(_ctx(), name="blink") == "blinked"
    assert ran == ["blink"]


async def test_a_refused_call_leaves_the_active_context_as_it_was(ran):
    before = try_get_context()
    with pytest.raises(InstructionInactiveError):
        await run_instruction(_ctx(exclude=("acme",)), name="blink")
    assert try_get_context() is before


async def test_the_refusal_comes_before_option_validation(ran):
    """An instance of a class the instruction does not accept would raise
    OptionsRegistrationError; the inactive refusal must win."""

    class Stray:
        pass

    with pytest.raises(InstructionInactiveError):
        await run_instruction(_ctx(exclude=("acme",)), name="blink", opts=[Stray()])
    assert ran == []


# ── A project instruction no participating project contributes ─────────────────


def _walk_ctx(*, exclude: "tuple[str, ...]" = ()) -> OttoContext:
    """``a`` (no loaded lab applies) and ``b`` (taking part); *exclude* switches one off."""
    from tests._fixtures.scoping import verdict

    ctx = OttoContext(
        lab=Lab(name="t"),
        exclude_projects=exclude,
        bootstrap=fake_bootstrap_result([fake_project("b"), fake_project("a")]),
    )
    seed_scope_verdicts(ctx, {"a": verdict("a", excluded=True), "b": verdict("b")})
    return ctx


@pytest.fixture
def flashed() -> "list[str]":
    """Register ``a``'s ``a-flash`` and ``b``'s ``b-flash``; each body appends its project."""
    from otto.instructions import instruction
    from otto.project import ProjectActions, register_project_actions

    calls: list[str] = []

    class AActions(ProjectActions):
        @instruction()
        async def a_flash(self) -> None:
            calls.append(self.project.name)

    class BActions(ProjectActions):
        @instruction()
        async def b_flash(self) -> None:
            calls.append(self.project.name)

    for project, cls in (("a", AActions), ("b", BActions)):
        with registering_project(project):
            register_project_actions(cls)
    return calls


async def test_no_participating_contributor_refuses_in_the_library(flashed):
    with pytest.raises(InstructionInactiveError) as exc:
        await run_instruction(_walk_ctx(), name="a-flash")
    assert (exc.value.instruction, exc.value.owner, exc.value.project) == ("a-flash", "a", "a")
    assert exc.value.reason == "out_of_lab_scope"
    assert exc.value.lab_patterns == ["a-lab"]
    assert flashed == []


async def test_a_switched_off_contributor_refuses_for_its_switch(flashed):
    with pytest.raises(InstructionInactiveError) as exc:
        await run_instruction(_walk_ctx(exclude=("b",)), name="b-flash")
    assert (exc.value.owner, exc.value.reason) == ("b", "excluded")
    assert flashed == []


async def test_a_participating_contributor_runs_in_the_library(flashed):
    await run_instruction(_walk_ctx(), name="b-flash")
    assert flashed == ["b"]
