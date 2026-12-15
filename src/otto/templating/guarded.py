"""The guarded render: the one place a render's protection, key, import policy and memo meet.

Every memoized Jsonnet render renders through here: a ``jsonnet`` lab
source's entry (:func:`~otto.labs.documents.render_outcome`) and a project's
declared list. Each caller does two things, in order:

1. :func:`guard` resolves the operation's protected-file catalog once and
   refuses a protected entry, or a catalog that refuses to render, before
   anything is read. A caller with a cache of its own calls it before that
   cache's lookup, so no hit can bypass protection.
2. :func:`render_guarded` renders under that one catalog value: it builds
   the :class:`~otto.templating.memo.RenderKey` (:func:`memo_key`) and the
   :class:`~otto.templating.imports.ImportPolicy` from it, with the import
   roots in search order, and renders through the operation's
   :class:`~otto.templating.memo.RenderMemo`, so equal keys evaluate once per
   operation.

:func:`catalog_identity` is the catalog's stable digest, for a record kept
beyond one operation.

Importing this module is light: the import policy and the renderer load
when a function runs.
"""

import hashlib
import json
from collections.abc import Callable, Hashable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..inventory.config import ProtectedPaths
    from ..inventory.view import InventoryView
    from .memo import RenderKey, RenderOutcome
    from .render import RenderResult


def guard(entry: Path, *, view: "InventoryView") -> "ProtectedPaths":
    """Return *view*'s protected-file catalog, resolved once, after refusing what never renders.

    The catalog (:attr:`~otto.inventory.InventoryView.protected`) is called
    exactly once; the value returned is the one :func:`render_guarded` must
    render under, so the refusal, the key and the import policy agree.
    Nothing is read: neither *entry* nor any file the catalog names is opened.

    Raises:
        TemplatingError: *entry* is a protected file
            (``"<entry>: a protected file is never rendered"``), or the
            catalog refuses to render
            (:attr:`~otto.inventory.ProtectedPaths.refusal`, as
            ``"<entry>: <refusal>"``).
    """
    from .errors import TemplatingError

    protected = view.protected()
    if protected.contains(entry):
        raise TemplatingError(f"{entry}: a protected file is never rendered")
    if protected.refusal is not None:
        raise TemplatingError(f"{entry}: {protected.refusal}")
    return protected


def memo_key(
    entry: Path,
    *,
    scope: Path,
    protected: "ProtectedPaths",
    import_roots: tuple[Path, ...],
    key_extra: Hashable,
) -> "RenderKey":
    """Return the memo key *entry* renders under: THE one construction of a render key.

    The :class:`~otto.templating.memo.RenderKey` holds the scope, the
    resolved entry, the import roots in search order, the caller's
    *key_extra*, the catalog value and the packaged library's digest
    (:func:`~otto.templating.imports.library_digest`).
    :func:`render_guarded` renders under it; a caller that keys something
    derived from a render (a lab source's validated read) builds the same
    key through it.

    Raises:
        TemplatingError: The packaged library is missing.
    """
    from .imports import library_digest
    from .memo import RenderKey

    return RenderKey(
        scope=scope,
        entry=entry.resolve(),
        import_roots=import_roots,
        extra=key_extra,
        protected=protected,
        library_digest=library_digest(),
    )


def render_guarded(
    entry: Path,
    *,
    scope: Path,
    protected: "ProtectedPaths",
    import_roots: tuple[Path, ...],
    view: "InventoryView",
    tla: "Callable[[], Mapping[str, object] | None]",
    key_extra: Hashable,
    on_evaluate: Callable[[], None] = lambda: None,
) -> "RenderOutcome":
    """Return how *entry* renders under *protected*: the operation's one evaluation of its key.

    *protected* is the value :func:`guard` returned; the key (:func:`memo_key`)
    and the :class:`~otto.templating.imports.ImportPolicy` are both built
    from it, with *import_roots* in search order. *scope* is the memo's
    cancellation unit (:meth:`~otto.templating.memo.RenderMemo.cancel`), the
    declaring project's root. *key_extra* is whatever else the render
    depends on.

    The render runs through *view*'s memo
    (:meth:`~otto.templating.memo.RenderMemo.get_or_render`). When this call
    really evaluates, its callback asks the operation's cancellation first,
    then builds the top-level arguments (*tla*), then calls *on_evaluate*
    just before the evaluation; on a memo hit neither runs. *on_evaluate*
    marks an evaluation attempt, not a success: the render may still fail
    after it, and its outcome says so. A key error
    (the packaged library is missing) or a refusing *protected* is the
    outcome's error, ``"<entry>: <reason>"``, and nothing is memoized.
    """
    from .errors import TemplatingError
    from .imports import ImportPolicy
    from .memo import RenderOutcome
    from .render import RenderRequest, refuse_if_cancelled, render

    try:
        key = memo_key(
            entry,
            scope=scope,
            protected=protected,
            import_roots=import_roots,
            key_extra=key_extra,
        )
        policy = ImportPolicy(roots=import_roots, protected=protected)
    except TemplatingError as e:  # the catalog refuses to render, or no packaged library
        return RenderOutcome(error=f"{entry}: {e}")

    def run() -> "RenderResult":
        refuse_if_cancelled(entry)
        arguments = tla()
        on_evaluate()
        return render(RenderRequest(entry=entry, tla=arguments, policy=policy))

    return view.render_memo.get_or_render(key, run)


def catalog_identity(protected: "ProtectedPaths") -> str:
    """Return a stable digest of *protected*: equal catalogs, equal digests, in any process.

    The sha256 of the catalog's sorted files and its refusal, so a record
    kept beyond one operation can tell the catalog it was rendered under
    from today's. The digest names no file: the paths come from table
    strings, which may be tokens.
    """
    document = {"files": sorted(str(p) for p in protected.files), "refusal": protected.refusal}
    return hashlib.sha256(json.dumps(document).encode("utf-8")).hexdigest()
