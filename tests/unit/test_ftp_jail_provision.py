"""The chrooted ftp server on test3: one script states it, the ftp_jail role runs it on test3 alone.

All text reads: the script is shell, so its values are read off its text by
the one parser the cell module also uses, and the role script and the bed's
host table are read for who runs it.
"""

from pathlib import PurePosixPath

import pytest

from scripts.bed.hosts import read_hosts
from tests._fixtures.ftp_jail import SCRIPT, FtpJail, ftp_jail, jail_settings
from tests._fixtures.paths import CHECKOUT_ROOT

_VAGRANTFILE = CHECKOUT_ROOT / "Vagrantfile"


def test_the_script_states_the_port_the_root_and_the_writable_name():
    jail = ftp_jail()
    assert isinstance(jail.port, int)
    assert jail.root.is_absolute()
    assert "/" not in jail.writable


def test_the_parser_reads_each_value_once_and_refuses_a_missing_one():
    text = "PORT=1\nJAIL_ROOT=/a/b\nWRITABLE=x\n"
    assert jail_settings(text) == FtpJail(port=1, root=PurePosixPath("/a/b"), writable="x")
    with pytest.raises(ValueError, match="WRITABLE"):
        jail_settings("PORT=1\nJAIL_ROOT=/a/b\n")
    with pytest.raises(ValueError, match="PORT"):
        jail_settings(text + "PORT=2\n")


def test_the_server_config_takes_every_value_from_the_script_variables():
    text = SCRIPT.read_text(encoding="utf-8")
    jail = ftp_jail()
    # Each value is stated once, in its assignment; the config names the variable.
    assert text.count(str(jail.port)) == 1
    assert text.count(str(jail.root)) == 1
    for line in ("chroot_local_user=YES", "background=NO", "seccomp_sandbox=NO"):
        assert line in text
    assert "listen_port=%s" in text
    assert "<<'CONF'" in text, "the config heredoc is quoted, so $USER stays literal"
    assert "/etc/ftpusers" in text
    assert text.startswith("#!/bin/bash\n")
    assert "set -eu" in text


def test_the_ftp_jail_role_runs_the_script_and_only_test3_has_the_role():
    role = (CHECKOUT_ROOT / "scripts" / "bed" / "provision" / "ftp_jail.sh").read_text(
        encoding="utf-8"
    )
    relative = SCRIPT.relative_to(CHECKOUT_ROOT).as_posix()
    code = "\n".join(line for line in role.splitlines() if not line.lstrip().startswith("#"))
    assert code.count(relative) == 1
    assert 'bash "$JAIL_SCRIPT" install' in role
    assert 'bash "$JAIL_SCRIPT" start' in role
    hosts = read_hosts()["host"]
    assert [key for key, host in hosts.items() if "ftp_jail" in host["roles"]] == ["test3"]


def test_the_vagrantfile_has_no_copy_of_the_script_or_its_values():
    text = _VAGRANTFILE.read_text(encoding="utf-8")
    assert "vsftpd" not in text
    assert str(ftp_jail().port) not in text
    assert str(ftp_jail().root) not in text


def test_a_rerun_changes_nothing_and_a_run_by_hand_does_both_parts():
    text = SCRIPT.read_text(encoding="utf-8")
    assert text.count("bed_put ") == 2, "the config and the unit are written only on a change"
    assert '>"$CONF"' not in text
    assert "systemctl restart" not in text
    assert 'case "${1:-all}" in' in text
