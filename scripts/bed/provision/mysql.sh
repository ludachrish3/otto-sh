#!/bin/bash
# MySQL server + the login-proxy e2e target account (see
# docs/superpowers/specs/2026-07-04-login-proxy-and-app-shell-design.md section 14).
# `mysql.sh install|start`. The packaged `mysql` Unix user is the proxy target: it keeps its
# restricted shell (/bin/false) and is DenyUsers-blocked in sshd, so direct SSH must FAIL: the
# only way to become it is a login proxy. NB: the proxy must be root-mediated (`sudo su -s
# /bin/bash mysql`): util-linux `su` silently ignores `-s` for NON-root callers when the
# target's shell is not in /etc/shells, so a plain `su -s ... mysql` + password lands in
# /bin/false and exits.
# A socket-auth MySQL account for that Unix user plus an `otto_test` database completes the
# REPL path for the AppShell e2e (become mysql -> `mysql` -> REPL). All three Unix test hosts
# get it, matching docker.sh, so the suite can lease whichever is free. See _lib.sh for what
# install and start are and for the rerun rules.
set -euo pipefail
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"

role_packages() {
    bed_apt_install mysql-server
}

role_install() {
    role_packages

    # Known password so a `su mysql` proxy step can exercise the
    # password expect/send path (su prompts for the TARGET user's
    # password). The nologin shell is left in place deliberately:
    # proxies must supply a shell (`su -s /bin/bash`), and the plain
    # built-in `su` proxy must NOT be able to reach this user.
    bed_password mysql Password1

    # Hard-deny remote logins: nologin already ends any session
    # immediately, but DenyUsers rejects the auth itself so the e2e
    # can assert that direct SSH login fails outright.
    bed_append_line /etc/ssh/sshd_config '^DenyUsers mysql' 'DenyUsers mysql' ssh

    bed_enable mysql
}

role_start() {
    bed_up ssh mysql

    # Socket-auth MySQL account for the mysql Unix user + a test
    # database it owns. auth_socket maps the connecting Unix user to
    # the same-named MySQL account, so once proxied to `mysql` the
    # bare `mysql` command drops straight into the REPL.
    # The statements are idempotent, so every run states them again: a dropped database or a
    # lost grant is repaired, not assumed.
    mysql <<'SQL'
CREATE USER IF NOT EXISTS 'mysql'@'localhost' IDENTIFIED WITH auth_socket;
CREATE DATABASE IF NOT EXISTS otto_test;
GRANT ALL PRIVILEGES ON otto_test.* TO 'mysql'@'localhost';
FLUSH PRIVILEGES;
SQL
}

bed_dispatch "$@"
