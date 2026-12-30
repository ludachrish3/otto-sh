"""``import otto.link`` loads none of the modules that do the impairing."""

from .test_lazy_exports import _loaded

_SPLIT = [
    "otto.link.hostio",
    "otto.link.commands",
    "otto.link.site",
    "otto.link.sitecore",
    "otto.link.timers",
    "otto.link.turns",
    "otto.link.resolve",
    "otto.link.manage",
    "otto.link.host_reads",
    "otto.link.host_form",
    "otto.link.receive",
    "otto.link.roots",
    "otto.link.block",
]


def test_importing_otto_link_leaves_the_impair_modules_unloaded():
    assert _loaded("import otto.link", _SPLIT) == [False] * len(_SPLIT)
