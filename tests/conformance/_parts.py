"""One item's named parts, run to the end, failed as the exact set that failed.

An item that checks several parts (a put and a get, say) runs every part
even after one fails, then raises once with a class named by the failed set.
An expected failure bounded by ``raises=parts_failed("get")`` absorbs only a
failure of the get alone: a put that also fails raises a different class,
which the mark does not absorb.
"""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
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


class Parts:
    """Runs named parts of one item, keeps going after an AssertionError, raises once at the end."""

    def __init__(self, label: str) -> None:
        self._label = label
        self._failures: "dict[str, str]" = {}
        self.asked: "list[str]" = []
        """Every part run by :meth:`bounded`, by its own name, in order."""

    def bounded(self, name: str, known: bool = True) -> AbstractContextManager[None]:
        """Runs the block as part *name*. Where a known defect fails that part, *known* says
        whether what was seen has the defect's own shape: where it has not, a failure is
        kept under another name (:data:`NOT_THE_KNOWN`), so no expected failure absorbs
        it. THE ONE SPELLING of that bound."""
        self.asked.append(name)
        return self.part(name if known else name + NOT_THE_KNOWN)

    @contextmanager
    def part(self, name: str) -> Iterator[None]:
        """Runs the block as part *name*; an AssertionError is kept, anything else propagates.

        A name used twice keeps both messages under the one part.
        """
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
        """Returns when no part failed; else raises the failed set's class with every message."""
        if not self._failures:
            return
        lines = [f"{self._label}: {len(self._failures)} part(s) failed"]
        lines += [f"[{name}] {text}" for name, text in self._failures.items()]
        raise parts_failed(*self._failures)("\n".join(lines))


def passes(judge: "Callable[[], object]") -> bool:
    """Whether *judge* passes: THE ONE READING of a judge as a yes or no."""
    try:
        judge()
    except AssertionError:
        return False
    return True
