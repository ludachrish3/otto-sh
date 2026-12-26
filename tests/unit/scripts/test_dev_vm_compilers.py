"""Unit guard: the dev VM installs every compiler the gcov differential lane builds with.

``tests/integration/cov/test_gcov_differential.py`` builds its sample with each
gcc in its ``COMPILERS`` and fails, not skips, when one is missing. The dev VM's
provisioning installed only ``gcc-11`` and the default ``gcc``, so a dev VM (or
a Linux host set up from the same list) built from the ``Vagrantfile`` turned
coverage-bed red on every gate (#1809). The provisioner is shell inside a Ruby
heredoc, run only by hand, so this hostless guard is what keeps the list in step.
"""

import re

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.integration.cov.test_gcov_differential import COMPILERS


def _test_prerequisites() -> set[str]:
    """The packages of dev-root's ``test prerequisites`` install, as committed."""
    text = (CHECKOUT_ROOT / "Vagrantfile").read_text()
    match = re.search(
        r"apt-get install -y ([^|]*?)\s*\|\| \{ "
        r"echo \"dev-root: could not install the test prerequisites\"",
        text,
    )
    assert match, "the Vagrantfile has no dev-root test-prerequisites install"
    return set(match.group(1).replace("\\\n", " ").split())


def test_every_gcc_the_differential_lane_builds_with_is_provisioned():
    packages = _test_prerequisites()
    commands = [word.split(maxsplit=1)[0] for entry in COMPILERS for word in entry[:2] if word]
    wanted = {cmd for cmd in commands if re.fullmatch(r"g(cc|\+\+)-\d+", cmd)}
    assert wanted, "COMPILERS names no versioned gcc; the guard reads it wrong"
    assert wanted <= packages, f"not provisioned: {sorted(wanted - packages)}"
