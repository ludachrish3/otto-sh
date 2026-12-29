#!/usr/bin/env bash
# Install apt packages in a CI job: the ONE place every workflow step that
# needs a package goes through (issue #1598). Usage:
#
#   scripts/ci_apt_install.sh [--no-install-recommends] PACKAGE...
#
# A PACKAGE that is an absolute path is a package file the step already has; it is installed as it
# is, in the same call, and only its dependencies come from the archive.
#
# A step that may already have the tool keeps its own `command -v X ||` in
# front of the call; this script always installs what it is given.
#
# Two runner failures, both before any test ran, are why this exists:
#
# (a) An Ubuntu mirror refused connections mid `apt-get install` (the
#     dashboard-e2e job's make/jq step). apt fetches each file once by
#     default, so one refused connection failed the job. Every apt call here
#     retries each fetch (Acquire::Retries) and gives up on a dead mirror
#     after a bounded wait instead of hanging.
#
# (b) An ubuntu-26.04 runner came up whose `apt-get update` fetched only
#     packages.microsoft.com: the Ubuntu archive sources were absent, so
#     `apt-get install gcc-11 clang llvm` failed "Unable to locate package"
#     (tests_hostless_e2e-3.10, run 48518277029). After the update, when a
#     requested package has no candidate AND no index from the Ubuntu archive
#     is loaded, this says so, writes the distribution's default deb822
#     sources for the runner's codename, and updates again.
#
# (c) GitHub's Azure mirror, the first in the runner's list, sent 40 to 110 kB/s,
#     so an install took from ten minutes to more than half an hour (#2412).
#     apt leaves a mirror that fails, never one that is slow, and
#     Acquire::http::Timeout ends only a silent connection. A download from it
#     that is not done within a short limit is stopped, the Azure mirror leaves
#     the list, and the download goes on from the next one.
#
# Every failure names which case it hit, so the job log says whether the
# mirror, the sources or the package list is at fault.
set -euo pipefail

me=ci_apt_install
sources_dir=${CI_APT_SOURCES_DIR:-/etc/apt/sources.list.d}
os_release=${CI_APT_OS_RELEASE:-/etc/os-release}
mirrors=${CI_APT_MIRRORS:-/etc/apt/apt-mirrors.txt}

die() {
  echo "::error::${me}: $*" >&2
  exit 1
}

install_flags=(-y)
packages=()
for arg in "$@"; do
  case "$arg" in
    --no-install-recommends) install_flags+=("$arg") ;;
    -*) die "unknown option ${arg}" ;;
    *) packages+=("$arg") ;;
  esac
done
((${#packages[@]})) || die "no packages named (usage: $0 [--no-install-recommends] PACKAGE...)"

# The Playwright container jobs run as root with no sudo; the runner VMs run
# as a user with passwordless sudo.
sudo=()
[[ $(id -u) -eq 0 ]] || sudo=(sudo)

# Retry each fetch, bound how long a silent mirror may stall one, and wait for
# an image's own apt run (unattended-upgrades) rather than failing on its lock.
apt_opts=(
  -o Acquire::Retries=5
  -o Acquire::http::Timeout=30
  -o Acquire::https::Timeout=30
  -o DPkg::Lock::Timeout=120
)

# The seconds a download may take: while the Azure mirror can still be left, and otherwise.
azure_limit=120
limit=600
azure="^http://azure\.archive\.ubuntu\.com/"

# download SECONDS VERB ARG...: one apt-get call that only downloads, stopped (124) after SECONDS,
# killed (137) if it is still there 30 s later.
download() {
  "${sudo[@]}" timeout --kill-after=30 "$1" apt-get "${apt_opts[@]}" "${@:2}"
}

# True when the runner's list has the Azure mirror and another one to go on with. Leaving it writes
# a system path: never on a developer's machine.
can_leave_azure() {
  [[ "${CI:-}" == "true" ]] || return 1
  grep -qs "$azure" "$mirrors" || return 1
  (($(grep "^http" "$mirrors" | grep -vc "$azure") > 0))
}

# fetch VERB ARG...: download, from the next mirror when the Azure one is too slow.
fetch() {
  local status=0
  if can_leave_azure; then
    download "$azure_limit" "$@" || status=$?
    if ((status == 124)); then
      echo "::notice::${me}: apt-get $1 was not done after ${azure_limit} s: leaving the Azure mirror"
      "${sudo[@]}" sed -i "\\|${azure}|d" "$mirrors" || die "cannot take the Azure mirror off ${mirrors}"
      # Another mirror may hold other versions than the index says, so the index comes first.
      [[ "$1" == update ]] || update
      fetch "$@"
      return
    fi
  else
    download "$limit" "$@" || status=$?
  fi
  ((status != 124)) ||
    die "apt-get $1 was still downloading after ${limit} s and was stopped (the last lines above say from where)"
  ((status != 137)) || die "apt-get $1 was killed: by its time limit, or by the system"
  return "$status"
}

update() {
  fetch update ||
    die "apt-get update failed after retries: an apt mirror refused or dropped the connection (see the Err: lines above)"
}

# apt-cache's output is read whole into a variable, never piped into a reader
# that stops early (grep -q, awk's exit): under pipefail the writer's SIGPIPE
# would fail the pipeline whenever its output outgrew the pipe buffer.
policy() {
  apt-cache policy "$@" 2>/dev/null || true
}

# The requested packages apt has no install candidate for.
without_candidate() {
  local pkg candidate
  for pkg in "${packages[@]}"; do
    [[ "$pkg" != /* ]] || continue
    candidate=$(awk '/Candidate:/ && !c {c = $2} END {print c}' <<<"$(policy "$pkg")")
    [[ -n "$candidate" && "$candidate" != "(none)" ]] || echo "$pkg"
  done
}

# True when apt has loaded at least one index the Ubuntu archive published.
ubuntu_archive_loaded() {
  [[ "$(policy)" == *"o=Ubuntu,"* ]]
}

# Write the distribution's default deb822 sources for this runner's codename.
restore_ubuntu_sources() {
  local codename arch archive security
  # This writes system paths: never on a developer's machine.
  [[ "${CI:-}" == "true" ]] || die "the Ubuntu archive sources are missing; refusing to rewrite apt sources outside CI (CI != 'true')"
  codename=$(sed -n -E '/^(VERSION|UBUNTU)_CODENAME="?[a-z]+"?$/{s/^[A-Z_]+="?([a-z]+)"?$/\1/p;q}' "$os_release")
  [[ -n "$codename" ]] || die "the Ubuntu archive sources are missing and ${os_release} names no codename to restore them for"
  arch=$(dpkg --print-architecture)
  if [[ "$arch" == amd64 || "$arch" == i386 ]]; then
    archive=http://archive.ubuntu.com/ubuntu/
    security=http://security.ubuntu.com/ubuntu/
  else
    archive=http://ports.ubuntu.com/ubuntu-ports/
    security=$archive
  fi
  echo "${me}: restoring ${sources_dir}/ubuntu.sources for ${codename} (${arch}) from ${archive}"
  "${sudo[@]}" tee "${sources_dir}/ubuntu.sources" >/dev/null <<EOF
Types: deb
URIs: ${archive}
Suites: ${codename} ${codename}-updates ${codename}-backports
Components: main restricted universe multiverse
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg

Types: deb
URIs: ${security}
Suites: ${codename}-security
Components: main restricted universe multiverse
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg
EOF
}

update
mapfile -t missing < <(without_candidate)
if ((${#missing[@]})); then
  if ubuntu_archive_loaded; then
    die "no install candidate for: ${missing[*]} although the Ubuntu archive is loaded: the package name is wrong or this release dropped it"
  fi
  echo "${me}: no install candidate for: ${missing[*]}, and apt loaded no index from the Ubuntu archive: this runner's image is missing its Ubuntu sources. apt sources found:"
  grep -rhs -E '^(deb |URIs:)' /etc/apt/sources.list "$sources_dir" || echo "  (none)"
  restore_ubuntu_sources
  update
  mapfile -t missing < <(without_candidate)
  ((${#missing[@]} == 0)) ||
    die "the Ubuntu archive sources were missing; after restoring them there is still no install candidate for: ${missing[*]}"
fi

# Downloaded first, under the limit; then installed without one, because dpkg must not be stopped
# while it configures a package.
fetch install --download-only "${install_flags[@]}" "${packages[@]}" ||
  die "apt-get install ${packages[*]} failed after retries: an apt mirror refused or dropped a download (see the Err: lines above)"
"${sudo[@]}" apt-get "${apt_opts[@]}" install --no-download "${install_flags[@]}" "${packages[@]}" ||
  die "apt-get install ${packages[*]} failed after its packages were downloaded (see the lines above)"
