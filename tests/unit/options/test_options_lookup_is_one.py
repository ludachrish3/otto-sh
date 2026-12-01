"""``ctx.options`` and ``otto.get_options`` match: the same signature, and the same values.

``otto.get_options(Cls)`` returns the same values as the in-force context's
``ctx.options(Cls)``, or the class's defaults with no context in force.
``ctx.options`` reads its own context's record, so it also answers from a
thread that does not inherit the context in force.
"""

import contextlib
import threading

import pytest

from otto import options
from otto.context import reset_context, set_context, try_get_context
from otto.params import get_options, register_options, use_options


@options
class Firmware:
    firmware: str = "latest"


@options
class Image:
    firmware: str = "x"


@contextlib.contextmanager
def _installed(ctx):
    binding = set_context(ctx)
    try:
        yield ctx
    finally:
        reset_context(binding)


@pytest.fixture
def ctx(make_otto_context):
    """A context whose command bound ``--firmware 2.1``, as the CLI binds it."""
    register_options(Firmware, verbs=["test"])
    built = make_otto_context()
    built.bind_verb_options(verb="test", kwargs={"firmware": "2.1"})
    return built


def test_with_the_context_in_force_both_reads_return_one_object(ctx):
    with _installed(ctx):
        assert ctx.options(Firmware) is get_options(Firmware)
        assert get_options(Firmware).firmware == "2.1"


def test_inside_a_block_with_the_context_in_force_both_reads_return_one_object(ctx):
    with _installed(ctx), use_options(Image(firmware="9")):
        assert ctx.options(Firmware) is get_options(Firmware)
        assert get_options(Firmware).firmware == "9"


def test_from_a_plain_thread_ctx_options_reads_the_runs_recorded_value(ctx):
    seen: list[str] = []
    with _installed(ctx):
        # A plain thread does not inherit the context in force; ctx.options reads ctx itself.
        worker = threading.Thread(target=lambda: seen.append(ctx.options(Firmware).firmware))
        worker.start()
        worker.join()
    assert seen == ["2.1"]


def test_with_no_context_in_force_get_options_returns_the_defaults():
    assert try_get_context() is None
    assert get_options(Firmware) == Firmware()
