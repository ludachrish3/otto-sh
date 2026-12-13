"""A YAML file the tests read (a GitHub workflow, a local action), parsed once per text per session.

``ci.yml`` and ``nightly.yml`` take 60-70 ms each to parse, and several test modules
parse every workflow file again for each test that asks (#1988: about 9 CPU-seconds of
a unit run, most of it the same few texts). :func:`load` reads the file every time and
parses a text the session has not seen; the session's parse is kept by
:func:`tests._fixtures.session_memo.per_session` under the text's digest, so an edited
file is parsed again, and every caller gets its own deep copy (half a millisecond for
``ci.yml``), so no test can change what the next one reads.
"""

import copy
import hashlib
from pathlib import Path
from typing import Any

import yaml

from tests._fixtures.session_memo import per_session


def load(path: Path, basetemp: "Path | None") -> Any:
    """*path* as ``yaml.safe_load`` gives it, a copy of the session's one parse of its text.

    *basetemp* names the session (``tmp_path_factory.getbasetemp()``). ``None`` is for
    a module-level read at collection, before the session has one: the text is parsed
    and nothing is kept.
    """
    text = path.read_text(encoding="utf-8")
    if basetemp is None:
        return yaml.safe_load(text)
    digest = hashlib.blake2b(text.encode(), digest_size=20).hexdigest()
    parsed = per_session(f"workflow_yaml:{digest}", basetemp, lambda: yaml.safe_load(text))
    return copy.deepcopy(parsed)
