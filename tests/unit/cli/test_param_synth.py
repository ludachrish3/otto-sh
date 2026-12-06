"""Signature-driven CLI parameter synthesis."""

import inspect
from pathlib import Path
from typing import Annotated, get_args

import pytest
import typer
import typer.main
import typer.models

from otto.cli.param_synth import (
    build_cli_binding,
    convert_element,
    parse_comma_list,
    parse_kv_dict,
)
from otto.utils import Arg, Exclude, Opt


@pytest.mark.parametrize(
    ("raw", "elem", "want"),
    [
        ("1,2", int, [1, 2]),
        ("1.5,2", float, [1.5, 2.0]),
        ("/x,y", Path, [Path("/x"), Path("y")]),
        ("a,b,c", str, ["a", "b", "c"]),
        ("1,0,true,False,YES,no,on,off,t,f,y,n", bool, [True, False] * 6),
    ],
)
def test_parse_comma_list_converts_each_element(raw, elem, want):
    assert parse_comma_list(raw, elem) == want


@pytest.mark.parametrize(
    ("raw", "elem", "want"),
    [
        ("K=1,K2=2", int, {"K": 1, "K2": 2}),
        ("K=1.5", float, {"K": 1.5}),
        ("K=on,K2=0", bool, {"K": True, "K2": False}),
        ("K=/x", Path, {"K": Path("/x")}),
        ("K=V,K2=V2", str, {"K": "V", "K2": "V2"}),
    ],
)
def test_parse_kv_dict_converts_each_value(raw, elem, want):
    assert parse_kv_dict(raw, elem) == want


def test_empty_and_omitted_collections_keep_their_shape():
    assert parse_comma_list("", str) == []
    assert parse_comma_list(None, str) is None
    assert parse_kv_dict("", str) == {}
    assert parse_kv_dict(None, str) is None


def test_an_unrecognised_bool_is_refused_never_false():
    with pytest.raises(typer.BadParameter, match="'garbage'"):
        parse_comma_list("yes,garbage", bool)


def test_a_bad_list_element_is_refused_naming_the_segment():
    with pytest.raises(typer.BadParameter) as excinfo:
        parse_comma_list("1,x", int)
    message = excinfo.value.message
    assert "'x'" in message
    assert "valid integer" in message
    assert "pydantic" not in message  # no docs URL
    assert "\n" not in message


def test_a_bad_dict_value_is_refused_naming_the_pair():
    with pytest.raises(typer.BadParameter, match="'B=x'"):
        parse_kv_dict("A=1,B=x", int)


def test_every_segment_is_stripped():
    assert parse_comma_list("a, b", str) == ["a", "b"]
    assert parse_comma_list(" yes", bool) == [True]
    assert parse_kv_dict(" k = 3 ", int) == {"k": 3}


class _Plain:
    """A user class pydantic cannot build a schema for."""


def test_a_type_pydantic_cannot_validate_passes_through_as_a_string():
    assert parse_comma_list("a, b", _Plain) == ["a", "b"]
    assert parse_kv_dict("k=v", _Plain) == {"k": "v"}


def test_any_pydantic_type_is_an_element():
    import ipaddress
    from typing import Literal

    assert convert_element("10.0.0.1", ipaddress.IPv4Address) == ipaddress.IPv4Address("10.0.0.1")
    assert convert_element("b", Literal["a", "b"]) == "b"
    with pytest.raises(typer.BadParameter):
        convert_element("c", Literal["a", "b"])
    # pydantic never turns a string into a Literal int.
    with pytest.raises(typer.BadParameter):
        convert_element("1", Literal[1, 2])


def test_an_enum_element_is_validated_by_value():
    import enum

    class Color(enum.Enum):
        RED = "red"
        BLUE = "blue"

    assert parse_comma_list("red,blue", Color) == [Color.RED, Color.BLUE]
    with pytest.raises(typer.BadParameter, match="'green'"):
        parse_comma_list("green", Color)


def _names(binding):
    return [p.name for p in binding.params]


def _by_name(binding, name):
    return next(p for p in binding.params if p.name == name)


def _built_param(param: inspect.Parameter):
    """Return the parser parameter Typer builds for synthesized *param*, through its public API."""
    app = typer.Typer()

    def command(**kwargs): ...

    command.__signature__ = inspect.Signature([param])  # ty: ignore[missing-attribute]
    app.command()(command)
    return next(p for p in typer.main.get_command(app).params if p.name == param.name)


def _has_typer(param, typer_type):
    # annotation is Annotated[T, typer.Argument()/Option()] -> check metadata
    meta = getattr(param.annotation, "__metadata__", ())
    return any(isinstance(m, typer_type) for m in meta)


def test_no_default_scalar_is_positional_argument():
    async def f(self, path: str): ...

    b = build_cli_binding(f)
    assert _names(b) == ["path"]
    p = _by_name(b, "path")
    assert p.default is inspect.Parameter.empty
    assert _has_typer(p, typer.models.ArgumentInfo)


def test_bool_default_wrapped_in_typer_option():
    async def f(self, *, hard: bool = False): ...

    b = build_cli_binding(f)
    p = _by_name(b, "hard")
    assert _has_typer(p, typer.models.OptionInfo)
    assert p.default is False


def test_scalar_union_normalizes_to_str():
    async def f(self, path: "str | Path" = "."): ...

    b = build_cli_binding(f)
    p = _by_name(b, "path")
    # base type handed to Typer must be a non-union (str); union would assert in Typer
    base = getattr(p.annotation, "__origin__", p.annotation)
    assert base is str or p.annotation is str


def test_a_defaulted_positional_scalar_stays_an_argument():
    async def f(self, path: Annotated["str | Path", Arg()] = "."): ...

    b = build_cli_binding(f)
    assert _has_typer(_by_name(b, "path"), typer.models.ArgumentInfo)


def test_a_positional_list_union_becomes_the_list_argument():
    async def f(self, cmds: Annotated[str | list[str], Arg(elem_type=str)]): ...

    b = build_cli_binding(f)
    p = _by_name(b, "cmds")
    assert p.annotation.__metadata__  # Annotated
    assert (
        getattr(p.annotation, "__origin__", None) is list or p.annotation.__args__[0] == list[str]
    )


def test_exclude_marker_drops_param_and_records_default():
    async def f(self, log: Annotated[bool, Exclude] = True): ...

    b = build_cli_binding(f)
    assert "log" not in _names(b)
    assert b.excluded == {"log": True}


def test_opt_marker_on_a_keyword_only_parameter_is_an_option():
    async def f(self, *, timeout: Annotated[float | None, Opt(help="t")] = None): ...

    b = build_cli_binding(f)
    assert _has_typer(_by_name(b, "timeout"), typer.models.OptionInfo)


def test_list_option_is_a_str_option_parsed_by_typer():
    async def f(self, *, tags: list[str] = []):  # noqa: B006 — function never called; type must stay list[str] for synthesizer
        ...

    b = build_cli_binding(f)
    meta = get_args(_by_name(b, "tags").annotation)[1:]
    option = next(m for m in meta if isinstance(m, typer.models.OptionInfo))
    assert option.parser("a,b") == ["a", "b"]
    assert b.omitted_defaults == {"tags": []}


def test_opt_name_renames_the_flag():
    async def verb(self, *, dest_dir: Annotated[str, Opt(name="--dest", help="Target.")] = "/tmp"):
        """Verb."""

    binding = build_cli_binding(verb)
    (param,) = binding.params
    typer_meta = param.annotation.__metadata__[0]
    assert "--dest" in typer_meta.param_decls


def test_opt_name_renames_the_flag_for_list_option():
    async def verb(self, *, tags: Annotated[list[str], Opt(name="--tag", help="Tags.")] = []):  # noqa: B006 — function never called; type must stay list[str] for the comma-list synthesizer branch
        """Verb."""

    binding = build_cli_binding(verb)
    (param,) = binding.params
    typer_meta = param.annotation.__metadata__[0]
    assert "--tag" in typer_meta.param_decls


def test_arg_name_sets_the_metavar():
    async def verb(self, src: Annotated[str, Arg(name="SOURCE")]):
        """Verb."""

    binding = build_cli_binding(verb)
    (param,) = binding.params
    typer_meta = param.annotation.__metadata__[0]
    assert typer_meta.metavar == "SOURCE"


def _autocompletion_of(param):
    """Read the ``autocompletion`` callback off a synthesized param's typer metadata."""
    (meta,) = [
        m
        for m in param.annotation.__metadata__
        if isinstance(m, typer.models.ArgumentInfo | typer.models.OptionInfo)
    ]
    return meta.autocompletion


def test_remote_path_marker_attaches_completer_to_variadic_arg():
    async def verb(
        self,
        src_files: Annotated[list[Path], Arg(elem_type=Path, remote_path="any")],
        dest_dir: Path,
    ):
        """Verb."""

    binding = build_cli_binding(verb)
    assert callable(_autocompletion_of(_by_name(binding, "src_files")))
    assert _autocompletion_of(_by_name(binding, "dest_dir")) is None


def test_remote_path_marker_attaches_completer_to_scalar_arg():
    async def verb(self, dest_dir: Annotated[Path, Arg(remote_path="dir")]):
        """Verb."""

    binding = build_cli_binding(verb)
    param = _by_name(binding, "dest_dir")
    assert _has_typer(param, typer.models.ArgumentInfo)
    assert callable(_autocompletion_of(param))


def test_remote_path_marker_attaches_completer_to_opt():
    async def verb(self, *, target: Annotated[str, Opt(remote_path="any")] = "/tmp"):
        """Verb."""

    binding = build_cli_binding(verb)
    param = _by_name(binding, "target")
    assert _has_typer(param, typer.models.OptionInfo)
    assert callable(_autocompletion_of(param))


@pytest.mark.parametrize("kind", ["any", "dir"])
def test_remote_path_kind_reaches_the_completer(monkeypatch, kind):
    import otto.cli.remote_completion as rc

    seen = {}

    def fake(ctx, incomplete, kind="any"):
        seen["kind"] = kind
        seen["incomplete"] = incomplete
        return ["x"]

    monkeypatch.setattr(rc, "remote_path_completer", fake)

    async def verb(self, dest_dir: Annotated[Path, Arg(remote_path=kind)]):
        """Verb."""

    completer = _autocompletion_of(_by_name(build_cli_binding(verb), "dest_dir"))
    assert completer(object(), "/et") == ["x"]
    assert seen == {"kind": kind, "incomplete": "/et"}


def test_remote_path_on_a_comma_list_option_is_rejected():
    async def verb(self, *, paths: Annotated[list[str], Opt(remote_path="any")] = []):  # noqa: B006 — function never called; type must stay list[str] for the comma-list synthesizer branch
        """Verb."""

    with pytest.raises(ValueError, match="remote_path is not supported") as excinfo:
        build_cli_binding(verb)
    # The message must carry the remedy, not just the refusal.
    assert "positional list parameter with Arg(remote_path=...)" in str(excinfo.value)


def test_unmarked_params_get_no_completer():
    async def verb(self, dest_dir: Path, *, flag: bool = False):
        """Verb."""

    binding = build_cli_binding(verb)
    assert _autocompletion_of(_by_name(binding, "dest_dir")) is None
    assert _autocompletion_of(_by_name(binding, "flag")) is None


def test_markers_without_remote_path_get_no_completer():
    """A marker present but *not* carrying remote_path must stay completion-free.

    Pins all three branches the remote_path wiring touches, so a helper that
    returned a truthy callback unconditionally could not pass.
    """

    async def verb(
        self,
        src_files: Annotated[list[Path], Arg(elem_type=Path, help="Files.")],
        src: Annotated[str, Arg(name="SOURCE")],
        *,
        dest_dir: Annotated[str, Opt(name="--dest", help="Target.")] = "/tmp",
    ):
        """Verb."""

    binding = build_cli_binding(verb)
    assert _autocompletion_of(_by_name(binding, "src_files")) is None  # variadic Arg
    assert _autocompletion_of(_by_name(binding, "src")) is None  # scalar Arg
    assert _autocompletion_of(_by_name(binding, "dest_dir")) is None  # scalar Opt


def test_opt_short_adds_a_short_alias_beside_the_synthesized_long_flag():
    async def verb(self, *, recursive: Annotated[bool, Opt(short="-r", help="Recurse.")] = False):
        return recursive

    binding = build_cli_binding(verb)
    param = next(p for p in binding.params if p.name == "recursive")
    typer_meta = param.annotation.__metadata__[0]
    # A bool's synthesized long flag is the click slash form: see
    # test_opt_short_on_bool_keeps_the_auto_generated_negative for why plain
    # "--recursive" would silently drop typer's auto "--no-recursive".
    assert typer_meta.param_decls == ("--recursive/--no-recursive", "-r")


def test_opt_short_on_bool_keeps_the_auto_generated_negative():
    """Opt(short=...) on a bool must not cost the option its "--no-<name>" secondary.

    Regression guard: an earlier version of ``_opt_decls`` spelled the
    synthesized long flag as a bare ``--recursive``, which — passed to
    ``typer.Option`` as an explicit decl — suppresses typer's normal
    auto-generated ``--no-recursive`` for a bool option (verified below via
    click's own parsed ``secondary_opts``, not just the raw param_decls
    string typer was given).
    """

    async def verb(self, *, recursive: Annotated[bool, Opt(short="-r", help="Recurse.")] = False):
        return recursive

    binding = build_cli_binding(verb)
    param = next(p for p in binding.params if p.name == "recursive")
    typer_meta = param.annotation.__metadata__[0]
    assert typer_meta.param_decls == ("--recursive/--no-recursive", "-r")

    # Behavioural check: let Typer build a real command from the synthesized
    # parameter and inspect the parsed opts/secondary_opts, the way the parser
    # itself will see them at parse time.
    click_param = _built_param(param)
    assert click_param.opts == ["--recursive", "-r"]
    assert click_param.secondary_opts == ["--no-recursive"]


def test_a_default_true_bool_option_renders_with_its_off_switch():
    """``--concurrent/--no-concurrent``: the off switch is the whole point of a default-True flag.

    A default-``False`` flag is turned ON by naming it; a default-``True``
    one can only be turned OFF through the negative, so a synthesizer that
    dropped typer's auto-generated ``--no-<name>`` would leave the option
    with no way to say no at all.
    """

    async def verb(self, *, concurrent: Annotated[bool, Opt(help="Fan out.")] = True):
        return concurrent

    binding = build_cli_binding(verb)
    param = next(p for p in binding.params if p.name == "concurrent")
    click_param = _built_param(param)
    assert "--concurrent" in click_param.opts
    assert "--no-concurrent" in click_param.secondary_opts


def test_opt_short_with_explicit_name_keeps_both():
    async def verb(self, *, dest_dir: Annotated[str, Opt(name="--dest", short="-d")] = "/tmp"):
        return dest_dir

    binding = build_cli_binding(verb)
    param = next(p for p in binding.params if p.name == "dest_dir")
    typer_meta = param.annotation.__metadata__[0]
    assert list(typer_meta.param_decls) == ["--dest", "-d"]


def test_opt_without_name_or_short_gets_no_explicit_decls():
    """Regression guard for every pre-existing ``Opt(help=...)`` with no name/short.

    It must still get an empty ``param_decls`` so typer synthesizes its own
    ``--<param-name>`` — a helper that started defaulting to a non-empty decl
    list here would rename every option in the CLI that never asked for one.
    """

    async def verb(self, *, dest_dir: Annotated[str, Opt(help="Target.")] = "/tmp"):
        return dest_dir

    binding = build_cli_binding(verb)
    param = next(p for p in binding.params if p.name == "dest_dir")
    typer_meta = param.annotation.__metadata__[0]
    assert typer_meta.param_decls == ()


def test_host_user_marker_attaches_the_login_completer():
    from otto.cli.completers import host_user_completer

    async def verb(self, *, user: Annotated[str | None, Opt(host_user="direct")] = None):
        """Verb."""

    completer = _autocompletion_of(_by_name(build_cli_binding(verb), "user"))
    assert completer.__completion_source__ == host_user_completer("direct").__completion_source__


def test_host_user_on_a_comma_list_option_is_rejected():
    async def verb(self, *, users: Annotated[list[str], Opt(host_user="any")] = []):  # noqa: B006 — function never called; type must stay list[str] for the comma-list synthesizer branch
        """Verb."""

    with pytest.raises(ValueError, match="host_user is not supported"):
        build_cli_binding(verb)


# --- The parameter KIND decides argument versus option (spec §6.6) ---------


def _shape(binding):
    """``name:ARG`` / ``name:VARG`` / ``name:--opt`` / ``name:--opt!`` per CLI parameter."""
    out = []
    for p in binding.params:
        info = next(
            m
            for m in p.annotation.__metadata__
            if isinstance(m, typer.models.ArgumentInfo | typer.models.OptionInfo)
        )
        base = get_args(p.annotation)[0]
        if isinstance(info, typer.models.ArgumentInfo):
            tag = "VARG" if getattr(base, "__origin__", None) is list else "ARG"
        else:
            tag = "--opt!" if p.default is inspect.Parameter.empty else "--opt"
        out.append(f"{p.name}:{tag}")
    return out


def test_positional_parameters_become_arguments_in_order():
    async def verb(self, first: str, second: int = 3, *, flag: bool = False): ...

    binding = build_cli_binding(verb)
    assert _shape(binding) == ["first:ARG", "second:ARG", "flag:--opt"]
    assert _by_name(binding, "second").default == 3


def test_keyword_only_without_default_is_a_required_option():
    async def verb(self, path: str, *, data: str, force: bool): ...

    binding = build_cli_binding(verb)
    assert _shape(binding) == ["path:ARG", "data:--opt!", "force:--opt!"]
    app = typer.Typer()

    def body(**kw):
        return kw

    body.__signature__ = inspect.Signature(  # ty: ignore[missing-attribute]
        [p.replace(kind=inspect.Parameter.KEYWORD_ONLY) for p in binding.params]
    )
    app.command()(body)
    from typer.testing import CliRunner

    missing = CliRunner().invoke(app, ["p", "--force"])
    assert missing.exit_code == 2
    assert "--data" in missing.output
    no_flag = CliRunner().invoke(app, ["p", "--data", "x"])
    assert no_flag.exit_code == 2
    assert "--force" in no_flag.output
    ok = CliRunner().invoke(app, ["p", "--data", "x", "--no-force"])
    assert ok.exit_code == 0, ok.output


def test_keyword_only_with_default_is_an_option():
    async def verb(self, *, timeout: float = 5.0, tags: list[str] = []): ...  # noqa: B006 — never called

    binding = build_cli_binding(verb)
    assert _shape(binding) == ["timeout:--opt", "tags:--opt"]
    assert _by_name(binding, "timeout").default == 5.0
    assert "tags" in binding.omitted_defaults


def test_a_positional_union_list_is_the_variadic_argument():
    async def verb(self, src_files: list[Path] | Path, dest_dir: Path): ...

    binding = build_cli_binding(verb)
    assert _shape(binding) == ["src_files:VARG", "dest_dir:ARG"]
    assert get_args(_by_name(binding, "src_files").annotation)[0] == list[Path]


def test_a_defaulted_positional_list_is_the_variadic_argument_with_its_default():
    async def verb(self, dest_dir: Path, files: list[Path] = []): ...  # noqa: B006 — never called

    binding = build_cli_binding(verb)
    assert _shape(binding) == ["dest_dir:ARG", "files:VARG"]
    assert _by_name(binding, "files").default == []


def test_an_optional_positional_list_is_the_variadic_argument():
    async def verb(self, files: list[Path] | None = None): ...

    binding = build_cli_binding(verb)
    assert _shape(binding) == ["files:VARG"]
    assert get_args(_by_name(binding, "files").annotation)[0] == list[Path]
    assert _by_name(binding, "files").default is None


def test_two_variadics_are_refused():
    async def verb(self, a: list[str], b: list[str] | str): ...

    with pytest.raises(ValueError, match="at most one positional list-typed parameter"):
        build_cli_binding(verb)


@pytest.mark.parametrize(
    ("marker", "spelling"),
    [
        pytest.param("arg", "keyword-only", id="Arg-on-keyword-only"),
        pytest.param("opt", "positional", id="Opt-on-positional"),
    ],
)
def test_a_marker_contradicting_the_signature_is_refused(marker, spelling):
    if marker == "arg":

        async def verb(self, *, name: Annotated[str, Arg(help="n")]): ...

    else:

        async def verb(self, name: Annotated[str, Opt(help="n")]): ...

    with pytest.raises(ValueError, match="marker contradicts the signature") as excinfo:
        build_cli_binding(verb)
    assert spelling in str(excinfo.value)
    assert "'name'" in str(excinfo.value)


def test_po_and_var_positional_are_refused():
    async def po(self, path: str, /): ...

    async def star(self, *paths: str): ...

    with pytest.raises(
        ValueError, match="positional-only parameters cannot be dispatched by keyword"
    ):
        build_cli_binding(po)
    with pytest.raises(ValueError, match=r"\*args on an exposed verb"):
        build_cli_binding(star)


def test_var_keyword_is_not_exposed():
    async def verb(self, path: str, **extra: str): ...

    assert _shape(build_cli_binding(verb)) == ["path:ARG"]


def test_exclude_is_untouched():
    async def verb(
        self,
        path: str,
        *,
        quiet: Annotated[bool, Exclude] = True,
        hidden: Annotated[int, Exclude] = 3,
    ): ...

    binding = build_cli_binding(verb)
    assert _shape(binding) == ["path:ARG"]
    assert binding.excluded == {"quiet": True, "hidden": 3}


def test_put_keeps_sources_then_destination():
    from otto.host import UnixHost

    binding = build_cli_binding(UnixHost.put)
    assert _shape(binding)[:2] == ["src_files:VARG", "dest_dir:ARG"]
    assert all(s.endswith(("--opt", "--opt!")) for s in _shape(binding)[2:])


def test_the_arg_record_has_no_variadic_field():
    import dataclasses

    assert "variadic" not in {f.name for f in dataclasses.fields(Arg)}


def _collection_verb_app(monkeypatch, default_ports, seen, resolved):
    """A ``host``-style app whose one verb takes ``ports: list[int]`` and ``env: dict[str, int]``.

    The verb is synthesized by :func:`otto.cli.expose.make_method_command`, the
    dispatch every exposed host verb runs, and the host resolver is a spy, so a
    test sees whether the host was ever resolved.
    """
    from unittest.mock import AsyncMock

    from otto.cli import host as cli_host
    from otto.cli.expose import make_method_command
    from otto.utils import cli_exposed

    class _Host:
        id = "h1"
        close = AsyncMock()

        async def tag(self, *, ports: list[int] = default_ports, env: dict[str, int] = {}):  # noqa: B006 — the defaults under test
            seen.update(ports=ports, env=env)

    def _resolve(ctx):
        resolved.append(ctx)
        return _Host()

    monkeypatch.setattr(cli_host, "resolve_cli_host", _resolve)

    @cli_exposed
    async def tag(self, *, ports: list[int] = default_ports, env: dict[str, int] = {}): ...  # noqa: B006 — never called

    app = typer.Typer()

    @app.callback()
    def main() -> None: ...

    app.command("tag")(make_method_command("tag", tag))
    return app


@pytest.mark.parametrize(
    ("argv", "ports", "env"),
    [
        ([], [1], {}),  # omitted: the declared default
        (["--ports", "1,2"], [1, 2], {}),
        (["--ports", ""], [], {}),
        (["--env", "k=3"], [1], {"k": 3}),
    ],
)
def test_a_collection_option_reaches_the_verb_converted(monkeypatch, argv, ports, env):
    """Spec §6.6: an omitted list/dict option is the parameter's own default, not ``None``."""
    from tests._fixtures.dispatch import DispatchRunner

    default_ports = [1]
    seen: dict = {}
    resolved: list = []
    app = _collection_verb_app(monkeypatch, default_ports, seen, resolved)
    r = DispatchRunner().invoke(app, ["tag", *argv], spec_name="host")
    assert r.exit_code == 0, r.output
    assert resolved  # positive control: the resolver spy sees a resolution
    assert seen == {"ports": ports, "env": env}
    assert seen["ports"] is not default_ports  # a copy: the verb may mutate it


@pytest.mark.parametrize(
    ("argv", "option", "segment"),
    [
        (["--ports", "1,x"], "--ports", "'x'"),
        (["--env", "A=1,B=x"], "--env", "'B=x'"),
    ],
)
def test_a_bad_collection_element_is_a_usage_error_before_the_host(
    monkeypatch, argv, option, segment
):
    """A bad element fails in the option's parse step: exit 2, the option named, no host."""
    from tests._fixtures.dispatch import DispatchRunner

    seen: dict = {}
    resolved: list = []
    app = _collection_verb_app(monkeypatch, [1], seen, resolved)
    r = DispatchRunner().invoke(app, ["tag", *argv], spec_name="host")
    assert r.exit_code == 2, r.output
    assert f"Invalid value for '{option}'" in r.output
    assert segment in r.output
    assert "Traceback" not in r.output
    assert "pydantic.dev" not in r.output
    assert resolved == []
    assert seen == {}


def test_a_list_of_a_plain_class_reaches_the_verb_as_strings(monkeypatch):
    """A type pydantic cannot build a schema for passes each element through as its string."""
    from unittest.mock import AsyncMock

    from otto.cli import host as cli_host
    from otto.cli.expose import make_method_command
    from otto.utils import cli_exposed
    from tests._fixtures.dispatch import DispatchRunner

    seen: dict = {}

    class _Host:
        id = "h1"
        close = AsyncMock()

        async def take(self, *, items: list[_Plain] = []):  # noqa: B006 — never mutated
            seen["items"] = items

    monkeypatch.setattr(cli_host, "resolve_cli_host", lambda ctx: _Host())

    @cli_exposed
    async def take(self, *, items: list[_Plain] = []): ...  # noqa: B006 — never called

    app = typer.Typer()

    @app.callback()
    def main() -> None: ...

    app.command("take")(make_method_command("take", take))
    r = DispatchRunner().invoke(app, ["take", "--items", "a,b"], spec_name="host")
    assert r.exit_code == 0, r.output
    assert seen == {"items": ["a", "b"]}


# --- #1635: a remote path is never checked against the local filesystem ------


@pytest.fixture
def unreadable_dir(tmp_path):
    """A directory that exists locally and that this user cannot read, like ``/root``."""
    import os

    if os.geteuid() == 0:
        pytest.skip("root reads every directory, so nothing is unreadable")
    d = tmp_path / "root-owned"
    d.mkdir()
    d.chmod(0)
    yield d
    d.chmod(0o700)


def _convert(param: inspect.Parameter, raw: "str | list[str]"):
    """Run *raw* through the parser parameter Typer builds, as the command line would."""
    app = typer.Typer()

    def command(**kwargs): ...

    command.__signature__ = inspect.Signature([param])  # ty: ignore[missing-attribute]
    app.command()(command)
    cmd = typer.main.get_command(app)
    built = next(p for p in cmd.params if p.name == param.name)
    return built.process_value(cmd.make_context("c", [], resilient_parsing=True), raw)


def test_a_local_path_argument_is_still_checked_for_readability(unreadable_dir):
    """The control: an unmarked (local) ``Path`` keeps click's readability check."""

    async def verb(self, src: Path):
        """Verb."""

    with pytest.raises(typer.BadParameter, match="not readable"):
        _convert(_by_name(build_cli_binding(verb), "src"), str(unreadable_dir))


@pytest.mark.parametrize("kind", ["any", "dir"])
def test_a_remote_path_argument_is_not_checked_on_the_local_filesystem(unreadable_dir, kind):
    async def verb(
        self,
        src_files: Annotated[list[Path], Arg(elem_type=Path, remote_path=kind)],
        dest_dir: Annotated[Path, Arg(remote_path=kind)],
    ):
        """Verb."""

    binding = build_cli_binding(verb)
    assert _convert(_by_name(binding, "dest_dir"), str(unreadable_dir)) == unreadable_dir
    assert _convert(_by_name(binding, "src_files"), [str(unreadable_dir)]) == [unreadable_dir]


def test_a_remote_path_option_is_not_checked_on_the_local_filesystem(unreadable_dir):
    async def verb(self, *, target: Annotated[Path, Opt(remote_path="dir")] = Path("/tmp")):
        """Verb."""

    param = _by_name(build_cli_binding(verb), "target")
    assert _convert(param, str(unreadable_dir)) == unreadable_dir


def _host_class(name: str) -> type:
    from otto.host.docker_host import DockerContainerHost
    from otto.host.embedded_host import EmbeddedHost
    from otto.host.unix_host import UnixHost

    return {"unix": UnixHost, "docker": DockerContainerHost, "embedded": EmbeddedHost}[name]


@pytest.mark.parametrize("host", ["unix", "docker", "embedded"])
@pytest.mark.parametrize(("verb", "remote"), [("put", "dest_dir"), ("get", "src_files")])
def test_a_hosts_transfer_does_not_validate_its_remote_side_locally(
    unreadable_dir, host, verb, remote
):
    """``otto host <id> put f.txt /root/`` was refused by click before connecting,
    on every host kind, whether or not its remote paths complete live."""
    param = _by_name(build_cli_binding(getattr(_host_class(host), verb)), remote)
    if remote == "src_files":
        assert _convert(param, [str(unreadable_dir)]) == [unreadable_dir]
    else:
        assert _convert(param, str(unreadable_dir)) == unreadable_dir


@pytest.mark.parametrize("host", ["unix", "docker", "embedded"])
@pytest.mark.parametrize(("verb", "local"), [("put", "src_files"), ("get", "dest_dir")])
def test_a_hosts_transfer_still_validates_its_local_side(unreadable_dir, host, verb, local):
    """The control: the local side of a transfer keeps click's readability check."""
    param = _by_name(build_cli_binding(getattr(_host_class(host), verb)), local)
    raw = [str(unreadable_dir)] if local == "src_files" else str(unreadable_dir)
    with pytest.raises(typer.BadParameter, match="not readable"):
        _convert(param, raw)
