"""
Unit tests for the :class:`~otto.host.command_frame.CommandFrame` value
objects — bash and Zephyr dialects — and the registry.

These test the frames *standalone* (no session) — except
``TestReadyPatternShape``, which is the seam where a frame's readiness payload
meets the session's matcher — with a fixed
:class:`SessionMarkers` so expected strings are concrete. End-to-end coverage
(frame driven by a real session's read loop) lives in test_session.py (bash)
and test_zephyr.py (Zephyr).
"""

import dataclasses
import re
import subprocess

import pytest

from otto.host.command_frame import (
    FRAME_CLASSES,
    IDENTITY_MARK_PREFIX,
    READY_SUFFIX,
    RECOVER_SUFFIX,
    AshFrame,
    BashFrame,
    CommandFrame,
    RawFrame,
    SessionMarkers,
    WorkShellLines,
    ZephyrFrame,
    ZephyrSerialFrame,
    build_command_frame,
    handshake_prefix,
    history_prefix,
    register_command_frame,
    shell_prefix,
    whole_line_echo,
)
from otto.host.errors import RawLandingError
from otto.host.login_proxy import _identity_probe
from otto.host.session import ready_pattern
from otto.host.terminal_mapping import CALIBRATION_COMMAND
from otto.registry import Ref
from tests._fixtures.fake_shell import probe_marker
from tests._fixtures.interactive_shell import SHELLS

M = SessionMarkers.for_session(session_id="cafef00d")


class TestSessionMarkers:
    def test_for_session_derives_all_four_tokens(self):
        m = SessionMarkers.for_session(session_id="abc123")
        assert m.begin == "__OTTO_abc123_BEGIN__"
        assert m.end_prefix == "__OTTO_abc123_END__"
        assert m.ready == "__OTTO_abc123_READY__"
        assert m.recover == "__OTTO_abc123_RECOVER__"

    def test_is_frozen(self):
        with pytest.raises(dataclasses.FrozenInstanceError):
            M.begin = "nope"  # type: ignore[misc]


class TestBashFrame:
    frame = BashFrame()

    def test_type_name(self):
        assert BashFrame.type_name == "bash"

    def test_handshake_silences_echo_and_tabs_calibrates_and_prints_ready(self):
        assert self.frame.handshake(M) == (
            "__otto_probe=READY__; __otto_echo=; 2>/dev/null stty -echo || __otto_echo=E; "
            "case : in *) 2>/dev/null stty tab0 iexten || :;; esac; echo; "
            f"{CALIBRATION_COMMAND} || :; unset __otto_echo; "
            "__otto_base=$(2>/dev/null stty -g) || __otto_base=; __otto_e=; __otto_tty=; "
            "echo __OTTO_cafef00d_$__otto_probe; unset __otto_probe\n"
        )

    def test_the_split_ignores_underscores_in_the_id(self):
        m = SessionMarkers.for_session(session_id="a_b")
        assert whole_line_echo(m.ready, READY_SUFFIX).startswith("__otto_probe=READY__; ")
        assert "echo __OTTO_a_b_$__otto_probe;" in whole_line_echo(m.ready, READY_SUFFIX)
        with pytest.raises(ValueError, match="does not end in"):
            whole_line_echo("__R__", READY_SUFFIX)

    @pytest.mark.parametrize("marker", ["READY__", "__OTTO_cafef0edREADY__"])
    def test_whole_line_echo_refuses_a_head_that_does_not_end_in_the_separator(self, marker):
        # A cut inside the head leaves a suffix of it as the tail's command
        # (#853): ending in `_`, no such fragment is a command; ending in the
        # id, one ending in `ed` ran BusyBox's ed.
        with pytest.raises(ValueError, match="head ending in _"):
            whole_line_echo(marker, READY_SUFFIX)

    @pytest.mark.parametrize("after", ["x", "[2]", ":l"])
    def test_whole_line_echo_refuses_an_after_that_extends_the_variable_name(self, after):
        # The probe variable is unbraced in the echo word (#853), so a word
        # character in *after* would rename the variable it expands, and zsh
        # reads a leading `[` or `:` as a subscript or modifier of it.
        with pytest.raises(ValueError, match="would extend the variable name"):
            whole_line_echo(M.ready, READY_SUFFIX, after=after)

    def test_the_history_prefix_rides_after_the_anchor(self):
        quiet = self.frame.quiet_history()
        line = self.frame.handshake(M, prefix=quiet)
        assert line.startswith("__otto_probe=")
        assert line.index(quiet) < line.index("stty -echo")

    def test_the_double_reads_what_the_shell_prints(self):  # pins probe_marker to the product
        assert probe_marker(self.frame.handshake(M, prefix=self.frame.quiet_history())) == M.ready
        assert probe_marker(_identity_probe(M, "")) == M.recover

    def test_the_typed_handshake_never_carries_ready_whole(self):
        assert M.ready not in self.frame.handshake(M)

    def test_frame_brackets_command_and_bakes_retcode_into_end(self):
        assert self.frame.frame("ls /tmp", m=M) == (
            f'echo "{M.begin}"; {{ ls /tmp\n}}; echo "{M.end_prefix}$?__"\n'
        )

    def test_recover_is_an_anchored_exit_code_probe(self):
        # The same cut-tolerant line as the handshake (#853), the status after it.
        assert self.frame.recover(M) == whole_line_echo(M.recover, RECOVER_SUFFIX, after="$?__")

    def test_end_pattern_captures_retcode_digits(self):
        pat = self.frame.end_pattern(M)
        assert pat.search(f"{M.end_prefix}127__").group(BashFrame.END_CODE_GROUP) == "127"

    def test_extract_retcode_reads_end_marker_digits(self):
        buf = f"{M.begin}\nhi\n{M.end_prefix}0__\n"
        assert self.frame.extract_retcode(buf, m=M) == 0
        buf_fail = f"{M.begin}\nboom\n{M.end_prefix}127__\n"
        assert self.frame.extract_retcode(buf_fail, m=M) == 127

    def test_extract_retcode_missing_marker_is_minus_one(self):
        assert self.frame.extract_retcode("no markers here", m=M) == -1

    def test_marks_begin_on_own_line_or_suffix(self):
        assert self.frame.marks_begin(f"{M.begin}\r\n", m=M)
        assert self.frame.marks_begin(f"$ {M.begin}", m=M)  # prompt prefix
        assert not self.frame.marks_begin("unrelated output", m=M)

    def test_parse_output_slices_between_markers(self):
        buf = f"{M.begin}\nline one\nline two\n{M.end_prefix}0__\n"
        assert self.frame.parse_output(buf, cmd="cmd", m=M) == "line one\nline two"

    def test_parse_output_uses_last_begin_marker(self):
        # Echoed wrapped command means the marker appears twice; rfind wins.
        buf = (
            f'echo "{M.begin}"; cmd\n'  # echoed command line (false marker)
            f"{M.begin}\nreal output\n{M.end_prefix}0__\n"
        )
        assert self.frame.parse_output(buf, cmd="cmd", m=M) == "real output"

    def test_streams_output_live_is_true(self):
        # Bash with echo off emits a clean line-by-line stream, so it streams live.
        assert BashFrame.streams_output_live is True


class TestReadyPatternShape:
    """The one place a frame's payload is checked against the session's matcher.

    The rest of this module tests the frames standalone, but the bare ``echo``
    in bash's handshake exists solely because of this pattern, and the two are
    only correct together: the anchor is what makes the marker unfakeable, and
    a payload that does not put the marker at a line start cannot satisfy it.
    A live-bed run found exactly that pairing broken.
    """

    def test_ready_pattern_rejects_a_prompt_prefixed_marker_and_the_echo(self):
        pat = ready_pattern(M)
        # Echo off, no blank line first: the shell's pending prompt runs into
        # the marker on one line — what the second handshake on a session used
        # to produce, and what could never confirm.
        assert pat.search("vagrant@h:~$ " + M.ready) is None
        # The bare `echo` closes that prompt's line, and the marker starts one.
        assert pat.search("vagrant@h:~$ \r\n" + M.ready) is not None
        # The anchor's original job: a failed login that merely echoes the
        # probe back must not confirm a shell that never ran it.
        assert pat.search("echo " + M.ready + "\r\n") is None


class TestAshFrame:
    """The BusyBox ash dialect: a registered seam, deliberately near-empty.

    Its value is not the code it contains but the fact that it exists to be
    filled: a host declaring `command_frame: "ash"` is documented as a
    BusyBox shell, and any future ash-only divergence has one obvious home.
    """

    def test_ash_is_registered_and_buildable_by_name(self):
        """Lab data selects a frame by string; an unregistered name is
        rejected by HostSpec, so registration is the whole interface."""
        assert "ash" in FRAME_CLASSES, (
            '`ash` must be registered, or `command_frame: "ash"` in lab data '
            "fails HostSpec validation"
        )
        assert isinstance(build_command_frame(type_name="ash"), AshFrame)

    def test_the_registry_key_and_the_class_constant_agree(self):
        """`register_command_frame` raises when they disagree; assert the
        value rather than trusting the registration call site."""
        assert AshFrame.type_name == "ash"

    def test_ash_inherits_bashs_marker_scheme_rather_than_restating_it(self):
        """A copied scheme is two schemes that drift.

        The payloads were measured identical under real BusyBox ash across
        the matrix, so ash must INHERIT them. This asserts the payloads
        match BashFrame's byte for byte — a re-implementation that happens
        to agree today fails the moment BashFrame changes, which is the
        drift worth catching.
        """
        markers = SessionMarkers.for_session(session_id="cafef00d")
        ash, bash = AshFrame(), BashFrame()

        assert ash.frame("cmd", m=markers) == bash.frame("cmd", m=markers)
        assert ash.handshake(markers) == bash.handshake(markers)
        assert ash.recover(markers) == bash.recover(markers)
        assert ash.quiet_history() == bash.quiet_history()

    def test_ash_is_distinguishable_from_bash(self):
        """Two names for one behaviour still have to be two names.

        Registering ``BashFrame`` itself under ``ash`` is refused on both
        paths, the wrapper and the raw `FRAME_CLASSES.register("ash",
        ClassEntry(BashFrame), overwrite=True)`, by the one type_name check
        (see `AshFrame`'s docstring). What remains is a refactor that folds
        ash back into bash: the payload-equality assertions above
        (`test_ash_inherits_bashs_marker_scheme_rather_than_restating_it`)
        stay satisfied by design, since ash renders bash's strings. This
        test's identity assertions, and
        `test_ash_is_registered_and_buildable_by_name`'s `isinstance`, are
        what catch it: they construct through the registry and check the
        class that comes back.
        """
        assert AshFrame is not BashFrame
        assert issubclass(AshFrame, BashFrame)
        assert type(build_command_frame(type_name="ash")) is AshFrame
        assert type(build_command_frame(type_name="bash")) is BashFrame

    def test_ash_overrides_nothing_but_type_name(self):
        """The docstring's central claim — "the override set is EMPTY" —
        needs a guard of its own, not just an inference from the payload
        equality test above.

        That test compares four RENDERED strings; it says nothing about the
        PARSE half (`end_pattern`, `marks_begin`, `parse_output`,
        `extract_retcode`, `recover_pattern`) or `streams_output_live`. A
        silently added `AshFrame.end_pattern` that happens to return a
        byte-identical compiled pattern to `BashFrame.end_pattern` would
        satisfy every payload-equality assertion above while still
        contradicting the docstring — this asserts the CLASS BODY directly,
        so any override at all, parse-half or render-half, is caught
        regardless of what it returns.

        Only DUNDERS are filtered (`__module__`, `__doc__`, ...) — not every
        underscore-prefixed name, or a genuine *private* override would slip
        through uncaught, contradicting "any override at all... is caught"
        above. `_abc_impl` is the one non-dunder, non-`type_name` name every
        direct `CommandFrame` subclass carries (confirmed present in
        `BashFrame.__dict__` and `ZephyrSerialFrame.__dict__` too, stamped
        there by `ABCMeta` at class-creation time, not by anything either
        class defines) — allowed explicitly, by name, in the expected set
        below, rather than swept away by a looser filter that would also
        hide a real one.
        """
        own_attrs = {
            name for name in vars(AshFrame) if not (name.startswith("__") and name.endswith("__"))
        }
        expected = {"type_name", "_abc_impl"}
        assert own_attrs == expected, (
            f"AshFrame defines {own_attrs - expected} beyond type_name "
            "(and ABCMeta's own _abc_impl) — the docstring's 'override set "
            "is EMPTY' claim no longer holds"
        )


class TestZephyrFrame:
    frame = ZephyrFrame()

    def test_type_name(self):
        assert ZephyrFrame.type_name == "zephyr"

    def test_handshake_is_bare_ready_marker(self):
        assert self.frame.handshake(M) == f"{M.ready}\n"
        assert self.frame.handshake(M, prefix="") == f"{M.ready}\n"

    def test_frame_is_four_cr_separated_lines_with_retval(self):
        assert self.frame.frame("kernel version", m=M) == (
            f"{M.begin}\rkernel version\rretval\r{M.end_prefix}\r"
        )

    def test_end_pattern_reads_the_rejection_and_has_no_group(self):
        pattern = self.frame.end_pattern(M)
        assert pattern.groups == 0
        assert pattern.fullmatch(f"{M.end_prefix}: command not found\r\n")
        assert not pattern.search(M.end_prefix)  # the bare token is not the answer's end (#1987)

    def test_marks_begin_is_substring(self):
        assert self.frame.marks_begin(f"{M.begin}: command not found", m=M)
        assert not self.frame.marks_begin("nope", m=M)

    def test_streams_output_live_with_its_tail_held_back(self):
        # The Zephyr stream follows the output with a prompt, a `retval` line and
        # a prompt, so it streams with those three held back until END.
        assert ZephyrFrame.streams_output_live is True
        assert ZephyrFrame.live_hold_lines == 3
        assert ZephyrFrame().live_skip_lines == 1

    def test_clean_output_is_the_cleaning_its_value_gets(self):
        raw = "\x1b[1;31merr\x1b[m\r\n\x1b[17Cmore\r\n"
        assert self.frame.clean_output(raw) == "err\n\x1b[17Cmore\n"

    def test_extract_retcode_reads_retval_integer_line(self):
        # Modelled on the real shell: prompt after each executed line.
        buf = (
            f"\r\n{M.begin}: command not found\r\n~$ "
            f"\r\nZephyr version 3.7.2\r\n~$ "
            f"\r\n-8\r\n~$ "
            f"\r\n{M.end_prefix}: command not found\r\n~$ "
        )
        assert self.frame.extract_retcode(buf, m=M) == -8

    def test_parse_output_drops_bracketing_prompts(self):
        buf = (
            f"\r\n{M.begin}: command not found\r\n~$ "
            f"\r\nZephyr version 3.7.2\r\n~$ "
            f"\r\n0\r\n~$ "
            f"\r\n{M.end_prefix}: command not found\r\n~$ "
        )
        assert self.frame.parse_output(buf, cmd="version", m=M) == "Zephyr version 3.7.2"


class TestZephyrSerialFrame:
    """The 3.7 dialect for a serial/UART shell behind a ``-serial telnet:``
    bridge: identical framing to ZephyrFrame, but the handshake disables the
    shell's input echo (the bridge swallows otto's ``IAC DONT ECHO``, so unlike
    the in-guest telnet backend the UART shell never turns echo off itself).
    """

    frame = ZephyrSerialFrame()

    def test_type_name(self):
        assert ZephyrSerialFrame.type_name == "zephyr-serial"

    def test_handshake_disables_echo_then_prints_ready(self):
        assert self.frame.handshake(M) == f"shell echo off\r{M.ready}\n"
        assert self.frame.handshake(M, prefix="") == f"shell echo off\r{M.ready}\n"

    def test_inherits_retval_framing_from_zephyr(self):
        assert self.frame.frame("kernel version", m=M) == (
            f"{M.begin}\rkernel version\rretval\r{M.end_prefix}\r"
        )

    def test_inherits_retcode_parse_from_zephyr(self):
        buf = (
            f"\r\n{M.begin}: command not found\r\n~$ "
            f"\r\nZephyr version 3.7.2\r\n~$ "
            f"\r\n0\r\n~$ "
            f"\r\n{M.end_prefix}: command not found\r\n~$ "
        )
        assert self.frame.extract_retcode(buf, m=M) == 0

    def test_inherits_held_back_streaming(self):
        assert ZephyrSerialFrame.streams_output_live is True
        assert ZephyrSerialFrame.live_hold_lines == 3


class TestRecoverProbe:
    bash = BashFrame()
    zephyr = ZephyrFrame()

    def test_bash_recover_is_exit_code_probe(self):
        assert self.bash.recover(M) == (
            f"__otto_probe=RECOVER__; echo {M.recover.removesuffix(RECOVER_SUFFIX)}"
            "$__otto_probe$?__; unset __otto_probe\n"
        )

    def test_the_typed_recover_probe_never_carries_recover_whole(self):
        assert M.recover not in self.bash.recover(M)

    def test_bash_recover_pattern_matches_digit_form(self):
        pat = self.bash.recover_pattern(M)
        assert pat.search(f"{M.recover}0__")
        assert pat.search(f"prompt$ {M.recover}130__")

    def test_bash_recover_pattern_rejects_echoed_literal_probe(self):
        # An echo/REPL reflects the probe text verbatim: literal "$?", no digits.
        pat = self.bash.recover_pattern(M)
        assert pat.search(self.bash.recover(M)) is None

    def test_bash_recover_pattern_distinct_from_end_marker(self):
        # The whole point of the RECOVER marker: a dying command's own
        # compound-line tail echo (`{end_prefix}<code>__`) must NOT be mistaken
        # for the recovery probe's reply.
        pat = self.bash.recover_pattern(M)
        assert pat.search(f"{M.end_prefix}0__") is None

    def test_zephyr_recover_pattern_reads_the_whole_rejection(self):
        pat = self.zephyr.recover_pattern(M)
        assert pat.search(f"{M.recover}: command not found\r\n")
        assert not pat.search(f"{M.recover}")
        # The rejection's line ending is the answer's end.
        assert not pat.search(f"{M.recover}: command not found")

    def test_zephyr_serial_inherits_recover_pattern(self):
        serial = ZephyrSerialFrame().recover_pattern(M)
        assert serial.pattern == self.zephyr.recover_pattern(M).pattern


class TestQuietHistory:
    """The per-dialect payload that stops a shell recording otto's commands."""

    def test_bash_assigns_histfile_rather_than_unsetting_it(self):
        # ksh falls back to ~/.sh_history when HISTFILE is UNSET, so `unset
        # HISTFILE` is the portable-looking option that silently fails on the
        # oldest targets. Assignment is the load-bearing choice here.
        payload = BashFrame().quiet_history()
        assert "HISTFILE=/dev/null" in payload
        assert "unset HISTFILE" not in payload

    def test_bash_never_reaches_for_histsize_zero(self):
        # Destructive: bash writes its emptied history list OVER $HISTFILE at
        # exit, deleting the user's real history.
        assert "HISTSIZE" not in BashFrame().quiet_history()

    def test_bash_guards_the_parts_ash_and_dash_reject(self):
        # All three guards are load-bearing; see the portability suite for the
        # per-shell proof. `command` is the critical one — without it dash
        # treats the rejected option as a fatal special-builtin error and exits
        # the whole shell, killing otto's session.
        payload = BashFrame().quiet_history()
        assert "command set +o history" in payload  # not a special builtin -> survivable
        # Silence on the merged PTY stream. The redirect is on the BRACE GROUP,
        # not the simple command: ksh reports a readonly HISTFILE from its
        # assignment processing outside the command's own redirection, so
        # `command export … 2>/dev/null` still leaks that line.
        assert "{ command export HISTFILE=/dev/null; } 2>/dev/null" in payload
        assert "{ command set +o history; } 2>/dev/null" in payload
        # $? pinned to 0 for the resync probe: every group that can fail ends
        # in `|| :`, and the trailing zsh clause is a `case` (always 0).
        assert "|| :;" in payload
        assert payload.endswith("; ")  # statement prefix, ready to concatenate

    def test_bash_assignment_precedes_the_fragile_option(self):
        # If an exotic shell chokes part-way through the line, the load-bearing
        # half must already have landed.
        payload = BashFrame().quiet_history()
        assert payload.index("HISTFILE=/dev/null") < payload.index("set +o history")

    def test_bash_payload_is_a_statement_prefix_not_a_line(self):
        # Placed in an existing handshake/probe line, so it must terminate
        # its last statement and must not introduce a newline of its own.
        payload = BashFrame().quiet_history()
        assert payload.endswith("; ")
        assert "\n" not in payload

    def test_zephyr_dialects_have_no_persistent_history(self):
        # Zephyr's shell history is a RAM ring buffer. The empty default is how
        # non-unix dialects are excluded — no isinstance checks anywhere.
        assert ZephyrFrame().quiet_history() == ""
        assert ZephyrSerialFrame().quiet_history() == ""

    def test_base_default_is_empty_so_third_party_frames_opt_out(self):
        class ThirdParty(CommandFrame):
            type_name = "third-party-quiet-test"

            def handshake(self, m, *, prefix=""):
                return ""

            def frame(self, cmd, *, m):
                return ""

            def recover(self, m):
                return ""

            def end_pattern(self, m):
                return re.compile("x")

            def marks_begin(self, data, *, m):
                return False

            def parse_output(self, buffer, *, cmd, m):
                return ""

            def extract_retcode(self, buffer, *, m):
                return -1

        assert ThirdParty().quiet_history() == ""


class TestHistoryPrefix:
    """Resolution of frame + flag into the prefix actually written."""

    def test_returns_empty_when_history_is_kept(self):
        assert history_prefix(BashFrame(), shell_history=True) == ""

    def test_returns_the_dialect_payload_when_history_is_suppressed(self):
        assert history_prefix(BashFrame(), shell_history=False) == BashFrame().quiet_history()

    def test_none_frame_defaults_to_bash(self):
        # Mirrors ShellSession's own `command_frame or BashFrame()` default, so
        # callers holding an unresolved host field don't have to repeat it.
        assert history_prefix(None, shell_history=False) == BashFrame().quiet_history()

    def test_suppressed_zephyr_still_yields_nothing(self):
        assert history_prefix(ZephyrFrame(), shell_history=False) == ""


class TestShellPrefix:
    """The statements every fresh shell otto drives starts with (#1346)."""

    def test_script_parsing_comes_first_whatever_shell_history_says(self):
        script = BashFrame().script_parsing()
        assert script.endswith("; ")
        assert shell_prefix(BashFrame(), shell_history=True) == script
        assert shell_prefix(None, shell_history=False) == script + BashFrame().quiet_history()

    def test_a_shell_for_a_person_gets_no_script_parsing(self):
        assert shell_prefix(BashFrame(), shell_history=True, script_lines=False) == ""

    def test_the_handshake_carries_it(self):
        prefix = handshake_prefix(BashFrame(), M, shell_history=True, save_terminal=False)
        assert prefix == BashFrame().script_parsing()

    def test_it_makes_tab_a_plain_character_in_each_line_editor(self):
        """bash, zsh and mksh read a TAB the line discipline left bare as a character (#1356)."""
        script = BashFrame().script_parsing()
        assert "bind TAB:self-insert" in script
        assert "bindkey \\^I self-insert" in script
        assert "case $- in *i*) set +o vi-tabcomplete; bind \\^I=auto-insert;;" in script
        assert ">" not in script  # a restricted bash refuses any redirection

    def test_it_holds_no_quote_a_cut_could_leave_open(self):
        """A tail cut inside a quote would open one the line never closes (whole_line_echo)."""
        script = BashFrame().script_parsing()
        assert [q for q in ("'", '"', "`", "$(") if q in script] == []

    @pytest.mark.parametrize("shell", [*dict(SHELLS), "rbash"])
    @pytest.mark.parametrize("options", ["", "set -e; ", "set -u; "])
    def test_it_is_silent_off_a_terminal(self, shell, options):
        argv = ["bash", "--restricted"] if shell == "rbash" else dict(SHELLS)[shell]
        script = f"{options}{BashFrame().script_parsing()}echo S=$?\n"
        done = subprocess.run(argv, input=script, capture_output=True, text=True, check=False)
        assert (done.stdout, done.stderr) == ("S=0\n", "")

    def test_frames_with_no_such_options_render_nothing(self):
        assert ZephyrFrame().script_parsing() == ""
        assert RawFrame().script_parsing() == ""
        assert AshFrame().script_parsing() == BashFrame().script_parsing()


class TestRegistry:
    def test_stock_frames_resolve_by_name(self):
        assert isinstance(build_command_frame(type_name="bash"), BashFrame)
        assert isinstance(build_command_frame(type_name="zephyr"), ZephyrFrame)
        assert isinstance(build_command_frame(type_name="zephyr-serial"), ZephyrSerialFrame)

    def test_unknown_frame_raises_with_known_list(self):
        with pytest.raises(ValueError, match="Unknown command frame"):
            build_command_frame(type_name="does-not-exist")

    def test_register_then_build(self):
        class CustomFrame(ZephyrFrame):
            type_name = "custom-frame-test"

        register_command_frame("custom-frame-test", CustomFrame)
        assert isinstance(build_command_frame(type_name="custom-frame-test"), CustomFrame)

    def test_register_rejects_name_mismatch(self):
        class Mismatch(ZephyrFrame):
            type_name = "right-name"

        with pytest.raises(ValueError, match="doesn't match"):
            register_command_frame("wrong-name", Mismatch)

    def test_is_a_command_frame(self):
        assert isinstance(build_command_frame(type_name="bash"), CommandFrame)


def test_builtins_are_registered_and_build():
    from otto.host import command_frame as cf

    # _register_builtin_frames() registers each built-in by reference; building
    # one resolves it through the registry's validator, as a third party's is.
    assert set(cf.FRAME_CLASSES.names()) >= {"bash", "zephyr", "zephyr-serial"}
    assert cf.build_command_frame(type_name="bash").type_name == "bash"


def test_the_registry_registers_exactly_the_builtin_frames_list():
    """BUILTIN_FRAMES is the one list: registration reads it, nothing else lists them."""
    from otto.host import command_frame as cf

    registered = [
        name
        for name in cf.FRAME_CLASSES.names()
        if name in {frame.name for frame in cf.BUILTIN_FRAMES}
    ]
    assert registered == [frame.name for frame in cf.BUILTIN_FRAMES]
    for frame in cf.BUILTIN_FRAMES:
        cls = cf.FRAME_CLASSES.peek(name=frame.name).cls
        # As registered, or as the first read resolved it.
        assert cls is frame.ref or f"{cls.__module__}:{cls.__qualname__}" == frame.ref.target


class TestRestoreInteractive:
    def test_default_is_none_for_a_minimal_project_frame(self):
        class Minimal(ZephyrFrame):
            type_name = "minimal-project"

        assert Minimal().restore_interactive() is None

    def test_bash_restores_echo(self):
        assert BashFrame().restore_interactive() == "2>/dev/null stty echo || :"

    def test_ash_inherits_bash(self):
        assert AshFrame().restore_interactive() == "2>/dev/null stty echo || :"

    def test_zephyr_has_nothing_to_undo(self):
        assert ZephyrFrame().restore_interactive() is None

    def test_zephyr_serial_turns_echo_back_on(self):
        assert ZephyrSerialFrame().restore_interactive() == "shell echo on"


class TestRawFrame:
    frame = RawFrame()

    def test_registered_under_raw(self):
        assert isinstance(build_command_frame(type_name="raw"), RawFrame)
        assert RawFrame.type_name == "raw"

    def test_handshake_is_empty(self):
        assert self.frame.handshake(M) == ""
        assert self.frame.handshake(M, prefix="") == ""

    def test_quiet_history_is_empty_and_restore_is_none(self):
        assert self.frame.quiet_history() == ""
        assert self.frame.restore_interactive() is None
        assert history_prefix(self.frame, shell_history=False) == ""

    def test_frame_and_recover_refuse(self):
        with pytest.raises(RawLandingError, match="enter_frame"):
            self.frame.frame("ls", m=M)
        with pytest.raises(RawLandingError, match="enter_frame"):
            self.frame.recover(M)

    def test_parse_half_is_inert(self):
        assert self.frame.end_pattern(M).search("anything at all") is None
        # The hostile case: even a buffer carrying a real end-marker-shaped
        # sentinel must not match — a copy-pasted BashFrame end_pattern would
        # pass the line above (bash's pattern also fails on plain text) but
        # fail this one.
        assert self.frame.end_pattern(M).search(f"{M.end_prefix}0__") is None
        assert self.frame.marks_begin(M.begin, m=M) is False
        assert self.frame.parse_output("x", cmd="ls", m=M) == ""
        assert self.frame.extract_retcode("x", m=M) == -1
        # Same hostile case for the retcode side: a buffer that DOES carry a
        # well-formed end marker still yields -1, because RawFrame's
        # end_pattern never matches anything for it to find.
        assert self.frame.extract_retcode(f"{M.end_prefix}7__", m=M) == -1
        assert self.frame.streams_output_live is False


# ---------------------------------------------------------------------------
# The work shell: the frame's lines for a console whose shell outlives the session
# ---------------------------------------------------------------------------


class _OnlyAbstract(CommandFrame):
    """A frame that implements the abstract methods and nothing else."""

    type_name = "only-abstract-test"

    def handshake(self, m, *, prefix=""):
        return ""

    def frame(self, cmd, *, m):
        return ""

    def recover(self, m):
        return ""

    def end_pattern(self, m):
        return re.compile("x")

    def marks_begin(self, data, *, m):
        return False

    def parse_output(self, buffer, *, cmd, m):
        return ""

    def extract_retcode(self, buffer, *, m):
        return -1


class WorkShellText(_OnlyAbstract):
    """Returns text where a record belongs; named by a ``Ref`` below."""

    type_name = "work-shell-text"

    def work_shell(self, *, prefix):  # ty: ignore[invalid-method-override]
        return "start a shell"


class WorkShellRecord(_OnlyAbstract):
    """Returns bash's record; named by a ``Ref`` below."""

    type_name = "work-shell-record"

    def work_shell(self, *, prefix):
        return BashFrame().work_shell(prefix=prefix)


class WorkShellBadRecord(_OnlyAbstract):
    """Builds a record its own check refuses; named by a ``Ref`` below."""

    type_name = "work-shell-bad-record"

    def work_shell(self, *, prefix):
        return dataclasses.replace(BashFrame().work_shell(prefix=prefix), lead="x")


def test_only_the_posix_frames_offer_a_work_shell():
    class ProjectBash(BashFrame):
        type_name = "project-bash-work-shell"

    for frame in (BashFrame(), AshFrame(), ProjectBash()):
        assert isinstance(frame.work_shell(prefix=""), WorkShellLines), frame
    for frame in (ZephyrFrame(), ZephyrSerialFrame(), RawFrame(), _OnlyAbstract()):
        assert frame.work_shell(prefix="") is None, frame


def test_the_work_shell_lines_are_pinned():
    lines = BashFrame().work_shell(prefix="P; ")
    assert lines.lead == " "
    # A restricted shell (`r` in its `$-`) starts no child: it would run unrestricted.
    assert lines.start == (
        "case $- in *r*) ;; *) if >/dev/null 2>&1 alias __otto_as_w; then :; "
        "else __otto_c=${BASH:-${0#-}}; "
        "case $__otto_c in *sh) __otto_child=1 $__otto_c;; esac; unset __otto_c; fi;; esac\n"
    )
    assert lines.proof == (
        "case ${__otto_child-} in ?*) alias __otto_as_w=:; unset __otto_child;; esac; "
        "if >/dev/null 2>&1 alias __otto_as_w; then P; :; fi; "
    )
    assert lines.readback == "$(>/dev/null 2>&1 alias __otto_as_w && echo 1)"
    assert lines.exit == (
        "if >/dev/null 2>&1 alias __otto_as_w; then case ${ZSH_VERSION:-} in ?*) "
        "setopt CHECKJOBS NOCHECKRUNNINGJOBS NOHUP;; esac; "
        "case ${BASH_VERSION:-} in ?*) shopt -u checkjobs;; esac; exit; fi"
    )
    assert len(lines.exit) == 187  # it rides a framed close line of its own
    # The history suppression runs only where the mark is owned.
    assert "then P; :; fi" in lines.proof
    every = [lines.lead, lines.start, lines.proof, lines.readback, lines.exit]
    named = {name for line in every for name in re.findall(rf"{IDENTITY_MARK_PREFIX}\w*", line)}
    assert named == {"__otto_as_w"}
    assert all(
        f"alias {name}" in line
        for line in every
        for name in re.findall(rf"{IDENTITY_MARK_PREFIX}\w*", line)
    )
    # The mark is an alias, never a variable: no line assigns one in its namespace.
    assigned = {name for line in every for name in re.findall(r"(?<!alias )\b(\w+)=", line)}
    assert assigned == {"__otto_c", "__otto_child"}
    assert not any(name.startswith(IDENTITY_MARK_PREFIX) for name in assigned)


_GOOD_LINES = BashFrame().work_shell(prefix="")


_QUOTE, _SPACES, _CR, _ONE_LINE, _ENDING, _SEMI, _PROBE_WORD, _ACTED_ON = (
    "holds a quote",
    "must hold only spaces",
    "holds a \\r",
    "must be one line, ending in its one newline",
    "holds a line ending",
    "must end in '; '",
    "would change the probe word",
    "holds a ! or a TAB",
)


@pytest.mark.parametrize(
    ("field", "value", "rule"),
    [
        *[
            (f, v, _QUOTE)
            for f, v in [
                ("lead", "'"),
                ("start", "'\n"),
                ("proof", "'; "),
                ("readback", '$"x"'),
                ("exit", "exit '"),
            ]
        ],
        ("lead", "x", _SPACES),
        ("lead", " \n", _SPACES),  # a newline would type the line early
        ("lead", "\t", _SPACES),  # a TAB completes in the person's line editor
        ("lead", "\r", _SPACES),  # a CR ends the line
        ("lead", "\x0c", _SPACES),  # readline's clear-screen; str.isspace() calls it blank
        ("start", "exec sh\r\n", _CR),
        ("start", "exec sh", _ONE_LINE),  # no newline to end it
        ("start", "exec sh\n\n", _ONE_LINE),  # an empty line after it
        ("start", "exec sh\nexit\n", _ONE_LINE),  # two lines
        ("proof", ":\n: ; ", _ENDING),
        ("proof", ":\r: ; ", _ENDING),
        ("readback", "$(echo 1)\n", _ENDING),
        ("readback", "$(echo 1)\r", _ENDING),
        ("exit", "exit\n", _ENDING),
        ("exit", "exit\r", _ENDING),
        ("proof", ":", _SEMI),  # the probe's echo would be an argument of `:`
        ("proof", "", _SEMI),
        ("readback", "x$(echo 1)", _PROBE_WORD),  # a letter extends the variable name
        ("readback", "1", _PROBE_WORD),
        ("readback", "_", _PROBE_WORD),
        ("readback", "[1]", _PROBE_WORD),  # zsh reads a subscript
        ("readback", ":-1", _PROBE_WORD),  # zsh reads a modifier
        # Each reaches a shell otto has not prepared: history expands a `!`,
        # the line editor completes at a TAB.
        ("start", "exec sh !\n", _ACTED_ON),
        ("start", "exec\tsh\n", _ACTED_ON),
        ("proof", "! :; ", _ACTED_ON),
        ("proof", ":\t; ", _ACTED_ON),
        ("readback", "$(echo !)", _ACTED_ON),
        ("readback", "$(echo\t1)", _ACTED_ON),
    ],
)
def test_a_work_shell_record_refuses_a_line_otto_could_not_type(field, value, rule):
    with pytest.raises(ValueError, match=rf"WorkShellLines\.{field}\b") as refused:
        dataclasses.replace(_GOOD_LINES, **{field: value})
    assert rule in str(refused.value)


@pytest.mark.parametrize("how", ["eager", "by_reference"])
def test_a_frame_whose_work_shell_returns_something_else_is_refused(how):
    refused = (
        r"register_command_frame\('work-shell-text'\): WorkShellText\.work_shell returned str; "
        r"it returns WorkShellLines or None"
    )
    if how == "eager":
        with pytest.raises(TypeError, match=refused):
            register_command_frame("work-shell-text", WorkShellText)
        register_command_frame("work-shell-record", WorkShellRecord)
    else:
        register_command_frame("work-shell-text", Ref(target=f"{__name__}:WorkShellText"))
        with pytest.raises(TypeError, match=refused):
            build_command_frame(type_name="work-shell-text")
        register_command_frame("work-shell-record", Ref(target=f"{__name__}:WorkShellRecord"))
    assert isinstance(build_command_frame(type_name="work-shell-record"), WorkShellRecord)


class WorkShellQuotedHistory(BashFrame):
    """A bash frame whose history suppression holds a quote, which the entry proof refuses."""

    type_name = "work-shell-quoted-history"

    def quiet_history(self) -> str:
        return "HISTFILE='/dev/null'; "


def test_a_history_suppression_the_work_shell_record_refuses_is_refused_at_registration():
    """Registration gives ``work_shell`` the frame's history suppression too, not only none."""
    with pytest.raises(
        ValueError,
        match=r"register_command_frame\('work-shell-quoted-history'\): "
        r"WorkShellQuotedHistory\.work_shell: WorkShellLines\.proof .* holds a quote",
    ):
        register_command_frame("work-shell-quoted-history", WorkShellQuotedHistory)


def test_a_record_a_frame_builds_wrong_is_refused_with_the_frames_name():
    with pytest.raises(ValueError, match=r"WorkShellBadRecord\.work_shell.*WorkShellLines\.lead"):
        register_command_frame("work-shell-bad-record", WorkShellBadRecord)


def test_a_frame_that_cannot_be_built_is_refused_as_that_not_as_its_work_shell():
    class NeedsArgument(_OnlyAbstract):
        type_name = "needs-argument"

        def __init__(self, depth):
            self.depth = depth

    class RefusesItsDefaults(_OnlyAbstract):
        type_name = "refuses-its-defaults"

        def __init__(self):
            raise ValueError("no default depth")

    with pytest.raises(
        TypeError,
        match=r"register_command_frame\('needs-argument'\): NeedsArgument\(\) could not be built: "
        r"TypeError: ",
    ):
        register_command_frame("needs-argument", NeedsArgument)
    with pytest.raises(TypeError) as refused:
        register_command_frame("refuses-its-defaults", RefusesItsDefaults)
    assert str(refused.value) == (
        "register_command_frame('refuses-its-defaults'): RefusesItsDefaults() could not be "
        "built: ValueError: no default depth"
    )
    assert "work_shell" not in str(refused.value)


def test_a_work_shell_that_raises_is_refused_naming_the_registration_and_the_hook():
    class Raises(_OnlyAbstract):
        type_name = "work-shell-raises"

        def work_shell(self, *, prefix):
            raise RuntimeError("no shell here")

    with pytest.raises(TypeError) as refused:
        register_command_frame("work-shell-raises", Raises)
    assert str(refused.value) == (
        "register_command_frame('work-shell-raises'): Raises.work_shell raised "
        "RuntimeError: no shell here"
    )
