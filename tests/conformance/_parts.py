"""One item's named parts, run to the end, failed as the exact set that failed.

An item that checks several parts (a put and a get, say) runs every part
even after one fails, then raises once with a class named by the failed set.
An expected failure bounded by ``raises=parts_failed("get")`` absorbs only a
failure of the get alone: a put that also fails raises a different class,
which the mark does not absorb.
"""

from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import ClassVar


class PartsFailed(AssertionError):  # noqa: N818 - named for what failed
    """An item whose named parts failed; a subclass per set names which (:func:`parts_failed`)."""

    parts: ClassVar[frozenset[str]] = frozenset()


_CLASSES: "dict[frozenset[str], type[PartsFailed]]" = {}


def parts_failed(*names: str) -> "type[PartsFailed]":
    """The one class for the set *names*.

    Classes for different sets share only :class:`PartsFailed` as a base.
    """
    if not names:
        raise ValueError("parts_failed needs at least one part name")
    key = frozenset(names)
    found = _CLASSES.get(key)
    if found is None:
        found = type(f"PartsFailed_{'_'.join(sorted(key))}", (PartsFailed,), {"parts": key})
        found.__module__ = __name__
        _CLASSES[key] = found
    return found


NOT_THE_KNOWN = " (failed, but not with the known refusal)"
"""Ends the name of a part a known defect fails, where it failed in another way than the
defect does: a name no expected failure holds. THE ONE WORDING."""


@dataclass(frozen=True)
class KnownFailure:
    """A known product defect that fails one item on one cell, and how: any other failure of that
    item stays a failure.

    Never declared on a whole cell: a defect that breaks one item leaves the control beside it
    passing, so marking every item drawn there would mark the control too.
    """

    reason: str
    """The defect, naming its issue, as the expected failure is reported."""

    raises: "type[PartsFailed]"
    """The failure of exactly the parts the defect fails."""

    hides: "frozenset[str]" = frozenset()
    """The parts that cannot be asked once it has failed."""


class Parts:
    """Runs named parts of one item, keeps going after an AssertionError, raises once at the end.

    *owed* are the parts the item's module lists for it (its ``asked_parts``), which a known
    failure is declared from: a part that is not listed is refused, and so is an item that ends
    with a listed one not asked, but for those a failed part left nothing to ask
    (:meth:`leave`).

    *known* is the failure the item is expected to end with, for an item that leaves parts
    unasked: where that failure happens, exactly the parts it hides were left.
    """

    def __init__(
        self,
        label: str,
        owed: "Iterable[str] | None" = None,
        known: "KnownFailure | None" = None,
    ) -> None:
        self._label = label
        self._known = known
        self._failures: "dict[str, str]" = {}
        self._owed = None if owed is None else tuple(owed)
        self.asked: "list[str]" = []
        """Every part run, by its own name, in order."""
        self._left: "set[str]" = set()

    def bounded(self, name: str, known: bool = True) -> AbstractContextManager[None]:
        """Runs the block as part *name*; an AssertionError is kept, anything else propagates.
        A name used twice keeps both messages under the one part.

        Where a known defect fails that part, *known* says whether what was seen has the
        defect's own shape: where it has not, a failure is kept under another name
        (:data:`NOT_THE_KNOWN`), so no expected failure absorbs it. THE ONE SPELLING of that
        bound."""
        if self._owed is not None and name not in self._owed:
            raise AssertionError(
                f"{self._label}: asks {name!r}, which its module does not list: {self._owed}"
            )
        self.asked.append(name)
        return self._kept(name if known else name + NOT_THE_KNOWN)

    def leave(self, *names: str, after: "Iterable[str]") -> None:
        """Say that *names* cannot be asked, because one of *after*, the parts they are read
        from, failed. Where none of those did, that is a fault of the item."""
        after = tuple(after)
        if not any(one in self._failures or one + NOT_THE_KNOWN in self._failures for one in after):
            raise AssertionError(f"{self._label}: {names} left unasked, and none of {after} failed")
        self._left.update(names)

    @contextmanager
    def _kept(self, name: str) -> Iterator[None]:
        try:
            yield
        except AssertionError as failure:
            earlier = self._failures.get(name)
            self._failures[name] = f"{earlier}\n{failure}" if earlier else str(failure)

    @property
    def failed(self) -> bool:
        """Whether any part has failed so far."""
        return bool(self._failures)

    def finish(self) -> None:
        """Returns when no part failed and every listed one was asked; else raises the failed
        set's class with every message, or, where a listed part was neither asked nor left
        (:meth:`leave`), or the known failure left others unasked than it hides, a plain
        failure, which no expected failure absorbs."""
        lines = [f"[{name}] {text}" for name, text in self._failures.items()]
        unasked = [n for n in self._owed or () if n not in self.asked and n not in self._left]
        if unasked:
            raise AssertionError(
                "\n".join([f"{self._label}: ended without asking {unasked}", *lines])
            )
        known = self._known
        as_known = known is not None and self._failures.keys() == known.raises.parts
        if as_known and self._left != known.hides:
            raise AssertionError(
                f"{self._label}: the known failure left {sorted(self._left)} unasked, and is "
                f"said to hide {sorted(known.hides)}"
            )
        if self._failures:
            head = f"{self._label}: {len(self._failures)} part(s) failed"
            left = [f"not asked after that: {sorted(self._left)}"] if self._left else []
            raise parts_failed(*self._failures)("\n".join([head, *lines, *left]))


def passes(judge: "Callable[[], object]") -> bool:
    """Whether *judge* passes: THE ONE READING of a judge as a yes or no."""
    try:
        judge()
    except AssertionError:
        return False
    return True


async def refusal_of_judge(
    judging: "Awaitable[object] | Callable[[], object]",
) -> "str | None":
    """What the judge *judging* refuses with, or ``None`` where it passes.

    One to await, or one to call, whose answer is awaited if it can be. A control reads the
    words, not only that there are some: a judge that fails for another reason proves nothing.
    """
    try:
        judged = judging() if callable(judging) else judging
        if isinstance(judged, Awaitable):
            await judged
    except AssertionError as refused:
        return str(refused)
    return None


async def assert_refused_because(
    judging: "Awaitable[object] | Callable[[], object]", because: str, label: str
) -> None:
    """The judge *judging* refuses, and its words hold *because*: THE ONE PROOF a control makes
    of a judge, so that one which stopped looking, or fails on everything, fails the control."""
    why = await refusal_of_judge(judging)
    if because not in (why or ""):
        raise AssertionError(
            f"{label}: the judge should have refused this with {because!r}; it said {why!r}"
        )
