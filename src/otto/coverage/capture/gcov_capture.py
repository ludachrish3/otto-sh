"""Capturing ``.gcda`` counters into a tracefile by running gcov directly.

:class:`GcovCapture` asks the gcov binary what it offers (``--help``), picks
the newest output form (:func:`~otto.coverage.capture.gcov_run.choose_form`),
runs gcov as an argument list in an empty temporary directory per process,
reads every file gcov wrote there (or its standard output), parses that with
the form's parser and writes the merged records with
:func:`~otto.coverage.merge.tracefile.write_info`.

A capture never silently returns less than gcov read: a data file with no
parsed result, an error line naming it, a non-zero exit status or output
that cannot be parsed fails the capture, and the full output of the failing
process goes to a file beside the tracefile.
"""

import asyncio
import gzip
import logging
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from ...host.toolchain_discovery import gcov_argv, gcov_help_argv, gcov_help_capabilities
from ..errors import CaptureFailedError, CoverageDataMismatchError, CoverageToolVersionError
from ..merge.gcovfile import gcno_functions_or_why, gcno_sources, incompatibility
from ..merge.tracefile import SourceRecord, merge_records, write_info
from .gcov_intermediate import intermediate_source_names, parse_intermediate_reports
from .gcov_json import json_source_names, parse_json, split_documents
from .gcov_run import (
    GcovForm,
    GcovOutputError,
    ProcessOutput,
    absolute_source,
    choose_form,
    form_argv,
    run_argv,
    source_base,
)
from .gcov_text import parse_text

if TYPE_CHECKING:
    from ...host.toolchain import Toolchain
    from ..pairing import Pair

logger = logging.getLogger(__name__)

CAPTURE_TIMEOUT_S = 300
"""Seconds one whole capture may take, the ``--help`` probe and every gcov process included."""

JSON_BATCH = 64
"""Data files one gcov process reads when it writes JSON documents to its standard output."""

# GNU gcov names a version other than its own. It says so and reads on when
# the two are close (11.5 over 11.4 data), so the line alone fails nothing:
# it names the cause only when the process failed or a file has no result.
_VERSION_NOTE = r"version '[^']*', prefer (?:version )?'[^']*'"
# llvm-cov cannot read these notes; it exits 0, so the line itself is the failure.
_UNREADABLE_NOTES = r"Invalid \.gcno File!"
# gcov reports that it cannot read this version of the notes or data.
_VERSION_PATTERN = re.compile(rf"{_VERSION_NOTE}|{_UNREADABLE_NOTES}")
# gcov reports that a data file was not written against these notes.
_MISMATCH_PATTERN = re.compile(r"stamp mismatch with notes file|file checksums do not match")
# Every line by which gcov says it could not read a file; any other line it
# writes about a file (``no lines for``, ``no functions found``, a version
# note, and the ``assuming not executed`` of notes without data) leaves that
# file's result standing.
_FAILURE_PATTERN = re.compile(
    rf"{_UNREADABLE_NOTES}|{_MISMATCH_PATTERN.pattern}"
    r"|cannot open (?!data file, assuming not executed)|No such file or directory"
    r"|not a gcov|corrupted|Invalid \.gcda File!"
)
# The line a failure report leads with: a recognised failure, a version note, or an error.
_DIAGNOSTIC_PATTERN = re.compile(rf"{_FAILURE_PATTERN.pattern}|{_VERSION_NOTE}|[Ee]rror")
_MISSING_SOURCE = re.compile(r"Cannot open source file (.+)")


def short_failure(output: str, log_path: Path | None, tail: int = 20) -> str:
    """Return gcov's first diagnostic line, the last *tail* lines, and where the full output is.

    The diagnostic leads, followed by ``...``, only when it is not already
    among the last lines. The last line is ``full gcov output: <where>``.
    """
    lines = (output or "").splitlines()
    last = lines[-tail:]
    first = next((ln for ln in lines if _DIAGNOSTIC_PATTERN.search(ln)), None)
    body = [first, "...", *last] if first is not None and first not in last else last
    where = str(log_path) if log_path is not None else "not kept"
    return "\n".join([*body, f"full gcov output: {where}"])


def classify(stderr: str) -> type[Exception] | None:
    """Return the error gcov's *stderr* names for a capture that failed, or ``None``.

    :class:`~otto.coverage.errors.CoverageToolVersionError` when gcov cannot
    read this version of the notes or data;
    :class:`~otto.coverage.errors.CoverageDataMismatchError` when the data
    was not written against these notes. It names the cause of a failure and
    does not decide that there is one: GNU gcov prints its version line over
    data it then reads in full.
    """
    if _VERSION_PATTERN.search(stderr):
        return CoverageToolVersionError
    if _MISMATCH_PATTERN.search(stderr):
        return CoverageDataMismatchError
    return None


@dataclass(frozen=True)
class _Run:
    """One gcov process: what it read, what it wrote, and where its full output goes on failure."""

    data_files: list[Path]
    argv: list[str]
    output: ProcessOutput
    files: dict[str, bytes]
    """Every file the process created in its working directory, by name."""
    failure_file: Path

    def fail(self, error: type[Exception], message: str) -> NoReturn:
        """Write the full output to the failure file and raise *error* with *message*."""
        self.failure_file.write_text(
            f"$ {' '.join(self.argv)}\n"
            f"exit status: {self.output.returncode}\n"
            f"--- stdout ---\n{self.output.stdout}\n"
            f"--- stderr ---\n{self.output.stderr}\n",
            encoding="utf-8",
            errors="surrogateescape",
        )
        raise error(message)

    def short(self) -> str:
        """Return :func:`short_failure` of the process's standard error."""
        return short_failure(self.output.stderr, self.failure_file)


class GcovCapture:
    """Capture coverage by running gcov (or ``llvm-cov gcov``) and writing the tracefile.

    *gcov* is the default reader; a call's *toolchain* names another.
    What each gcov offers is asked once per instance.
    """

    def __init__(self, gcov: str = "gcov") -> None:
        self.gcov = gcov
        self._capabilities: dict[str, frozenset[str]] = {}

    async def capture_pairs(
        self,
        pairs: "list[Pair]",
        staging: Path,
        output: Path,
        toolchain: "Toolchain | None" = None,
    ) -> Path:
        """Stage each pair (``.gcda`` copied, ``.gcno`` symlinked beside it) and capture them."""
        if staging.exists():
            shutil.rmtree(staging)
        for pair in pairs:
            data = staging / pair.rel
            data.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pair.gcda, data)
            data.with_name(data.name[: -len(".gcda")] + ".gcno").symlink_to(pair.gcno.resolve())
        logger.info("gcov capture: %d file(s) -> %s", len(pairs), output)
        return await self._capture(sorted(staging.rglob("*.gcda")), output, toolchain)

    async def capture_dir(
        self,
        directory: Path,
        output: Path,
        toolchain: "Toolchain | None" = None,
        notes: list[Path] | None = None,
    ) -> Path:
        """Capture a directory whose ``.gcda`` already sit beside their ``.gcno``.

        With *notes*, only the data files of those notes are read; without,
        every ``.gcda`` under *directory*. A data file without its notes, or
        one not written against them, raises
        :class:`~otto.coverage.errors.CoverageDataMismatchError` before gcov runs.
        """
        if notes is None:
            data_files = sorted(directory.rglob("*.gcda"))
        else:
            data_files = sorted(
                gcda for gcda in (n.with_suffix(".gcda") for n in notes) if gcda.is_file()
            )
        mismatches = []
        for gcda in data_files:
            gcno = gcda.with_suffix(".gcno")
            if not gcno.is_file():
                mismatches.append(f"{gcda}: no notes file {gcno}")
                continue
            reason = incompatibility(gcda, gcno)
            if reason is not None:
                mismatches.append(reason)
        if mismatches:
            raise CoverageDataMismatchError("\n".join(mismatches))
        logger.info("gcov capture -> %s", output)
        return await self._capture(data_files, output, toolchain)

    async def _capabilities_of(self, gcov: str, deadline: float) -> frozenset[str]:
        """Return what *gcov* offers, asking its ``--help`` once, under the capture's *deadline*."""
        capabilities = self._capabilities.get(gcov)
        if capabilities is None:
            argv = gcov_help_argv(gcov)
            try:
                with tempfile.TemporaryDirectory(prefix="otto-gcov-") as work:
                    result = await run_argv(argv, cwd=Path(work), deadline=deadline)
            except OSError as e:
                raise CaptureFailedError(f"gcov failed: `{' '.join(argv)}` did not run: {e}") from e
            if result.timed_out or result.returncode != 0:
                ended = "timed out" if result.timed_out else f"exit status {result.returncode}"
                raise CaptureFailedError(f"gcov failed: `{' '.join(argv)}` did not run: {ended}")
            capabilities = self._capabilities[gcov] = gcov_help_capabilities(result.stdout)
        return capabilities

    async def _capture(
        self, data_files: list[Path], output: Path, toolchain: "Toolchain | None"
    ) -> Path:
        gcov = toolchain.gcov_bin if toolchain is not None else self.gcov
        deadline = asyncio.get_running_loop().time() + CAPTURE_TIMEOUT_S
        capabilities = await self._capabilities_of(gcov, deadline)
        form = choose_form(capabilities)
        prefix = [*gcov_argv(gcov), *form_argv(form, capabilities)]
        batched = form is GcovForm.JSON and "stdout" in capabilities
        size = JSON_BATCH if batched else 1
        failure_file = output.with_name(output.name + ".gcov.log")
        failure_file.unlink(missing_ok=True)
        records: dict[str, SourceRecord] = {}
        absolute = [d.absolute() for d in data_files]
        for start in range(0, len(absolute), size):
            batch = absolute[start : start + size]
            run = await _run_gcov([*prefix, *map(str, batch)], batch, deadline, failure_file)
            for found in _results(run, form, batched):
                merge_records(records, found)
        write_info(records, output)
        return output


async def _run_gcov(
    argv: list[str], batch: list[Path], deadline: float, failure_file: Path
) -> _Run:
    """Run *argv* in an empty temporary directory and keep everything it wrote there."""
    with tempfile.TemporaryDirectory(prefix="otto-gcov-") as work:
        result = await run_argv(argv, cwd=Path(work), deadline=deadline)
        files = {
            path.name: path.read_bytes() for path in sorted(Path(work).iterdir()) if path.is_file()
        }
    run = _Run(batch, argv, result, files, failure_file)
    _check_process(run)
    return run


def _check_process(run: _Run) -> None:
    """Fail on what the whole process says: deadline, gcov's own refusal, exit status."""
    result = run.output
    if result.timed_out:
        run.fail(
            CaptureFailedError,
            f"gcov failed: the capture did not finish within {CAPTURE_TIMEOUT_S} s\n{run.short()}",
        )
    error = classify(result.stderr)
    failed = result.returncode != 0 or _FAILURE_PATTERN.search(result.stderr) is not None
    if error is not None and failed:
        run.fail(error, run.short())
    if result.returncode != 0:
        run.fail(
            CaptureFailedError,
            f"gcov failed: exit status {result.returncode}\n{run.short()}",
        )
    if "Invalid .gcda File!" in result.stderr:
        run.fail(CaptureFailedError, f"gcov failed: a data file is invalid\n{run.short()}")


def _results(run: _Run, form: GcovForm, batched: bool) -> list[dict[str, SourceRecord]]:
    """Return the parsed records of each data file of *run*, failing on any one without."""
    documents = _batch_documents(run, form) if batched else None
    found: list[dict[str, SourceRecord]] = []
    for data_file in run.data_files:
        notes = data_file.with_suffix(".gcno")
        try:
            if documents is not None:
                document = documents.get(str(data_file))
                names = [] if document is None else json_source_names(document)
                base = source_base(str(data_file.parent), names)
                records = {} if document is None else parse_json(document, base)
            else:
                base = source_base(str(data_file.parent), _source_names(run, form, notes))
                records = _parse_files(run, form, notes, base)
        except GcovOutputError as e:
            run.fail(
                CaptureFailedError,
                f"gcov failed: its {form.value} output for {data_file} cannot be parsed: {e}",
            )
        if form is GcovForm.TEXT:
            _check_sources(run, records, base)
        errors = [
            line
            for line in run.output.stderr.splitlines()
            if line.startswith((f"{data_file}:", f"{notes}:")) and _FAILURE_PATTERN.search(line)
        ]
        if errors or not records:
            named = classify(run.output.stderr)
            if named is not None:
                run.fail(named, run.short())
            run.fail(
                CaptureFailedError,
                f"gcov failed: {data_file} produced no result.\n{run.short()}",
            )
        found.append(records)
    return found


def _batch_documents(run: _Run, form: GcovForm) -> dict[str, dict[str, Any]]:
    """Return the JSON documents of *run*'s standard output by the data file each names."""
    try:
        documents = split_documents(run.output.stdout)
    except GcovOutputError as e:
        first = run.data_files[0]
        more = f" and {len(run.data_files) - 1} more" if len(run.data_files) > 1 else ""
        run.fail(
            CaptureFailedError,
            f"gcov failed: its {form.value} output for {first}{more} cannot be parsed: {e}",
        )
    return {str(document.get("data_file")): document for document in documents}


def _source_names(run: _Run, form: GcovForm, notes: Path) -> list[str]:
    """Return the source names the base is searched with: gcov's own, else the notes'.

    JSON and intermediate text name their sources, so the names come from
    the output, as lcov 2.0 takes them; classic text is matched against the
    notes, so its names come from the notes.
    """
    if form is GcovForm.JSON:
        return [name for document in _json_documents(run) for name in json_source_names(document)]
    if form is GcovForm.INTERMEDIATE:
        return intermediate_source_names(_texts(run))
    sources = gcno_sources(notes)
    return [] if sources is None else sources.names


def _texts(run: _Run) -> list[str]:
    """Return every file *run* created, decoded."""
    return [content.decode("utf-8", "surrogateescape") for content in run.files.values()]


def _json_documents(run: _Run) -> list[dict[str, Any]]:
    """Return the JSON documents of every gzip file *run* created, in name order."""
    documents: list[dict[str, Any]] = []
    for name, content in run.files.items():
        try:
            text = gzip.decompress(content).decode("utf-8", "surrogateescape")
        except (OSError, EOFError) as e:
            raise GcovOutputError(f"{name} is not gzip data: {e}") from e
        documents.extend(split_documents(text))
    return documents


def _parse_files(run: _Run, form: GcovForm, notes: Path, base: str) -> dict[str, SourceRecord]:
    """Parse every file one data file's process created, by *form*.

    The files are one gcov output: a source a later JSON document names
    again replaces the earlier one's record, and intermediate reports read
    as one (:func:`~otto.coverage.capture.gcov_intermediate.parse_intermediate_reports`).
    """
    if form is GcovForm.JSON:
        records: dict[str, SourceRecord] = {}
        for document in _json_documents(run):
            records.update(parse_json(document, base))
        return records
    texts = _texts(run)
    if form is GcovForm.INTERMEDIATE:
        return parse_intermediate_reports(texts, base)
    functions = gcno_functions_or_why(notes)
    if isinstance(functions, str):
        run.fail(
            CaptureFailedError, f"gcov failed: the notes file {notes} cannot be read: {functions}"
        )
    return parse_text(texts, functions, base)


def _check_sources(run: _Run, records: dict[str, SourceRecord], base: str) -> None:
    """Fail when gcov could not open a source and its report holds no line for it."""
    for line in run.output.stderr.splitlines():
        match = _MISSING_SOURCE.search(line)
        if match is None:
            continue
        name = match[1].strip()
        record = records.get(absolute_source(name, base))
        if record is None or not record.lines:
            run.fail(
                CaptureFailedError,
                f"gcov failed: it could not open the source file {name} and reported "
                f"no line of it\n{run.short()}",
            )
