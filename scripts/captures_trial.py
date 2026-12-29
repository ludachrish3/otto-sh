"""Trial: check each project's captures alone, so that one failure does not hide the next."""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.refresh_docs_captures import DEFAULT_MANIFEST, read_manifest


def main() -> int:
    """Run the check once per ordered set and once per other capture; return 1 when one is red."""
    manifest = read_manifest(DEFAULT_MANIFEST)
    sets: "dict[str, list[str]]" = {}
    for cap in manifest.captures:
        if cap.labless or cap.project == "quickstart-kmod":
            continue
        key = cap.project if cap.project in manifest.ordered else cap.id
        sets.setdefault(key, []).append(cap.id)
    red = []
    for key, ids in sets.items():
        print(f"##### {key}", flush=True)
        only = [arg for cap_id in ids for arg in ("--only", cap_id)]
        command = [sys.executable, "scripts/refresh_docs_captures.py", "--check", *only]
        if subprocess.run(command, check=False).returncode:  # noqa: S603
            red.append(key)
    print(f"##### red: {red or 'none'} of {list(sets)}")
    return int(bool(red))


if __name__ == "__main__":
    sys.exit(main())
