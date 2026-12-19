"""What the sub-cache builders share with the CLI's walks: the candidates the cache describes.

The section registry this file once pinned is gone (the completion sub-caches,
``otto.subcache``, replaced its digests and taint); the case left is about the
payloads the builders collect, which every reader shares.
"""

from otto.cli.main import _completion_collectors
from otto.config.completion_cache import projects_payload, registered_names
from otto.pre_lab_scope import known_names, normalize


def test_every_candidate_names_a_project_the_cache_describes_or_none(scope_world):
    projects = scope_world.projects
    registered = registered_names(_completion_collectors(projects))
    known = known_names(r["name"] for r in projects_payload(projects)["project_scopes"])
    owners = [use["project"] for use in registered["option_candidates"]["uses"]]
    assert any(owner is not None for owner in owners)
    assert all(owner is None or normalize(owner) in known for owner in owners)
