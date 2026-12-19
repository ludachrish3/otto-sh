"""Spec §6: for every generated case, the shim's answer equals bootstrapped Typer's.

Byte for byte: what ``answer_or_reason`` joins is what Typer's bash completer prints.
"""

import contextlib
import io
import itertools
import json
import os
import sys
import time
import warnings
from pathlib import Path

import pytest

from otto import _shim_complete as sc
from otto import bootstrap as bs
from otto import registry, subcache, subcache_refresh
from otto.cli import expose
from otto.config import completion_cache as cc
from otto.config.completion_cache import subcache_dir
from otto.config.project import PYTEST_CONFIG_NAMES
from tests._fixtures.completion_sites import completion_nodes
from tests._fixtures.entry_runner import bash_tab
from tests._fixtures.shim_project import make_shim_project
from tests._fixtures.subcache_records import build_subcaches
from tests._fixtures.subcache_records import rewrite_record as _rewrite_record

EXPECTED_HANDOVER_REASONS = {
    "live",  # a completer that must run product code (a live source)
    "multi-value",  # `--size 1 ` : an option that takes two words, which the shim does not model
    "list fragment past its first separator",  # `--hosts dut1,` : live past the separator
    "value given to flag",  # `--debug=x` : click aborts the whole parse of that command
    "stacked short flags",  # `-hx` : click stacks them, the shim does not model it
    "unknown option",  # only the hand-written lines; counted below
    "unknown command",  # only the hand-written lines; counted below
}
"""Every hand-over CLASS the corpus may produce, bucketed by ``_reason_class``."""

HAND_WRITTEN_UNKNOWNS = {"unknown option": 12, "unknown command": 8}
"""The hand-written unknown-name lines, counted: 4 envs x (--bogus, --la, -m) and (nope, blink).

Counted rather than prefix-allowed because an "unknown" hand-over is what a corpus
shape that never reaches Typer looks like: while this was a prefix allow-list, ~880
generated cases walked ``otto host <verb>`` with no host id -- where Typer reads the
verb as the ``host_id`` positional and every option of that verb as an unknown option
of the host group. They handed over, compared nothing, and counted as coverage.
"""

CHUNKS = 8
"""The generated corpus is compared in this many interleaved slices, one test each.

One test over the whole corpus was 150-290 s on one xdist worker under coverage —
the long pole of every hostless leg, since nothing else on that worker could start
until it finished (measured 2026-09-11; ~86 s uncontended). Interleaved
(``cases[chunk::CHUNKS]``) rather than contiguous, so every slice walks every
command group and a generator change shows up in all of them, not in whichever
slice happened to hold the affected subtree. Eight slices on four workers keeps
each under a minute and lets xdist spread them; the corpus itself is unchanged.
"""

MIN_ANSWERED_PER_CHUNK = 3000
"""A floor under the cases that actually COMPARE, per slice.

The whole generated corpus answered 29 920 of 37 628 cases when measured
(2026-09-11; the hand-written lines below are counted separately: 308 cases, 260
answered, 20 of the hand-overs the unknown-name ones). Interleaving spreads that
evenly — 3 724 to 3 752 per slice, ~10.5 s each uncontended, ~21 s under coverage
and xdist. 3 000 is loose enough that adding a command or an option cannot fail
it, tight enough that a generator change which turns real cases back into
hand-overs does.
"""


def _seed_observed(projects) -> None:
    """One fresh and one expired sub-entry per kind, so the TTL rows compare on both sides."""
    cc.record_docker_images(
        projects, "dut1", refs=["api:latest", "api:1.2"], ids=["sha-a", "sha-b"]
    )
    cc.record_docker_containers(
        projects, "dut1", names=["east-integration-x-api-1"], ids=["3f9a3f9a"]
    )
    # west's dut3 (no default parent: dut2 ties it) holds an image only a fleet union offers.
    cc.record_docker_images(projects, "dut3", refs=["west:1"], ids=["sha-w"])

    def expire_dut2(payload: dict) -> None:
        payload[cc.DOCKER_OBSERVED_KEY]["hosts"]["dut2"] = {
            "images": {"observed_at": time.time() - 25 * 3600, "refs": ["stale:1"], "ids": ["old"]},
            "containers": {
                "observed_at": time.time() - 16 * 60,
                "names": ["stale-1"],
                "ids": ["dead"],
            },
        }

    _rewrite_record("docker_observed", expire_dut2)


def _schema_dir() -> str:
    """This workspace's sub-cache directory (``OTTOPATH``, ``OTTO_HOME`` as the world set)."""
    directory = subcache_dir()
    assert directory is not None
    return str(directory)


def _names_view() -> subcache.NamesView:
    """A reader over this workspace's records, as a TAB now would open them."""
    return subcache.NamesView(_schema_dir(), time.time())


_awaited: list[list[str]] = []
"""The ids each bounded build waited for while a world is up (``_bootstrapped`` starts none).

A cold TAB's one build also carries the absent records its next words may need; those
are built, never waited for, so they are not listed here.
"""


def _seed_matching_tables(projects) -> None:
    """A current per-file table, as a whole-tree collection of this project records it.

    Both sides answer a test-name or ``-m`` TAB from it: the shim by its own
    stat pass, Typer through ``completion_view``. ``test_gen`` stands for a
    generated test, which no reading of the source could find. The registered
    markers are what pytest registers here: the project's declared ``slow`` and
    ``smoke``, and otto's own (``OTTO_MARKERS``), which its plugin registers
    in every session. Built by hand rather than collected: this process's
    marker registry is otto-sh's own, and importing the project's test files here
    would warn about the project's markers.
    """
    [project] = projects
    tests = project.root / "tests"
    _write_table(
        project,
        {
            tests / "test_shim_suite.py": (
                [(["TestShim"], "test_one"), (["TestShim"], "test_two")],
                ["slow", "smoke"],
            ),
            tests / "sub" / "test_nested.py": (
                [([], "test_deep"), ([], "test_gen")],
                ["deep", "generated"],
            ),
        },
        markers=["slow", "smoke"],
        dirs=[tests, tests / "sub"],
    )


def _write_table(project, files: dict, *, markers: list, dirs: list) -> None:
    """Write *project*'s current whole-tree table: *files* maps a test file to its
    ``(tests, markers)``, each test a ``(classes, name)`` pair; the registered markers are
    *markers* and otto's own (``OTTO_MARKERS``), which its plugin registers in every session.
    """
    from otto.config import collected_tests as ct
    from otto.suite.markers import OTTO_MARKERS

    def stat(path):
        st = path.stat()
        return [st.st_mtime_ns, st.st_size]

    records = {
        str(path): ct.FileRecord(
            stat=stat(path),
            tests=[ct.RecordedTest(classes=c, name=n) for c, n in tests_],
            markers=file_markers,
        )
        for path, (tests_, file_markers) in files.items()
    }
    table = ct.updated_table(
        project,
        None,
        ct.classify(project, None),
        records,
        registered_markers=sorted({*markers, *OTTO_MARKERS}),
        whole_tree=True,
        dirs={str(d): stat(d) for d in dirs},
    )
    ct.write_tables([table])
    assert ct.classify(project, table).is_current


def _labs_hosts_payload() -> "dict":
    """The ``labs_hosts`` record's payload, as the real builder wrote it for this workspace."""
    record = subcache.read_record(subcache.record_path(_schema_dir(), "labs_hosts"))
    assert record is not None
    return record.payload


@contextlib.contextmanager
def _bootstrapped(monkeypatch, ottopath: str, home: Path, seed):
    """Bootstrap the projects on *ottopath*, write their cache, *seed* it; yield the projects
    and Typer's command tree.

    The Typer side runs BOOTSTRAPPED and COLD (``set_completion_names(None)``),
    except on docker lines, which read the sub-caches the builders wrote, as
    their TAB does: ``docker_default_parent_by_lab`` is a stored fact a TAB
    reads without bootstrapping (see ``_typer``). Only docker lines, because a
    warm view takes ``_OttoGroup._real``'s fast path, which attaches ``run``'s
    cached instruction stubs in place of the live commands (the warm path is
    held equal to the shim in ``tests/unit/cli/test_subcache_typer_path.py``).
    Spec §1 decision 7 makes bootstrapped Typer the equality target,
    and the warm-stub path (``_OttoGroup._real`` attaching cached stubs) is
    explicitly NOT it — a warm-side difference would be a stub defect, not a
    shim one.
    """
    monkeypatch.setenv("OTTOPATH", ottopath)
    monkeypatch.setenv("OTTO_HOME", str(home))
    monkeypatch.delenv("OTTO_LAB", raising=False)
    # A cold TAB on `otto host <id> ...` memoises the discovered id -> class map for the
    # process (one-shot in a shell); a world's ids are not another world's, so each
    # world starts without it and leaves none behind.
    monkeypatch.setattr(expose, "_discovered_host_classes", None)
    bs._reset()  # the bracket tests/unit/cli/test_default_instructions.py:198-202 uses
    try:
        with warnings.catch_warnings():
            # Should anything import the project's test files inside THIS pytest process,
            # whose marker registry is otto-sh's own, `pytest.mark.slow`/`.smoke`
            # (registered in the project's pyproject exactly as a real project registers
            # them) would warn, and this checkout's `filterwarnings=["error"]` would turn
            # a foreign project's valid marker into a BootstrapError. Scoped to that one
            # warning class around the bootstrap; nothing else is muted. The cache
            # write below never imports a test file: it reads no test file at all.
            warnings.filterwarnings("ignore", category=pytest.PytestUnknownMarkWarning)
            result = bs.bootstrap()
        assert not result.errors, result.errors
        projects = result.projects
        build_subcaches(projects)  # what the refresher builds, which both readers read
        seed(projects)
        # A missing sub-cache would start a real refresher from this process: record the
        # ids instead, so a test that removes one sees what the TAB asked for.
        _awaited.clear()
        monkeypatch.setattr(
            subcache_refresh,
            "await_build",
            lambda _ws, ids, _environ, _deadline_at, **wait: _awaited.append(
                list(wait.get("wait_for", ids))
            ),
        )

        def _no_child(*_args):
            raise AssertionError("the cache is on: the live collect child must not run")

        monkeypatch.setattr(cc, "run_live_collect_child", _no_child)
        registry.set_completion_names(None)
        import typer

        from otto.cli.main import app
        from tests._fixtures.typer_internals import completion_init

        completion_init()  # registers Typer's BashComplete in click's completion registry
        yield projects, typer.main.get_command(app)
    finally:
        bs._reset()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The shim project bootstrapped, its cache written and seeded, and Typer's command tree.

    One project exercising every completion source (:func:`make_shim_project`),
    with observed docker state and a current test table (:func:`_bootstrapped`).
    """
    project = make_shim_project(tmp_path)

    def seed(projects) -> None:
        _seed_observed(projects)
        _seed_matching_tables(projects)

    with _bootstrapped(monkeypatch, str(project), tmp_path / "home", seed) as (_, cli):
        yield project, cli


_ROOT_OPTIONS_WITH_A_VALUE = {"-l", "--lab", "--log-level"}
"""Root options that consume the NEXT word as their value (``-l east docker ...``)."""


def _subcommand_word(words: str) -> str | None:
    """Return the first word that names a subcommand (not an option, not an option's value)."""
    tokens = words.split()[1:]
    skip = False
    for token in tokens:
        if skip:
            skip = False
        elif token in _ROOT_OPTIONS_WITH_A_VALUE:
            skip = True
        elif not token.startswith("-"):
            return token
    return None


def _typer(cli, words: str, cword: int, env: dict[str, str], monkeypatch) -> str:
    """What Typer prints for this TAB — its bash completer, from Typer's vendored registry.

    ``complete()``'s RETURN VALUE is the answer under test. Its stdout is not: click
    still runs eager-option callbacks under ``resilient_parsing`` (it only swallows
    what they RAISE — ``Parameter.handle_parse_result``), so a corpus line carrying
    ``otto test --list-markers`` makes ``list_markers_callback`` — a value-only Typer
    callback with no ``ctx`` to check — render its rich panels. That is pre-existing
    product behaviour on the Typer side, identical with or without the shim; it is
    swallowed here so it cannot be mistaken for either side's answer.
    """
    from otto.config._typer import get_completion_class

    monkeypatch.delenv("OTTO_LAB", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("_OTTO_COMPLETE", "complete_bash")
    monkeypatch.setenv("COMP_WORDS", words)
    monkeypatch.setenv("COMP_CWORD", str(cword))
    completer = get_completion_class("bash")(cli, {}, "otto", "_OTTO_COMPLETE")
    # The default parent is a stored-cache fact (a TAB never bootstraps to rank hosts), so
    # on docker lines Typer reads the sub-caches the real builders wrote, as its TAB does:
    # the whole view, since with a view installed no completer answers live. Only docker
    # lines get it: a warm view also turns ``otto test``'s option stubs from live to cached
    # (the project's own options vanish), which is the warm-stub path this differential
    # deliberately does not compare.
    saved = registry.get_completion_names()
    if _subcommand_word(words) == "docker":
        registry.set_completion_names(subcache.NamesView(_schema_dir(), time.time()))
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return completer.complete()
    finally:
        registry.set_completion_names(saved)


def _shim(words: str, cword: int, env: dict[str, str]) -> tuple[str | None, str]:
    environ = {k: v for k, v in os.environ.items() if k != "OTTO_LAB"}
    environ.update(env, _OTTO_COMPLETE="complete_bash", COMP_WORDS=words, COMP_CWORD=str(cword))
    out = sc.answer_or_reason(environ)
    return (None if out.items is None else "\n".join(out.items)), out.reason


def _node_cases(add, path: list[str], node: dict, candidates: dict | None) -> None:
    """Every fragment and complete-word shape this corpus knows, for one command.

    A command's parameters are the shim's: its own, then the candidate rows its
    node names (``sc._params``).
    """
    params = sc._params(node, sc.Resolution(node, candidates=lambda: candidates))
    for frag in ("", "-", "--", "="):
        add(path, frag)
    for name in node["commands"]:
        add(path, name[:1])
    value_flags = [p["flags"][0] for p in params if p["flags"] and p["takes_value"]]
    for param in params:
        if param["flags"]:
            for flag in param["flags"]:
                add(path, flag[:3])
                # click splits the fragment on `=` and RE-READS the value part with its
                # option-name rule, whatever the flag takes
                add(path, f"{flag}=-")
                if param["takes_value"]:
                    add([*path, flag], "")
                    add([*path, flag], "t")
                    add([*path, flag], "-")
                    add(path, f"{flag}=")
                    add(path, f"{flag}=d")
                    add([*path, flag, "x"], "-")
                    # a COMPLETE `--flag=value` word with words after it: the parser
                    # attaches the value and keeps going
                    add([*path, f"{flag}=x"], "")
                    add([*path, f"{flag}=x"], "-")
                    # two value-taking flags in a row: the parser eats the second as a
                    # value, click's completer still completes it (its textual rule)
                    for other in value_flags[:2]:
                        add([*path, flag, other], "")
                        add([*path, flag, other], "-")
                else:
                    add([*path, flag], "-")
                    add(path, f"{flag}=d")
                    # the same complete word on a flag that takes NO value: click raises
                    # BadOptionUsage and resilient parsing drops the rest of the line
                    add([*path, f"{flag}=d"], "")
                    add([*path, f"{flag}=d"], "-")
        else:
            add(path, "")
            add(path, "d")
            add([*path, "dut1"], "")
            add([*path, "dut2"], "")
            add([*path, "box"], "-")


UNKNOWN_HOST = "ghost"
"""A host id the cache does not know: ``otto host ghost <TAB>`` completes from the union menu."""


def _view_ids(classes: dict[str, str]) -> dict[str | None, str]:
    """One real host id per host-class view: the first id (sorted) of each class the cache
    maps, and :data:`UNKNOWN_HOST` for the union menu (``None``). A class no id has is a
    view no TAB in this project reaches, so it generates no case."""
    ids: dict[str | None, str] = {None: UNKNOWN_HOST}
    for host_id in sorted(classes):
        ids.setdefault(classes[host_id], host_id)
    return ids


def _corpus(
    tree: dict, classes: dict[str, str], candidates: dict | None = None
) -> list[tuple[str, int]]:
    """(COMP_WORDS, COMP_CWORD) per spec §6, generated from the tree itself.

    Every node of the shared enumeration (:func:`completion_nodes`), the scoped
    group's verbs included. A node reached by name alone is walked at its own path.
    A scoped verb is never reachable by name: ``otto host`` consumes its next word as
    the ``host_id`` positional, so ``["host", "cleanup"]`` would read ``cleanup`` as
    the id, every option of the verb as an unknown option of the host GROUP and every
    word after it as an unknown command -- a hand-over that compares nothing. Each
    view's verbs are generated under a real id of that view's class instead
    (:func:`_view_ids`).
    """
    cases: list[tuple[str, int]] = []

    def add(words: list[str], frag: str) -> None:
        line = " ".join(["otto", *words, frag])
        cases.append((line, 1 + len(words)))

    ids = _view_ids(classes)
    for entry in completion_nodes(tree):
        if entry.scope is None:
            _node_cases(add, list(entry.path), entry.node, candidates)
            continue
        host_id = ids.get(entry.host_class)
        if host_id is None:
            continue
        depth = len(entry.scope)
        words = [*entry.scope, host_id, *entry.path[depth:]]
        if len(entry.path) == depth + 1:  # a verb of the view's own menu
            add(words[:-1], entry.path[-1][:2])
        _node_cases(add, words, entry.node, candidates)
    return cases


def _reason_class(reason: str) -> str:
    """Bucket a hand-over reason by CLASS: the quoted name varies case by case."""
    if reason.startswith("live source for "):
        return "live"
    if reason.startswith("nargs="):
        return "multi-value"
    return reason.split("'", maxsplit=1)[0].strip()


HAND_WRITTEN = [
    ("otto --log-level ", 2),
    ("otto --log-level deb", 2),
    ("otto --log-level DEB", 2),
    ("otto --log-level w", 2),
    ("otto --log-level Wa", 2),
    ("otto --log-level=cr", 1),
    ('otto run "bl', 2),
    ("otto run blink-all --lev", 3),
    ("otto --lab=east host ", 3),
    ("otto -least host ", 2),
    ("otto -l=east host ", 2),
    ("otto -l east -l west host ", 6),
    ("otto --la east host ", 4),
    ("otto -l east+west host d", 4),
    ("otto -l east+ host ", 4),
    ("otto --xdir --lab ", 3),
    ("otto --xdir --lab e", 3),
    ("otto --xdir --debug=x", 2),
    ("otto test ", 2),
    ("otto test te", 2),
    ("otto test test_one ", 3),
    ("otto test --seed 5 te", 4),
    ("otto test -m slow te", 4),
    ("otto test --no-random Te", 3),
    ("otto test --list-tests te", 3),
    ("otto -m ", 2),
    ("otto test -m ", 3),
    ("otto test -m", 2),
    ('otto test -m "smoke and not s', 3),
    ("otto test -m 'not (s", 3),
    ('otto test -m "smoke and s', 3),
    ('otto test -m "smoke and "', 3),
    ("otto test --markers=sl", 2),
    ("otto host dut1 exec -- -", 5),
    ("otto -- -", 2),
    ("otto -- host -", 3),
    ("otto -- host dut1 --term ", 5),
    ("otto --xdir -", 2),
    ("otto host dut1 put a b ", 6),
    ("otto host dut1 put a b /", 6),
    ("otto tunnel add --hosts ", 4),
    ("otto tunnel add --hosts dut1,", 4),
    ("otto tunnel remove ", 3),
    ("otto link ", 2),
    ("otto -l west link ", 4),
    ("otto docker ", 2),
    ("otto docker compose up --parent ", 5),
    ("otto -l west docker compose up --parent ", 7),
    ("otto -I ", 2),
    ("otto -I s", 2),
    ("otto --holder ", 2),
    ("otto plug ", 2),
    ("otto plug nest leaf --kind f", 5),
    ("otto plug nest leaf ", 4),
    ("otto plug nest leaf --loud ", 5),
    ("otto --debug ", 2),
    ("otto --debug -", 2),
    ("otto -x /tmp -", 3),
    ("otto --field --", 2),
    ("otto host dut2 bl", 3),
    ("otto host dut1 blink ", 4),  # a shimos verb on a unix host: unknown command
    # a value attached to a flag that takes none: click raises BadOptionUsage and
    # resilient parsing abandons the parse of that whole command
    ("otto --debug=x host ", 3),
    ("otto --field=1 host ", 3),
    ("otto -l east --debug=x host ", 5),
    ("otto --debug=x -", 2),
    ("otto test --list-tests=1 TestShim ", 4),
    # the value part of a split fragment, read by click's option-name rule
    ("otto --lab=-", 1),
    ("otto --lab=--", 1),
    ("otto --lab=-l", 1),
    ("otto -l=-", 1),
    ("otto --xdir=-", 1),
    ("otto --xdir=--l", 1),
    ("otto host box ", 3),
    ("otto host ghost ", 3),
    ("otto host dut1 --term ", 4),
    ("otto host dut1 --transfer ", 4),
    ("otto test TestShim --de", 3),
    ("otto test --de", 2),
    ("otto  host   dut1  ", 4),
    ("otto ho", 1),
    ("otto --bogus ", 2),
    ("otto nope ", 2),
    ("otto host dut1 exec --user ", 5),
    ("otto host dut1 exec --user r", 5),
    ("otto host dut1 exec --user=", 4),
    ("otto host dut1 get --user ", 5),
    ("otto host dut1 put --user ", 5),
    ("otto host dut1 login --user ", 5),
    ("otto host dut1 probe --user ", 5),
    ("otto host --term ssh dut1 exec --user ", 7),
    ("otto host --term telnet dut1 exec --user ", 7),
    ("otto host --term=ssh dut1 get --user ", 6),
    ("otto host dut2 exec --user ", 5),
    ("otto host box get --user ", 5),
    ("otto host ghost exec --user ", 5),
    ("otto -l west host dut1 exec --user ", 7),
    ("otto docker build ", 3),
    ("otto docker build a", 3),
    ("otto docker build --project ", 4),
    ("otto docker build --parent dut1 --tag ", 6),
    ("otto docker build --parent dut1 --tag api:", 6),
    ("otto docker build --parent dut2 --tag ", 6),
    ("otto docker build --tag ", 4),
    ("otto docker compose build integration ", 5),
    ("otto docker compose up integration ", 5),
    ("otto docker compose up integration d", 5),
    ("otto docker compose up ", 4),
    ("otto docker compose down integration ", 5),
    ("otto docker compose logs integration ", 5),
    ("otto docker logs ", 3),
    ("otto docker logs --parent dut1 ", 5),
    ("otto docker logs --parent dut2 ", 5),
    ("otto docker logs 3f", 3),
    ("otto docker image rm ", 4),
    ("otto docker image rm --parent dut1 a", 6),
    ("otto docker image rm --parent dut2 ", 6),
    ("otto -l west docker image rm ", 6),
    ("otto -l east docker image rm ", 6),
    ("otto docker image rm w", 4),
]
ENVS = [{}, {"OTTO_LAB": "east"}, {"OTTO_LAB": "west east"}, {"OTTO_LAB": ""}]


def _generated_corpus(world) -> list[tuple[str, int]]:
    names = _names_view()
    tree = names.tree()
    assert tree is not None
    # Every class view, to walk: the TAB's tree reads them one host id at a time.
    tree["host_classes"] = names["host_class_views"]
    return _corpus(tree, names["host_classes_by_id"], names["option_candidates"])


class _DecodeOnce:
    """Stands in for ``otto.subcache.read_record`` while a corpus is compared: every TAB
    still reads each record file it opens, but each distinct text is decoded once.

    A real TAB is one process that reads each record once; the corpus is tens of
    thousands of TABs in one process over the same bytes, and decoding them again
    was a quarter of each slice's time. The read is the reader's own (same open,
    same text), and the key is the TEXT, never the file's mtime or size, so a
    rewritten record is always decoded afresh. Every case still runs the real
    ``answer_or_reason`` against Typer; only re-decoding identical text goes.
    """

    def __init__(self) -> None:
        self.decoded: dict[str, subcache.Record | None] = {}
        self.decodes = 0

    def load(self, path: str) -> "subcache.Record | None":
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            return None
        if text not in self.decoded:
            self.decoded[text] = subcache.record_from_json(json.loads(text))
            self.decodes += 1
        return self.decoded[text]

    def assert_unmutated(self) -> None:
        """Every TAB got the same decoded record; one that wrote to it would leak into the next.

        Compared serialized, never by equality: ``1 == True`` and dicts compare
        without their order, and a TAB can change either.
        """
        for text, record in self.decoded.items():
            seen = None if record is None else record.to_json()
            assert json.dumps(seen) == json.dumps(json.loads(text)), (
                "a TAB mutated the decoded record it was handed"
            )


def _compare(cli, cases, monkeypatch, envs=ENVS) -> tuple[int, dict[str, int]]:
    """Shim vs Typer over ``cases`` x *envs*; asserts equality, returns the census.

    Returns how many cases actually COMPARED and the hand-over reasons bucketed by
    class, for the caller to hold against its own floor and expected classes.
    The shim decodes each distinct record text once (:class:`_DecodeOnce`).
    """
    from otto.cli import expose

    real_iter_exposed_verbs = expose.iter_exposed_verbs
    menu = list(real_iter_exposed_verbs())
    monkeypatch.setattr(expose, "iter_exposed_verbs", lambda: list(menu))
    memo = _DecodeOnce()
    monkeypatch.setattr(subcache, "read_record", memo.load)
    answered = 0
    reasons: dict[str, int] = {}
    mismatches: list[str] = []
    for (words, cword), env in itertools.product(cases, envs):
        got, reason = _shim(words, cword, env)
        if got is None:
            key = _reason_class(reason)
            reasons[key] = reasons.get(key, 0) + 1
            continue
        expected = _typer(cli, words, cword, env, monkeypatch)
        if got != expected:
            mismatches.append(
                f"{words!r} cword={cword} env={env}\n  shim : {got!r}\n  typer: {expected!r}"
            )
        answered += 1
    # One real call per chunk, and one at the end: the menu the Typer side answered
    # from must still be the real menu, or the chunk compared against a stale one.
    assert list(real_iter_exposed_verbs()) == menu, "the real verb menu changed during the chunk"
    # A TAB that wrote to its cache can be what made later cases mismatch: say so first.
    memo.assert_unmutated()
    assert not mismatches, "\n".join(mismatches[:40]) + f"\n… {len(mismatches)} mismatches"
    assert memo.decodes > 0, "the shim never read a record through subcache.read_record"
    return answered, reasons


def _record_text(payload: dict) -> str:
    """The text of a record file holding *payload*, as a refresher writes one."""
    record = subcache.Record(
        payload=payload,
        generation="g",
        built_at=0.0,
        build_seconds=0.0,
        ttl_seconds=1,
        checked_at=0.0,
    )
    return json.dumps(record.to_json())


def test_the_decode_memo_sees_a_rewrite_that_keeps_the_size_and_the_mtime(tmp_path):
    """The rewrite keeps the byte count and is stamped back to the first write's mtime:
    exactly what a key on ``(mtime, size)`` cannot tell apart."""
    memo = _DecodeOnce()
    path = tmp_path / "registered.json"
    path.write_text(_record_text({"k": 1}), encoding="utf-8")
    first = path.stat()
    assert memo.load(str(path)).payload == {"k": 1}
    path.write_text(_record_text({"k": 2}), encoding="utf-8")
    os.utime(path, ns=(first.st_atime_ns, first.st_mtime_ns))
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (first.st_size, first.st_mtime_ns)
    assert memo.load(str(path)).payload == {"k": 2}


def test_the_decode_memo_decodes_identical_text_once(tmp_path):
    memo = _DecodeOnce()
    path = tmp_path / "registered.json"
    path.write_text(_record_text({"k": 1}), encoding="utf-8")
    assert memo.load(str(path)) is memo.load(str(path))
    assert memo.decodes == 1
    assert memo.load(str(tmp_path / "absent.json")) is None


def _set_true(data: dict) -> None:
    data["k"] = True


def _reorder(data: dict) -> None:
    data["a"] = data.pop("a")


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda data: data.update(k=3), id="a changed value"),
        # Each of these still compares EQUAL to the fresh decode: 1 == True, and
        # dicts compare without their order.
        pytest.param(_set_true, id="1 made True"),
        pytest.param(_reorder, id="keys reordered"),
    ],
)
def test_the_decode_memo_refuses_a_tab_that_mutates_what_it_was_handed(tmp_path, mutate):
    memo = _DecodeOnce()
    path = tmp_path / "registered.json"
    path.write_text(_record_text({"a": 0, "k": 1}), encoding="utf-8")
    mutate(memo.load(str(path)).payload)
    with pytest.raises(AssertionError, match="mutated"):
        memo.assert_unmutated()


# Every ANSWERED case bootstraps Typer's completer, ~10 s per slice uncontended.
# Under coverage + xdist on a shared box that is one contention factor from
# the 180 s default, so the slices carry their own ceiling rather than a trim.
@pytest.mark.timeout(600)
@pytest.mark.parametrize("chunk", range(CHUNKS))
def test_shim_equals_typer_over_the_generated_corpus(world, monkeypatch, chunk):
    _project, cli = world
    cases = _generated_corpus(world)[chunk::CHUNKS]
    answered, reasons = _compare(cli, cases, monkeypatch)
    assert answered >= MIN_ANSWERED_PER_CHUNK, (answered, reasons)
    # Counted, not prefix-allowed: every hand-over falls in a named class, and the two
    # classes a corpus shape that never reaches Typer lands in are counted exactly, so
    # such a shape cannot creep back in as coverage. The generated corpus produces
    # NONE of them — the unknown-name hand-overs are the hand-written lines' alone.
    assert set(reasons) <= EXPECTED_HANDOVER_REASONS, reasons
    unknowns = {r: n for r, n in reasons.items() if r.startswith("unknown ")}
    assert unknowns == {}, reasons


def test_shim_equals_typer_over_the_hand_written_lines(world, monkeypatch):
    _project, cli = world
    _answered, reasons = _compare(cli, HAND_WRITTEN, monkeypatch)
    assert set(reasons) <= EXPECTED_HANDOVER_REASONS, reasons
    unknowns = {r: n for r, n in reasons.items() if r.startswith("unknown ")}
    assert unknowns == HAND_WRITTEN_UNKNOWNS, reasons


def test_the_merged_test_flags_complete_from_the_shim(world, monkeypatch):
    """``otto test --de<TAB>`` offers ``--depth``, a flag the project registered for ``test``.

    Pins that the differential is not vacuous for the verb-wide flags: both
    sides answer, and the answer holds the registered flag, not just whatever
    the two happen to agree on.
    """
    _project, cli = world
    got, reason = _shim("otto test --de", 2, {})
    assert got is not None, reason
    assert "--depth" in got.split("\n")
    assert got == _typer(cli, "otto test --de", 2, {}, monkeypatch)


# ── a tests site answers from the per-file table (design 2026-09-27 §9.2) ──────

TESTS_SITE_LINES = [
    ("otto test ", 2),
    ("otto test Te", 2),
    ("otto test test_one ", 3),
    ("otto test -m ", 3),
    ('otto test -m "smoke and s', 3),
]
"""Test-name and ``-m`` sites: the two the table serves."""


def _outcome(words: str, cword: int) -> "sc.Outcome":
    environ = {k: v for k, v in os.environ.items() if k != "OTTO_LAB"}
    environ.update(_OTTO_COMPLETE="complete_bash", COMP_WORDS=words, COMP_CWORD=str(cword))
    return sc.answer_or_reason(environ)


def _bump(path, seconds: int = 5) -> None:
    """Move *path*'s mtime forward, as the seconds between two real edits would."""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + seconds * 1_000_000_000))


def _answers_like_typer(cli, monkeypatch) -> list["sc.Outcome"]:
    outcomes = []
    for words, cword in TESTS_SITE_LINES:
        out = _outcome(words, cword)
        assert out.items is not None, (words, out.reason)
        assert "\n".join(out.items) == _typer(cli, words, cword, {}, monkeypatch), words
        outcomes.append(out)
    return outcomes


def _typer_asked(cli, words: str, cword: int, monkeypatch) -> bool:
    """Whether Typer's answer to *words* found a test table due a check.

    Typer's test-name completers read each table through the shim's own reader
    (``otto.config.collected_tests.completion_view`` → ``table_view``); the view
    they read it from notes the table due, and the entry queues it after the
    answer. The view is caught on its way in.
    """
    seen: list = []
    real = sc.table_view

    def spy(names, roots):
        seen.append(names)
        return real(names, roots)

    with monkeypatch.context() as mp:
        mp.setattr(sc, "table_view", spy)
        _typer(cli, words, cword, {}, monkeypatch)
    return any(i.startswith(subcache.TABLE_PREFIX) for view in seen for i in view.due)


def _table_ids() -> list[str]:
    """The id of every test-table record in this workspace."""
    return [i for i in subcache.record_ids(_schema_dir()) if i.startswith(subcache.TABLE_PREFIX)]


def _age_the_check(seconds: float) -> None:
    """Date the last check of every table *seconds* ago: each record's."""
    then = time.time() - seconds
    for sub_id in _table_ids():
        _rewrite_record(sub_id, checked_at=then)


def test_a_current_table_answers_every_tests_site_and_asks_for_no_check(world, monkeypatch):
    """A table written inside the check window: answered, and no background check."""
    _project, cli = world
    outcomes = _answers_like_typer(cli, monkeypatch)
    assert not any(out.refresh for out in outcomes)
    names = _outcome("otto test ", 2).items
    assert {"TestShim", "TestShim::test_one", "test_deep", "test_gen"} <= set(names or [])


def test_the_tab_answers_last_known_names_and_never_stats_the_test_tree(world, monkeypatch):
    """Edited, added and deleted files do not change a TAB's answer; the check does.

    The TAB reads the table and the identity half of its ``env`` (the
    settings and site-packages: a handful of stats, whatever the corpus
    size) and nothing the table tracks, the pytest configs included, so a
    deleted file's names are offered until the
    background check drops its record, and a new file's names are not
    offered until a collection has seen them. Typer's completer (zsh, fish,
    a handed-over bash TAB) answers the same, the same way.
    """
    project, cli = world
    before = _outcome("otto test ", 2).items
    suite = project / "tests" / "test_shim_suite.py"
    suite.write_text(suite.read_text() + "\n\ndef test_three():\n    pass\n")
    (project / "tests" / "sub" / "test_nested.py").unlink()
    (project / "tests" / "test_added.py").write_text("def test_added():\n    pass\n")

    stats: list[str] = []
    real = os.stat

    def spy(path, *args, **kwargs):
        stats.append(str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(sc.os, "stat", spy)
    _age_the_check(subcache.TABLE_CHECK_WINDOW_SECONDS + 1)  # whatever the check window says
    after = _outcome("otto test ", 2)
    assert after.items == before
    assert after.refresh == dict.fromkeys(_table_ids(), "check window lapsed"), (
        "with the window lapsed, the refresher checks"
    )
    assert "\n".join(after.items) == _typer(cli, "otto test ", 2, {}, monkeypatch)
    assert _typer_asked(cli, "otto test ", 2, monkeypatch), "and so does Typer's"
    tests_dir = str(project / "tests")
    assert not [p for p in stats if p == tests_dir or p.startswith(tests_dir + os.sep)]
    configs = {str(project / name) for name in PYTEST_CONFIG_NAMES}
    assert not configs & set(stats), "the pytest configs are the refresher's to check"


def test_writing_the_table_starts_the_check_window(world):
    """Whoever writes the table has just classified it (a run, a listing, the refresher),
    so a TAB right after it queues no check."""
    assert _table_ids()
    assert _outcome("otto test ", 2).refresh == {}


def test_a_lapsed_check_window_queues_the_table_and_nothing_else(world):
    """Past ``TABLE_CHECK_WINDOW_SECONDS`` since the table was last checked, the answer is
    served and the table queued for the refresher; inside it, nothing is."""
    _age_the_check(subcache.TABLE_CHECK_WINDOW_SECONDS - 30)
    assert _outcome("otto test ", 2).refresh == {}, "inside the window"
    _age_the_check(subcache.TABLE_CHECK_WINDOW_SECONDS + 1)
    due = _outcome("otto test ", 2)
    assert due.items
    assert due.refresh == dict.fromkeys(_table_ids(), "check window lapsed")
    assert _outcome("otto host ", 2).refresh == {}, "a names site reads no table"


def _rewrite_table(mutate) -> None:
    """Apply *mutate* to the one test table this workspace holds (its record's ``table``)."""
    [sub_id] = _table_ids()
    _rewrite_record(sub_id, lambda payload: mutate(payload["table"]))


def _rewrite_env(field: str, value: str) -> None:
    _rewrite_table(lambda table: table["env"].__setitem__(field, value))


def _rewrite_site_packages() -> None:
    def move(table):
        sites = table["env"]["site_packages"]
        assert sites, "the table records where pytest and otto are installed"
        for site in sites:
            sites[site] = [0, 0]

    _rewrite_table(move)


def _remove_table() -> None:
    [sub_id] = _table_ids()
    Path(subcache.record_path(_schema_dir(), sub_id)).unlink()


COLD_TABLES = {
    "missing": lambda project: _remove_table(),
    "another-schema": lambda project: _rewrite_table(lambda t: t.__setitem__("schema_version", 0)),
    "another-python": lambda project: _rewrite_env("python", "0.0.0"),
    "another-venv": lambda project: _rewrite_env("prefix", "/another/venv"),
    "site-packages-moved": lambda project: _rewrite_site_packages(),
}


@pytest.mark.parametrize("cold", list(COLD_TABLES.values()), ids=list(COLD_TABLES))
def test_a_cold_table_is_built_not_served_on_tests_sites_only(world, monkeypatch, cold):
    """No table, or one another schema, interpreter, venv or installation wrote: it
    vouches for nothing, so the TAB asks the refresher to build it within its
    deadline and offers none of its names; a names site never reads it."""
    project, cli = world
    [table] = _table_ids()
    cold(project)
    for words, cword in TESTS_SITE_LINES:
        _awaited.clear()
        out = _outcome(words, cword)
        assert out.items is not None, out.reason
        assert not set(out.items) & {"TestShim", "test_deep", "slow", "smoke"}, (words, out.items)
        assert _awaited == [[table]], words
        assert out.refresh == {}
    _awaited.clear()
    got, _ = _shim("otto host ", 2, {})
    assert got == _typer(cli, "otto host ", 2, {}, monkeypatch), "a names site is untouched"
    assert _awaited == []


def test_a_table_past_its_collection_ttl_is_served_until_its_check(world):
    """A table whose whole-tree collection is old is still a current record: served, and the
    refresher's check (``classify``) rebuilds it once its window lapses."""
    _rewrite_table(lambda table: table.__setitem__("generated_at", 0))
    out = _outcome("otto test ", 2)
    assert "TestShim" in (out.items or [])
    assert _awaited == []


def test_pytest_config_names_are_pytests_own():
    """Pinned literally: pytest keeps the list in a local of ``locate_config``
    (``_pytest.config.findpaths``), which no API exposes. Re-read it there when
    pytest is upgraded; a name missing here is a config edit no table sees."""
    from otto.config.project import PYTEST_CONFIG_NAMES

    assert PYTEST_CONFIG_NAMES == (
        "pytest.toml",
        ".pytest.toml",
        "pytest.ini",
        ".pytest.ini",
        "pyproject.toml",
        "tox.ini",
        "setup.cfg",
    )


@pytest.mark.parametrize("name", PYTEST_CONFIG_NAMES)
def test_every_pytest_config_name_is_an_input_the_tables_check_finds_moved(world, name):
    """Adding (or, for one the project already has, editing) any of pytest's config files
    makes ``classify`` want a whole-tree collection, and moves an input of the table's
    record (its sidecar), which the refresher's check finds at the table's check window.
    The TAB, which stats no config, still serves the table until then: a config edit is
    seen one check later, as a test file's is."""
    from otto.config import collected_tests as ct
    from otto.config.project import Project

    project, _cli = world
    [table] = _table_ids()
    record = subcache.read_record(subcache.record_path(_schema_dir(), table))
    assert record is not None
    inputs = subcache.read_inputs(_schema_dir(), table, record)
    assert inputs is not None
    assert str(project / name) in {path for path, *_ in inputs}, "every config is an input"
    assert subcache.moved_input(inputs) is None, "control: nothing moved yet"
    path = project / name
    if path.exists():
        _bump(path)
    else:
        path.write_text("")
    live = Project(root=project)
    assert ct.classify(live, ct.read_table(live)).whole_tree, name
    assert str(path) in (subcache.moved_input(inputs) or ""), name
    _awaited.clear()
    out = _outcome("otto test ", 2)
    assert "TestShim" in (out.items or []), name
    assert _awaited == [], name
    assert out.refresh == {}, "inside its window the TAB queues no check"


def test_the_real_collector_wrote_the_default_parents_the_pins_rely_on(world):
    """east defaults to dut1 (priority 10); west ties dut2/dut3 so the rule leaves it absent."""
    project, _cli = world

    del project
    assert _labs_hosts_payload()["docker_default_parent_by_lab"] == {"east": "dut1"}


@pytest.mark.parametrize(
    ("line", "cword", "expected"),
    [
        ("otto docker logs --parent dut1 ", 5, ["east-integration-x-api-1", "3f9a3f9a"]),
        # dut2's containers entry is past its 15 min TTL
        ("otto docker logs --parent dut2 ", 5, []),
        ("otto docker build --parent dut1 --tag ", 6, ["api:latest", "api:1.2"]),
        # dut2's images entry is past its 24 h TTL
        ("otto docker build --parent dut2 --tag ", 6, []),
        ("otto docker compose up integration ", 5, ["api", "db"]),
        ("otto docker compose up ", 4, ["integration"]),  # the use-case site, not the services
        # No --parent: the default parent is dut1 (the strictly highest docker_priority in
        # east, the map's only entry); the names then dut1's ids, nothing else.
        ("otto docker logs ", 3, ["east-integration-x-api-1", "3f9a3f9a"]),
        ("otto docker build --tag ", 4, ["api:latest", "api:1.2"]),
        # west's dut2 and dut3 tie on docker_priority: the rule refuses, so TAB offers nothing.
        ("otto -l west docker logs ", 5, []),
        ("otto docker build ", 3, ["api"]),
        ("otto docker build --project ", 4, ["shimsut"]),
        # `image rm IMAGE`: the declared names, then the parent's observed references.
        ("otto docker image rm --parent dut1 ", 6, ["api", "api:latest", "api:1.2"]),
        ("otto docker image rm --parent dut2 ", 6, ["api"]),
        # No --parent: every docker host's refs (dut2's are expired), not the default's alone.
        ("otto docker image rm ", 4, ["api", "api:latest", "api:1.2", "west:1"]),
        # west ties on docker_priority, so the parent rule refuses; image rm still unions.
        ("otto -l west docker image rm ", 6, ["api", "west:1"]),
        ("otto -l east docker image rm ", 6, ["api", "api:latest", "api:1.2"]),
    ],
)
def test_the_docker_sites_are_answered_with_the_seeded_values(
    world, monkeypatch, line, cword, expected
):
    """Pins the docker differential lines as non-vacuous: answered, and holding the seed."""
    _project, cli = world
    got, reason = _shim(line, cword, {})
    assert got is not None, reason
    assert got.split("\n") == expected if expected else got == ""
    assert got == _typer(cli, line, cword, {}, monkeypatch)


def _settings_path_in(tmp_path: Path, case: str) -> Path:
    """A settings path in one of the states ``user_settings._stat_file`` tells apart."""
    if case == "absent":
        return tmp_path / "settings.toml"
    if case == "under a file":  # ENOTDIR
        (tmp_path / "blocker").write_text("")
        return tmp_path / "blocker" / "settings.toml"
    if case == "self loop":  # ELOOP
        loop = tmp_path / "settings.toml"
        loop.symlink_to(loop)
        return loop
    if case == "unsearchable parent":  # EACCES
        if os.geteuid() == 0:
            pytest.skip("root ignores directory modes")
        (tmp_path / "locked").mkdir()
        (tmp_path / "locked").chmod(0)
        return tmp_path / "locked" / "settings.toml"
    raise AssertionError(case)


@pytest.mark.parametrize("case", ["absent", "under a file", "self loop", "unsearchable parent"])
def test_the_input_check_and_the_settings_load_agree_on_what_is_absent(tmp_path, case):
    """``moved_input`` mirrors ``user_settings._stat_file``: an input stored as missing stays
    unchanged exactly when the settings load would call the file absent."""
    from otto.config.user_settings import _stat_file

    path = _settings_path_in(tmp_path, case)
    try:
        try:
            absent = _stat_file(path) is None
        except ValueError:
            absent = False
        shim_absent = subcache.moved_input([[str(path), None, None]]) is None
    finally:
        if (tmp_path / "locked").exists():
            (tmp_path / "locked").chmod(0o700)
    assert shim_absent == absent


# ── one stat classification: the writer's triple and digest vs the refresher's check ──

_KEY_STATES = ["absent", "under a file", "loop", "unsearchable", "regular", "changed"]


def _put_key_in(base: Path, state: str) -> Path:
    """Make ``base/x/key`` absent, ENOTDIR, ELOOP, EACCES, or a regular file of two sizes."""
    import shutil

    parent = base / "x"
    if parent.is_dir():
        parent.chmod(0o700)
        shutil.rmtree(parent)
    elif parent.exists():
        parent.unlink()
    key = parent / "key"
    if state == "absent":
        return key
    if state == "under a file":
        parent.write_text("")
        return key
    parent.mkdir()
    if state == "loop":
        key.symlink_to(key)
    elif state == "unsearchable":
        key.write_text("a")
        parent.chmod(0)
    else:
        key.write_text("a" if state == "regular" else "ab")
    return key


def _digest(key: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    cc.hash_file(h, key)
    return h.hexdigest()


@pytest.mark.parametrize("after", _KEY_STATES)
@pytest.mark.parametrize("before", _KEY_STATES)
def test_the_input_check_and_the_digest_see_the_same_key_changes(tmp_path, before, after):
    """For an arbitrary input, ``moved_input`` passes exactly when the writer's digest holds.

    Whatever the refresher's check rebuilds on, the full path's stale check must see too,
    and the other way round: an input the check calls changed while the digest calls it
    the same is a sub-cache rebuilt at every window, and the converse one served stale.
    """
    from otto.config.completion_tree import stat_triple

    if os.geteuid() == 0 and "unsearchable" in (before, after):
        pytest.skip("root ignores directory modes")
    try:
        key = _put_key_in(tmp_path, before)
        triple, digest = stat_triple(key), _digest(key)
        key = _put_key_in(tmp_path, after)
        writer_same = _digest(key) == digest
        shim_same = subcache.moved_input([triple]) is None
    finally:
        if (tmp_path / "x").is_dir():
            (tmp_path / "x").chmod(0o700)
    assert shim_same == writer_same
    if (before, after) in {
        ("loop", "loop"),
        ("unsearchable", "unsearchable"),
        ("absent", "under a file"),
    }:
        assert shim_same, "a key still in its class is unchanged"
    if (
        before != after
        and {before, after} & {"loop", "unsearchable"}
        and {before, after} != {"loop", "unsearchable"}
    ):
        assert not shim_same, "a change of class is a change"


def _json_inventory(path: Path):
    from otto.inventory.json_backend import JsonInventory

    return JsonInventory(path)


def _json_creds_store(path: Path):
    from otto.creds.json_store import _JsonCredsStore

    return _JsonCredsStore(path)


def _creds_overlay(path: Path):
    """The inventory's file in each state, beside a creds store that never exists."""
    from otto.creds.json_store import _JsonCredsStore
    from otto.inventory.creds import CredsOverlay
    from otto.inventory.json_backend import JsonInventory

    return CredsOverlay(
        JsonInventory(path), store=_JsonCredsStore(path.parent.parent / "creds.json")
    )


def _inventory_view(path: Path):
    """A named view (not default-only, which passes through): its fingerprint is its own."""
    from otto.inventory import InventoryView
    from otto.inventory.json_backend import JsonInventory

    return InventoryView(inventories={"physical": JsonInventory(path)})


# Every class in otto that names its freshness files, by class name. A new
# one joins here, or the coverage guard below fails.
_STAT_SOURCES = {
    "JsonInventory": _json_inventory,
    "_JsonCredsStore": _json_creds_store,
    "CredsOverlay": _creds_overlay,
    "InventoryView": _inventory_view,
}

# Classes that define stat_paths without being a source themselves.
_NOT_SOURCES = {
    "SupportsStatPaths": "the protocol",
    "JsonFileSource": "a base: JsonInventory and _JsonCredsStore are its sources",
}


def _binds_stat_paths(item) -> bool:
    """A class-body statement that defines ``stat_paths``: ``def``, ``async def`` or assignment."""
    import ast

    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return item.name == "stat_paths"
    targets = (
        item.targets
        if isinstance(item, ast.Assign)
        else [item.target]
        if isinstance(item, ast.AnnAssign)
        else []
    )
    return any(isinstance(t, ast.Name) and t.id == "stat_paths" for t in targets)


def _classes_with_stat_paths() -> set[str]:
    """Every class under src/otto that defines or inherits ``stat_paths``, by name.

    By bare class name, across modules: two classes of one name are one entry,
    and a base reached through an alias or a call is not followed. None of
    those exists today; a source added through one would need its own entry.
    """
    import ast

    from tests._fixtures.paths import CHECKOUT_ROOT

    bases: dict[str, set[str]] = {}
    defining: set[str] = set()
    for path in (CHECKOUT_ROOT / "src" / "otto").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ClassDef):
                continue
            bases.setdefault(node.name, set()).update(
                b.id if isinstance(b, ast.Name) else b.attr
                for b in node.bases
                if isinstance(b, (ast.Name, ast.Attribute))
            )
            if any(_binds_stat_paths(item) for item in node.body):
                defining.add(node.name)
    found = set(defining)
    while True:
        grown = {name for name, parents in bases.items() if parents & found} - found
        if not grown:
            return found
        found |= grown


def test_every_stat_paths_class_is_held_to_the_input_check():
    """A class that names its freshness files is in the check/fingerprint differential below.

    The refresher stats those files (``labs_hosts``' inputs) and the digest
    mixes in the fingerprint; a source whose fingerprint sorts a stat error
    differently rebuilds at every window while the digest never moves. Listing the
    sources by hand let one go unchecked; this finds them all.
    """
    found = _classes_with_stat_paths()
    assert found - set(_NOT_SOURCES) == set(_STAT_SOURCES), (
        "add each new stat_paths class to _STAT_SOURCES (or _NOT_SOURCES, with why)"
    )


@pytest.mark.parametrize("source", list(_STAT_SOURCES.values()), ids=list(_STAT_SOURCES))
@pytest.mark.parametrize("after", _KEY_STATES)
@pytest.mark.parametrize("before", _KEY_STATES)
def test_the_input_check_and_the_inventory_fingerprint_see_the_same_file_changes(
    tmp_path, before, after, source
):
    """The same pairs, for a file-backed inventory or creds store.

    The refresher stats the source's ``stat_paths()`` (stored as stat triples)
    while the digest mixes in its ``fingerprint()``. Both must sort a stat error
    into the same three classes, or a file whose parent turns unsearchable is a
    sub-cache rebuilt at every window while the digest never moves.
    """
    from otto.config.completion_tree import stat_triple

    if os.geteuid() == 0 and "unsearchable" in (before, after):
        pytest.skip("root ignores directory modes")
    try:
        key = _put_key_in(tmp_path, before)
        src = source(key)
        triples = [stat_triple(p) for p in src.stat_paths()]
        fingerprint = src.fingerprint()
        _put_key_in(tmp_path, after)
        writer_same = source(key).fingerprint() == fingerprint
        shim_same = subcache.moved_input(triples) is None
    finally:
        if (tmp_path / "x").is_dir():
            (tmp_path / "x").chmod(0o700)
    assert shim_same == writer_same


@pytest.mark.parametrize("source", list(_STAT_SOURCES.values()), ids=list(_STAT_SOURCES))
def test_the_inventory_fingerprint_and_its_stored_triple_share_one_stat(
    tmp_path, monkeypatch, source
):
    """Within a rebuild, the digest's fingerprint and the stored triple are one observation.

    Two stats of the same file could straddle an edit and store a triple the digest
    never saw; one stat makes them agree whatever the order of the calls.
    """
    from otto.config.completion_tree import stat_triple
    from otto.config.corpus_snapshot import corpus_snapshot

    key = tmp_path / "inventory.json"
    key.write_text("{}")
    real_stat = os.stat
    seen: list[str] = []

    def counting_stat(path, *args, **kwargs):
        if str(path) == str(key):
            seen.append(str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", counting_stat)
    src = source(key)
    with corpus_snapshot():
        src.fingerprint()
        [stat_triple(p) for p in src.stat_paths()]
    assert len(seen) == 1, seen


# ── the flags of options classes: the shim reads them from the candidates ─────


def _both(cli, words: str, monkeypatch) -> str:
    """The shim's answer to *words* (it must answer), held equal to Typer's; returns it."""
    cword = int(bash_tab(words)["COMP_CWORD"])
    got, reason = _shim(words, cword, {})
    assert got is not None, reason
    assert got == _typer(cli, words, cword, {}, monkeypatch), words
    return got


def test_a_covering_flag_on_a_plugin_command_completes_from_the_shim(world, monkeypatch):
    """``otto plug nest leaf --de`` offers the plugin class's flag, from the shim, as Typer does."""
    _project, cli = world
    assert _both(cli, "otto plug nest leaf --de", monkeypatch).split() == ["--debug"]


@pytest.mark.parametrize(
    ("line", "offered", "not_offered"),
    [
        ("otto plug nest leaf --mode ", {"fast", "slow"}, set()),  # an enum option: its choices
        ("otto plug nest leaf --mode slow ", set(), set()),  # the positional after it
        ("otto plug nest leaf --mode slow --", {"--debug"}, {"--mode"}),  # the value was taken
        ("otto plug nest leaf -d 3 ", set(), set()),  # an alias takes its value
        ("otto plug nest leaf -d 3 --", {"--mode"}, {"--debug"}),
        # the value-taking flag eats the next word, so --debug was never given
        ("otto plug nest leaf --plain --debug 3 --", {"--debug"}, {"--plain"}),
        # a declared (payload) completion source: the host ids, sub-hosts included
        ("otto plug nest leaf --source ", {"box", "dut1", "dut2", "dut3", "local"}, set()),
    ],
)
def test_a_candidate_row_completes_as_the_live_parameter_does(
    world, monkeypatch, line, offered, not_offered
):
    """A candidate's row parses and completes as the live parameter: shim == Typer."""
    _project, cli = world
    got = set(_both(cli, line, monkeypatch).split())
    assert offered <= got, got
    assert not (not_offered & got), got


@pytest.mark.parametrize(
    "line", ["otto plug nest leaf --size 1 ", "otto plug nest leaf --size 1 2 "]
)
def test_a_line_that_uses_a_tuple_candidate_is_handed_over(world, line):
    """The shim models one value per option: a two-value candidate hands the line over."""
    got, reason = _shim(line, len(line.split()), {})
    assert got is None
    assert reason == "nargs=2 option size"


def test_two_classes_that_share_a_spelling_offer_it_once(world, monkeypatch):
    """The fixture's colliding pair: the live command stops, both TABs offer ``--debug`` once.

    The fixture's class that cannot be imported would stop the live command
    first, so it is set aside for the live parse: what stops it is the collision.
    """
    from otto.params import OPTIONS, OptionsCollisionError, register_options
    from otto.registry import registering_project

    _project, cli = world
    gone = "shimsut_gone:Missing"
    OPTIONS.unregister(name=gone)
    try:
        with pytest.raises(OptionsCollisionError, match="--debug"):
            cli.main(["plug", "nest", "leaf", "--help"], prog_name="otto", standalone_mode=False)
    finally:
        with registering_project("shimsut"):
            register_options(gone, verbs=["plug"])
    flags = _both(cli, "otto plug nest leaf --", monkeypatch).split()
    assert flags.count("--debug") == 1
    assert "--clash-only" in flags  # the second class still offers what it alone spells


def test_a_class_that_cannot_be_imported_costs_the_tab_nothing(world, monkeypatch):
    """A registration whose class does not import is left out; every other flag completes."""
    _project, cli = world
    recorded = _names_view()["option_candidates"]
    assert not any(use["key"].startswith("shimsut_gone") for use in recorded["uses"])
    flags = _both(cli, "otto plug nest leaf --", monkeypatch).split()
    assert {"--debug", "--size", "--mode", "--clash-only"} <= set(flags)


SHIM_KINDS = {
    "static": "--mode",
    "payload": "--source",
    "tests": "--pick-test",
    "markers": "--pick-marker",
    "observed": "--pick-image",
}


@pytest.mark.parametrize("kind", list(SHIM_KINDS))
def test_the_shim_answers_those_sources_for_a_candidate_from_its_row(world, monkeypatch, kind):
    """A bash TAB gets a candidate's values from the shim, from its row: shim == cold Typer."""
    _project, cli = world
    assert _both(cli, f"otto plug nest leaf {SHIM_KINDS[kind]} ", monkeypatch)


@pytest.mark.parametrize(
    ("line", "offered", "not_offered"),
    [
        # shimos: the class every host command takes and blink's own
        ("otto host dut2 blink --", {"--trace", "--color"}, set()),
        ("otto host dut2 blink --color ", {"fast", "slow"}, set()),  # an enum's choices
        ("otto host dut2 blink --color slow ", set(), set()),  # the positional after it
        # unix: the host-wide class, and exec's own, never blink's
        (
            "otto host dut1 exec --",
            {"--trace", "--exec-only"},
            {"--color", "--install-only", "--flavor"},
        ),
        # shimos overrides exec with an option of its own
        ("otto host dut2 exec --", {"--flavor", "--trace", "--exec-only"}, {"--install-only"}),
        # an id the cache does not know: the union menu's exec
        ("otto host ghost exec --", {"--trace", "--exec-only"}, {"--install-only"}),
        # a host id that spells a verb: the id is the id, the next word the verb
        ("otto host install exec --", {"--trace", "--exec-only"}, {"--install-only"}),
        ("otto host install install --", {"--trace", "--install-only"}, {"--exec-only"}),
    ],
)
def test_a_host_command_flag_completes_from_the_shim_scoped_by_host_class(
    world, monkeypatch, line, offered, not_offered
):
    """A host command's covering flags complete from the shim by the host's class, as in Typer."""
    _project, cli = world
    got = set(_both(cli, line, monkeypatch).split())
    assert offered <= got, got
    assert not (not_offered & got), got


# --- the run's projects: a scoped workspace ------------------------------------------


def _leaf_loaded_after_a_tab(words: str) -> "tuple[list[str] | None, str, bool]":
    """Answer the TAB on *words* in a fresh interpreter; return its items, reason, and
    whether ``otto.pre_lab_scope`` was loaded by then.

    A fresh process, because this one has long imported the leaf.
    """
    import subprocess

    child = (
        "import json, os, sys\n"
        "from otto import _shim_complete as sc\n"
        "out = sc.answer_or_reason(dict(os.environ))\n"
        "print(json.dumps([out.items, out.reason, 'otto.pre_lab_scope' in sys.modules]))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", child],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **bash_tab(words)},
    )
    items, reason, loaded = json.loads(done.stdout)
    return items, reason, loaded


def test_no_declared_scope_imports_no_leaf(world):
    """Nothing can be dropped (``otto._shim_complete._can_drop``), so the leaf is never imported.

    No project declares ``lab_patterns``: no ``-E`` word, ``-l`` or ``-I`` or not. One record
    with ``lab_patterns == []`` (declared: no lab) and no selection: still none. Only a lab
    selected against that declared record, or an ``-E``, loads it."""
    for words in ("otto host ", "otto -l east host ", "otto test te", "otto -l ", "otto -I x "):
        items, reason, loaded = _leaf_loaded_after_a_tab(words)
        assert items is not None, reason
        assert not loaded, words
    _rewrite_record("projects", lambda p: p["project_scopes"][0].__setitem__("lab_patterns", []))
    for words in ("otto host ", "otto -l ", "otto test te"):
        items, reason, loaded = _leaf_loaded_after_a_tab(words)
        assert items is not None, reason
        assert not loaded, f"declared scope, no selection: {words}"
    for words in ("otto -l east host ", "otto -E x host "):
        items, reason, loaded = _leaf_loaded_after_a_tab(words)
        assert items is not None, reason
        assert loaded, words


def _seed_scoped_tables(projects) -> None:
    """Each scoped project's current table: its one test, marked ``<name>mark``."""
    for project in projects:
        tests = project.root / "tests"
        _write_table(
            project,
            {
                tests / f"test_{project.name}.py": (
                    [([], f"test_in_{project.name}")],
                    [f"{project.name}mark"],
                )
            },
            markers=[f"{project.name}mark"],
            dirs=[tests],
        )


@pytest.fixture
def scoped_world(tmp_path, monkeypatch):
    """The scoped workspace (:func:`make_scoped_shim_workspace`) bootstrapped, its cache
    written, every project's table current; yields Typer's command tree."""
    from tests._fixtures.shim_project import make_scoped_shim_workspace

    roots = make_scoped_shim_workspace(tmp_path)
    ottopath = os.pathsep.join(str(r) for r in roots)
    with _bootstrapped(monkeypatch, ottopath, tmp_path / "home", _seed_scoped_tables) as (_, cli):
        yield cli


SELECTIONS = [
    "",
    "-l alpha1 ",
    "-l beta1 ",
    "-l gamma1 ",
    "-l delta1 ",
    "-l alpha1+beta1 ",
    "-E a ",
    "-E a,b ",
    "-E a -E lib ",
    "-E LIB ",
    "-l beta1 -I a ",
    "-I a -l beta1 ",
    "-I lib ",
]
"""The ``-l``/``-I``/``-E`` spellings the scoped corpus prefixes every line with."""

SCOPED_ENVS = [{}, {"OTTO_LAB": "beta1"}, {"OTTO_LAB": "alpha1 gamma1"}]

SCOPED_LINES = [
    "",
    "run ",
    "run a-flash -",
    "run a-flash --",
    "-l ",
    "docker compose up ",
    "docker compose up a-stack ",
    "docker compose up b-stack ",
    "docker build ",
    "docker build --project ",
    "docker image rm ",
    "test ",
    "test -m ",
    "host ",
    "b-wide --use-case ",
    "b-grp open --use-case ",
    "b-grp closed --use-case ",
    "b-wide --",
    "b-grp open --",
    "b-grp closed --",
    "host alpha-dut exec --",
    "host beta-dut exec --",
]
"""Each surface the run's projects filter: the root and ``run`` menus, ``-l``, every owned
payload, the test tables and markers, the two opt-outs, and the registered flags of a scoped
command and of both opt-outs. The value tail of ``a``'s ``--a-level`` is
:func:`test_a_value_tail_hands_over_exactly_where_its_flag_is_dropped`'s: where ``a`` takes no
part the shim hands it over."""


def test_the_scoped_shim_equals_typer_over_every_selection(scoped_world, monkeypatch):
    """Every line under every selection and ``OTTO_LAB``: the shim answers, and as Typer."""
    cases = [
        (words, int(bash_tab(words)["COMP_CWORD"]))
        for words in (
            f"otto {selection}{line}" for selection in SELECTIONS for line in SCOPED_LINES
        )
    ]
    answered, reasons = _compare(scoped_world, cases, monkeypatch, envs=SCOPED_ENVS)
    assert reasons == {}, reasons
    assert answered == len(cases) * len(SCOPED_ENVS)


def test_a_value_tail_hands_over_exactly_where_its_flag_is_dropped(scoped_world, monkeypatch):
    """``run a-flash --a-level <TAB>``, and the words after its value, under every selection
    and ``OTTO_LAB``.

    Where the shim's ``--`` answer on the same command offers ``--a-level``
    (that answer is the differential's, equal to Typer's), the value tail and
    the word after the value are answered as Typer answers them; where it does
    not, ``a`` takes no part, the walk reads the flag as unknown, as Typer
    refuses it, and the shim hands over.
    """
    seen = set()
    for selection, env in itertools.product(SELECTIONS, SCOPED_ENVS):
        offered = f"otto {selection}run a-flash --"
        flags, reason = _shim(offered, int(bash_tab(offered)["COMP_CWORD"]), env)
        assert flags is not None, reason
        kept = "--a-level" in flags.split()
        seen.add(kept)
        # the value itself, then the word after the value and an option name there
        for after in ("", "3 ", "3 -"):
            tail = f"otto {selection}run a-flash --a-level {after}"
            cword = int(bash_tab(tail)["COMP_CWORD"])
            got, reason = _shim(tail, cword, env)
            if kept:
                assert got is not None, (tail, env, reason)
                assert got == _typer(scoped_world, tail, cword, env, monkeypatch), (tail, env)
            else:
                assert got is None, (tail, env)
                assert reason == "unknown option '--a-level'", (tail, env)
    assert seen == {True, False}


def test_the_out_of_scope_projects_flag_is_not_offered_by_the_shim(scoped_world, monkeypatch):
    """``b`` takes no part under ``alpha1``: ``b-wide``, ``scoped=False`` though it is, offers
    no ``--b-level``. Flags follow the run's projects whatever the command's ``scoped``; ``lib``,
    which ``a`` requires but no lab here admits, offers none either."""
    for line in ("b-wide --", "b-grp open --", "b-grp closed --", "run a-flash --"):
        flags = set(_both(scoped_world, f"otto -l alpha1 {line}", monkeypatch).split())
        assert "--a-level" in flags, line
        assert not {"--b-level", "--lib-level"} & flags, line
    every = set(_both(scoped_world, "otto b-wide --", monkeypatch).split())
    assert {"--a-level", "--b-level", "--lib-level"} <= every


def test_a_host_commands_flags_follow_the_runs_projects(scoped_world, monkeypatch):
    """``otto host <id> exec --`` offers the kept projects' flags only, from both readers.

    Each project registers ``--<name>-level`` for ``host``; under ``alpha1`` only
    ``a`` takes part, so the host-class view drops ``b``'s and ``lib``'s flags as
    the union menu and the tree leaves do.
    """
    for host_id in ("alpha-dut", "beta-dut", "ghost"):
        line = f"otto -l alpha1 host {host_id} exec --"
        flags = set(_both(scoped_world, line, monkeypatch).split())
        assert "--a-level" in flags, line
        assert not {"--b-level", "--lib-level"} & flags, line
    every = set(_both(scoped_world, "otto host alpha-dut exec --", monkeypatch).split())
    assert {"--a-level", "--b-level", "--lib-level"} <= every


def test_include_brings_it_back_on_a_later_tab(scoped_world, monkeypatch):
    """The same line once ``-I b`` is typed: ``b`` takes part, and its flag is offered again."""
    assert "--b-level" not in _both(scoped_world, "otto -l alpha1 b-wide --", monkeypatch).split()
    back = _both(scoped_world, "otto -l alpha1 -I b b-wide --", monkeypatch).split()
    assert {"--a-level", "--b-level"} <= set(back)


def test_an_out_of_scope_flag_on_the_line_hands_over(scoped_world, monkeypatch):
    """``--b-level`` typed under ``-E b``: unknown on the walk, as Typer refuses it."""
    words = "otto -E b run a-flash --b-level x "
    got, reason = _shim(words, int(bash_tab(words)["COMP_CWORD"]), {})
    assert got is None
    assert reason == "unknown option '--b-level'"
    # the positive control: with b taking part the same word parses
    given = _both(scoped_world, "otto run a-flash --b-level --", monkeypatch).split()
    assert "--a-level" in given
    assert "--b-level" not in given


SEVEN = {
    "install",
    "uninstall",
    "cleanup",
    "get-logs",
    "install-tools",
    "uninstall-tools",
    "status",
}


def _owned(answer: str) -> "set[str]":
    """The words of *answer* a scoped project contributes (``a-``, ``b-``, ``lib-`` named)."""
    return {w for w in answer.split() if w.startswith(("a-", "b-", "lib-"))}


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        # a kept; lib, which a requires, runs its standalone and its verb but walks nothing
        ("otto -l alpha1 run ", {"a-flash", "a-tool", "lib-tool"}),
        ("otto -l alpha1 ", {"a-verb", "lib-verb"}),
        ("otto -l beta1 run ", {"b-flash", "b-tool"}),
        # b's verbs are hidden while b takes no part, scoped=False or not
        ("otto -l beta1 ", {"b-verb", "b-wide", "b-grp"}),
        ("otto -l alpha1 docker compose up ", {"a-stack"}),
        ("otto -E a docker compose up ", {"b-stack", "lib-stack"}),
        ("otto -E LIB docker compose up ", {"a-stack", "b-stack"}),
        ("otto -l beta1 -I a docker build ", {"a-img", "b-img"}),
        ("otto -I a -l beta1 docker image rm ", {"a-img", "b-img"}),
        ("otto -l gamma1 run ", {"lib-flash", "lib-tool"}),
        ("otto -l delta1 run ", set()),
        # the opt-outs offer every project's use-cases
        ("otto -l alpha1 b-wide --use-case ", {"a-stack", "b-stack", "lib-stack"}),
        ("otto -l alpha1 b-grp open --use-case ", {"a-stack", "b-stack", "lib-stack"}),
        ("otto -l alpha1 b-grp closed --use-case ", {"a-stack"}),
    ],
)
def test_the_scoped_shim_offers_exactly_the_runs_projects(
    scoped_world, monkeypatch, words, expected
):
    """The explicit answers, so two identical wrong answers cannot both pass the differential."""
    answer = _both(scoped_world, words, monkeypatch)
    assert _owned(answer) == expected, answer


def test_the_scoped_shim_offers_the_runs_tests_labs_and_projects(scoped_world, monkeypatch):
    assert _both(scoped_world, "otto -l alpha1 test ", monkeypatch).split() == ["test_in_a"]
    assert _both(scoped_world, "otto -E b test ", monkeypatch).split() == [
        "test_in_a",
        "test_in_lib",
    ]
    assert _both(scoped_world, "otto -l ", monkeypatch).split() == ["alpha1", "beta1", "gamma1"]
    assert _both(scoped_world, "otto -E a -l ", monkeypatch).split() == [
        "alpha1",
        "beta1",
        "gamma1",
    ]
    # An -I name forces its project on under any lab, delta1 included: every lab is offered.
    every = ["alpha1", "beta1", "delta1", "gamma1"]
    assert _both(scoped_world, "otto -I a -l ", monkeypatch).split() == every
    assert _both(scoped_world, "otto -l beta1 -I a -l ", monkeypatch).split() == every
    assert _both(scoped_world, "otto -E a docker build --project ", monkeypatch).split() == [
        "b",
        "lib",
    ]
    assert set(_both(scoped_world, "otto -l delta1 run ", monkeypatch).split()) >= SEVEN


@pytest.fixture
def mixed_world(tmp_path, monkeypatch):
    """The scoped workspace with ``b`` undeclared (no ``[project]`` table): it takes part under
    every lab. Its cache written and every table current; yields Typer's command tree."""
    from tests._fixtures.shim_project import make_scoped_shim_workspace

    roots = make_scoped_shim_workspace(tmp_path, undeclared=("b",))
    ottopath = os.pathsep.join(str(r) for r in roots)
    with _bootstrapped(monkeypatch, ottopath, tmp_path / "home", _seed_scoped_tables) as (_, cli):
        yield cli


MIXED_SELECTIONS = ["", "-l alpha1 ", "-l delta1 ", "-E b ", "-I lib "]


def test_a_mixed_workspace_shim_equals_typer(mixed_world, monkeypatch):
    """A declared and an undeclared project side by side: the shim answers, and as Typer."""
    cases = [
        (words, int(bash_tab(words)["COMP_CWORD"]))
        for words in (
            f"otto {selection}{line}" for selection in MIXED_SELECTIONS for line in SCOPED_LINES
        )
    ]
    answered, reasons = _compare(mixed_world, cases, monkeypatch, envs=[{}])
    assert reasons == {}, reasons
    assert answered == len(cases)


def test_an_undeclared_project_makes_every_lab_offered(mixed_world, monkeypatch):
    """``b`` takes part under every lab, ``delta1`` included, so ``-l`` offers every lab."""
    every = ["alpha1", "beta1", "delta1", "gamma1"]
    assert _both(mixed_world, "otto -l ", monkeypatch).split() == every
    assert _owned(_both(mixed_world, "otto -l delta1 run ", monkeypatch)) == {"b-flash", "b-tool"}


def test_typed_hidden_name_descends(scoped_world, monkeypatch):
    """``a-flash`` is not offered under ``-l beta1``, yet typed in full it completes its own."""
    assert "a-flash" not in _both(scoped_world, "otto -l beta1 run ", monkeypatch).split()
    assert "--help" in _both(scoped_world, "otto -l beta1 run a-flash -", monkeypatch).split()


def test_zero_kept_tables_keep_builtin_markers(scoped_world, monkeypatch):
    """No project takes part: no test name, and otto's own markers alone."""
    from otto.suite.markers import OTTO_MARKERS

    assert _both(scoped_world, "otto -l delta1 test ", monkeypatch) == ""
    markers = _both(scoped_world, "otto -l delta1 test -m ", monkeypatch).split()
    assert markers == sorted(OTTO_MARKERS)
    assert "amark" in _both(scoped_world, "otto -l alpha1 test -m ", monkeypatch).split()


@pytest.mark.parametrize("line", ["test ", "test -m "])
def test_no_kept_project_asks_neither_reader_for_a_check(scoped_world, monkeypatch, line):
    """No project takes part: with the check due, neither reader asks for it.

    No table could contribute to the answer, so none is read. The same line
    with a project taking part is the positive control: both readers ask.
    """
    _age_the_check(subcache.TABLE_CHECK_WINDOW_SECONDS + 60)

    def asked(words: str) -> "tuple[bool, bool]":
        _both(scoped_world, words, monkeypatch)
        cword = int(bash_tab(words)["COMP_CWORD"])
        shim = bool(_outcome(words, cword).refresh)
        return shim, _typer_asked(scoped_world, words, cword, monkeypatch)

    assert asked(f"otto -l delta1 {line}") == (False, False)
    assert asked(f"otto -l alpha1 {line}") == (True, True)


@pytest.mark.parametrize(
    ("drop", "holder", "words"),
    [
        ("hosts", "labs_hosts", "otto -l alpha1 host "),
        ("docker_use_cases", "docker_decl", "otto -l alpha1 docker compose up "),
    ],
)
def test_an_owner_map_missing_makes_its_record_unreadable_for_the_shim_and_typer(
    scoped_world, drop, holder, words
):
    """A missing owner map: its record vouches for nothing, for every reader and the refresher.

    The records hold each owned key with its owner map
    (``otto.subcache.unreadable_key``), so a record holding the values without
    the map is one no reader can filter by. The view the shim and the Typer
    path both read through refuses it as it reads the map, and marks the
    record for the build as an absent one (the shim answers, it does not hand
    over); the Typer path's completers read it as owning nothing, so the
    values are offered unfiltered, never a traceback.
    """
    from otto.cli.completers import _payload_owners

    view = subcache.NamesView(_schema_dir(), time.time())
    assert view.get("owners").get(drop) is not None, "positive control: the map is recorded"
    _rewrite_record(holder, lambda payload: payload.pop(f"owners.{drop}"))
    record = subcache.read_record(subcache.record_path(_schema_dir(), holder))
    assert record is not None
    assert subcache.unreadable_key(record.payload) == f"owners.{drop}"
    refused = subcache.NamesView(_schema_dir(), time.time())
    assert refused.get("owners").get(drop) is None
    assert refused.missing == [holder]
    registry.set_completion_names(subcache.NamesView(_schema_dir(), time.time()))
    try:
        assert _payload_owners(drop, None, None) == {}
    finally:
        registry.set_completion_names(None)
    got, reason = _shim(words, int(bash_tab(words)["COMP_CWORD"]), {})
    assert got is not None, f"answered, the record built as absent; no hand-over: {reason}"


def test_a_dropped_projects_missing_table_is_never_waited_for(scoped_world, monkeypatch):
    """A dropped project's missing table is never read: no wait, no build asked for."""
    [b_table] = [
        sub_id
        for sub_id in _table_ids()
        if sub_id == subcache.table_id(next(r for r in _roots() if r.endswith(f"{os.sep}b")))
    ]
    Path(subcache.record_path(_schema_dir(), b_table)).unlink()
    _awaited.clear()

    def answer(words: str) -> "list[str]":
        got, reason = _shim(words, int(bash_tab(words)["COMP_CWORD"]), {})
        assert got is not None, reason
        return got.split()

    assert answer("otto -l alpha1 test ") == ["test_in_a"]
    assert answer("otto -E b test ") == ["test_in_a", "test_in_lib"]
    assert _awaited == []
    assert answer("otto test ") == ["test_in_a", "test_in_lib"], (
        "what is present, past the deadline"
    )
    assert _awaited == [[b_table]]


def test_a_cold_test_site_builds_only_the_tables_the_answer_reads(scoped_world, monkeypatch):
    """The tables built with a missing one are the run's projects', never an excluded one's.

    Both tables are missing; ``-E b`` keeps ``a`` and ``lib``: the one build is
    handed their tables, and ``b``'s, which the answer never reads, is not
    collected for it.
    """
    roots = _roots()
    a, b = (next(r for r in roots if r.endswith(f"{os.sep}{name}")) for name in ("a", "b"))
    for root in (a, b):
        Path(subcache.record_path(_schema_dir(), subcache.table_id(root))).unlink()
    handed: list[list[str]] = []
    monkeypatch.setattr(
        subcache_refresh,
        "await_build",
        lambda _ws, ids, _environ, _deadline_at, **_wait: handed.append(list(ids)),
    )

    words = "otto -E b test "
    _shim(words, int(bash_tab(words)["COMP_CWORD"]), {})

    asked = {sub_id for ids in handed for sub_id in ids}
    assert subcache.table_id(a) in asked
    assert subcache.table_id(b) not in asked


def _roots() -> list[str]:
    """Every project root of the workspace, as the ``projects`` record lists them."""
    return [record["root"] for record in _names_view()["project_scopes"]]
