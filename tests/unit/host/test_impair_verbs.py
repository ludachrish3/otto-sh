"""The impairment verbs are one implementation for every host class that has them."""

import inspect

import pytest

from otto.host.impair_verbs import ImpairVerbs
from otto.host.unix_host import UnixHost

VERBS = ("impairments", "impair", "impaired", "repair")


@pytest.mark.parametrize("verb", VERBS)
def test_a_unix_host_has_the_shared_verb(verb: str) -> None:
    assert inspect.getattr_static(UnixHost, verb) is inspect.getattr_static(ImpairVerbs, verb)


def test_the_mixin_adds_no_storage_to_a_host() -> None:
    assert ImpairVerbs.__slots__ == ()
