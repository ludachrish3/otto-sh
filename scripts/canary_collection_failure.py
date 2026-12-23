"""Say whether the canary's failed collection failed only for the missing Jsonnet binding.

Nightly's next-Python canary expects its climb to stop at rung 3 until gojsonnet
publishes a wheel for that Python, because rung 4 (the hostless suite's
collection) renders a Jsonnet lab and otto raises its "no binding" error. A
stop at rung 3 for any other reason is a regression the ratchet would hide, so
the log must hold that error and no other collection failure.

Usage: python -m scripts.canary_collection_failure <rung4.log>

Exits 0 for the expected stop, 1 with the reason printed otherwise, 2 for a
usage error.
"""

import re
import sys
from pathlib import Path

from otto.templating.binding import NO_BINDING_PREFIX

# The lines on which pytest names a failure: the last line of a traceback
# (``E   pkg.SomeError: text``), its short summary (``ERROR path - ...``) and its own crash.
_FAILURE = re.compile(r"^(?:E   (?:\w+\.)*[A-Z]\w*(?::|$)|ERROR\b|INTERNALERROR>).*", re.MULTILINE)


def unexpected(log: Path) -> "str | None":
    """Return why *log* is not the "no binding" stop alone, or ``None`` when it is.

    otto's error reaches the log inside the lab loader's, so a failure is known by the
    product's text in its line, not by its exception type.
    """
    failures = [found.group(0) for found in _FAILURE.finditer(log.read_text(errors="replace"))]
    if not failures:
        return f"{log} names no failure"
    others = [line for line in failures if NO_BINDING_PREFIX not in line]
    if others:
        return f"{log} holds a failure that is not the missing binding: {others[0]}"
    return None


def main(argv: "list[str]") -> int:
    """Check the log named in *argv*; print the reason and return 1 when it is unexpected."""
    if len(argv) != 1:
        print("usage: python -m scripts.canary_collection_failure <rung4.log>", file=sys.stderr)
        return 2
    problem = unexpected(Path(argv[0]))
    if problem is not None:
        print(problem)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
