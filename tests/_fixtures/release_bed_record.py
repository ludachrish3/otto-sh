"""What ``release_bed.py start`` and ``wait`` leave in the release record, without GitHub.

A stand-in for the two verbs in a test that runs the real ``release_record.py`` (the release's
landing tail): ``start`` stores a run id for the pid's pending record, ``wait`` stores the
checkout's HEAD as the judged commit, as the real verbs do once GitHub's lanes are green.
``check`` changes nothing. Run from the repository the release runs in, as
``python -m tests._fixtures.release_bed_record`` with the checkout on ``PYTHONPATH``.
"""

import sys
from pathlib import Path

from scripts import release_record
from scripts.gate_stamp_common import _git


def main(argv: "list[str]") -> int:
    verb, rest = argv[0], argv[1:]
    root = Path.cwd()
    if verb == "start":
        pid = int(rest[rest.index("--pid") + 1])
        release_record.set_bed_run(root, release_record.identity(pid), "1")
    elif verb == "wait":
        head = _git(root, "rev-parse", "HEAD").strip()
        record = release_record.read(root)
        assert record is not None
        assert record.bed_run is not None
        release_record.set_bed_head(root, record.run, record.bed_run, head, "7")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
