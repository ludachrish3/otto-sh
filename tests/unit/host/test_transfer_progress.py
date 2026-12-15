"""Tests for the shared Progress singleton that backs get/put.

Concurrent host transfers previously each opened their own ``rich.Live`` on
the shared module-level ``CONSOLE``, producing overlapping cursor escapes and
ghost rows.  The fix funnels every concurrent transfer through a single
reference-counted Progress/Live managed inside ``otto.host.transfer``.

These tests exercise the ref-count manager directly so callers don't need to
know it exists — they just call ``get``/``put`` concurrently.
"""

import asyncio
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import otto.host.transfer.progress as transfer_mod
from otto.host.transfer import BaseFileTransfer, _acquire_shared_progress
from otto.result import Result
from otto.utils import Status


@pytest.fixture(autouse=True)
def _reset_shared_progress_state():
    """Ensure no state leaks between tests if an earlier one crashed mid-entry."""
    transfer_mod._shared_progress = None
    transfer_mod._shared_progress_refs = 0
    yield
    transfer_mod._shared_progress = None
    transfer_mod._shared_progress_refs = 0


class TestSharedProgress:
    @pytest.mark.asyncio
    async def test_single_entry_starts_and_stops(self):
        fake_progress = MagicMock()
        with patch.object(transfer_mod, "make_transfer_progress", return_value=fake_progress):
            async with _acquire_shared_progress() as p:
                assert p is fake_progress
                fake_progress.start.assert_called_once()
                fake_progress.stop.assert_not_called()
            fake_progress.stop.assert_called_once()
        assert transfer_mod._shared_progress is None
        assert transfer_mod._shared_progress_refs == 0

    @pytest.mark.asyncio
    async def test_nested_reuses_one_progress(self):
        """A nested acquire within an outer one must not create a second Live."""
        fake_progress = MagicMock()
        with patch.object(transfer_mod, "make_transfer_progress", return_value=fake_progress):
            async with _acquire_shared_progress() as outer:
                async with _acquire_shared_progress() as inner:
                    assert outer is inner
                    fake_progress.start.assert_called_once()
                fake_progress.stop.assert_not_called()
            fake_progress.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_concurrent_gather_shares_one_live(self):
        """Mixed concurrent acquirers (e.g. several put calls in one gather) share one Progress."""
        factory = MagicMock(side_effect=MagicMock)
        with patch.object(transfer_mod, "make_transfer_progress", new=factory):

            async def one():
                async with _acquire_shared_progress() as p:
                    await asyncio.sleep(0)
                    return p

            results = await asyncio.gather(one(), one(), one())

        # Only one Progress was ever constructed.
        assert factory.call_count == 1
        # All acquirers saw the same instance.
        assert results[0] is results[1] is results[2]
        results[0].start.assert_called_once()
        results[0].stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_exception_still_decrements_ref(self):
        """An exception inside the context still releases the ref count cleanly."""
        fake_progress = MagicMock()
        with (
            patch.object(transfer_mod, "make_transfer_progress", return_value=fake_progress),
            pytest.raises(RuntimeError),
        ):
            async with _acquire_shared_progress():
                raise RuntimeError("boom")
        assert transfer_mod._shared_progress_refs == 0
        assert transfer_mod._shared_progress is None
        fake_progress.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_sequential_calls_make_fresh_progress(self):
        """Back-to-back (non-overlapping) calls each get their own Progress."""
        factory = MagicMock(side_effect=MagicMock)
        with patch.object(transfer_mod, "make_transfer_progress", new=factory):
            async with _acquire_shared_progress():
                pass
            async with _acquire_shared_progress():
                pass
        assert factory.call_count == 2


# ---------------------------------------------------------------------------
# BaseFileTransfer enforces the progress contract at the type level
# ---------------------------------------------------------------------------


class TestBaseFileTransferIsAbstract:
    """``BaseFileTransfer`` makes progress reporting a structural requirement
    of every transfer backend: ``run_put`` and ``run_get`` are both
    ``@abstractmethod`` and receive a ``TransferProgressFactory`` and a
    keyword-only ``concurrent``. A new
    backend cannot be instantiated without implementing both — the type
    system, not a runtime test, is the first line of defense."""

    def test_missing_both_hooks_raises_type_error(self):
        class NoHooks(BaseFileTransfer):
            pass

        with pytest.raises(TypeError, match="abstract"):
            NoHooks(name="x")

    def test_missing_run_get_raises_type_error(self):
        class OnlyPut(BaseFileTransfer):
            async def run_put(self, src_files, dest_dir, progress_factory, *, concurrent=True):
                return Status.Success, ""

        with pytest.raises(TypeError, match="run_get"):
            OnlyPut(name="x")

    def test_missing_run_put_raises_type_error(self):
        class OnlyGet(BaseFileTransfer):
            async def run_get(self, src_files, dest_dir, progress_factory, *, concurrent=True):
                return Status.Success, ""

        with pytest.raises(TypeError, match="run_put"):
            OnlyGet(name="x")

    def test_both_hooks_present_instantiates(self):
        class Concrete(BaseFileTransfer):
            async def run_put(self, src_files, dest_dir, progress_factory, *, concurrent=True):
                return Status.Success, ""

            async def run_get(self, src_files, dest_dir, progress_factory, *, concurrent=True):
                return Status.Success, ""

        # No exception — both abstract methods supplied.
        Concrete(name="x")


class TestBaseFileTransferProgressWiring:
    """The base owns the progress-acquisition plumbing — verify the factory
    actually reaches ``run_put`` / ``run_get``, and that
    ``show_progress=False`` short-circuits with ``progress_factory=None``."""

    def _spy_subclass(self):
        captured: dict[str, object] = {}

        class Spy(BaseFileTransfer):
            async def run_put(self, src_files, dest_dir, progress_factory, *, concurrent=True):
                captured["put_factory"] = progress_factory
                return {
                    s: Result(status=Status.Success, value=dest_dir / s.name) for s in src_files
                }

            async def run_get(self, src_files, dest_dir, progress_factory, *, concurrent=True):
                captured["get_factory"] = progress_factory
                return {
                    s: Result(status=Status.Success, value=dest_dir / s.name) for s in src_files
                }

        return Spy(name="spy"), captured

    @pytest.mark.asyncio
    async def test_show_progress_true_passes_a_factory(self):
        spy, captured = self._spy_subclass()
        await spy.put_files(src_files=[Path("/a/foo")], dest_dir=Path("/dest"), show_progress=True)
        assert callable(captured["put_factory"])

    @pytest.mark.asyncio
    async def test_show_progress_false_passes_none(self):
        spy, captured = self._spy_subclass()
        await spy.put_files(src_files=[Path("/a/foo")], dest_dir=Path("/dest"), show_progress=False)
        assert captured["put_factory"] is None

    @pytest.mark.asyncio
    async def test_filename_validation_short_circuits_before_run_put(self):
        """An over-limit name returns Status.Error before ``run_put``
        executes — the spy never gets called."""
        spy, captured = self._spy_subclass()
        spy._max_filename_len = 5
        result = await spy.put_files(
            src_files=[Path("/a/long_filename.bin")],
            dest_dir=Path("/dest"),
        )
        assert result.status == Status.Error
        assert "put_factory" not in captured

    @pytest.mark.asyncio
    async def test_filename_validation_failure_keys_every_source_path(self):
        """A validation failure must key EVERY as-passed source path in
        ``result.value`` — not return an empty mapping. An empty mapping
        would make ``result.value[some_source]`` raise KeyError, violating
        the every-source-is-a-key contract shared with the transfer aggregate."""
        spy, _captured = self._spy_subclass()
        spy._max_filename_len = 5
        short = Path("/a/ok.bin")
        long = Path("/a/long_filename.bin")
        result = await spy.put_files(src_files=[short, long], dest_dir=Path("/dest"))
        assert result.status == Status.Error
        assert set(result.value.keys()) == {short, long}
        assert not result.value[short].is_ok
        assert not result.value[long].is_ok

    @pytest.mark.asyncio
    async def test_get_filename_validation_failure_keys_every_source_path(self):
        """Symmetric to the put case: ``get_files`` must also key every
        as-passed source path on a validation failure."""
        spy, _captured = self._spy_subclass()
        spy._max_filename_len = 5
        short = Path("/a/ok.bin")
        long = Path("/a/long_filename.bin")
        result = await spy.get_files(src_files=[short, long], dest_dir=Path("/dest"))
        assert result.status == Status.Error
        assert set(result.value.keys()) == {short, long}
        assert not result.value[short].is_ok
        assert not result.value[long].is_ok


# ---------------------------------------------------------------------------
# A multi-file transfer's progress costs linear, not quadratic, rendering
# ---------------------------------------------------------------------------


class TestProgressRenderingIsLinearInFileCount:
    """Each file's row must not redraw every earlier file's row.

    Rich's ``Progress.add_task`` redraws the whole Live table, and every
    file of a transfer adds a task, so a transfer of N files rendered
    1 + 2 + ... + N rows: 0.5 CPU seconds of rendering for 100 stubbed files,
    6.8 for 400. Counted in rows rendered rather than seconds, so the test is
    deterministic: the Live's timed refresh (the one that paints new rows on
    a terminal) is switched off, leaving only the renders the transfer itself
    asks for.
    """

    async def _rows_rendered(self, count: int, *, terminal: bool) -> "tuple[int, str]":
        from rich.console import Console

        console = Console(
            record=True, width=120, height=25, force_terminal=terminal, color_system=None
        )
        rows = 0
        real_render = transfer_mod._LiteralEmojiTextColumn.render
        real_make = transfer_mod.make_transfer_progress

        def counting_render(column, task):
            nonlocal rows
            rows += 1
            return real_render(column, task)

        def untimed_progress():
            progress = real_make()
            progress.live.auto_refresh = False
            return progress

        class Stub(BaseFileTransfer):
            async def run_put(self, src_files, dest_dir, progress_factory, *, concurrent=True):
                for s in src_files:
                    handler = progress_factory()
                    handler(str(s), str(dest_dir / s.name), 2048, 4096)
                    handler(str(s), str(dest_dir / s.name), 4096, 4096)
                return {
                    s: Result(status=Status.Success, value=dest_dir / s.name) for s in src_files
                }

            async def run_get(self, src_files, dest_dir, progress_factory, *, concurrent=True):
                raise NotImplementedError

        files = [Path(f"/src/f{i:04}.bin") for i in range(count)]
        with (
            patch.object(transfer_mod, "CONSOLE", console),
            patch.object(transfer_mod, "make_transfer_progress", new=untimed_progress),
            patch.object(transfer_mod._LiteralEmojiTextColumn, "render", new=counting_render),
        ):
            result = await Stub(name="stub").put_files(src_files=files, dest_dir=Path("/dest"))
        assert result.is_ok
        return rows, console.export_text()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("terminal", [True, False], ids=["terminal", "not-a-terminal"])
    async def test_twice_the_files_render_about_twice_the_rows(self, terminal):
        small, _ = await self._rows_rendered(40, terminal=terminal)
        large, _ = await self._rows_rendered(80, terminal=terminal)
        assert large <= 2.5 * small, (
            f"40 files rendered {small} rows, 80 rendered {large}: "
            "the progress table is redrawn whole for every file"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("terminal", [True, False], ids=["terminal", "not-a-terminal"])
    async def test_the_final_frame_still_shows_every_file_finished(self, terminal):
        _, text = await self._rows_rendered(30, terminal=terminal)
        last_frame = text.split("f0000.bin")[-1]
        for i in range(1, 30):
            assert f"f{i:04}.bin" in last_frame, f"f{i:04}.bin is missing from the final frame"
        assert last_frame.count("4.1/4.1 kB") == 30  # f0000.bin's own bar included


class TestRichAddTaskRedrawIsPinned:
    """Pin, by behaviour, the Rich assumption ``_TransferProgress`` rests on.

    ``_TransferProgress`` skips the redraw that a stock ``Progress.add_task``
    asks for by calling ``refresh()``. That call is Rich's behaviour, not its
    documented contract. If a Rich upgrade drops it, the override is dead
    weight (output stays correct, nothing is lost). If an upgrade redraws
    some other way, the override stops working and the transfer's rendering
    goes back to quadratic. Either way the first test below goes red, which
    says it is time to revisit the override instead of leaving it to fail
    silently. Rows are counted through a column's ``render``, using public
    Rich API only, on a Live with its timed refresh off. That leaves only the
    redraws that ``add_task`` itself causes.
    """

    @staticmethod
    def _rows_rendered_per_add(progress_cls: type, monkeypatch) -> list[int]:
        from rich.console import Console
        from rich.progress import Task, TextColumn
        from rich.text import Text

        # tests/conftest.py sets TERM=dumb, and a dumb terminal's Live never
        # paints, so nothing would render either way.
        monkeypatch.setenv("TERM", "xterm-256color")
        rows = 0

        class CountingColumn(TextColumn):
            def render(self, task: Task) -> Text:
                nonlocal rows
                rows += 1
                return super().render(task)

        console = Console(
            width=120, height=25, force_terminal=True, color_system=None, file=MagicMock()
        )
        progress = progress_cls(
            CountingColumn("{task.description}"), console=console, auto_refresh=False
        )
        per_add = []
        with progress:
            for i in range(4):
                before = rows
                progress.add_task(f"f{i}", total=1)
                per_add.append(rows - before)
        return per_add

    def test_a_stock_rich_add_task_redraws_every_row(self, monkeypatch):
        from rich.progress import Progress

        assert self._rows_rendered_per_add(Progress, monkeypatch) == [1, 2, 3, 4], (
            "Rich's Progress.add_task no longer redraws the whole table on each add: "
            "revisit _TransferProgress in otto/host/transfer/progress.py (#455)"
        )

    def test_a_transfer_progress_add_task_redraws_no_row(self, monkeypatch):
        assert self._rows_rendered_per_add(transfer_mod._TransferProgress, monkeypatch) == [
            0,
            0,
            0,
            0,
        ]
