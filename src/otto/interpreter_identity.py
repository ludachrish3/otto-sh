"""The one answer to "which interpreter is this": its build, by value.

A cache or a record that only one interpreter may reuse (bytecode, a
measurement) names the interpreter it was written under, and every site that
names one asks here. The answer is the whole of ``sys.version``: the version,
and the build that ``platform.python_version()`` and ``sys.version_info``
leave out (its date, its compiler, a free-threaded build's mark), because two
builds of one version are two interpreters to a cache.

An interpreter that cannot import otto (one ``uv`` found, outside any venv)
asks by running this file, isolated: ``python -I <this file>`` prints the
identity. So the module imports nothing but :mod:`sys`, and runs on every
Python otto supports.
"""

import sys


def interpreter_identity() -> str:
    """Return this interpreter's identity: ``sys.version`` on one line.

    Some builds spell ``sys.version`` over two lines; the identity joins its
    words with single spaces, so it can stand in a key or a line of a file.
    """
    return " ".join(sys.version.split())


if __name__ == "__main__":
    print(interpreter_identity())  # noqa: T201 -- the command's output
