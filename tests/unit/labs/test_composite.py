"""CompositeLabRepository: ordered sources, later-wins override, loud errors.

Also covers the v2-specific composite rules: existence, element-wholesale
replacement, and labs-entry wholesale replacement (spec §6, §9).
"""

import json
import logging
from dataclasses import dataclass

import pytest

from otto.examples.lab_repository import ExampleLabRepository
from otto.host.element import Element
from otto.host.factory import create_host_from_dict
from otto.host.local_host import LocalHost
from otto.labs import (
    CompositeLabRepository,
    HostSummary,
    LabNotFoundError,
    LabRepositoryError,
    LabSource,
)
from otto.labs.json_repository import _JsonFileLabRepository
from otto.labs.loader import Lab
from otto.testing import assert_lab_repository_conforms

_CREDS = [{"login": "u", "password": "p"}]


def _element(name: str, ip: str) -> dict:
    """One :class:`~otto.examples.lab_repository.ExampleLabRepository` element dict."""
    return {"name": name, "hosts": [{"ip": ip, "creds": _CREDS}]}


def _composite(*labeled: tuple) -> CompositeLabRepository:
    """Build a composite from ``(label, labs)`` or ``(label, labs, resources)`` entries.

    Resources are per LAB since v2 (spec §8.1), so they are a source-level
    table here, not a host field; omitting them declares none.
    """
    return CompositeLabRepository(
        [
            LabSource(
                label=item[0],
                repository=ExampleLabRepository(
                    labs=item[1], resources=item[2] if len(item) > 2 else {}
                ),
            )
            for item in labeled
        ]
    )


def _h(element, ip, element_id=None, board=None):
    """An element dict carrying one host — the ``id``/``board`` variants of :func:`_element`."""
    host = {"ip": ip, "creds": _CREDS}
    if board is not None:
        host["board"] = board
    el = {"name": element, "hosts": [host]}
    if element_id is not None:
        el["id"] = element_id
    return el


def _comp(*sources):
    return CompositeLabRepository(
        [
            LabSource(label=lbl, repository=ExampleLabRepository(labs=labs, resources=res))
            for lbl, labs, res in sources
        ]
    )


def test_union_of_disjoint_sources() -> None:
    comp = _composite(
        ("r/global", {"site": [_element("alt1", "10.0.0.1")]}),
        ("r/virtual", {"site": [_element("test2", "10.0.0.2")]}),
    )
    lab = comp.load_lab("site")
    assert set(lab.hosts) == {"alt1", "test2"}
    assert lab.name == "site"
    assert lab.component_names == ["site"]


def test_later_source_overrides_wholesale_and_warns(caplog) -> None:
    comp = _composite(
        ("r/global", {"site": [_element("alt1", "10.0.0.1")]}),
        ("r/virtual", {"site": [_element("alt1", "10.9.9.9")]}),
    )
    with caplog.at_level(logging.WARNING, logger="otto.labs.composite"):
        lab = comp.load_lab("site")
    assert lab.hosts["alt1"].ip == "10.9.9.9"
    msgs = [r.getMessage() for r in caplog.records]
    # The warning names the ELEMENT, not the host id: the element is the unit
    # that was replaced (spec §6), and restating the id would hide that its
    # siblings went with it.
    assert any(
        "element 'alt1'" in m and "'site'" in m and "r/virtual" in m and "r/global" in m
        for m in msgs
    )
    assert any("overrides" in m for m in msgs)


def test_two_spellings_of_one_element_across_sources_replace_rather_than_collide(
    caplog,
) -> None:
    """The merge key is the element SLUG, so ``Alt1`` and ``alt1`` are one element.

    Every other cross-source pair in this file spells its element identically,
    where a key of ``element.name`` reads the same as one of ``element.slug``.
    Here the two diverge, and keying by the raw name does not merely miss the
    replacement: both entries derive the host id ``alt1`` (an id's prefix IS
    its element's slug), so the second one lands on an occupied id and the
    merge raises a cross-element collision instead of overriding.
    """
    comp = _composite(
        ("r/global", {"site": [_element("Alt1", "10.0.0.1")]}),
        ("r/virtual", {"site": [_element("alt1", "10.9.9.9")]}),
    )
    with caplog.at_level(logging.WARNING, logger="otto.labs.composite"):
        lab = comp.load_lab("site")
    assert set(lab.hosts) == {"alt1"}
    assert lab.hosts["alt1"].ip == "10.9.9.9", "the later source replaced the element wholesale"
    msgs = [r.getMessage() for r in caplog.records]
    # The warning names the shared slug — the token that made them one element —
    # not either source's spelling of it.
    assert any("element 'alt1'" in m and "r/virtual" in m and "r/global" in m for m in msgs), msgs


def test_no_element_warning_without_collision(caplog) -> None:
    """Disjoint elements merge silently — the only warning is the labs-entry one.

    Both sources DECLARE ``site`` here (this sample backend's dataset key IS
    its declaration), and two declarations of one lab are a labs-entry
    collision, which warns by design (spec §9). So the silence pinned here is
    the ELEMENT merge's, and the hosts assertion proves both contributions
    really did land in one lab rather than one source being skipped.
    """
    comp = _composite(
        ("r/global", {"site": [_element("alt1", "10.0.0.1")]}),
        ("r/virtual", {"site": [_element("test2", "10.0.0.2")]}),
    )
    with caplog.at_level(logging.WARNING, logger="otto.labs.composite"):
        lab = comp.load_lab("site")
    assert set(lab.hosts) == {"alt1", "test2"}
    assert not [r for r in caplog.records if "element" in r.getMessage()]


def test_declared_resources_come_from_the_declaring_source() -> None:
    """Spec §8.2: declared per lab, replaced wholesale — never recomputed or unioned.

    Both sources declare ``site``, so the later one's ``labs`` entry replaces
    the earlier one's entirely; a union would keep ``r-old``, which the
    override deliberately dropped, and the reservation gate would then demand
    a resource nobody declares.
    """
    comp = _composite(
        ("r/global", {"site": [_element("alt1", "10.0.0.1")]}, {"site": {"r-old"}}),
        ("r/virtual", {"site": [_element("test4", "10.0.0.3")]}, {"site": {"r-new"}}),
    )
    assert comp.load_lab("site").resources == {"r-new"}


def test_lab_backlink_repaired_on_override() -> None:
    comp = _composite(
        ("r/global", {"site": [_element("alt1", "10.0.0.1")]}),
        ("r/virtual", {"site": [_element("alt1", "10.9.9.9")]}),
    )
    lab = comp.load_lab("site")
    assert lab.hosts["alt1"]._lab is lab


def test_links_merge_keyed_by_id_later_wins() -> None:
    @dataclass
    class FakeLink:
        id: str
        tag: str

    class LinkSource:
        def __init__(self, element, links):
            self._element = element
            self._links = links

        def load_lab(self, name, preferences=None, inventory=None):
            lab = Lab(name=name)
            # A member, because a declared lab that no element matches is an
            # error (spec §9): even a link-only source must carry a host.
            lab.add_host(
                create_host_from_dict(
                    {"ip": "10.0.0.1", "creds": _CREDS},
                    lab_name=name,
                    element=Element(name=self._element),
                )
            )
            lab.links = list(self._links)
            return lab

        def list_labs(self):
            return ["site"]

    comp = CompositeLabRepository(
        [
            LabSource(
                "r/a", LinkSource("la", [FakeLink("l1", "from-a"), FakeLink("l2", "from-a")])
            ),
            LabSource("r/b", LinkSource("lb", [FakeLink("l1", "from-b")])),
        ]
    )
    links = {link.id: link.tag for link in comp.load_lab("site").links}
    assert links == {"l1": "from-b", "l2": "from-a"}


def test_preferences_forwarded_verbatim_to_every_source() -> None:
    seen: list[object] = []

    class Recorder:
        def __init__(self, element):
            self._element = element

        def load_lab(self, name, preferences=None, inventory=None):
            seen.append(preferences)
            lab = Lab(name=name)
            # A member, for the same reason as the link source above.
            lab.add_host(
                create_host_from_dict(
                    {"ip": "10.0.0.1", "creds": _CREDS},
                    lab_name=name,
                    element=Element(name=self._element),
                )
            )
            return lab

        def list_labs(self):
            return ["site"]

    prefs = {".*": {"term": ["ssh"]}}
    CompositeLabRepository(
        [LabSource("r/a", Recorder("ra")), LabSource("r/b", Recorder("rb"))]
    ).load_lab("site", preferences=prefs)
    assert seen == [prefs, prefs]
    assert seen[0] is prefs
    assert seen[1] is prefs


def test_not_found_absorbed_when_any_source_knows() -> None:
    comp = _composite(
        ("r/global", {"other": [_element("test4", "10.0.0.3")]}),
        ("r/virtual", {"site": [_element("alt1", "10.0.0.1")]}),
    )
    assert set(comp.load_lab("site").hosts) == {"alt1"}


def test_all_miss_raises_naming_every_label() -> None:
    comp = _composite(
        ("r/global", {"other": [_element("test4", "10.0.0.3")]}),
        ("r/virtual", {"more": [_element("alt1", "10.0.0.1")]}),
    )
    with pytest.raises(LabNotFoundError, match=r"r/global.*r/virtual"):
        comp.load_lab("site")


def test_backend_error_propagates_not_absorbed() -> None:
    class Broken:
        def load_lab(self, name, preferences=None, inventory=None):
            raise LabRepositoryError("db down")

        def list_labs(self):
            # Raises rather than returning: a source whose list_labs answers
            # normally could not prove list_labs propagates (spec §6.2).
            raise LabRepositoryError("db down")

    comp = CompositeLabRepository(
        [
            LabSource("r/ok", ExampleLabRepository(labs={"site": [_element("alt1", "10.0.0.1")]})),
            LabSource("r/db", Broken()),
        ]
    )
    with pytest.raises(LabRepositoryError, match="db down"):
        comp.load_lab("site")
    with pytest.raises(LabRepositoryError, match="db down"):
        comp.list_labs()  # list_labs propagates too (spec §6.2)


def test_empty_composite() -> None:
    comp = CompositeLabRepository([])
    assert comp.list_labs() == []
    assert comp.list_host_summaries() == []
    with pytest.raises(LabNotFoundError, match=r"\[\[lab\.sources\]\]"):
        comp.load_lab("site")


def test_summaries_union_later_wins_labs_unioned() -> None:
    a = ExampleLabRepository(labs={"east": [_element("alt1", "10.0.0.1")]})
    b = ExampleLabRepository(labs={"west": [_element("alt1", "10.9.9.9")]})
    comp = CompositeLabRepository([LabSource("r/a", a), LabSource("r/b", b)])
    (s,) = comp.list_host_summaries()
    assert s.ip == "10.9.9.9"  # later source wins the fields
    assert set(s.labs) == {"east", "west"}  # memberships unioned


def test_summaries_stay_silent_on_a_colliding_host_id(caplog) -> None:
    """Spec §6.3: summaries merge silently — only ``load_lab`` warns.

    Completion reads ``list_host_summaries``, and a WARNING emitted here goes
    to whatever handler the completing process has installed, corrupting the
    candidate list the shell is parsing. The e2e completion test cannot prove
    this: that subprocess never opens a CLI session, so the library
    ``NullHandler`` swallows every record and its ``"overrides" not in output``
    assertion passes whether or not the warning was emitted. This observes the
    logger directly, so it is the one place the silence is actually tested.

    The collision is INJECTED, not assumed: same lab, same host id, different
    ip — and the merged ip is asserted, so a refactor that stopped colliding
    could not leave this passing vacuously.
    """
    comp = _composite(
        ("r/global", {"site": [_element("alt1", "10.0.0.1")]}),
        ("r/virtual", {"site": [_element("alt1", "10.9.9.9")]}),
    )
    with caplog.at_level(logging.WARNING, logger="otto.labs.composite"):
        summaries = comp.list_host_summaries()
    assert [s.ip for s in summaries] == ["10.9.9.9"]  # the collision really happened
    assert not caplog.records


def test_summaries_skip_broken_source() -> None:
    class Broken:
        def load_lab(self, name, preferences=None, inventory=None):
            raise LabRepositoryError("db down")

        def list_labs(self):
            raise LabRepositoryError("db down")

    comp = CompositeLabRepository(
        [
            LabSource("r/db", Broken()),
            LabSource("r/ok", ExampleLabRepository(labs={"site": [_element("alt1", "10.0.0.1")]})),
        ]
    )
    assert [s.id for s in comp.list_host_summaries()] == ["alt1"]


def test_list_labs_sorted_union() -> None:
    comp = _composite(
        ("r/a", {"zeta": [_element("alt1", "10.0.0.1")], "alpha": [_element("test4", "10.0.0.3")]}),
        ("r/b", {"alpha": [_element("test2", "10.0.0.2")]}),
    )
    assert comp.list_labs() == ["alpha", "zeta"]


def test_composite_satisfies_full_conformance_contract() -> None:
    comp = _composite(
        ("r/a", {"east": [_element("alt1", "10.0.0.1")]}),
        (
            "r/b",
            {"west": [_element("test2", "10.0.0.2")], "east": [_element("alt1", "10.9.9.9")]},
        ),
    )
    assert_lab_repository_conforms(comp, expected_labs=["east", "west"])


def test_element_replaced_wholesale_and_warns(caplog) -> None:
    comp = _comp(
        (
            "r/global",
            {"site": [_h("dut", "10.0.0.1", 3, "cpu"), _h("dut", "10.0.0.2", 3, "mgmt")]},
            None,
        ),
        ("r/local", {"site": [_h("dut", "10.9.9.9", 3, "cpu")]}, None),
    )
    with caplog.at_level(logging.WARNING, logger="otto.labs.composite"):
        lab = comp.load_lab("site")
    # The global element's mgmt board is gone with its element. The element's
    # ``id`` (3) is data and reaches neither the ids nor the merge key.
    assert set(lab.hosts) == {"dut-cpu"}
    assert lab.hosts["dut-cpu"].ip == "10.9.9.9"
    msgs = [r.getMessage() for r in caplog.records]
    assert any("'dut'" in m and "r/local" in m and "r/global" in m for m in msgs)


def test_finer_host_level_merge_is_not_what_happens() -> None:
    """Red-first guard for the decision: a host-granular merge would keep dut3_mgmt."""
    comp = _comp(
        ("a", {"site": [_h("dut", "10.0.0.1", 3, "cpu"), _h("dut", "10.0.0.2", 3, "mgmt")]}, None),
        ("b", {"site": [_h("dut", "10.9.9.9", 3, "cpu")]}, None),
    )
    assert "dut_mgmt" not in comp.load_lab("site").hosts


def test_labs_entry_replaced_wholesale_by_declaring_source(caplog) -> None:
    """Spec §9 "labs entry collision across sources": later wins, warning names BOTH.

    The labels are deliberately distinctive and asserted as one ORDERED phrase
    in a single record. Two weaker forms were rejected:

    * ``"labs entry" in m and "'site'" in m`` says nothing about the sources,
      which is half of what the ledger row promises;
    * two separate ``in`` checks against short labels would be near-vacuous —
      with sources named ``a``/``b`` the literal string ``"labs entry"``
      already contains an ``a``, so the assertion passes on the format string
      alone, and even with distinct labels a per-label check cannot tell
      ``X overrides Y`` from ``Y overrides X``.

    The direction is the load-bearing half: this warning is the only place a
    user is told WHICH declaration is live, and the two arguments are adjacent
    ``%s``s in one format call, so transposing them is a one-character defect.
    """
    comp = _comp(
        ("r/global", {"site": [_h("x", "10.0.0.1")]}, {"site": {"old", "shared"}}),
        ("r/local", {"site": [_h("y", "10.0.0.2")]}, {"site": {"new"}}),
    )
    with caplog.at_level(logging.WARNING, logger="otto.labs.composite"):
        lab = comp.load_lab("site")
    assert lab.resources == {"new"}  # not unioned: 'shared' went with the replaced entry
    msgs = [r.getMessage() for r in caplog.records]
    assert any(
        "labs entry" in m and "'site'" in m and "r/local overrides r/global" in m for m in msgs
    )


class _MembersOnly:
    """A source that MATCHES a name but declares nothing — the migration mistake."""

    def list_labs(self):
        return []

    def load_lab(self, name, preferences=None, inventory=None):
        from otto.host.factory import create_host_from_dict

        lab = Lab(name=name)
        lab.add_host(
            create_host_from_dict(
                {"ip": "10.0.0.1", "creds": _CREDS}, lab_name=name, element=Element(name="x")
            )
        )
        return lab


def test_undeclared_lab_is_not_found_even_with_matching_members() -> None:
    comp = CompositeLabRepository([LabSource(label="m", repository=_MembersOnly())])
    with pytest.raises(LabNotFoundError, match="declare"):
        comp.load_lab("ghost")


def test_undeclared_but_matched_says_so_and_undeclared_unmatched_does_not() -> None:
    """The second sentence, and the load-before-decide ordering that buys it.

    ``load_lab`` deliberately loads every source BEFORE ruling on existence,
    purely so it can tell "nothing declares this" from "your elements match it
    but nothing declares it" — the actual mistake when a v1 file is migrated.
    Checking existence first would be cheaper and would lose that sentence, so
    both halves are pinned: present when members matched, ABSENT when they did
    not (otherwise the message would blame elements that do not exist).
    """
    matched = CompositeLabRepository([LabSource(label="m", repository=_MembersOnly())])
    with pytest.raises(LabNotFoundError) as matched_err:
        matched.load_lab("ghost")
    assert "not declared by any configured source (m)" in str(matched_err.value)
    assert "elements match it by pattern but nothing declares it" in str(matched_err.value)

    empty = _comp(("a", {"other": [_h("x", "10.0.0.1")]}, None))
    with pytest.raises(LabNotFoundError) as unmatched_err:
        empty.load_lab("ghost")
    assert "not declared by any configured source (a)" in str(unmatched_err.value)
    assert "elements match it" not in str(unmatched_err.value)


def test_declared_but_memberless_errors_naming_the_source() -> None:
    comp = _comp(("a", {"site": []}, {"site": set()}))
    with pytest.raises(LabRepositoryError, match=r"'site'.*declared.*no element"):
        comp.load_lab("site")


def test_host_id_clash_across_distinct_elements_after_merge_errors() -> None:
    """Two elements landing on one host id is an error, not a silent drop.

    A host with NO element — a backend's own ``local`` keys under ``""`` —
    meeting an element the author actually named ``local`` is one way in; the
    kebab pair in the next test is the other.
    """

    class LocalOnly:
        def list_labs(self):
            return ["site"]

        def load_lab(self, name, preferences=None, inventory=None):
            lab = Lab(name=name)
            lab.add_host(LocalHost())
            return lab

    comp = CompositeLabRepository(
        [
            LabSource(label="a", repository=LocalOnly()),
            LabSource(
                label="b",
                repository=ExampleLabRepository(labs={"site": [_element("local", "1.2.3.4")]}),
            ),
        ]
    )
    with pytest.raises(
        LabRepositoryError, match=r"host id 'local'.*element '' from a.*element 'local' from b"
    ):
        comp.load_lab("site")


def test_kebab_pair_from_two_sources_collides_naming_both_elements() -> None:
    """Element ``a-b`` in one source and element ``a`` + board ``b`` in another compose ``a-b``.

    Every portion of an id joins with ``-``, so the two different declarations
    meet on one key when the sources merge; the composite refuses, naming both
    elements and the source each came from.
    """
    comp = CompositeLabRepository(
        [
            LabSource(
                label="src1",
                repository=ExampleLabRepository(labs={"site": [_element("a-b", "10.0.0.1")]}),
            ),
            LabSource(
                label="src2",
                repository=ExampleLabRepository(
                    labs={
                        "site": [
                            {
                                "name": "a",
                                "hosts": [{"ip": "10.0.0.2", "board": "b", "creds": _CREDS}],
                            }
                        ]
                    }
                ),
            ),
        ]
    )
    with pytest.raises(
        LabRepositoryError,
        match=r"host id 'a-b' in lab 'site'.*'a-b' from src1 collides with element 'a' from src2",
    ):
        comp.load_lab("site")


def test_summaries_survive_a_backend_pattern_that_is_not_a_regex() -> None:
    """Completion must never raise into the user's TAB (spec §6.3).

    ``lab_patterns`` is open to any backend — the json one rejects an
    uncompilable pattern at parse, a custom one need not — and re-resolving it
    here is a live ``re.fullmatch``, so an unusable pattern must degrade to
    "no extra labs", never to a traceback in the shell.
    """

    class BadPattern:
        def list_labs(self):
            # Two declared labs, one of them NOT already in the summary's
            # ``labs`` — otherwise re-resolution short-circuits and the
            # unusable pattern is never compiled.
            return ["site", "other"]

        def load_lab(self, name, preferences=None, inventory=None):
            raise LabNotFoundError(name)

        def list_host_summaries(self, *, inventory=None):
            return [HostSummary(id="h", labs=["site"], lab_patterns=["site(["])]

    comp = CompositeLabRepository([LabSource(label="bad", repository=BadPattern())])
    (s,) = comp.list_host_summaries()
    assert s.labs == ["site"]  # the concrete membership survives; the pattern is skipped


def test_summaries_resolve_patterns_against_all_declared_labs(tmp_path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "lab.json").write_text(
        json.dumps(
            {
                "labs": {},
                "elements": [
                    {
                        "name": "g",
                        "labs": ["site.*"],
                        "hosts": [{"ip": "10.0.0.1", "creds": _CREDS}],
                    }
                ],
            }
        )
    )
    (b / "lab.json").write_text(json.dumps({"labs": {"site.b4": {}}, "elements": []}))
    comp = CompositeLabRepository(
        [
            LabSource(label="a", repository=_JsonFileLabRepository([a])),
            LabSource(label="b", repository=_JsonFileLabRepository([b])),
        ]
    )
    (s,) = comp.list_host_summaries()
    assert s.labs == ["site.b4"]
    assert set(comp.load_lab("site.b4").hosts) == {"g"}


def _composite_over(tmp_path, docs: list[dict]) -> CompositeLabRepository:
    """Build an ordered composite of one json source per document.

    The module's ``_composite`` / ``_comp`` helpers wrap
    :class:`~otto.examples.lab_repository.ExampleLabRepository`, whose dataset
    is a flat list of host dicts — it has no element layer at all, so it cannot
    carry an element's resources. These sources are real lab files, each in its
    own directory under *tmp_path*, in the order given.
    """
    sources = []
    for idx, doc in enumerate(docs):
        d = tmp_path / f"src{idx}"
        d.mkdir(exist_ok=True)
        (d / "lab.json").write_text(json.dumps(doc))
        sources.append(LabSource(label=f"src{idx}", repository=_JsonFileLabRepository([d])))
    return CompositeLabRepository(sources)


def test_element_resources_survive_replacement_and_vanish_when_the_later_source_omits_them(
    tmp_path,
) -> None:
    """Spec §6: element resources replace WITH the element, wholesale.

    No new merge unit — the element is the unit, so a later source that
    restates it without ``resources`` REMOVES the element-level lock. The ip
    assertion is what proves the replacement actually happened, rather than the
    later source being ignored.
    """
    base = {
        "labs": {"rig": {}},
        "elements": [
            {
                "name": "chassis",
                "labs": ["rig"],
                "resources": ["chassis-1"],
                "hosts": [{"ip": "10.0.0.1", "os_type": "unix", "creds": _CREDS}],
            }
        ],
    }
    later = {
        "labs": {"rig": {}},
        "elements": [
            {
                "name": "chassis",
                "labs": ["rig"],
                "hosts": [{"ip": "10.0.0.2", "os_type": "unix", "creds": _CREDS}],
            }
        ],
    }
    lab = _composite_over(tmp_path, [base]).load_lab("rig")
    assert lab.hosts["chassis"].element.resources == frozenset({"chassis-1"})

    lab = _composite_over(tmp_path, [base, later]).load_lab("rig")
    assert lab.hosts["chassis"].element.resources == frozenset()
    assert lab.hosts["chassis"].ip == "10.0.0.2"


def test_names_matching_patterns_keeps_declared_order_and_skips_nothing_else() -> None:
    """The declared names the patterns fullmatch, in the declared order."""
    from otto.labs.composite import names_matching_patterns

    declared = ["bench", "bench2", "spare", "lab-a"]
    assert names_matching_patterns(patterns=["bench.*", "spare"], names=declared) == [
        "bench",
        "bench2",
        "spare",
    ]
    assert names_matching_patterns(patterns=["bench"], names=declared) == ["bench"], "fullmatch"
    assert names_matching_patterns(patterns=[], names=declared) == []


@pytest.mark.parametrize("unusable", ["(", "a{99999999999999999999}"])
def test_names_matching_patterns_skips_only_the_unusable_pattern(unusable: str) -> None:
    """An unusable pattern (a custom backend's) never raises, and the others still resolve."""
    from otto.labs.composite import names_matching_patterns

    declared = ["bench", "spare"]
    assert names_matching_patterns(patterns=[unusable, "spare"], names=declared) == ["spare"]
    assert names_matching_patterns(patterns=[unusable], names=declared) == []


@pytest.mark.parametrize(
    ("user_a", "user_b", "ip_b", "warns"),
    [
        ("s", "s", "10.0.0.1", False),  # one user entry, same machines: nothing to report
        ("s", "s", "10.9.9.9", True),  # one user entry, different machines: a real override
        ("s", "t", "10.0.0.1", True),  # two user entries
        (None, None, "10.0.0.1", True),  # no user entry: as before
    ],
)
def test_merge_skips_warning_only_for_same_user_entry_and_same_machines(
    caplog, user_a, user_b, ip_b, warns
) -> None:
    comp = CompositeLabRepository(
        [
            LabSource(
                label="a/site",
                repository=ExampleLabRepository(labs={"site": [_element("alt1", "10.0.0.1")]}),
                user_source=user_a,
            ),
            LabSource(
                label="b/site",
                repository=ExampleLabRepository(labs={"site": [_element("alt1", ip_b)]}),
                user_source=user_b,
            ),
        ]
    )
    with caplog.at_level(logging.WARNING, logger="otto.labs.composite"):
        lab = comp.load_lab("site")
    assert lab.hosts["alt1"].ip == ip_b
    element_warned = "element 'alt1' in lab 'site': b/site overrides a/site" in caplog.text
    assert element_warned is warns
    entry_warned = "labs entry 'site': b/site overrides a/site" in caplog.text
    assert entry_warned is (user_a is None or user_a != user_b)


def test_same_user_entry_with_a_different_lab_declaration_warns(caplog) -> None:
    comp = CompositeLabRepository(
        [
            LabSource(
                label=label,
                repository=ExampleLabRepository(
                    labs={"site": [_element("alt1", "10.0.0.1")]}, resources={"site": res}
                ),
                user_source="s",
            )
            for label, res in (("a/site", {"old"}), ("b/site", {"new"}))
        ]
    )
    with caplog.at_level(logging.WARNING, logger="otto.labs.composite"):
        lab = comp.load_lab("site")
    assert lab.resources == {"new"}
    assert "labs entry 'site': b/site overrides a/site" in caplog.text
    assert "element 'alt1'" not in caplog.text
