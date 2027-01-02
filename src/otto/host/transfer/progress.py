"""Rich progress-bar helpers for file transfers.

Provides a process-wide shared :class:`~rich.progress.Progress` instance
(``_acquire_shared_progress``) so concurrent transfers from multiple hosts
attach tasks to a single Live instead of launching competing Rich Lives that
corrupt the terminal. The public helpers (:func:`make_rich_progress_handler`,
:func:`make_rich_progress_factory`, :func:`make_transfer_progress`) build and
wire the handlers consumed by :class:`~otto.host.transfer.BaseFileTransfer`
subclasses.
"""

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from rich.markup import escape
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    Task,
    TaskID,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.text import Text
from typing_extensions import override

from ...console import CONSOLE
from ...logger.relay import escape_relayed

if TYPE_CHECKING:
    from .base import TransferProgressFactory, TransferProgressHandler


def make_rich_progress_handler(*, progress: Progress, host_name: str) -> "TransferProgressHandler":
    """Return a ``TransferProgressHandler`` that drives the given Rich Progress bar.

    One task is created per source file, detected by a change in *src_path*.
    The caller is responsible for the Progress context (entering and exiting it).

    Example::

        with make_transfer_progress() as progress:
            handler = make_rich_progress_handler(progress, host_name=host.hostname)
            result = await host.get(files, dest)
            if not result.is_ok:
                ...
    """
    current_src: str | None = None
    task_id: TaskID | None = None

    def handler(src: str, dst: str, bytes_done: int, bytes_total: int) -> None:  # noqa: ARG001 — required by TransferProgressFactory callback signature; dst not needed for progress display
        nonlocal current_src, task_id
        if src != current_src:
            current_src = src
            description = f"[green]{escape(host_name)}[/] {escape_relayed(Path(src).name)}"
            task_id = progress.add_task(description, total=bytes_total)
        assert task_id is not None  # noqa: S101 — internal invariant: task_id set above when src changes; always set on second+ call
        progress.update(task_id, completed=bytes_done)

    return handler


def make_rich_progress_factory(*, progress: Progress, host_name: str) -> "TransferProgressFactory":
    """Return a factory that creates a fresh ``TransferProgressHandler`` per file.

    Each call to the returned factory produces an independent handler with its
    own closure state, so concurrent transfers don't share progress tracking.

    Example::

        with make_transfer_progress() as progress:
            factory = make_rich_progress_factory(progress, host_name=host.name)
            result = await host.put(files, dest)
            if not result.is_ok:
                ...
    """

    def factory() -> "TransferProgressHandler":
        return make_rich_progress_handler(progress=progress, host_name=host_name)

    return factory


class _LiteralEmojiTextColumn(TextColumn):
    """A :class:`~rich.progress.TextColumn` whose markup pass leaves ``:emoji:`` codes alone.

    A file name is foreign text: ``a:b:c.txt`` must not turn into an emoji.
    """

    @override
    def render(self, task: Task) -> Text:
        _text = self.text_format.format(task=task)
        if self.markup:
            text = Text.from_markup(_text, style=self.style, justify=self.justify, emoji=False)
        else:
            text = Text(_text, style=self.style, justify=self.justify)
        if self.highlighter:
            self.highlighter.highlight(text)
        return text


class _TransferProgress(Progress):
    """A :class:`~rich.progress.Progress` whose new rows wait for the next timed refresh.

    Rich's ``add_task`` redraws the whole table at once, and a transfer adds
    one task per file, so N files cost 1 + 2 + ... + N row renders -- 0.5
    CPU seconds of rendering for 100 small files, 6.8 for 400 (#455). This
    Progress always auto-refreshes (:func:`make_transfer_progress` builds it
    that way), so the timed refresh paints a new row within one tick anyway:
    the redraw ``add_task`` asks for is skipped, and the rendering cost is
    linear in the file count. Every other refresh, explicit or timed, and the
    final frame on ``stop`` are untouched.

    That ``add_task`` redraws through ``refresh()`` is Rich's behaviour, not
    its documented contract, so the override uses public API only (it wraps
    ``add_task`` and ``refresh``, and its flag is its own). A test in
    tests/unit/host/test_transfer_progress.py checks that behaviour on a
    stock Progress, so a Rich upgrade that changes it fails a test instead of
    making this override do nothing without anyone noticing.
    """

    _adding_task: bool = False

    @override
    def add_task(
        self,
        description: str,
        start: bool = True,
        total: float | None = 100.0,
        completed: int = 0,
        visible: bool = True,
        **fields: object,
    ) -> TaskID:
        self._adding_task = True
        try:
            return super().add_task(
                description,
                start=start,
                total=total,
                completed=completed,
                visible=visible,
                **fields,
            )
        finally:
            self._adding_task = False

    @override
    def refresh(self) -> None:
        if not self._adding_task:
            super().refresh()


def make_transfer_progress() -> Progress:
    """Return a pre-configured Rich Progress suited for file transfers."""
    return _TransferProgress(
        _LiteralEmojiTextColumn("[bold blue]{task.description}"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(elapsed_when_finished=True),
        console=CONSOLE,
    )


# Rich's Live isn't meant to run multiple instances on the same console — two
# Lives rendering simultaneously produce overlapping cursor escapes and ghost
# rows. Concurrent host transfers (e.g. `asyncio.gather(host_a.put(...),
# host_b.get(...))`) used to hit exactly that. Instead we share one
# Progress across every in-flight transfer: the first caller to enter starts
# the Live, subsequent callers just attach a task, and the last caller to
# leave stops the Live and drops the singleton. Single-threaded asyncio makes
# the naive ref-count safe without a lock.
_shared_progress: Progress | None = None
_shared_progress_refs: int = 0


@asynccontextmanager
async def _acquire_shared_progress() -> AsyncGenerator[Progress, None]:
    """Yield a process-wide Progress, creating/destroying the Live on demand."""
    global _shared_progress, _shared_progress_refs  # noqa: PLW0603 — module-level singleton/cache
    if _shared_progress is None:
        _shared_progress = make_transfer_progress()
        _shared_progress.start()
    progress = _shared_progress
    _shared_progress_refs += 1
    try:
        yield progress
    finally:
        _shared_progress_refs -= 1
        if _shared_progress_refs == 0:
            progress.stop()
            _shared_progress = None


def _make_sftp_progress(
    handler: "TransferProgressHandler",
) -> Callable[[bytes, bytes, int, int], None]:
    """Wrap Otto's str-path TransferProgressHandler into asyncssh's bytes-path type."""

    def adapted(src: bytes, dst: bytes, done: int, total: int) -> None:
        handler(src.decode(), dst.decode(), done, total)

    return adapted
