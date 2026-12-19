"""Write a sub-cache record straight to disk, stamped as a test needs it.

A record written through :func:`otto.config.subcache_store.write_record` is
built and checked "now"; a test of staleness, the refresher or the TAB path
needs one built and checked at chosen times instead.
:func:`write_fake_record` writes exactly the format :func:`otto.subcache.read_record`
reads (:meth:`otto.subcache.Record.to_json`), and its inputs sidecar as
:func:`otto.subcache.read_inputs` reads it (:func:`otto.subcache.inputs_json`),
so the fixture cannot drift from either.
"""

import json
from pathlib import Path
from typing import Any

from otto.atomic_file import write_then_rename
from otto.subcache import SPECS, Record, inputs_json, inputs_path, key_readable, record_path

_EMPTY_VALUES: "tuple[Any, ...]" = ([], {}, False)
"""What :func:`complete_payload` gives a key it lacks: the first a reader takes for that key."""


def complete_payload(sub_id: str, payload: "dict[str, Any]") -> "dict[str, Any]":
    """Return *payload* with every key sub-cache *sub_id*'s spec holds that it lacks, empty.

    A reader refuses a refreshable record missing one of its keys
    (``otto.subcache.unreadable_key``), so a test that cares about one key
    writes that key and gets the rest empty: each the first of
    :data:`_EMPTY_VALUES` its check takes. A test table or a sub-cache no
    refresher builds is returned as it is.
    """
    spec = next((spec for spec in SPECS if spec.id == sub_id and spec.refreshable), None)
    if spec is None:
        return payload
    filled = dict(payload)
    for key in spec.keys:
        if key not in filled:
            filled[key] = next(v for v in _EMPTY_VALUES if key_readable(key, v))
    return filled


def write_fake_record(  # noqa: PLR0913 - one keyword per field a test stamps
    schema_dir: str,
    sub_id: str,
    payload: "dict[str, Any]",
    *,
    built_at: float,
    checked_at: float,
    ttl_seconds: int = 86400,
    inputs: "list[list[Any]] | None" = None,
    build_seconds: float = 0.0,
    reason: "str | None" = None,
    reason_at: "float | None" = None,
    complete: bool = True,
) -> Record:
    """Write *sub_id*'s record and its inputs sidecar into *schema_dir* (created as needed).

    Returns the record. The sidecar first, as the store writes them. The
    payload is completed (:func:`complete_payload`): every key its spec holds,
    unless *complete* is ``False`` (a test of a record that lacks one).
    """
    record = Record(
        payload=complete_payload(sub_id, payload) if complete else payload,
        generation=f"fake-{sub_id}",
        built_at=built_at,
        build_seconds=build_seconds,
        ttl_seconds=ttl_seconds,
        checked_at=checked_at,
        reason=reason,
        reason_at=reason_at,
        otto_version="0.0.0+fake",
    )
    Path(schema_dir).mkdir(parents=True, exist_ok=True)
    sidecar = inputs_json(record, [] if inputs is None else inputs)
    write_then_rename(inputs_path(schema_dir, sub_id), json.dumps(sidecar).encode())
    write_then_rename(record_path(schema_dir, sub_id), json.dumps(record.to_json()).encode())
    return record


BUILT_IDS = tuple(spec.id for spec in SPECS if spec.refreshable)
"""Every fixed sub-cache a builder makes (``tunnels`` and ``docker_observed`` have none)."""


def build_subcaches(projects: "list[Any]") -> "list[str]":
    """Build every fixed sub-cache over the bootstrapped *projects* and write its record.

    In this process, as the refresher would after its bootstrap: each builder
    of :data:`otto.config.subcache_builders.BUILDERS` over a context already
    bootstrapped, each record written through
    :func:`otto.config.subcache_store.write_record` into this workspace's
    schema directory (``OTTOPATH`` and ``OTTO_HOME`` as the caller set them).
    Returns the ids written (``holders`` only with a source).
    """
    import time

    from otto.cli.main import _completion_collectors
    from otto.config.completion_cache import subcache_dir
    from otto.config.refresher import BuildContext
    from otto.config.subcache_builders import BUILDERS
    from otto.config.subcache_store import write_record

    directory = subcache_dir()
    assert directory is not None, "the cache is off: there is nowhere to build into"
    ctx = BuildContext.ready(projects, [], _completion_collectors(projects))
    written = []
    for sub_id in BUILT_IDS:
        built = BUILDERS[sub_id](ctx)
        if built is None:
            continue
        assert write_record(
            directory,
            sub_id,
            built.payload,
            inputs=built.inputs,
            ttl_seconds=built.ttl_for(sub_id),
            build_seconds=0.0,
            reason=built.reason,
            previous=None,
            now=time.time(),
            retry=built.retry,
        ), sub_id
        written.append(sub_id)
    return written


def built_names(projects: "list[Any]") -> "dict[str, Any]":
    """Every completion payload key over the bootstrapped *projects*, as the sub-caches hold them.

    Each builder of :data:`otto.config.subcache_builders.BUILDERS` run in this
    process (as :func:`build_subcaches` runs them, nothing written), their
    payloads merged into one mapping keyed by
    :data:`otto.config.completion_cache.NAMES_KEYS`, ``owners`` whole again:
    what a :class:`~otto.subcache.NamesView` over their records reads, for a
    test that installs it as a plain mapping.
    """
    from otto.cli.main import _completion_collectors
    from otto.config.completion_cache import NAMES_KEYS, names_value
    from otto.config.refresher import BuildContext
    from otto.config.subcache_builders import BUILDERS

    ctx = BuildContext.ready(projects, [], _completion_collectors(projects))
    merged: dict[str, Any] = {}
    owners: dict[str, Any] = {}
    for sub_id in BUILT_IDS:
        built = BUILDERS[sub_id](ctx)
        for key, value in ({} if built is None else built.payload).items():
            if key.startswith("owners."):
                owners[key.removeprefix("owners.")] = value
            else:
                merged[key] = value
    merged["owners"] = owners
    return {key: names_value(merged, key) for key in NAMES_KEYS}


def warm_subcaches(env: "dict[str, str]", *, tables: bool = True) -> None:
    """Have the refresher build every sub-cache a TAB in *env* may read, and wait for it.

    Every fixed sub-cache of :data:`BUILT_IDS` and, with *tables*, the test
    table of each project root on ``env["OTTOPATH"]``, built by the real
    refresher (a child of this interpreter's ``otto``) as a TAB's bounded
    build would; returns once it has finished and released the workspace's
    lock. The import-budget harness's own priming (``prime_subcaches``), run by
    this interpreter rather than the measured one, so a test table records
    the venv the test's TABs run in. A test that must prove a TAB ran no
    project code arms its marker after this.
    """
    import subprocess
    import sys

    from otto import subcache
    from tests._fixtures.budget_harness import load_harness

    def run(code: str, child_env: "dict[str, str]") -> str:
        done = subprocess.run(
            [sys.executable, "-c", code], env=child_env, capture_output=True, text=True, check=True
        )
        return done.stdout.strip().splitlines()[-1]

    ids = list(BUILT_IDS)
    if tables:
        ids += [subcache.table_id(root) for root in subcache.workspace_roots(env)]
    load_harness().prime_subcaches(env, ids, run=run)


def rewrite_record(
    sub_id: str, mutate: "Any" = None, *, directory: "str | None" = None, **changes: "Any"
) -> Record:
    """Rewrite sub-cache *sub_id*'s record of this workspace in place; return what was written.

    *mutate* is called on its payload first, then *changes* replace record
    fields (``checked_at=...``). The records are in *directory*, by default
    the one this process's ``OTTOPATH`` and ``OTTO_HOME`` name
    (:func:`otto.config.completion_cache.subcache_dir`).
    """
    from otto.config.completion_cache import subcache_dir
    from otto.subcache import read_record

    if directory is None:
        found = subcache_dir()
        assert found is not None, "the cache is off"
        directory = str(found)
    path = record_path(directory, sub_id)
    record = read_record(path)
    assert record is not None, f"no {sub_id} record at {path}"
    if mutate is not None:
        mutate(record.payload)
    written = record.replace(**changes)
    write_then_rename(path, json.dumps(written.to_json()).encode())
    return written


class PayloadView(dict):
    """A completion view as a plain payload dict, for a test that installs one by hand.

    It answers reads as the dict does and records each key a reader found
    unreadable (:meth:`otto.subcache.NamesView.mark_unreadable`) in
    :attr:`unreadable`, in order.
    """

    def __init__(self, *args: "Any", **kwargs: "Any") -> None:
        super().__init__(*args, **kwargs)
        self.unreadable: list[str] = []

    def mark_unreadable(self, key: str) -> None:
        self.unreadable.append(key)
