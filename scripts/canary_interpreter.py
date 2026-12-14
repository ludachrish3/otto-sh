#!/usr/bin/env python3
"""Print the newest CPython release of the canary minor worth climbing, or nothing.

nightly's ``python-canary`` job tracks the next Python from its first release
candidate: it climbs its rungs once uv lists a release candidate or a final
release of that minor to download, never on an alpha or a beta (their
breakage is upstream's to settle, and the ecosystem's wheels do not follow
them). Until then the job stays dormant and green, and says so in its
summary. This is the one place that decides "a release worth climbing": it
reads uv's own list of downloadable interpreters (``uv python list
--only-downloads``, the list bundled with uv, so no network) and keeps the
newest default CPython build of the minor that is a candidate or a final.

The decision only says whether to climb. Once such a release is listed,
installing it is the job's next step, and a failure there is red: a missing
download is never read as "not released yet".

Usage: python -m scripts.canary_interpreter MINOR
       (prints e.g. ``3.16.0rc1``, or nothing while only alphas and betas of
       3.16 are listed; exits non-zero if uv cannot list the downloads at all)
"""

import json
import subprocess
import sys

from packaging.version import InvalidVersion, Version

USAGE = "usage: python -m scripts.canary_interpreter MINOR"


def climbable_release(listing: str, minor: str) -> "str | None":
    """Return the newest CPython *minor* candidate or final in uv's JSON *listing*, or ``None``."""
    wanted = tuple(int(part) for part in minor.split("."))
    found = []
    for entry in json.loads(listing):
        if entry.get("implementation") != "cpython" or entry.get("variant", "default") != "default":
            continue
        try:
            version = Version(entry["version"])
        except (KeyError, InvalidVersion):
            continue
        early = version.dev is not None or (version.pre is not None and version.pre[0] != "rc")
        if version.release[:2] == wanted and not early:
            found.append(version)
    return str(max(found)) if found else None


def list_downloads(minor: str) -> str:
    """Return uv's JSON list of every downloadable interpreter of *minor*."""
    argv = ["uv", "python", "list", minor, "--only-downloads", "--all-versions"]
    argv += ["--output-format", "json"]
    return subprocess.run(  # noqa: S603 -- fixed argv; the minor is the caller's
        argv, capture_output=True, text=True, check=True
    ).stdout


def main(argv: "list[str]") -> int:
    """Print the release worth climbing, if any; return 2 on a usage error."""
    if len(argv) != 1 or argv[0].count(".") != 1:
        print(USAGE, file=sys.stderr)
        return 2
    release = climbable_release(list_downloads(argv[0]), argv[0])
    if release is not None:
        print(release)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
