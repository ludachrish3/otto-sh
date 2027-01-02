"""Ask the releases of the old-kernel guests for every file that is pinned, and name each problem.

The guests, their build trees and what they and their modules are built with are assets of GitHub
releases, each pinned by sha256 in ``tests/_fixtures/kmodcov_guest_pins.json``. A published release
is never edited, but nothing stops somebody from doing it, and a job that has its files from the
Actions cache would not notice. This asks GitHub itself: for every release the pins name, which
files it holds and the sha256 of each, as GitHub states it. Nothing is downloaded and nothing
comes from a cache.

Run it as ``python -m scripts.audit_kmodcov_releases`` with a ``GH_TOKEN`` that may read the
project's contents. It fails when a pinned file is missing, has another sha256 or has none stated,
or when a release cannot be read, and it names every one of them, not only the first. A call that
GitHub did not answer is made again a few times first. A file that no pin names is no problem.

It sees the releases alone. What the image of the 2.6.32 column pulls from elsewhere (its Ubuntu
12.04 base and the old-releases packages) is not in them.
"""

import re
import sys

from scripts.local_gate_status import gh_api, gh_rows
from tests._fixtures.kmodcov_guests import REPOSITORY, ask_again, pinned_releases


def _unanswered(exc: Exception) -> bool:
    """Whether *exc* is a call GitHub did not answer. A 4xx, which gh writes out, is an answer."""
    return isinstance(exc, OSError) and not re.search(r"\bHTTP 4\d\d\b", str(exc))


def held(release: str) -> "dict[str, str]":
    """Return the files of *release*: each name, and its sha256 or empty when none is stated.

    Raises:
        OSError: GitHub did not answer, or has no published release of that name.
    """
    base = f"repos/{REPOSITORY}/releases"
    number = ask_again(lambda: gh_api(f"{base}/tags/{release}", ".id"), _unanswered).strip()
    # By the release's number, whose listing can be asked for page by page: the release itself
    # may list only some of its files.
    listing = f"{base}/{number}/assets?per_page=100"
    files = ask_again(lambda: gh_rows(gh_api, listing, ".[] | {name, digest}"), _unanswered)
    return {f["name"]: (f["digest"] or "").removeprefix("sha256:") for f in files}


def problems(release: str, pins: "dict[str, str]") -> "list[str]":
    """Return what is wrong with *release* as the home of the files of *pins*, one line each."""
    try:
        files = held(release)
    except OSError as exc:
        return [f"{release}: cannot be read: {exc}"]
    found: "list[str]" = []
    for name, pin in pins.items():
        if name not in files:
            found.append(f"{release}: {name} is missing (pinned sha256 {pin})")
        elif not files[name]:
            found.append(f"{release}: {name} has no digest from GitHub (pinned sha256 {pin})")
        elif files[name] != pin:
            found.append(f"{release}: {name} has sha256 {files[name]}, pinned {pin}")
    return found


def main() -> int:
    """Judge every release the pins name; return the exit status."""
    found: "list[str]" = []
    for release, pins in pinned_releases().items():
        mine = problems(release, pins)
        found += mine
        print(f"{release}: {len(pins)} pinned files, {len(mine)} problems")
    if found:
        print("\n".join(found), file=sys.stderr)
        print(
            "A published release is never edited: find out what changed it. Do not pin it again.",
            file=sys.stderr,
        )
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
