"""otto.host.daemon: the sentinel-tagged daemon toolkit shared by tunnels and
link-impairment timers — launch, ps scan/parse, etime parsing, kill, and the
argv-tag sentinel framing codec."""

import shlex
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from otto.host.daemon import (
    DaemonProcess,
    dec,
    enc,
    encode_token,
    etime_seconds,
    group_listing,
    kill_command,
    launch_command,
    parse_etime,
    parse_group_listing,
    parse_ps_output,
    ps_failed,
    ps_listing,
    ps_scan_command,
    short_launch_command,
    signal_groups_command,
    split_token,
)
from otto.host.process_stop import SESSION_MARK
from otto.host.userland import bounded_command
from otto.utils import wait_for

_IN_FIVE_SECONDS = bounded_command(
    "systemd-run --user --collect -- bash -c", 5, timeout_style="coreutils"
)
"""Well inside the timeout of a launch's caller, so a ``systemd-run`` that hangs falls through."""


class TestLaunchCommand:
    def test_survival_template_shape(self) -> None:
        cmd = launch_command(
            "otto-impair:v1:lnk:eth1", ["bash", "-c", "sleep 5 && tc qdisc del dev eth1 root"]
        )
        # The whole script is wrapped in an outer `bash -c` so the
        # returned string is one opaque word — safe for a caller to splice into
        # a larger command by naive textual prefixing (e.g. sudo). The real
        # systemd-run invocation is its own question (falls through to setsid
        # when systemd-run is missing, or present but unusable — no dbus session)
        # and bounded so a hang-shaped failure also folds through.
        assert cmd.startswith("bash -c ")
        assert _IN_FIVE_SECONDS in cmd
        assert "setsid bash -c" in cmd
        assert "otto-impair:v1:lnk:eth1" in cmd

    def test_systemd_branch_enables_linger_before_launching(self) -> None:
        # Without linger, systemd stops the USER MANAGER — collecting its
        # transient units, i.e. our daemons — when the user's last login
        # session on the host ends. A CLI-created tunnel verified green, then
        # died the moment otto's own ssh session closed (live-bed A/B
        # 2026-07-11: with linger the daemon survives, without it dies).
        # Self-linger needs no sudo (polkit set-self-linger allows an active
        # session) and is best-effort: where it is denied, behavior degrades
        # to the old lifetime rather than failing the launch.
        cmd = launch_command("otto-impair:v1:lnk:eth1", ["sleep", "5"])
        linger = cmd.find("loginctl enable-linger")
        systemd_run = cmd.find("systemd-run --user")
        assert linger != -1, "systemd branch must best-effort enable linger"
        assert systemd_run != -1
        assert linger < systemd_run, "linger must be enabled BEFORE the unit launches"
        assert "loginctl enable-linger; " in cmd

    def test_fallback_starts_the_daemon_without_the_session_mark(self) -> None:
        # A shell session without a terminal exports the session mark, and a
        # later timed-out command on it stops every process started with the
        # mark set. The setsid fallback inherits the shell's environment, so it
        # drops the mark inside its own subshell before setsid; the systemd
        # branch's unit gets the user manager's environment and is unchanged.
        cmd = launch_command("otto-impair:v1:lnk:eth1", ["sleep", "5"])
        assert f"( unset {SESSION_MARK}; setsid bash -c" in cmd
        systemd_branch = cmd[: cmd.index("|| (")]
        assert "unset" not in systemd_branch
        assert _IN_FIVE_SECONDS in systemd_branch


_LAUNCHERS = pytest.mark.parametrize("build", [launch_command, short_launch_command])


class TestWhatALauncherStarts:
    """Each line, run by a real shell, starts the program it was given under the sentinel's name."""

    SCRIPT = (
        """tr '\\0' '\\n' </proc/$$/cmdline >"$OUT.part" && """
        """mv "$OUT.part" "$OUT" && : 'it''s' "$q" """
    )

    @_LAUNCHERS
    @pytest.mark.parametrize("way", ["systemd-run", "setsid"])
    def test_the_process_shows_the_sentinel_and_the_script_as_written(
        self, way: str, build: Callable[[str, list[str]], str], tmp_path: Path, monkeypatch
    ) -> None:
        tools = tmp_path / "bin"
        tools.mkdir()
        for tool in ("bash", "setsid", "timeout", "tr", "mv"):
            found = shutil.which(tool)
            assert found, f"the launch needs {tool} on this machine's PATH"
            (tools / tool).symlink_to(found)
        used, out = tmp_path / "used", tmp_path / "out"
        if way == "systemd-run":
            stub = tools / "systemd-run"
            stub.write_text(
                f"#!{tools}/bash\n: >{shlex.quote(str(used))}\n"
                'while [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n'
            )
            stub.chmod(0o755)
        monkeypatch.setenv("PATH", str(tools))
        monkeypatch.setenv("OUT", str(out))
        line = build("otto-test:v1:it", ["bash", "-c", self.SCRIPT])
        assert subprocess.run(["/bin/sh", "-c", line], check=False).returncode == 0
        wait_for(out.exists, 10.0, interval=0.01, on_timeout="nothing was started")
        assert out.read_text() == f"otto-test:v1:it\n-c\n{self.SCRIPT}\n"
        assert used.exists() == (way == "systemd-run")

    def test_the_short_line_has_its_argv_once(self) -> None:
        script = "sleep 5 && 'a b'"
        long, short = (
            build("otto-test:v1:it", ["bash", "-c", script])
            for build in (launch_command, short_launch_command)
        )
        assert [line.count("sleep 5") for line in (long, short)] == [2, 1]
        assert shlex.split(short)[-5:] == ["_", "otto-test:v1:it", "bash", "-c", script]


class TestPsScanCommand:
    def test_tunnel_prefix_golden(self):
        # STABILITY GOLDEN. `\grep` (not `grep`) is load-bearing: interactive
        # login shells (telnet terms) apply the distro alias
        # `grep='grep --color=auto'`, and the ANSI codes it injects corrupt
        # the sentinel tokens — discovery/verify/remove go blind on those
        # hosts and rollback leaks processes (live-bed finding 2026-07-11).
        # The backslash bypasses alias expansion in every POSIX shell;
        # non-interactive shells (ssh exec) never had the alias and are
        # byte-unaffected apart from the backslash itself.
        assert ps_scan_command("otto-tunnel") == (
            "{ ps -ww -eo pid= -eo etime= -eo args= 2>/dev/null"
            " || ps -eo pid= -eo etime= -eo args= 2>/dev/null; }"
            " | \\grep -a ' otto-tunnel:' || true"
        )

    @pytest.mark.parametrize(
        "bad", ["o'tto", "otto tunnel", "otto.tunnel", "otto[x]", "", "-x", "otto\n"]
    )
    def test_rejects_prefixes_that_break_shell_quoting_or_grep_regex(self, bad: str) -> None:
        # The prefix is spliced into a single-quoted grep BRE: a quote breaks
        # the shell line, a regex metachar changes match semantics, and the
        # trailing `|| true` would mask the resulting grep failure as an empty
        # (falsely clean) scan. Fail loud at build time instead.
        with pytest.raises(ValueError, match="prefix"):
            ps_scan_command(bad)

    def test_impair_prefix_golden(self):
        assert ps_scan_command("otto-impair") == (
            "{ ps -ww -eo pid= -eo etime= -eo args= 2>/dev/null"
            " || ps -eo pid= -eo etime= -eo args= 2>/dev/null; }"
            " | \\grep -a ' otto-impair:' || true"
        )

    def test_a_marked_scan_keeps_a_failed_ps_through_the_grep(self) -> None:
        """The other prefixes' bytes do not change; only this caller's pattern is wider."""
        assert ps_scan_command("otto-impair", mark_failure=True) == (
            "{ ps -ww -eo pid= -eo etime= -eo args= 2>/dev/null"
            " || ps -eo pid= -eo etime= -eo args= 2>/dev/null || echo @ps-failed; }"
            " | \\grep -a -e ' otto-impair:' -e '^@ps-failed$'"
            " || [ $? -eq 1 ] || echo @ps-failed"
        )

    @pytest.mark.parametrize("shell", ["sh", "bash"])
    @pytest.mark.parametrize("scan", ["timers", "echoes", "link check"])
    @pytest.mark.parametrize(
        ("grep_status", "expected"),
        [(1, ""), (2, "@ps-failed\n"), (127, "@ps-failed\n")],
        ids=["no match", "grep fails", "no grep"],
    )
    def test_only_a_grep_that_searched_makes_an_empty_scan(
        self, shell: str, scan: str, grep_status: int, expected: str, tmp_path: Path
    ) -> None:
        from otto.link.check_live import SWEEP_SCAN
        from otto.link.sentinel import IMPAIR_PS_COMMAND
        from otto.tunnel.check_probes import SWEEP_COMMAND

        for name, body in {"ps": "echo '1 05:00 init'", "grep": f"exit {grep_status}"}.items():
            (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n")
            (tmp_path / name).chmod(0o755)
        command = {
            "timers": IMPAIR_PS_COMMAND,
            "echoes": SWEEP_COMMAND,
            "link check": SWEEP_SCAN,
        }[scan]
        ran = subprocess.run(
            [f"/bin/{shell}", "-c", command],
            env={"PATH": str(tmp_path)},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert (ran.returncode, ran.stdout, ran.stderr) == (0, expected, "")

    def test_sweeps_share_one_listing_core(self) -> None:
        """The two failure-marking sweeps are the daemon scan's listing, not restatements."""
        from otto.host import daemon
        from otto.link import check_live
        from otto.tunnel import check_probes

        assert check_probes.SWEEP_COMMAND.startswith(ps_listing(mark_failure=True))
        assert check_live.SWEEP_SCAN.startswith(ps_listing(mark_failure=True))
        assert check_probes.PS_FAILED is check_live.PS_FAILED is daemon.PS_FAILED


class TestGroupListing:
    """Which processes belong to a daemon, and what state each one is in."""

    def test_golden(self) -> None:
        # One flag per field, as in the scans: procps 3.3.10 misreads a joined list.
        assert group_listing() == (
            "{ ps -ww -eo pid= -eo pgid= -eo stat= -eo args= 2>/dev/null"
            " || ps -eo pid= -eo pgid= -eo stat= -eo args= 2>/dev/null || echo @ps-failed; }"
        )

    @pytest.mark.parametrize(
        "listing",
        [
            "   4242    4242 Ss   otto-x:v1:a -c sleep 30 && tc a\n   4243    4242 S    sleep 30\n",
            " 4242  4242 S    otto-x:v1:a -c sleep 30 && tc a\n 4243  4242 S    sleep 30\n",
        ],
        ids=["procps-4", "procps-3.3.10"],
    )
    def test_members_are_read_by_group_with_their_whole_command_line(self, listing) -> None:
        [(group, [leader, child])] = parse_group_listing(listing).items()
        assert group == leader.pid == leader.group == child.group == 4242
        assert leader.args == "otto-x:v1:a -c sleep 30 && tc a"
        assert (child.pid, child.args) == (4243, "sleep 30")

    @pytest.mark.parametrize(
        ("stat", "stopped", "gone"),
        [
            ("T", True, False),
            ("Ts", True, False),
            ("t", True, False),
            ("S+", False, False),
            ("R", False, False),
            ("Z", False, True),
            ("X", False, True),
        ],
    )
    def test_the_first_letter_of_stat_is_the_state(self, stat, stopped, gone) -> None:
        [[member]] = parse_group_listing(f"12 12 {stat} sleep 5\n").values()
        assert (member.stopped, member.gone) == (stopped, gone)

    def test_a_process_with_no_command_line_and_a_line_that_is_none_are_told_apart(self) -> None:
        groups = parse_group_listing("12 12 Z\n@ps-failed\nnot a process line\n")
        assert [m.args for m in groups[12]] == [""]
        assert list(groups) == [12]
        assert ps_failed("12 12 Z\n@ps-failed\n")


class TestSignalGroups:
    def test_every_group_is_named_after_the_end_of_the_options(self) -> None:
        assert signal_groups_command("STOP", [34, 12]) == "kill -STOP -- -12 -34"
        assert signal_groups_command("CONT", {12}) == "kill -CONT -- -12"
        assert signal_groups_command("KILL", (12,)) == "kill -KILL -- -12"

    @pytest.mark.parametrize("groups", [[], [0], [1], [-5], [1, 12]])
    def test_a_target_that_is_not_one_daemon_s_group_is_refused(self, groups) -> None:
        """``-0`` and ``-1`` name the caller's own group and every process there is."""
        with pytest.raises(ValueError, match="groups above 1"):
            signal_groups_command("KILL", groups)


class TestParseEtime:
    # Moved from tests/unit/tunnel/test_discovery.py (the function moved).
    def test_bare_seconds(self):
        assert parse_etime("42") == 42

    def test_mm_ss(self):
        assert parse_etime("02:03") == 123

    def test_hh_mm_ss(self):
        assert parse_etime("01:02:03") == 3723

    def test_days(self):
        assert parse_etime("2-01:02:03") == 2 * 86400 + 3723

    def test_garbage_is_zero_not_an_error(self):
        assert parse_etime("garbage") == 0

    def test_empty_string_is_zero(self):
        assert parse_etime("") == 0


class TestEtimeSeconds:
    """Tells "just started" from "unreadable", which :func:`parse_etime`'s ``0`` hides."""

    @pytest.mark.parametrize(
        ("text", "seconds"),
        [("0", 0), ("42", 42), ("02:03", 123), ("01:02:03", 3723), ("2-01:02:03", 176523)],
    )
    def test_reads_every_procps_form(self, text, seconds):
        assert etime_seconds(text) == seconds

    @pytest.mark.parametrize("text", ["", "garbage", "?", "1:2:3:4", "01:-5", "x-01:02"])
    def test_unreadable_is_none(self, text):
        assert etime_seconds(text) is None


class TestParsePsOutput:
    PREFIX = "otto-test"

    def test_an_unreadable_etime_is_an_unknown_age_not_a_young_one(self):
        [proc] = parse_ps_output(f"7 ? {self.PREFIX}:v1:a", self.PREFIX)
        assert (proc.age_seconds, proc.age_known) == (0, False)
        [proc] = parse_ps_output(f"7 00:00 {self.PREFIX}:v1:a", self.PREFIX)
        assert (proc.age_seconds, proc.age_known) == (0, True)

    def test_extracts_pid_age_and_token(self):
        out = parse_ps_output(f"  123 01:00 bash {self.PREFIX}:v1:a:b extra", self.PREFIX)
        assert out == [DaemonProcess(pid=123, age_seconds=60, token=f"{self.PREFIX}:v1:a:b")]

    def test_skips_short_lines(self):
        assert parse_ps_output("123 01:00", self.PREFIX) == []

    def test_skips_non_numeric_pid(self):
        assert parse_ps_output(f"abc 01:00 {self.PREFIX}:v1:a", self.PREFIX) == []

    def test_skips_lines_without_our_token(self):
        assert parse_ps_output("123 01:00 socat TCP4-LISTEN:9 TCP4:h:9", self.PREFIX) == []

    def test_foreign_prefix_not_matched(self):
        assert parse_ps_output("123 01:00 other-tool:v1:a", self.PREFIX) == []

    def test_token_must_start_a_word(self):
        # The token is found by str.startswith on whitespace-split words.
        assert parse_ps_output(f"123 01:00 x{self.PREFIX}:v1:a", self.PREFIX) == []

    def test_multiple_lines(self):
        text = f"1 00:01 {self.PREFIX}:v1:a\n\n2 00:02 {self.PREFIX}:v1:b\n"
        assert [p.pid for p in parse_ps_output(text, self.PREFIX)] == [1, 2]


class TestKillCommand:
    def test_sorts_pids(self):
        assert kill_command([30, 10, 20]) == "kill 10 20 30"

    def test_empty_pids_is_a_loud_error(self):
        # A bare "kill " is a usage error on the host; fail at build time.
        with pytest.raises(ValueError, match="at least one pid"):
            kill_command([])

    def test_single_pid(self):
        assert kill_command([7]) == "kill 7"


class TestSentinelFraming:
    def test_enc_percent_encodes_everything(self):
        assert enc("a:b c/d") == "a%3Ab%20c%2Fd"

    def test_enc_none_is_empty(self):
        assert enc(None) == ""

    def test_enc_int(self):
        assert enc(8080) == "8080"

    def test_dec_reverses_enc(self):
        assert dec(enc("a:b c/d")) == "a:b c/d"

    def test_encode_token_layout(self):
        assert encode_token("otto-x", "v1", ("a", "b")) == "otto-x:v1:a:b"

    def test_encode_does_not_reencode_segments(self):
        # Framing must pass final segment strings through verbatim —
        # otto-tunnel's path segment is double-encoded by its OWN codec.
        assert encode_token("otto-x", "v1", ("a%3Ab",)) == "otto-x:v1:a%3Ab"

    def test_split_round_trip(self):
        assert split_token("otto-x:v1:a:b", "otto-x", "v1", 2) == ["a", "b"]

    def test_split_wrong_prefix_is_none(self):
        assert split_token("otto-y:v1:a:b", "otto-x", "v1", 2) is None

    def test_split_wrong_version_is_none(self):
        assert split_token("otto-x:v2:a:b", "otto-x", "v1", 2) is None

    def test_split_wrong_count_is_none(self):
        assert split_token("otto-x:v1:a", "otto-x", "v1", 2) is None
        assert split_token("otto-x:v1:a:b:c", "otto-x", "v1", 2) is None

    def test_split_preserves_empty_segments(self):
        assert split_token("otto-x:v1::b", "otto-x", "v1", 2) == ["", "b"]


@pytest.mark.parametrize(
    ("output", "failed"),
    [
        ("@ps-failed", True),
        ("  @ps-failed  \n", True),
        ("1 00:01 x @ps-failed", False),
        ("", False),
    ],
)
def test_ps_failed_reads_the_marker_on_a_line_of_its_own(output, failed):
    from otto.host.daemon import ps_failed

    assert ps_failed(output) is failed
