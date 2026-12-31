"""Cross-class consistency of ``@cli_exposed(output_dir=...)`` markers.

The leaf-invoke preamble reads ``__cli_output_dir__`` straight from the
resolved verb callback of whichever host class serves the invocation, where
the command was given the value its class resolves (``verb_marks``). A verb
that declared different flags on different classes would therefore behave
differently depending on ``--host`` — which no verb intends. These tests pin
the declared markers and their cross-class consistency.
"""

from otto.cli.expose import collect_exposed_methods, iter_exposed_verbs, verb_marks


def _declared_flags() -> dict[str, bool]:
    """cli_name -> resolved output-directory flag (first registration wins)."""
    return {cli_name: marks.output_dir for cli_name, _attr, marks in iter_exposed_verbs()}


def test_read_only_verbs_declare_no_dir() -> None:
    flags = _declared_flags()
    for verb in (
        "exists",
        "ls",
        "read-file",
        "is-installed",
        "is-uninstalled",
        "lsmod",
        "impairments",
        "impair",
        "repair",
    ):
        assert flags[verb] is False, verb


def test_forget_key_declares_no_dir() -> None:
    """``forget-key`` edits a local file and runs nothing on the host: no run tree."""
    assert _declared_flags()["forget-key"] is False


def test_work_verbs_declare_dir() -> None:
    flags = _declared_flags()
    for verb in ("exec", "get", "put", "login"):
        assert flags[verb] is True, verb


def test_output_dir_flag_consistent_across_host_classes() -> None:
    """Every host class exposing a verb must declare the SAME output_dir flag.

    ``iter_exposed_verbs`` is first-registration-wins, so an inconsistent
    marker would make behavior depend on HOST_CLASSES registration order.
    """
    from otto.host.os_profile import HOST_CLASSES
    from otto.registry import resolved

    per_verb: dict[str, dict[str, bool]] = {}
    for cls_name, entry in HOST_CLASSES.items():
        cls = resolved(entry.cls)
        for cli_name, attr_name in collect_exposed_methods(cls).items():
            marks = verb_marks(cls, attr_name)
            assert marks is not None
            per_verb.setdefault(cli_name, {})[cls_name] = marks.output_dir
    # A verb every built-in class shares was compared, so the loop is not vacuous.
    assert set(per_verb["exists"]) >= {"unix", "embedded", "zephyr"}
    for verb, per_class in sorted(per_verb.items()):
        assert len(set(per_class.values())) == 1, f"{verb} diverges across classes: {per_class}"


def test_marker_survives_synthesis_to_the_resolved_callback() -> None:
    """The opt-out must reach the RESOLVED command's callback, not just the source fn.

    The leaf-invoke preamble reads ``__cli_output_dir__`` off
    ``ctx.command.callback``. Since the ``@async_typer_command`` strip the
    marker travels through typer's own callback shim alone
    (``update_wrapper`` copies the registered function's ``__dict__``) — this
    pin fails if a typer upgrade stops wrapping registered callbacks, which
    would silently turn read-only verbs into output-dir creators.
    """
    from otto.cli.expose import _synthesize_command, iter_exposed_verbs

    by_name = {cli: (attr, marks) for cli, attr, marks in iter_exposed_verbs()}
    for verb, expected in (("ls", False), ("exec", True)):
        attr, marks = by_name[verb]
        cmd = _synthesize_command(verb, attr, marks)
        assert getattr(cmd.callback, "__cli_output_dir__", True) is expected, verb
