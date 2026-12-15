"""The guarded render core: protection first, one key and policy, one evaluation per memo.

:mod:`otto.templating.guarded` is what a ``jsonnet`` lab source and a
declared list both render through, so these tests drive it with no lab.
"""

import dataclasses
import json
from pathlib import Path

import pytest

from otto.inventory.config import NO_CATALOG, ProtectedPaths
from otto.templating.errors import TemplatingError
from otto.templating.guarded import catalog_identity, guard, render_guarded
from otto.templating.memo import RenderOutcome, cancellation
from tests.unit.templating._render_helpers import (
    NOTHING_PROTECTED,
    catalogued_view,
    count_evaluations,
    protecting,
    record_opens,
    root_with,
)


def _entry(tmp_path: Path, src: str = '[{"name": "a"}]') -> Path:
    entry = tmp_path / "products.jsonnet"
    entry.write_text(src)
    return entry


def _view():
    """A view of its own operation (its own memo) that protects nothing."""
    return catalogued_view(inventories={})


def _render(entry: Path, view, *, roots: "tuple[Path, ...]" = (), hook=lambda: None, extra=None):
    protected = guard(entry, view=view)
    return render_guarded(
        entry,
        scope=entry.parent,
        protected=protected,
        import_roots=roots,
        view=view,
        tla=lambda: None,
        key_extra=extra,
        on_evaluate=hook,
    )


def test_protected_entry_refused_before_read(monkeypatch, tmp_path):
    entry = _entry(tmp_path)
    view = _view()
    view = dataclasses.replace(view, protected=lambda: protecting(tmp_path, {entry.name}))
    opened = record_opens(monkeypatch)
    with pytest.raises(TemplatingError) as e:
        guard(entry, view=view)
    assert str(e.value) == f"{entry}: a protected file is never rendered"
    assert entry.resolve() not in [p.resolve() for p in opened()]


def test_refusing_catalog_refused(monkeypatch, tmp_path):
    entry = _entry(tmp_path)
    view = dataclasses.replace(_view(), protected=lambda: NO_CATALOG)
    opened = record_opens(monkeypatch)
    with pytest.raises(TemplatingError) as e:
        guard(entry, view=view)
    assert str(e.value) == f"{entry}: {NO_CATALOG.refusal}"
    assert entry.resolve() not in [p.resolve() for p in opened()]


def test_guard_resolves_the_catalog_once(tmp_path):
    entry = _entry(tmp_path)
    calls: list[ProtectedPaths] = []

    def provider() -> ProtectedPaths:
        calls.append(ProtectedPaths(files=frozenset()))
        return calls[-1]

    view = dataclasses.replace(_view(), protected=provider)
    assert guard(entry, view=view) is calls[0]
    assert len(calls) == 1


def test_same_key_renders_once_per_memo(monkeypatch, tmp_path):
    entry = _entry(tmp_path)
    n = count_evaluations(monkeypatch)
    view = _view()
    first = _render(entry, view)
    second = _render(entry, view)
    assert first.result is not None
    assert json.loads(first.result.text) == [{"name": "a"}]
    assert second == first
    assert n() == 1
    _render(entry, _view())  # a new view is a new operation: its own memo
    assert n() == 2


def test_key_extra_is_part_of_the_key(monkeypatch, tmp_path):
    entry = _entry(tmp_path)
    n = count_evaluations(monkeypatch)
    view = _view()
    _render(entry, view, extra="products")
    _render(entry, view, extra="dev_tools")
    _render(entry, view, extra="products")
    assert n() == 2


def test_on_evaluate_runs_only_on_real_evaluation(monkeypatch, tmp_path):
    entry = _entry(tmp_path)
    n = count_evaluations(monkeypatch)
    view = _view()
    seen: list[int] = []

    def hook() -> None:
        seen.append(n())  # how many evaluations had run when the hook fired

    _render(entry, view, hook=hook)
    _render(entry, view, hook=hook)  # a memo hit: no evaluation, no hook
    assert seen == [0]
    assert n() == 1


def test_tla_reaches_the_entry(tmp_path):
    entry = _entry(tmp_path, "function(otto) otto.who")
    view = _view()
    outcome = render_guarded(
        entry,
        scope=tmp_path,
        protected=guard(entry, view=view),
        import_roots=(),
        view=view,
        tla=lambda: {"otto": {"who": "me"}},
        key_extra=None,
    )
    assert outcome.result is not None
    assert json.loads(outcome.result.text) == "me"


def test_a_failed_render_is_the_outcome_error(tmp_path):
    entry = _entry(tmp_path, "error 'boom'")
    outcome = _render(entry, _view())
    assert outcome.result is None
    assert outcome.error is not None
    assert "boom" in outcome.error


def test_refusing_catalog_is_refused_without_guard(tmp_path):
    """The policy refuses a catalog ``guard`` was skipped for: nothing renders unprotected."""
    entry = _entry(tmp_path)
    outcome = render_guarded(
        entry,
        scope=tmp_path,
        protected=NO_CATALOG,
        import_roots=(),
        view=_view(),
        tla=lambda: None,
        key_extra=None,
    )
    assert outcome == RenderOutcome(error=f"{entry}: {NO_CATALOG.refusal}")


def test_root_order_changes_the_key(monkeypatch, tmp_path):
    first = root_with(tmp_path, {"boards.libsonnet": b"['first']"}, name="first")
    second = root_with(tmp_path, {"boards.libsonnet": b"['second']"}, name="second")
    entry = _entry(tmp_path, "import 'boards.libsonnet'")
    n = count_evaluations(monkeypatch)
    view = _view()
    forward = _render(entry, view, roots=(first, second))
    backward = _render(entry, view, roots=(second, first))
    assert forward.result is not None
    assert backward.result is not None
    assert json.loads(forward.result.text) == ["first"]
    assert json.loads(backward.result.text) == ["second"]
    assert n() == 2


def test_catalog_identity_changes_with_catalog(tmp_path):
    (tmp_path / "a.toml").write_text("")
    (tmp_path / "b.toml").write_text("")
    one = protecting(tmp_path, {"a.toml"})
    same = ProtectedPaths(files=frozenset(one.files))
    two = protecting(tmp_path, {"a.toml", "b.toml"})
    identity = catalog_identity(one)
    assert identity == catalog_identity(same)
    assert identity != catalog_identity(two)
    assert identity != catalog_identity(ProtectedPaths(files=frozenset()))
    assert catalog_identity(ProtectedPaths(files=frozenset())) != catalog_identity(NO_CATALOG)
    assert len(identity) == 64


def test_a_cancelled_operation_builds_no_arguments_and_never_evaluates(monkeypatch, tmp_path):
    entry = _entry(tmp_path)
    n = count_evaluations(monkeypatch)
    steps: list[str] = []

    def tla() -> None:
        steps.append("tla")

    with cancellation(lambda: True):
        outcome = render_guarded(
            entry,
            scope=tmp_path,
            protected=NOTHING_PROTECTED,
            import_roots=(),
            view=_view(),
            tla=tla,
            key_extra=None,
            on_evaluate=lambda: steps.append("hook"),
        )
    assert outcome.timed_out
    assert outcome.error == f"{entry}: the operation was cancelled before the render started"
    assert steps == []
    assert n() == 0
