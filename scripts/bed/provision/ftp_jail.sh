#!/bin/bash
# A second vsftpd whose logins are chrooted, beside the one on port 21: the conformance bed's
# ftp server whose root is not the host's. `ftp_jail.sh install|start`, on test3. The server is
# stated once, in tests/_fixtures/guest/ftp_jail.sh (its port, paths, units and rerun rules),
# which this runs; on a guest built before it existed, or to re-run it alone:
# `vagrant provision test3 --provision-with "test3 ftp-jail"`.
set -euo pipefail
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"

JAIL_SCRIPT="$BED_ROOT/tests/_fixtures/guest/ftp_jail.sh"

role_install() {
    bash "$JAIL_SCRIPT" install
}

role_start() {
    bash "$JAIL_SCRIPT" start
}

bed_dispatch "$@"
