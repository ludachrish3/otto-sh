"""Recipes for ``put`` and ``get`` on a unix host, made once per transfer backend.

Each recipe is made on every backend the scenario is generated with; the
backend is the host's, not the recipe's. The local side is real files in the
call's own directory (``double_local.local_dir()``); the remote side is the
world's file model. A transfer that completes is checked against the file
model, never assumed: the bytes, the owner the file ends up with and its
mode, and a fetched file's local bytes (``_outcome.Transfer``).

What otto should do with a file another user owns is not decided here: the
recipe records what it does.
"""

import posixpath
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ._facts import scenario_login, work_for
from ._outcome import Planted, Transfer
from .calls import KIND_NOT_DECLARED, Call, not_made, reached
from .calls_command import block_kinds, kind_with, password_for, user_kinds
from .double_local import local_dir
from .scenarios import Scenario, UserKind

DATA = b"host-record transfer bytes\n"
"""What every uploaded file holds."""
NESTED = b"host-record nested bytes\n"
"""What the nested file of a tree holds."""
REMOTE = b"host-record remote bytes\n"
"""What every file a ``get`` fetches holds."""
HOME_DECOY = b"host-record home bytes, not asked for\n"
"""The file of the same name in the home, where a relative get under default_dest_dir
should not read."""
LOCAL_MODE = 0o644
"""Every local source's mode, set by the recipe, so scp's sent mode never depends on the umask
of the process generating the record."""
EXEC_MODE = 0o755
"""The local mode of the baseline ``put``'s source: scp sends it in its ``C`` line and the
sink applies it less the umask; asyncssh's sftp ``put`` sends no attributes without
``preserve``, so the server's default applies. A mode other than that default shows the two
backends apart."""

DROP = "/tmp"
"""The absolute destination: root-owned and sticky, so every account may add a file there."""
NAME = "file.bin"
SET_MODE = 0o640
"""The ``mode`` a ``mode`` call sets: not the mode either backend gives by default."""
OTHER_OWNER = "frank"
"""Who owns the file already at the destination: no kind of user is this account."""
THEIRS = b"theirs"
"""The bytes of the other user's file a put lands onto."""
OTHER_MODE = 0o644


# The world's facts, read through the ssh double: a recipe receives the host, not the world.


def current_world() -> Any:
    """The world of the call being made, as the ssh double holds it."""
    from .double_ssh import current

    return current().world


def _source(mode: int = LOCAL_MODE) -> Path:
    out = local_dir() / "out"
    out.mkdir(exist_ok=True)
    source = out / NAME
    source.write_bytes(DATA)
    source.chmod(mode)
    return source


def _tree() -> Path:
    """A local tree: ``tree/top.bin`` and ``tree/sub/nested.bin``."""
    root = local_dir() / "out" / "tree"
    (root / "sub").mkdir(parents=True)
    for path, data in ((root / "top.bin", DATA), (root / "sub" / "nested.bin", NESTED)):
        path.write_bytes(data)
        path.chmod(LOCAL_MODE)
    return root


def login_of(scenario: Scenario) -> str | None:
    """The account *scenario*'s host logs in as (``_facts.scenario_login``)."""
    return scenario_login(scenario)


def _lands_as(scenario: Scenario, kind: UserKind | None, block: str | None = None) -> str | None:
    """Whom otto's ``user=`` says the file is owned by (``_facts.work_for``)."""
    return work_for(scenario, named=kind.account if kind is not None else None, block=block)


@dataclass(frozen=True)
class _Place:
    """Where a recipe's file goes and whom it belongs to, as the host's family has it."""

    owner: str | None
    """The account the file is owned by; ``None`` on a device, which has no owners."""
    drop: str
    """The absolute directory a plain transfer names."""
    home: str
    """The directory a relative path is expected under: the owner's home, a device's mount."""
    ids: tuple[int, int]
    """The uid and gid a seeded remote file carries (a device's file model needs numbers)."""


def _place(scenario: Scenario, owner: str | None) -> _Place:
    """The one decision of place: a world with owners lands as *owner* in its home; one
    without (a device) in its ``mount``, owned by no one, looking up no account."""
    world = current_world()
    if not world.owners:
        if world.mount is None:
            raise AssertionError("a world without owners that states no mount")
        return _Place(None, world.mount, world.mount, (0, 0))
    account = world.accounts[owner if owner is not None else "root"]
    return _Place(owner, DROP, account.home, (account.uid, account.gid))


# --- put ---


def _put(
    *,
    dest: str | None = None,
    mode: int | None = None,
    onto_other: bool = False,
    default_dest_dir: bool = False,
    tree: bool = False,
    block: tuple[str, str | None] | None = None,
    local_mode: int = LOCAL_MODE,
    again: bool = False,
    outside_mount: bool = False,
) -> Any:
    """A ``put`` recipe: one file (or a tree) to *dest* (``None``: the family's drop, see
    :func:`_place`), with the options named.

    *default_dest_dir*: the host's ``default_dest_dir`` is set to that same drop first.

    *again*: the call's history made the same put first, so what that call asked is
    what was there before this one (its mode not stated). That ``before`` equals what this
    call asks, so its row cannot read ``unchanged``: a second put that changed nothing reads
    ``as asked``, and only ``check`` (owner and mode against the second ask) covers it.
    """

    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        world = current_world()
        place = _place(scenario, _lands_as(scenario, kind, block[0] if block else None))
        owner = place.owner
        if outside_mount:
            target = posixpath.dirname(world.mount)
        else:
            target = place.drop if dest is None else dest
        if default_dest_dir:
            host.default_dest_dir = Path(place.drop)
        if target.startswith("/"):
            where = target
        elif default_dest_dir:
            where = place.drop
        else:
            where = place.home
        expected: dict[str, tuple[bytes, str | None]] = {}
        if tree:
            source = _tree()
            expected[f"{where}/tree/top.bin"] = (DATA, owner)
            expected[f"{where}/tree/sub/nested.bin"] = (NESTED, owner)
        else:
            source = _source(local_mode)
            expected[f"{where.rstrip('/')}/{NAME}"] = (DATA, owner)
        before: dict[str, Planted | None] = {
            path: Planted(data, owner) if again else None
            for path, (data, owner) in expected.items()
        }
        if onto_other:
            other = world.accounts[OTHER_OWNER]
            world.files.add(f"{where}/{NAME}", "f", other.uid, other.gid, OTHER_MODE, THEIRS)
            before[f"{where}/{NAME}"] = Planted(THEIRS, OTHER_OWNER, OTHER_MODE)
        options: dict[str, Any] = {}
        if kind is not None:
            options["user"] = kind.account
        if mode is not None:
            options["mode"] = mode
        if tree:
            options["recursive"] = True

        async def verb() -> object:
            if not call.setup:  # type: ignore[attr-defined]
                return await host.put(source, Path(target), **options)
            with reached():
                return await host.put(source, Path(target), **options)

        if block is not None:
            async with host.as_user(user=block[0], password=block[1]):
                result = await verb()
        else:
            result = await verb()
        # The call passes mode=; on a world without modes the check asks for none.
        checked = mode if world.owners else None
        return Transfer(result, world, local_dir(), put=expected, mode=checked, before=before)

    call.setup = block is not None or onto_other or default_dest_dir  # type: ignore[attr-defined]
    return call


# --- get ---


def _get(
    *,
    relative: bool = False,
    default_dest_dir: bool = False,
    tree: bool = False,
    block: tuple[str, str | None] | None = None,
) -> Any:
    """A ``get`` recipe: a file only its owner may read (or a tree), fetched into the call's
    local directory."""

    async def call(host: Any, scenario: Scenario, kind: UserKind | None) -> object:
        world = current_world()
        place = _place(scenario, _lands_as(scenario, kind, block[0] if block else None))
        uid, gid = place.ids
        if default_dest_dir:
            host.default_dest_dir = Path(place.drop)
        # A relative source is taken under default_dest_dir where that is set (the spec), so
        # that is the file asked for; the home holds one of the same name with other bytes,
        # so the row shows which of the two otto read.
        asked_dir = place.drop if (default_dest_dir or not relative) else place.home
        where = asked_dir
        fetched: dict[Path, str] = {}
        elsewhere: dict[str, str] = {}
        into = local_dir() / "in"
        into.mkdir(exist_ok=True)
        if tree:
            remote = f"{where}/tree"
            world.files.add(remote, "d", uid, gid, 0o700)
            world.files.add(f"{remote}/sub", "d", uid, gid, 0o700)
            world.files.add(f"{remote}/top.bin", "f", uid, gid, 0o600, REMOTE)
            world.files.add(f"{remote}/sub/nested.bin", "f", uid, gid, 0o600, REMOTE)
            fetched[into / "tree" / "top.bin"] = f"{remote}/top.bin"
            fetched[into / "tree" / "sub" / "nested.bin"] = f"{remote}/sub/nested.bin"
        else:
            remote = f"{where}/{NAME}"
            world.files.add(remote, "f", uid, gid, 0o600, REMOTE)
            fetched[into / NAME] = remote
            if relative and default_dest_dir and place.home != where:
                world.files.add(f"{place.home}/{NAME}", "f", uid, gid, 0o600, HOME_DECOY)
                elsewhere[remote] = f"{place.home}/{NAME}"
        before: dict[str, Planted | None] = {str(local): None for local in fetched}
        source = Path(NAME) if relative and not tree else Path(remote)
        options: dict[str, Any] = {}
        if kind is not None:
            options["user"] = kind.account
        if tree:
            options["recursive"] = True

        async def verb() -> object:
            with reached():
                return await host.get(source, into, **options)

        if block is not None:
            async with host.as_user(user=block[0], password=block[1]):
                result = await verb()
        else:
            result = await verb()
        return Transfer(
            result, world, local_dir(), fetched=fetched, before=before, elsewhere=elsewhere
        )

    call.setup = True  # type: ignore[attr-defined] -- the remote files are seeded first
    return call


# --- the calls ---


ELEVATED = "no-credential"
"""The one kind each named combination is made with: the user with no credential, reached by
elevating, where a different party sets the mode, makes the directories and resolves the
relative path than on a connection of their own."""

BLOCKS = (("own-credential", False), ("chain", False), ("no-credential", True))
"""The ``as_user()`` blocks a transfer is made inside: their own login, a switch, elevating."""

NAMED_IN_BLOCK = ("own-credential", "no-credential")
"""``user=`` inside ``as_user()``: the block is a user with a credential of their own, the
call names the user with none."""


def _one(
    scenario: Scenario, verb: str, suffix: str, varied: str, reason: str, recipe: Any
) -> list[Call]:
    """*verb* with ``user=`` the elevated kind and one more option; where the scenario has
    no such kind, the row is named as not made."""
    kind = kind_with(scenario, ELEVATED)
    if kind is None:
        return [not_made(f"{verb}-user-{ELEVATED}-{suffix}", verb, KIND_NOT_DECLARED)]
    return [Call(f"{verb}-user-{kind.kind}-{suffix}", verb, kind.kind, varied, reason, recipe)]


def _put_calls(scenario: Scenario, world: Any) -> list[Call]:
    kinds = user_kinds(scenario)
    out = [Call("put", "put", None, "baseline", "", _put(local_mode=EXEC_MODE))]
    out += [Call(f"put-user-{k.kind}", "put", k.kind, "user", "", _put()) for k in kinds]
    out.append(Call("put-mode", "put", None, "mode", "", _put(mode=SET_MODE)))
    out += _one(
        scenario,
        "put",
        "mode",
        "user+mode",
        "reached by elevating, the mode is set by the user's own chmod after root hands the "
        "file over",
        _put(mode=SET_MODE),
    )
    if world.owners:
        out.append(Call("put-onto-other", "put", None, "onto-other", "", _put(onto_other=True)))
        out += [
            Call(
                f"put-user-{k.kind}-onto-other",
                "put",
                k.kind,
                "user+onto-other",
                "a file another user owns is at the destination: "
                "what each way of landing does to it",
                _put(onto_other=True),
            )
            for k in kinds
        ]
    out.append(Call("put-relative", "put", None, "relative path", "", _put(dest=".")))
    out.append(
        Call(
            "put-relative-default-dest-dir",
            "put",
            None,
            "relative path+default_dest_dir",
            "a relative destination under the host's default_dest_dir",
            _put(dest=".", default_dest_dir=True),
        )
    )
    out += _one(
        scenario,
        "put",
        "relative",
        "user+relative path",
        "reached by elevating, otto resolves a relative destination against the user's home itself",
        _put(dest="."),
    )
    out.append(Call("put-recursive", "put", None, "recursive", "", _put(tree=True)))
    out += _one(
        scenario,
        "put",
        "recursive",
        "user+recursive",
        "reached by elevating, the tree's directories are made by root's su to the user",
        _put(tree=True),
    )
    out += _blocks(scenario, "put", _put)
    if world.mount is not None:
        out.append(
            Call(
                "put-outside-mount",
                "put",
                None,
                "outside mount",
                "a destination under no mount point: the directory above the mount",
                _put(outside_mount=True),
            )
        )
    root = kind_with(scenario, "root-no-credential")
    if root is None:
        out.append(not_made("put-user-root-no-credential-twice", "put", KIND_NOT_DECLARED))
    else:
        out.append(
            Call(
                "put-user-root-no-credential-twice",
                "put",
                root.kind,
                "user",
                "",
                _put(again=True),
                history=("put-user-root-no-credential",),
            )
        )
    return out


def _get_calls(scenario: Scenario) -> list[Call]:
    kinds = user_kinds(scenario)
    out = [Call("get", "get", None, "baseline", "", _get())]
    out += [Call(f"get-user-{k.kind}", "get", k.kind, "user", "", _get()) for k in kinds]
    out.append(Call("get-mode", "get", None, "mode", "", None))
    out.append(Call("get-relative", "get", None, "relative path", "", _get(relative=True)))
    out.append(
        Call(
            "get-relative-default-dest-dir",
            "get",
            None,
            "relative path+default_dest_dir",
            "whether the host's default_dest_dir bears on a relative source",
            _get(relative=True, default_dest_dir=True),
        )
    )
    out += _one(
        scenario,
        "get",
        "relative",
        "user+relative path",
        "reached by elevating, otto resolves a relative source against the user's home itself",
        _get(relative=True),
    )
    out.append(Call("get-recursive", "get", None, "recursive", "", _get(tree=True)))
    out += _one(
        scenario,
        "get",
        "recursive",
        "user+recursive",
        "reached by elevating, the tree is listed by root's su to the user",
        _get(tree=True),
    )
    out += _blocks(scenario, "get", _get)
    return out


def _blocks(scenario: Scenario, verb: str, recipe: Any) -> list[Call]:
    out = []
    for role, with_password, kind in block_kinds(scenario, BLOCKS):
        suffix = "-password" if with_password else ""
        if kind is None or kind.account is None:
            out.append(not_made(f"{verb}-in-as-user-{role}{suffix}", verb, KIND_NOT_DECLARED))
            continue
        password, secrets = password_for(scenario, kind) if with_password else (None, ())
        out.append(
            Call(
                f"{verb}-in-as-user-{kind.kind}{suffix}",
                verb,
                None,
                f"as_user:{kind.kind}{suffix}",
                "",
                recipe(block=(kind.account, password)),
                secrets=secrets,
                block=kind.kind,
                supplied="as-user-block" if with_password else None,
            )
        )
    block, named = (kind_with(scenario, k) for k in NAMED_IN_BLOCK)
    if block is not None and named is not None and block.account is not None:
        out.append(
            Call(
                f"{verb}-in-as-user-{block.kind}-user-{named.kind}",
                verb,
                named.kind,
                "user+as_user",
                "user= inside as_user(): which of the two the file is moved as",
                recipe(block=(block.account, None)),
                block=block.kind,
            )
        )
    else:
        call_id = f"{verb}-in-as-user-{NAMED_IN_BLOCK[0]}-user-{NAMED_IN_BLOCK[1]}"
        out.append(not_made(call_id, verb, KIND_NOT_DECLARED))
    return out


def calls(scenario: Scenario) -> list[Call]:
    """The transfer calls of *scenario*: a host that moves files at all.

    A host that declares no transfer backend has none. A row is left out only where its
    setup needs a fact the world lacks: another owner's file to land on needs owners; a
    path outside the mount needs a mount. Which of its
    backends each call is made on is not decided here: generation's ``row_backends`` picks
    those with a double, and lists a call with none as not run.
    """
    if not scenario.backends:
        return []
    world = scenario.build_world("base")
    made = _put_calls(scenario, world) + _get_calls(scenario)
    # A recipe says whether it has setup of its own (a seeded file, a host option, a block);
    # every transfer's answer can depend on the backend, so each is made on every backend.
    return [replace(c, setup=bool(getattr(c.run, "setup", False)), per_backend=True) for c in made]
