"""The host-sources page's lead examples are the shapes otto reads.

The page leads with a user-level lab source (``~/.otto/settings.toml``) and a
project that references it by ``key``: the first ``toml`` block must validate
as the user file's ``[lab]`` table, the second must compile as a project's
settings holding the reference.
"""

import re
from pathlib import Path

import tomli

from otto.labs.sources import LabSourceReference, compile_lab_sources
from otto.models.settings import LabConfigSpec, UserLabConfigSpec
from tests._fixtures.paths import CHECKOUT_ROOT

PAGE = CHECKOUT_ROOT / "docs" / "configuration" / "host-sources.md"


def _toml_blocks() -> list[str]:
    return re.findall(r"^```toml\n(.*?)^```", PAGE.read_text(), flags=re.DOTALL | re.MULTILINE)


def test_host_sources_lead_examples_validate() -> None:
    user, project = _toml_blocks()[:2]
    table = UserLabConfigSpec.model_validate(tomli.loads(user)["lab"])
    assert [s.name for s in table.sources] == ["site-labs"]
    data = tomli.loads(project)
    declared = compile_lab_sources(
        LabConfigSpec.model_validate(data["lab"]), project_name=data["name"], root=Path("/p")
    )
    assert [type(s) for s in declared] == [LabSourceReference]
    assert declared[0].key == "site-labs"
