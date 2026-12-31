"""``otto.testing.route``: what a key names, and what it cannot be made to say."""

import dataclasses

import pytest

from otto.testing.route import AXES, Route, route_key, whole_key

_ROUTE = Route(
    specimen="test1/test1",
    profile="gnu",
    host_class="unix",
    connection="ssh",
    path=(),
    command_frame="bash",
    landing="bash",
    entry="exec",
    login="vagrant",
    terminal="unset",
    transfer="scp",
    venue="bed",
)


def test_a_key_names_only_the_observed_axes_in_order():
    key = route_key(_ROUTE, frozenset({"connection", "specimen", "entry"}))
    assert key == "specimen=test1/test1;connection=ssh;entry=exec"


def test_a_value_cannot_forge_another_axis():
    route = dataclasses.replace(_ROUTE, login="a;entry=run")
    assert route_key(route, frozenset({"login", "entry"})) == "entry=exec;login=a%3Bentry%3Drun"


def test_an_encoded_value_is_not_the_value_it_encodes():
    """``%`` is encoded too, or a value spelled ``%3B`` would share the key of ``;``."""
    keys = {
        route_key(dataclasses.replace(_ROUTE, login=login), {"login"}) for login in ("a;", "a%3B")
    }
    assert keys == {"login=a%3B", "login=a%253B"}


def test_a_path_is_joined_in_order_and_its_hops_are_encoded():
    route = dataclasses.replace(_ROUTE, path=("jump", "a>b"))
    assert route_key(route, {"path"}) == "path=jump>a%3Eb"
    assert route_key(_ROUTE, {"path"}) == "path="


def test_the_whole_key_names_all_the_axes_and_not_the_venue():
    key = whole_key(_ROUTE)
    assert tuple(pair.split("=", 1)[0] for pair in key.split(";")) == AXES
    assert whole_key(dataclasses.replace(_ROUTE, venue="hermetic")) == key


def test_every_field_but_the_venue_is_an_axis():
    fields = tuple(field.name for field in dataclasses.fields(Route))
    assert fields == (*AXES, "venue")


def test_an_unknown_observed_axis_is_refused():
    with pytest.raises(ValueError, match="'speciman'"):
        route_key(_ROUTE, {"speciman", "entry"})
