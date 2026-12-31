"""Markers and metadata for signature-driven CLI exposure."""

from otto.utils import Arg, Exclude, Opt, cli_exposed


def test_markers_are_plain_data():
    a = Arg(elem_type=str, help="cmds")
    assert a.elem_type is str
    assert a.help == "cmds"
    o = Opt(help="timeout")
    assert o.elem_type is None
    assert o.help == "timeout"
    # Exclude is a reusable singleton — re-import proves identity, not just self-equality
    from otto.utils import Exclude as _Excl

    assert Exclude is _Excl
    assert type(Exclude).__name__ == "_Exclude"


def test_cli_exposed_records_success_message():
    from otto.cli.expose import verb_marks

    class _Host:
        @cli_exposed(name="put", success="Transfer complete.")
        async def put(self): ...

    marks = verb_marks(_Host, "put")
    assert marks is not None
    assert marks.cli_name == "put"
    assert marks.success == "Transfer complete."


def test_cli_exposed_success_defaults_none():
    from otto.cli.expose import verb_marks

    class _Host:
        @cli_exposed
        async def run(self): ...

    marks = verb_marks(_Host, "run")
    assert marks is not None
    assert marks.success is None
