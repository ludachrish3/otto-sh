"""@cli_exposed carries an output_dir flag (default: an output directory)."""

from otto.cli.expose import verb_marks
from otto.utils import cli_exposed


def test_default_output_dir_true() -> None:
    class _Host:
        @cli_exposed
        async def verb(self: object) -> None: ...

    marks = verb_marks(_Host, "verb")
    assert marks is not None
    assert marks.output_dir is True


def test_output_dir_false_when_declared() -> None:
    class _Host:
        @cli_exposed(output_dir=False)
        async def verb(self: object) -> None: ...

    class _Override(_Host):
        async def verb(self: object) -> None: ...

    marks, overridden = verb_marks(_Host, "verb"), verb_marks(_Override, "verb")
    assert marks is not None
    assert overridden is not None
    assert marks.output_dir is False
    # A replacement body gets an output directory unless it says otherwise.
    assert overridden.output_dir is True
