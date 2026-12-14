"""The chrooted ftp server on test3: one script states it, the Vagrantfile runs it on test3 alone.

All text reads: the script is shell, so its values are read off its text by
the one parser the cell module also uses, and the Vagrantfile is read for the
one provisioner that names the script.
"""

import re
from pathlib import PurePosixPath

import pytest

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


def test_the_vagrantfile_runs_the_script_on_test3_only():
    text = _VAGRANTFILE.read_text(encoding="utf-8")
    relative = SCRIPT.relative_to(CHECKOUT_ROOT).as_posix()
    assert text.count(relative) == 1
    assert re.search(
        r'^\s*provision_ftp_jail\(node, name\) if name == "test3"$', text, re.MULTILINE
    )
    assert str(ftp_jail().port) not in text
