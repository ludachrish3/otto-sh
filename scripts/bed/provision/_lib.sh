# shellcheck shell=bash
# What every script of this directory shares; sourced, never run.
#
# A script is `<script> install|start [host]`, run as root, and can be run again; a role
# that installs packages also answers `packages`:
#
#   packages installs the role's packages and nothing else; it needs no host and no systemd.
#            `install` begins with the same call, so the packages are stated once. An image
#            build runs it for every script, so that a container boots with them in place
#            and `install` at boot finds nothing to fetch.
#   install  needs no running systemd. It installs packages, writes files and enables
#            units with `systemctl enable` alone, and it starts and restarts nothing, so
#            an image build can run it.
#   start    needs systemd. It loads what `install` changed and starts what the host runs.
#
# A run that changes nothing writes no file and restarts no unit. A file that did change
# leaves a mark in BED_STATE, and the next `start` restarts just that unit (or reloads
# systemd, when a unit file changed); a unit with no mark is only started, which does
# nothing to one that is running. The marks live in /run, so a boot clears them, and a
# unit that was not running then starts from the files as they are.
#
# What the host or the image supplies before any script runs: the `vagrant` login with its passwordless sudo (the login otto
# authenticates as, and the one Vagrant itself needs), and root. A script that finds
# one missing says which and stops. The `test` login, the `nocred` account, the
# packages and every file below are made here.
#
# A command that fails stops the script (`set -e`): the first failure ends the host's
# provisioning, naming the command, where an older text carried on past it.
#
# BED_SYSROOT is a prefix for every file the scripts read or write, empty on a host: the unit
# tests point it at a scratch directory and stub the commands, so the real scripts run
# without root. A pipe from a command into `grep -q` or `head` is never written here: under
# pipefail the reader can exit first and the writer dies of SIGPIPE, so the pipeline fails at
# random. Capture the output in a variable, then test it.
#
# Nothing here sets net.ipv4.ip_forward, and nothing relies on a service starting when its
# package installs: a container starts with forwarding off, so that Docker sets its own
# firewall policy when it turns forwarding on, and Ubuntu's image has /usr/sbin/policy-rc.d,
# which keeps packages from starting services. Every start is explicit, in `start`.

BED_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
BED_SYSROOT=${BED_SYSROOT:-}
BED_STATE=$BED_SYSROOT/run/otto-bed-provision
BED_HOST=
export DEBIAN_FRONTEND=noninteractive

bed_fail() {
    echo "$(basename "$0"): $*" >&2
    exit 1
}

# bed_apt_install PACKAGE...: install the ones that are missing, from fresh package lists: a
# mirror drops a package's old version, so the lists of a VM that was last provisioned months ago
# name files that are gone. force-conf*: a conffile we
# overwrite (/etc/ser2net.yaml) would otherwise stop a later package upgrade at dpkg's
# prompt, which DEBIAN_FRONTEND does not cover, and abort the provision. Lock::Timeout: a
# freshly booted base box runs its own apt job (unattended upgrades) for a while, and an
# install that meets that lock waits for it, up to ten minutes, rather than failing.
bed_apt_install() {
    local missing=() pkg status
    for pkg in "$@"; do
        # shellcheck disable=SC2016 # ${Status} is dpkg-query's field, not the shell's
        status=$(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null || true)
        [ "$status" = "install ok installed" ] || missing+=("$pkg")
    done
    if [ "${#missing[@]}" -gt 0 ]; then
        apt-get -o DPkg::Lock::Timeout=600 update
        apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold \
            -o DPkg::Lock::Timeout=600 install "${missing[@]}"
    fi
}

# bed_get DOTTED.PATH: one value of scripts/bed/hosts.json (a list, one element a line). Callers
# capture its output, so it installs nothing: base.sh and bed_need_host put
# python3 there first.
bed_get() {
    python3 "$BED_ROOT/scripts/bed/hosts.py" get "$1"
}

# bed_mark NAME...: a unit (or `daemon-reload`) has to take a changed file into use.
bed_mark() {
    mkdir -p "$BED_STATE"
    local name
    for name in "$@"; do
        : >"$BED_STATE/$name"
    done
}

# bed_put PATH MODE [MARK...]: write stdin to PATH, only when its text or mode differs, and
# leave the marks when it did. The new file is made beside PATH and moved over it, so a reader
# (sudo, systemd) never sees a missing or half-written file; its name holds a dot, which sudo's
# include directory and systemd both skip.
bed_put() {
    local path=$BED_SYSROOT$1 mode=$2 tmp
    shift 2
    tmp=$(mktemp "$path.XXXXXX")
    cat >"$tmp"
    if [ -f "$path" ] && cmp -s "$tmp" "$path" && [ "$(stat -c %a "$path")" = "${mode#0}" ]; then
        rm -f "$tmp"
        return 0
    fi
    chmod "$mode" "$tmp"
    mv "$tmp" "$path"
    if [ "$#" -gt 0 ]; then
        bed_mark "$@"
    fi
}

# bed_append_line FILE PATTERN LINE [MARK...]: add LINE to FILE unless a line matches PATTERN
# (a grep expression), and leave the marks when it did.
bed_append_line() {
    local file=$BED_SYSROOT$1 pattern=$2 line=$3
    shift 3
    if ! grep -q "$pattern" "$file"; then
        echo "$line" >>"$file"
        if [ "$#" -gt 0 ]; then
            bed_mark "$@"
        fi
    fi
}

# bed_password USER PASSWORD: set it unless it already is that (chpasswd would write a new
# hash, and so a new /etc/shadow, on every run).
bed_password() {
    local entry hash
    entry=$(getent shadow "$1") || bed_fail "the login $1 does not exist; it is the image's to supply"
    hash=$(cut -d: -f2 <<<"$entry")
    if [ -n "$hash" ] &&
        [ "$(perl -e 'print crypt($ARGV[0], $ARGV[1])' "$2" "$hash")" = "$hash" ]; then
        return 0
    fi
    echo "$1:$2" | chpasswd
}

# bed_lock_password USER: no password lets USER in. Locked unless it already is (passwd would
# write a new /etc/shadow on every run).
bed_lock_password() {
    local entry
    entry=$(getent shadow "$1") || bed_fail "the login $1 does not exist"
    case "$(cut -d: -f2 <<<"$entry")" in
    '!'* | '*'*) ;;
    *) passwd -l "$1" ;;
    esac
}

# bed_enable UNIT...: enable the ones that are not.
bed_enable() {
    local unit
    for unit in "$@"; do
        systemctl is-enabled --quiet "$unit" 2>/dev/null || systemctl enable "$unit"
    done
}

# bed_up UNIT...: reload systemd if a unit file changed, then restart each unit a changed
# file marked and start the rest.
bed_up() {
    local unit
    if [ -e "$BED_STATE/daemon-reload" ]; then
        systemctl daemon-reload
        rm -f "$BED_STATE/daemon-reload"
    fi
    for unit in "$@"; do
        if [ -e "$BED_STATE/$unit" ]; then
            systemctl restart "$unit"
            rm -f "$BED_STATE/$unit"
        else
            systemctl start "$unit"
        fi
    done
}

# bed_need_host: this script's work differs per host, so the host must be one hosts.json
# knows.
bed_need_host() {
    [ -n "$BED_HOST" ] || bed_fail "needs a host: $(basename "$0") install|start HOST"
    bed_apt_install python3
    bed_get "host.$BED_HOST.name" >/dev/null || bed_fail "$BED_HOST is not in hosts.json"
}

# bed_dispatch "$@": the whole of a script's main. It calls role_install, role_start or
# role_packages (a role with no packages defines none), which the script defines.
bed_dispatch() {
    [ "$(id -u)" -eq 0 ] || bed_fail "run as root"
    BED_HOST=${2:-}
    case "${1:-}" in
    install) role_install ;;
    start) role_start ;;
    packages)
        if declare -F role_packages >/dev/null; then
            role_packages
        fi
        ;;
    *)
        echo "usage: $(basename "$0") install|start|packages [host]" >&2
        exit 2
        ;;
    esac
}
