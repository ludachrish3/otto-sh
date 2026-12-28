"""Which kernel the kernel-module fixture targets: ``KDIR``'s when set, else the running one.

The module is loaded into the lab's guests. On the dev VM the running kernel is the guests',
so it is the default; a dev box whose own kernel differs sets ``KDIR`` to the guests' headers,
and every site that builds or checks the module must then agree on that tree and its release
(#1812). ``tests/project5/kmod/build.sh`` applies the same rule.
"""

import os
from pathlib import Path

from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov._project5_build import target_kernel_kdir, target_kernel_release


def _headers(root: Path, release: str) -> Path:
    tree = root / release / "build"
    (tree / "include" / "config").mkdir(parents=True)
    (tree / "include" / "config" / "kernel.release").write_text(release + "\n")
    return tree


def test_kdir_names_the_tree_and_its_release(tmp_path, monkeypatch):
    tree = _headers(tmp_path, "6.8.0-86-generic")
    monkeypatch.setenv("KDIR", str(tree))
    assert target_kernel_kdir() == tree
    assert target_kernel_release() == "6.8.0-86-generic"


def test_without_kdir_the_running_kernel_is_the_target(monkeypatch):
    monkeypatch.delenv("KDIR", raising=False)
    release = os.uname().release
    assert target_kernel_kdir() == Path("/lib/modules") / release / "build"
    assert target_kernel_release() == release


def test_build_sh_reads_kdir_by_the_same_rule():
    """kmod/build.sh takes KDIR's release from the same file, so the two cannot diverge."""
    script = (CHECKOUT_ROOT / "tests" / "project5" / "kmod" / "build.sh").read_text()
    assert 'RELEASE="${1:-$(cat "$KDIR/include/config/kernel.release")}"' in script
    assert 'RELEASE="${1:-$(uname -r)}"' in script
