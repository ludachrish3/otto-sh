# shellcheck shell=bash
# What the guest scripts of this directory share; sourced after provision/_lib.sh, never run.
#
# A guest script starts guests (systemd units that run QEMU) on the host that hops them. Whether
# a guest is restarted is decided here, from what the guest was last started with and not from a
# mark of what changed: `start` hashes the files a guest is started from, restarts the guest when
# that differs from the hash recorded after its last start (or when its unit is not running), and
# records the hash once the unit is active. A run cut off after a file was replaced and before the
# restart therefore leaves the old record behind, and the next run restarts that guest; a mark
# written beside the file would be lost in that gap.
#
# The script sets GUEST_RECORDS (the directory of the records, as the host sees it) and defines
# two functions of its own:
#
#   guest_unit_of NAME   print the systemd unit of the guest NAME
#   guest_files_of NAME  print, one a line, every file the guest is started from: what it boots,
#                        the wrapper and unit that start it, and, where the script pins one, the
#                        program that runs it
#
# NAME is also the record's name: GUEST_RECORDS/started-NAME.
#
# A script ends its `start` with guest_finish, after guest_start has handled every guest: a guest
# that was left down then fails the run, once all of them have been handled.

GUEST_RECORDS=
GUEST_INPUTS=()
GUEST_DOWN=()

# guest_tap_up TAP HOST_IP / guest_tap_down TAP: the unit lines that make a guest's TAP (a /30 with
# the host side's address) when the unit starts and remove it when it stops. They need root, and
# qemu runs as vagrant, so the TAP is made `user vagrant`. Their bytes are in every unit that has
# them: a change here restarts every guest once. scripts/render_chaos_guest_seed.py (Python, which
# cannot call these) renders the same lines for the reboot guest; a test holds the two equal.
guest_tap_up() {
    echo "ExecStartPre=+/bin/sh -c 'ip link del $1 2>/dev/null; ip tuntap add $1 mode tap user vagrant && ip link set $1 up && ip addr add $2/30 dev $1'"
}

guest_tap_down() {
    echo "ExecStopPost=+/bin/sh -c 'ip link set $1 down 2>/dev/null; ip tuntap del $1 mode tap 2>/dev/null; true'"
}

# guest_names_host NAME: whether hosts.json has a host named exactly NAME, whatever whitespace the
# file puts around its colon. NAME is matched as text, never as a pattern.
guest_names_host() {
    local text re='"name"[[:space:]]*:[[:space:]]*"'
    text=$(<"$BED_ROOT/scripts/bed/hosts.json")
    [[ $text =~ $re"$1"\" ]]
}

# guest_need_bed_host: stop unless this machine is one of the bed's own hosts, told by its name. The
# guest scripts rewrite apt's sources, system configuration and whole directories of the home they
# run in, which a developer's machine has too (the dev VM keeps Zephyr workspaces under the same
# names), so `install` and `start` ask this first. `packages` does not: it only installs
# distribution packages, and an image build runs it on a machine that is no bed host; `install`
# and `start` never run in an image build. It reads hosts.json as text: it
# comes before anything is installed, python3 included.
guest_need_bed_host() {
    local name
    name=$(uname -n)
    name=${name%%.*}
    [ -f "$BED_ROOT/scripts/bed/hosts.json" ] || bed_fail "$BED_ROOT/scripts/bed/hosts.json is missing"
    if [ -z "$name" ] || ! guest_names_host "$name"; then
        bed_fail "'$name' is not a host of the bed (scripts/bed/hosts.json): this script changes the machine it runs on, and refuses any other"
    fi
}

# guest_path_ok PATH: whether PATH has only characters that need no quoting wherever a guest script
# or a unit it writes uses it (a shell word, a systemd line, a checksum file): A-Z a-z 0-9 _ . / + -
# and at least one. The one rule for every directory a script is given; apply it to the path as the
# script will use it (made absolute), not to what was typed.
guest_path_ok() {
    local LC_ALL=C
    [[ $1 =~ ^[A-Za-z0-9_./+-]+$ ]]
}

# guest_firmware_dir LABEL GIVEN ROOT SUBDIR: the firmware directory a run uses, as an absolute path
# (it prints it): GIVEN when one was given, else SUBDIR below ROOT (the table's firmware_dir below
# the home of the user it is built in, or below install_root for the guests that boot it: one
# user's home is both). A relative one is below the working directory. LABEL names where it came
# from, for the refusal of a path that is not guest_path_ok. The one place the default is decided.
guest_firmware_dir() {
    local dir=${2:-$3/$4}
    case $dir in
    /*) ;;
    *) dir=$PWD/$dir ;;
    esac
    guest_path_ok "$dir" ||
        bed_fail "$1 resolves to '$dir', which has a character outside A-Z a-z 0-9 _ . / + -"
    echo "$dir"
}

# guest_sdk_qemu ROOT SDK: the path of the qemu-system-i386 that the host tools of Zephyr SDK SDK
# hold below the install root ROOT. The one place that spells it: zephyr.sh runs the x86 guests
# from it and `zephyr_build.sh qemu` leaves it there.
guest_sdk_qemu() {
    echo "$1/zephyr-sdk-$2/sysroots/$(uname -m)-pokysdk-linux/usr/bin/qemu-system-i386"
}

# guest_recorded NAME: the hash the guest was last started with, empty when it never was.
guest_recorded() {
    cat "$BED_SYSROOT$GUEST_RECORDS/started-$1" 2>/dev/null || true
}

# guest_record NAME HASH: the guest was started with HASH.
guest_record() {
    mkdir -p "$BED_SYSROOT$GUEST_RECORDS"
    bed_put "$GUEST_RECORDS/started-$1" 0644 <<<"$2"
}

# guest_inputs NAME: fill GUEST_INPUTS with the files of the guest.
guest_inputs() {
    local listed
    listed=$(guest_files_of "$1") || exit 1
    mapfile -t GUEST_INPUTS <<<"$listed"
}

# guest_require NAME...: stop, naming the file, when one a guest is started from is missing. A
# hash of a missing file would be taken for a changed one, and the guest restarted without it.
guest_require() {
    local name file
    for name in "$@"; do
        guest_inputs "$name"
        for file in "${GUEST_INPUTS[@]}"; do
            [ -f "$file" ] || bed_fail "$file is missing; run install first"
        done
    done
}

# guest_fingerprint NAME: one hash of every file the guest is started from. A file that cannot be
# read fails the function: `cat` fails inside a command substitution, where `set -e` does not
# reach, so the status is passed on by hand.
guest_fingerprint() {
    local sum
    guest_inputs "$1"
    sum=$(cat "${GUEST_INPUTS[@]}" | sha256sum) || return 1
    echo "${sum%% *}"
}

# guest_start NAME...: reload systemd and restart each guest whose files differ from its record or
# whose unit is not running, then record each guest that is up.
guest_start() {
    local name unit now reload=
    guest_require "$@"
    for name in "$@"; do
        unit=$(guest_unit_of "$name") || exit 1
        now=$(guest_fingerprint "$name") || exit 1
        if [ "$now" != "$(guest_recorded "$name")" ]; then
            # The record is withdrawn before anything is loaded or restarted: from here the guest
            # may run, or systemd may hold, files this record no longer describes, and a revert
            # of the files must not make the hash equal to it again.
            rm -f "$BED_SYSROOT$GUEST_RECORDS/started-$name"
            reload=1
        elif ! systemctl is-active --quiet "$unit"; then
            # A stopped guest is restarted from a freshly loaded unit: what systemd holds may be
            # older than the file, as after a restart that failed.
            reload=1
        fi
    done
    if [ -n "$reload" ]; then
        systemctl daemon-reload
    fi
    for name in "$@"; do
        unit=$(guest_unit_of "$name") || exit 1
        now=$(guest_fingerprint "$name") || exit 1
        if [ "$now" != "$(guest_recorded "$name")" ] || ! systemctl is-active --quiet "$unit"; then
            systemctl restart "$unit"
        fi
        # Recorded only once the unit is up: a guest that did not come up is restarted by the next run.
        if systemctl is-active --quiet "$unit"; then
            guest_record "$name" "$now"
        else
            echo "$(basename "$0"): $unit is not active after its restart" >&2
            GUEST_DOWN+=("$unit")
        fi
    done
}

# guest_finish: end the run with a failure when a guest was left down, once every guest has been
# handled: a provision that leaves one down must not look green. The next run restarts it.
guest_finish() {
    if [ "${#GUEST_DOWN[@]}" -gt 0 ]; then
        bed_fail "left down: ${GUEST_DOWN[*]}"
    fi
}
