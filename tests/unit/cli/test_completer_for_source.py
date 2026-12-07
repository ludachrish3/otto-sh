"""``otto.cli.completers.completer_for_source``: a cached row's source to its completer (#1504)."""

import importlib
import json
import pkgutil

import pytest

import otto.cli
from otto.cli.completers import (
    _RECOMPUTED_KEYS,
    _as_cached,
    _declared_completer,
    completer_for_source,
    host_user_completer,
)


def _declared_completers() -> "list[tuple[str, object]]":
    """Every module-level completer of ``otto.cli`` that declares a cache-answerable source."""
    found = []
    for info in pkgutil.iter_modules(otto.cli.__path__, "otto.cli."):
        module = importlib.import_module(info.name)
        for attr, fn in vars(module).items():
            source = getattr(fn, "__completion_source__", None)
            if (
                callable(fn)
                and getattr(fn, "__module__", None) == info.name
                and isinstance(source, dict)
                and source.get("kind") in ("payload", "observed")
            ):
                found.append((f"{info.name}:{attr}", fn))
    return found


def test_the_walk_finds_the_completers():
    """So the next test is not vacuous."""
    names = {name for name, _ in _declared_completers()}
    assert "otto.cli.host:_host_id_completer" in names
    assert "otto.cli.docker:_container_completer" in names


@pytest.mark.parametrize(
    ("name", "fn"), _declared_completers(), ids=lambda v: v if isinstance(v, str) else ""
)
def test_every_declared_source_resolves_to_its_completer(name, fn):
    """A completer declared outside ``declaring_modules`` fails here by name.

    The source is read back as the cache stores it: through JSON.
    """
    cached = json.loads(json.dumps(fn.__completion_source__))
    assert _declared_completer(_as_cached(cached)) is fn, name
    if cached.get("key") not in _RECOMPUTED_KEYS:
        assert completer_for_source(cached) is not None, name


def test_a_serialised_source_resolves_like_its_declaration():
    """The tree adds ``always`` to a lab-scoped source; the lookup ignores it."""
    from otto.cli.host import _host_id_completer

    serialised = {**_host_id_completer.__completion_source__, "always": ["localhost"]}
    assert _declared_completer(_as_cached(serialised)) is _host_id_completer


@pytest.mark.parametrize("flavour", ["any", "direct"])
def test_the_user_source_is_rebuilt_by_its_factory(flavour):
    source = dict(host_user_completer(flavour).__completion_source__)
    got = _declared_completer(_as_cached(source))
    assert got is not None
    assert got.__completion_source__ == source


def test_a_static_source_answers_as_the_shim_does():
    complete = completer_for_source(
        {"kind": "static", "values": ["mild", "hot"], "case_sensitive": True}
    )
    assert complete is not None
    assert complete(None, "") == ["mild", "hot"]
    assert complete(None, "h") == ["hot"]
    assert complete(None, "H") == []


def test_an_echo_source_answers_the_fragment():
    complete = completer_for_source({"kind": "echo"})
    assert complete is not None
    assert complete(None, "a/b") == ["a/b"]


@pytest.mark.parametrize(
    "source",
    [
        None,
        {"kind": "none"},
        {"kind": "live"},
        {"kind": "tests"},
        {"kind": "markers"},
    ],
)
def test_a_source_no_cache_reading_answers_gives_no_completer(source):
    assert completer_for_source(source) is None


def test_an_undeclared_payload_source_offers_nothing():
    complete = completer_for_source({"kind": "payload", "key": "no-such-key"})
    assert complete is not None
    assert complete(None, "") == []


def test_building_a_completer_imports_nothing(monkeypatch):
    """The lookup waits for the TAB: a stub built and never completed walks no module."""
    from otto.cli import completers
    from otto.cli.tunnel import _hosts_completer

    walked: "list[str]" = []

    def spy():
        walked.append("walked")
        yield from ()

    monkeypatch.setattr(completers, "declaring_modules", spy)
    _declared_completer.cache_clear()
    complete = completer_for_source(dict(_hosts_completer.__completion_source__))
    assert complete is not None
    assert walked == []
    assert complete(None, "") == []
    assert walked == ["walked"]
    _declared_completer.cache_clear()


def test_a_completer_that_reads_the_projects_is_kept_off_the_stub():
    """The links completer recomputes from the projects: a warm stub would bootstrap."""
    from otto.cli.link import _link_completer

    assert completer_for_source(dict(_link_completer.__completion_source__)) is None


def test_a_live_past_sep_source_offers_nothing_past_its_separator(monkeypatch):
    """Past the comma the tunnel hosts completer reads the projects; the shim hands it over."""
    from otto.cli import completers
    from otto.cli.tunnel import _hosts_completer

    called = []
    monkeypatch.setattr(
        completers, "_declared_completer", lambda key: lambda ctx, inc: called.append(inc) or ["a"]
    )
    complete = completer_for_source(dict(_hosts_completer.__completion_source__))
    assert complete is not None
    assert complete(None, "a") == ["a"]
    assert complete(None, "a,") == []
    assert called == ["a"]


def test_a_declared_completers_words_are_kept_only_when_the_fragment_prefixes_them(monkeypatch):
    """As Typer's wrapper of an ``autocompletion`` completer keeps them, on the live command."""
    from otto.cli import completers

    monkeypatch.setattr(completers, "_declared_completer", lambda key: lambda ctx, inc: ["ab", "b"])
    complete = completer_for_source({"kind": "payload", "key": "hosts"})
    assert complete is not None
    assert complete(None, "a") == ["ab"]


def test_a_case_insensitive_choice_keeps_its_answer():
    """``--mode F`` completes ``fast``: the stub answers as click's Choice does."""
    complete = completer_for_source(
        {"kind": "static", "values": ["fast", "slow"], "case_sensitive": False}
    )
    assert complete is not None
    assert complete(None, "F") == ["fast"]
