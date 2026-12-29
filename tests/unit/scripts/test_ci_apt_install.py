"""Pins for scripts/ci_apt_install.sh — every CI apt install goes through it (#1598).

Two runner failures, both before any test ran: an Ubuntu mirror refused a
connection mid ``apt-get install``, and an ubuntu-26.04 runner came up whose
``apt-get update`` fetched only packages.microsoft.com, so ``gcc-11`` had no
candidate. The helper retries every fetch, restores the Ubuntu archive sources
when they are absent, and names the case it hit when it fails.

Each case runs the real script against fake ``sudo``, ``apt-get``,
``apt-cache`` and ``dpkg`` placed first on PATH. The fakes model one fact: the
Ubuntu archive is loaded exactly when ``ubuntu.sources`` exists in the
(throwaway) sources directory, as it is after ``apt-get update`` on a real
runner. The workflow half pins that no step calls apt itself.
"""

import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

_SCRIPT = CHECKOUT_ROOT / "scripts" / "ci_apt_install.sh"
_HELPER = "scripts/ci_apt_install.sh"

_FAKES = {
    "sudo": '#!/usr/bin/env bash\nexec "$@"\n',
    "dpkg": '#!/usr/bin/env bash\necho "$FAKE_ARCH"\n',
    # `timeout --kill-after=30 SECONDS apt-get ...`, without the wait: 124 for the verb that never
    # ends, or that is slow while the list still has the Azure mirror.
    "timeout": """#!/usr/bin/env bash
seconds=$2
shift 2
for a in "$@"; do
  case "$a" in update|install|--download-only) said+=" $a" ;; esac
done
echo "$seconds$said" >> "$FAKE_LIMITS"
for a in "$@"; do
  [ "$a" = "$FAKE_HANG" ] && exit 124
  [ "$a" = "$FAKE_SLOW" ] && grep -qs azure "$CI_APT_MIRRORS" && exit 124
done
exec "$@"
""",
    "apt-get": """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_LOG"
for a in "$@"; do
  case "$a" in
    update)
      grep -qs azure "$CI_APT_MIRRORS" || exit "${FAKE_UPDATE_EXIT_NEXT_MIRROR:-$FAKE_UPDATE_EXIT}"
      exit "$FAKE_UPDATE_EXIT"
      ;;
    install) exit "$FAKE_INSTALL_EXIT" ;;
  esac
done
""",
    "apt-cache": """#!/usr/bin/env bash
# A real `apt-cache policy` prints far more than a pipe buffer (64 KiB) after
# the lines the script reads, so a reader that stops early (grep -q, awk exit)
# SIGPIPEs it every time, not only when the scheduler happens to allow it.
pad() { yes '   500 http://azure.archive.ubuntu.com/ubuntu resolute/main amd64' | head -n 4000; }
loaded=; [ -e "$CI_APT_SOURCES_DIR/ubuntu.sources" ] && loaded=1
if [ "$#" -eq 1 ]; then
  [ -n "$loaded" ] && echo '     release v=26.04,o=Ubuntu,a=resolute,l=Ubuntu,c=main'
  echo '     release o=microsoft-ubuntu-resolute-prod,a=resolute,l=microsoft,c=main'
  pad
  exit 0
fi
pkg=$2
if [ -n "$loaded" ] && [[ " $FAKE_UNKNOWN " != *" $pkg "* ]]; then
  printf '%s:\\n  Installed: (none)\\n  Candidate: 1.0-1\\n' "$pkg"
else
  printf '%s:\\n  Installed: (none)\\n  Candidate: (none)\\n' "$pkg"
fi
pad
""",
}


_MICROSOFT_SOURCE = "deb https://packages.microsoft.com/ubuntu/26.04/prod resolute main\n"
_UBUNTU_SOURCE = "URIs: mirror+file:/etc/apt/apt-mirrors.txt\n"
_AZURE = "http://azure.archive.ubuntu.com/ubuntu/\tpriority:1\n"
_OTHERS = (
    "https://archive.ubuntu.com/ubuntu/\tpriority:2\n"
    "https://security.ubuntu.com/ubuntu/\tpriority:3\n"
)


def _run(
    tmp_path: Path,
    *args: str,
    archive: bool = True,
    update_exit: int = 0,
    install_exit: int = 0,
    unknown: str = "",
    arch: str = "amd64",
    ci: bool = True,
    hang: str = "",
    slow: str = "",
    mirrors: "str | None" = _AZURE + _OTHERS,
    **fakes: str,
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in _FAKES.items():
        fake = bin_dir / name
        fake.write_text(body)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    sources = tmp_path / "sources.list.d"
    sources.mkdir()
    (sources / "microsoft-prod.list").write_text(_MICROSOFT_SOURCE)
    if archive:
        (sources / "ubuntu.sources").write_text(_UBUNTU_SOURCE)
    os_release = tmp_path / "os-release"
    os_release.write_text('NAME="Ubuntu"\nVERSION_CODENAME=resolute\n')
    if mirrors is not None:
        (tmp_path / "apt-mirrors.txt").write_text(mirrors)
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "CI_APT_SOURCES_DIR": str(sources),
        "CI_APT_OS_RELEASE": str(os_release),
        "FAKE_LOG": str(tmp_path / "apt-get.log"),
        "FAKE_UPDATE_EXIT": str(update_exit),
        "FAKE_INSTALL_EXIT": str(install_exit),
        "FAKE_UNKNOWN": unknown,
        "FAKE_ARCH": arch,
        "FAKE_HANG": hang,
        "FAKE_SLOW": slow,
        "FAKE_LIMITS": str(tmp_path / "limits.log"),
        "CI_APT_MIRRORS": str(tmp_path / "apt-mirrors.txt"),
        **fakes,
    }
    if ci:
        env["CI"] = "true"
    return subprocess.run(
        ["bash", str(_SCRIPT), *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _apt_calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "apt-get.log"
    return log.read_text().splitlines() if log.exists() else []


def _limits(tmp_path: Path) -> list[str]:
    """Each download, in order: its limit in seconds, its verb and its flag."""
    return (tmp_path / "limits.log").read_text().splitlines()


def _restored(tmp_path: Path) -> str:
    return (tmp_path / "sources.list.d" / "ubuntu.sources").read_text()


def test_installs_with_retries_on_every_apt_call(tmp_path: Path) -> None:
    result = _run(tmp_path, "gcc-11", "clang", "llvm")
    assert result.returncode == 0, result.stderr
    calls = _apt_calls(tmp_path)
    assert [c.split()[-1] for c in calls[:1]] == ["update"]
    assert calls[1].endswith("install --download-only -y gcc-11 clang llvm")
    assert calls[2].endswith("install --no-download -y gcc-11 clang llvm")
    assert len(calls) == 3
    for call in calls:
        assert "-o Acquire::Retries=5" in call
        assert "-o Acquire::http::Timeout=30" in call


def test_a_package_file_is_installed_with_the_others_and_never_looked_up(tmp_path: Path) -> None:
    """No index has a candidate for a file, and the archive is not asked for one."""
    result = _run(
        tmp_path, "gcc-13", "/tmp/x/headers_1_all.deb", unknown="/tmp/x/headers_1_all.deb"
    )
    assert result.returncode == 0, result.stderr
    assert _apt_calls(tmp_path)[-1].endswith(
        "install --no-download -y gcc-13 /tmp/x/headers_1_all.deb"
    )


def test_passes_no_install_recommends_through(tmp_path: Path) -> None:
    result = _run(tmp_path, "--no-install-recommends", "make", "jq")
    assert result.returncode == 0, result.stderr
    assert _apt_calls(tmp_path)[-1].endswith(
        "install --no-download -y --no-install-recommends make jq"
    )


def test_no_packages_is_a_usage_error(tmp_path: Path) -> None:
    result = _run(tmp_path)
    assert result.returncode != 0
    assert "no packages named" in result.stderr
    assert _apt_calls(tmp_path) == []


def test_a_failed_update_names_the_mirror(tmp_path: Path) -> None:
    result = _run(tmp_path, "strace", update_exit=100)
    assert result.returncode != 0
    assert "apt-get update failed after retries" in result.stderr
    assert not any("install" in c for c in _apt_calls(tmp_path))


def test_a_failed_install_names_the_mirror(tmp_path: Path) -> None:
    """Shape (a): a mirror refuses a download mid install."""
    result = _run(tmp_path, "make", "jq", install_exit=100)
    assert result.returncode != 0
    assert "apt-get install make jq failed after retries" in result.stderr


def test_a_slow_azure_mirror_is_left_for_the_next_one(tmp_path: Path) -> None:
    """Shape (c): only the Azure line goes, and the index is read again before the download."""
    result = _run(tmp_path, "make", slow="install")
    assert result.returncode == 0, result.stderr
    assert "leaving the Azure mirror" in result.stdout
    assert (tmp_path / "apt-mirrors.txt").read_text() == _OTHERS
    assert _limits(tmp_path) == [
        "120 update",
        "120 install --download-only",
        "600 update",
        "600 install --download-only",
    ]
    assert "install --no-download" in _apt_calls(tmp_path)[-1]


def test_a_slow_index_leaves_the_azure_mirror_for_the_whole_run(tmp_path: Path) -> None:
    result = _run(tmp_path, "make", slow="update")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "apt-mirrors.txt").read_text() == _OTHERS
    assert _limits(tmp_path) == ["120 update", "600 update", "600 install --download-only"]


@pytest.mark.parametrize("verb", ["update", "install"])
def test_a_download_the_next_mirror_does_not_end_either_is_named(tmp_path: Path, verb: str) -> None:
    result = _run(tmp_path, "make", hang=verb)
    assert result.returncode != 0
    assert f"apt-get {verb} was still downloading after 600 s and was stopped" in result.stderr
    assert "failed after" not in result.stderr
    assert (tmp_path / "apt-mirrors.txt").read_text() == _OTHERS
    assert not any("--no-download" in call for call in _apt_calls(tmp_path))


@pytest.mark.parametrize(
    ("ci", "mirrors"),
    [(False, _AZURE + _OTHERS), (True, _AZURE), (True, _OTHERS), (True, None)],
    ids=["outside-ci", "azure-alone", "azure-already-left", "no-list"],
)
def test_without_an_azure_mirror_to_leave_each_download_has_the_long_limit(
    tmp_path: Path, ci: bool, mirrors: "str | None"
) -> None:
    result = _run(tmp_path, "make", hang="install", ci=ci, mirrors=mirrors)
    assert result.returncode != 0
    assert _limits(tmp_path) == ["600 update", "600 install --download-only"]
    if mirrors is not None:
        assert (tmp_path / "apt-mirrors.txt").read_text() == mirrors


def test_a_failed_index_from_the_next_mirror_is_named_as_the_update(tmp_path: Path) -> None:
    """The first update passes on the Azure mirror; the one after leaving it fails."""
    result = _run(tmp_path, "make", slow="install", FAKE_UPDATE_EXIT_NEXT_MIRROR="100")
    assert result.returncode != 0
    assert "apt-get update failed after retries" in result.stderr
    assert "apt-get install" not in result.stderr
    assert _limits(tmp_path) == ["120 update", "120 install --download-only", "600 update"]


def test_missing_ubuntu_sources_are_restored_then_updated_again(tmp_path: Path) -> None:
    """Shape (b): the update fetched only packages.microsoft.com."""
    result = _run(tmp_path, "gcc-11", "clang", "llvm", archive=False)
    assert result.returncode == 0, result.stderr
    assert "missing its Ubuntu sources" in result.stdout
    assert "packages.microsoft.com" in result.stdout, "the log lists the sources apt did have"
    restored = _restored(tmp_path)
    assert "URIs: http://archive.ubuntu.com/ubuntu/" in restored
    assert "Suites: resolute resolute-updates resolute-backports" in restored
    assert "URIs: http://security.ubuntu.com/ubuntu/" in restored
    assert "Suites: resolute-security" in restored
    assert "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg" in restored
    calls = _apt_calls(tmp_path)
    assert [c.split()[-1] for c in calls[:2]] == ["update", "update"]
    assert calls[2].endswith("install --download-only -y gcc-11 clang llvm")
    assert calls[3].endswith("install --no-download -y gcc-11 clang llvm")


def test_restored_sources_on_arm_use_the_ports_archive(tmp_path: Path) -> None:
    result = _run(tmp_path, "qemu-user-static", archive=False, arch="arm64")
    assert result.returncode == 0, result.stderr
    restored = _restored(tmp_path)
    assert "URIs: http://ports.ubuntu.com/ubuntu-ports/" in restored
    assert "archive.ubuntu.com" not in restored
    assert "security.ubuntu.com" not in restored


def test_sources_are_never_rewritten_outside_ci(tmp_path: Path) -> None:
    result = _run(tmp_path, "strace", archive=False, ci=False)
    assert result.returncode != 0
    assert "refusing to rewrite apt sources outside CI" in result.stderr
    assert not (tmp_path / "sources.list.d" / "ubuntu.sources").exists()


def test_an_unknown_package_with_the_archive_loaded_is_named(tmp_path: Path) -> None:
    result = _run(tmp_path, "strace", "no-such-pkg", unknown="no-such-pkg")
    assert result.returncode != 0
    assert (
        "no install candidate for: no-such-pkg although the Ubuntu archive is loaded"
        in result.stderr
    )
    assert _restored(tmp_path) == _UBUNTU_SOURCE, "the sources stay untouched"
    assert not any("install" in c for c in _apt_calls(tmp_path))


def test_still_no_candidate_after_restoring_is_named(tmp_path: Path) -> None:
    result = _run(tmp_path, "no-such-pkg", archive=False, unknown="no-such-pkg")
    assert result.returncode != 0
    assert (
        "after restoring them there is still no install candidate for: no-such-pkg" in result.stderr
    )
    assert not any("install" in c for c in _apt_calls(tmp_path))


# --- the workflows: one helper, no hand-rolled apt step ----------------------

_GITHUB = CHECKOUT_ROOT / ".github"
_DIRECT_APT = re.compile(r"\bapt(-get)?\s+(-\S+\s+)*(update|install)\b")
_HOSTLESS_SETUP = "./.github/actions/hostless-setup"


def _workflow_files() -> list[Path]:
    workflows = (_GITHUB / "workflows").glob("*.yml")
    actions = (_GITHUB / "actions").glob("*/action.yml")
    return sorted([*workflows, *actions])


def _steps(doc: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    if "runs" in doc:
        return [("composite", doc["runs"].get("steps", []))]
    return [(job_id, job.get("steps", [])) for job_id, job in doc.get("jobs", {}).items()]


@pytest.mark.parametrize("path", _workflow_files(), ids=lambda p: p.relative_to(_GITHUB).as_posix())
def test_no_step_calls_apt_itself(path: Path) -> None:
    doc = yaml.safe_load(path.read_text())
    for job_id, steps in _steps(doc):
        for step in steps:
            run = step.get("run", "")
            assert not _DIRECT_APT.search(run), (
                f"{job_id}: install through {_HELPER}, not apt directly:\n{run}"
            )


def test_the_helper_is_used() -> None:
    """The guard above is vacuous if the helper's call sites were renamed away."""
    text = "".join(p.read_text() for p in _workflow_files())
    assert text.count(_HELPER) >= 10


@pytest.mark.parametrize(
    "path", sorted((_GITHUB / "workflows").glob("*.yml")), ids=lambda p: p.name
)
def test_the_helper_runs_after_the_checkout(path: Path) -> None:
    doc = yaml.safe_load(path.read_text())
    for job_id, steps in _steps(doc):
        checkouts = [
            i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("actions/checkout@")
        ]
        for i, step in enumerate(steps):
            if _HELPER in step.get("run", "") or step.get("uses") == _HOSTLESS_SETUP:
                assert checkouts, f"{job_id}: step {i} needs a checkout"
                assert checkouts[0] < i, f"{job_id}: step {i} runs before the checkout"
