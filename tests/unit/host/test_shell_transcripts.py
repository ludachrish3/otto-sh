r"""Each frame's transcript model against the recorded bed, and the Zephyr frames against the kit.

``shell_transcripts/*.json`` holds what each bed shell really sent for each
framed command (``make shell-transcripts``).
``tests/_fixtures/shell_transcripts.py`` loads it and models it per frame; the
kit (:func:`~otto.testing.assert_command_frame_conforms`) drives the frames
through those models.
"""

import pytest

from otto.host.binary_loader import LlextHexLoader
from otto.host.command_frame import (
    BashFrame,
    CommandFrame,
    SessionMarkers,
    ZephyrFrame,
    ZephyrSerialFrame,
    command_value,
    follow_command,
    strip_zephyr_levels,
)
from otto.testing import OutputCase, assert_command_frame_conforms
from tests._fixtures.paths import ensure_custom_hosts_on_path
from tests._fixtures.shell_transcripts import (
    ERROR_OFF,
    ERROR_ON,
    EXEC_RESTORED,
    ZEPHYR_EXTRA_COMMANDS,
    ZEPHYR_MODELS,
    ZEPHYR_PROMPT,
    bash_recorded,
    recording_markers,
    recordings,
    zephyr_inline_transcript,
    zephyr_output,
    zephyr_recorded_output,
    zephyr_serial_transcript,
    zephyr_transcript,
)

ensure_custom_hosts_on_path()
from custom_hosts.zephyr_inline import ZephyrInlineRetcodeFrame

M = SessionMarkers.for_session(session_id="5e55a1e0")


def over(frame: CommandFrame, text: str, *, m: SessionMarkers) -> bool | None:
    """Return what *frame*'s test says of a command whose whole reply so far is *text*."""
    follow = follow_command(frame, m=m)
    assert follow is not None
    return follow(text)


_ZEPHYR_FRAMES = {
    "zephyr": ZephyrFrame,
    "zephyr-serial": ZephyrSerialFrame,
    "zephyr-inline": ZephyrInlineRetcodeFrame,
}


@pytest.mark.parametrize("stem", sorted(recordings()))
def test_each_model_reproduces_its_recorded_transcript(stem):
    r"""The frame's model, given a recorded command's output and exit code, rebuilds its buffer.

    What is circular: no recording states the program's output on its own (the
    recorded ``value`` is what otto returned then, trimmed), so it is derived
    from the buffer, positionally — between BEGIN's lines and the model's tail
    — and that derivation shares the model's view of where the output starts.

    What is not: the model then rebuilds every byte of the buffer, head and
    tail included (the previous END's rejection, each prompt, BEGIN's
    rejection, ``retval`` / ``retCode``, the colours, END), from the output,
    the exit code and the markers alone, for every recorded command; the
    derived output must have the README's shape (every line ending ``\r\n``,
    no other ``\r``, the error wrapper only around error output); and the
    frame must parse each recorded buffer to the derived output's value and
    the recorded exit code.
    """
    data = recordings()[stem]
    m = recording_markers(data)
    assert data["markers"] == {"begin": m.begin, "end_prefix": m.end_prefix}
    assert data["commands"], data["element"]
    for i, entry in enumerate(data["commands"]):
        buffer, rc = entry["buffer"], entry["retcode"]
        if data["frame"] == "bash":
            begin = buffer.index(m.begin)
            start = begin + len(m.begin) + 1
            end = buffer.index(m.end_prefix, start)
            output = buffer[start:end]
            head = buffer[:begin].removesuffix("> ")
            ps1 = head.removeprefix("\n")
            flag = EXEC_RESTORED if entry["entry"] == "exec" else ""
            assert (
                bash_recorded(output, retcode=rc, m=m, ps1=ps1, first=i == 0, flag=flag) == buffer
            )
            frame = BashFrame()
            found = frame.end_pattern(m).search(buffer)
            assert found is not None
            assert found.group(frame.END_FLAG_GROUP) == flag
            assert frame.parse_output(buffer, cmd=entry["cmd"], m=m) == command_value(output)
            assert command_value(output) == entry["value"]
        else:
            model = ZEPHYR_MODELS[data["frame"]]
            recorded = zephyr_recorded_output(data, entry)
            text = recorded.text
            rebuilt = model.build(recorded.sent, retcode=rc, m=m, prompt=model.prompt)
            assert rebuilt == buffer, entry["cmd"]
            if not recorded.levels:
                assert recorded.sent == zephyr_output(text, error=False), entry["cmd"]
            frame = _ZEPHYR_FRAMES[data["frame"]]()
            assert frame.parse_output(buffer, cmd=entry["cmd"], m=m) == command_value(text)
        assert frame.extract_retcode(buffer, m=m) == rc
        assert buffer == entry["raw"] or data["terminal_mapping"] == "onlcr"


def test_the_zephyr_frame_passes_the_kit():
    assert_command_frame_conforms(ZephyrFrame, transcript=zephyr_transcript)


def test_the_zephyr_serial_frame_passes_the_kit():
    assert_command_frame_conforms(ZephyrSerialFrame, transcript=zephyr_serial_transcript)


def test_the_custom_zephyr_frame_passes_the_kit():
    assert_command_frame_conforms(ZephyrInlineRetcodeFrame, transcript=zephyr_inline_transcript)


def test_a_blank_line_and_trailing_spaces_survive():
    buf = zephyr_transcript(OutputCase(id="x", command="x", writes=b"\na  \n\n"), M)
    assert ZephyrFrame().parse_output(buf, cmd="x", m=M) == "\na  \n"


def test_the_cursor_moves_in_help_survive():
    case = OutputCase(id="help", command="help", writes=b"  devmem : x\n\x1b[17CUsage:\n")
    buf = zephyr_transcript(case, M)
    assert ZephyrFrame().parse_output(buf, cmd="help", m=M) == "  devmem : x\n\x1b[17CUsage:"


#: Each message-level shape the bed sent, and the value the README's rule gives
#: it: every colour and reset the shell adds removed wherever it falls, ``\r\n``
#: read as ``\n``, then one final newline dropped. Written from the recorded
#: ``raw`` bytes by hand, never from a frame.
_LEVEL_VALUES = {
    "fs cat /nonexistent /nonexistent2": (
        "Failed to obtain file /nonexistent (err: -2)\n"
        "Failed to obtain file /nonexistent2 (err: -2)"
    ),
    "log enable inf otto_nope1 otto_nope2": (
        "otto_nope1: unknown source name.\notto_nope2: unknown source name."
    ),
    "dynamic show": "Please add some commands first.",
    "llext call_fn otto_nope otto_nope": "No such extension otto_nope",
}

_WARN_THEN_ERROR = (
    "This command is deprecated as it is a duplicate. "
    "Use 'log enable' command from logging commands set.\n"
    "Unable to find log source: otto_nope"
)


def _recorded_extra_entries() -> "list[pytest.ParameterSet]":
    return [
        pytest.param(stem, entry["cmd"], id=f"{stem}-{entry['cmd']}")
        for stem, data in recordings().items()
        if data["frame"] in ZEPHYR_MODELS
        for entry in data["commands"]
        if entry["cmd"] in ZEPHYR_EXTRA_COMMANDS
    ]


@pytest.mark.parametrize(("stem", "cmd"), _recorded_extra_entries())
def test_every_message_level_wrapper_is_removed_wherever_it_falls(stem, cmd):
    data = recordings()[stem]
    entry = next(one for one in data["commands"] if one["cmd"] == cmd)
    m = recording_markers(data)
    value = _ZEPHYR_FRAMES[data["frame"]]().parse_output(entry["buffer"], cmd=cmd, m=m)
    for colour in ["\x1b[1;31m", "\x1b[1;33m", "\x1b[m"]:
        assert colour not in value
    if cmd in _LEVEL_VALUES:
        assert value == _LEVEL_VALUES[cmd]
    elif cmd == "kernel log_level otto_nope 1" and data["release"] == "zephyr-4.4":
        assert value == _WARN_THEN_ERROR
    elif cmd == "devmem" and data["release"] != "zephyr-2.7":
        # An error line, then the command's help: the formatter's cursor moves stay.
        assert value.startswith(
            "devmem: wrong parameter count\ndevmem - Read/write physical memory\n\x1b[9CUsage:\n"
        )


def test_the_absent_extension_line_after_other_output_reports_not_loaded():
    """The consumer reads ``No such extension`` wherever the line falls in a value."""
    recorded = next(
        entry["value"]
        for data in recordings().values()
        for entry in data["commands"]
        if entry["cmd"] == "llext call_fn otto_nope otto_nope"
    )
    loader = LlextHexLoader()
    assert loader.reports_not_loaded(f"ok\n{recorded}", "otto_nope")
    # A build that prints the line through `shell_error`: the frame, not the
    # loader, removes the colouring, so the loader reads the frame's value.
    coloured = f"ok\r\n\x1b[1;31m{recorded}\r\n\x1b[m"
    assert not loader.reports_not_loaded(coloured, "otto_nope")
    assert loader.reports_not_loaded(strip_zephyr_levels(coloured), "otto_nope")
    assert not loader.reports_not_loaded(f"ok\n{recorded}", "otto_no")
    assert not loader.reports_not_loaded(f"ok\n{recorded}_two", "otto_nope")


_FRAMED = [
    (stem, i)
    for stem, data in sorted(recordings().items())
    if data["frame"] != "bash"
    for i in range(len(data["commands"]) - 1)
]


@pytest.mark.parametrize(("stem", "i"), _FRAMED)
def test_a_recorded_command_is_over_at_its_prompt_and_not_before(stem, i):
    """The next recording starts with what the shell still sent for this command's END line.

    So a recorded buffer and the head of the next one are what a release
    reads: over at its last byte, not over at any byte before, and not
    certain once anything else follows.
    """
    data = recordings()[stem]
    m = recording_markers(data)
    frame = _ZEPHYR_FRAMES[data["frame"]]()
    buffer, following = (data["commands"][n]["buffer"] for n in (i, i + 1))
    rest = following[: following.index("\r\n" + ERROR_ON + m.begin)]
    whole = buffer + rest
    assert over(frame, whole, m=m) is True
    piecewise = follow_command(frame, m=m)
    assert piecewise is not None
    assert [piecewise(byte) for byte in whole] == [False] * (len(whole) - 1) + [True]
    for more in ("\r\n", " ", "\r\n[00:01] <inf> net: up\r\n" + rest):
        assert over(frame, whole + more, m=m) is None


def test_the_bash_frame_cannot_tell_when_its_command_is_over():
    """Its recorded buffers show the prompt joined to the continuation prompt, never alone."""
    assert follow_command(BashFrame(), m=M) is None


REPLY = zephyr_transcript(OutputCase(id="x", command="x", writes=b"a\n"), M)
"""A finished reply up to its END token."""
ANSWER = ": command not found\r\n" + ERROR_OFF + ZEPHYR_PROMPT
"""What the shell still sends for END."""


def test_a_finished_reply_is_over_at_its_prompt():
    assert over(ZephyrFrame(), REPLY + ANSWER, m=M) is True


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(": command not found", "", id="no-rejection"),
        pytest.param(": command not found", ": see below", id="another-text"),
        pytest.param("\r\n0\r\n", "\r\nnone\r\n", id="no-exit-code"),
        pytest.param("\r\n0\r\n", "\r\n0\r\nmore ", id="a-longer-prompt-ran-END"),
        pytest.param(" not found\r\n", " not found\r\nmore ", id="a-longer-prompt-after-BEGIN"),
        pytest.param(
            ": command not found\r\n",
            ": command not found\r\n[00:01] <inf> net: up\r\n",
            id="a-log-message",
        ),
    ],
)
def test_a_reply_laid_out_otherwise_proves_nothing(old, new):
    """What follows END repeats what followed BEGIN, and it is not what the shell answers."""
    assert old in REPLY
    begin, rest = REPLY.split(M.begin, 1)
    changed = begin + M.begin + rest.replace(old, new, 1)
    after = changed.split(M.begin, 1)[1].split("\r\n")
    repeated = "\r\n".join(after[: ZephyrFrame.shell_lines_after_begin])
    assert over(ZephyrFrame(), changed + repeated, m=M) is None


def test_markers_and_prompts_alone_prove_nothing():
    assert over(ZephyrFrame(), f"{M.begin}\r\nP\r\n{M.end_prefix}\r\nP", m=M) is None


def test_a_long_reply_is_followed_without_being_kept():
    """Each piece costs its own length, so a flood does not use up the time of a release."""
    head, tail = REPLY.split("a\r\n", 1)
    follow = follow_command(ZephyrFrame(), m=M)
    assert follow is not None
    assert follow(head) is False
    for _ in range(500):
        assert follow("x" * 4000 + "\r\n") is False
        assert len(follow._kept) < 6000
    assert follow("y" * 100_000) is False
    assert len(follow._kept) < 6000
    assert follow("\r\n" + tail) is False
    assert follow(ANSWER) is True


def test_output_that_repeats_the_begin_line_is_not_kept_either():
    head, tail = REPLY.split("a\r\n", 1)
    follow = follow_command(ZephyrFrame(), m=M)
    assert follow is not None
    assert follow(head) is False
    for _ in range(500):
        assert follow(f"{M.begin}: command not found\r\n" + "x" * 90 + "\r\n") is False
        assert len(follow._kept) < 6000
    assert follow(tail) is False
    assert follow(ANSWER) is True


@pytest.mark.parametrize("name", ["zephyr", "zephyr-inline"])
def test_the_answer_to_begin_is_not_the_end_of_the_command_as_well(name):
    """The command's own exit code and prompt are missing."""
    code = "" if name == "zephyr" else "retCode = -8\r\n"
    answer = f": command not found\r\n{code}P"
    text = f"{M.begin}{answer}\r\n{M.end_prefix}{answer}"
    assert over(_ZEPHYR_FRAMES[name](), text, m=M) is None


@pytest.mark.parametrize(
    "name",
    [
        "frame",
        "frame_exec",
        "typed",
        "identity_guard",
        "own_body",
        "_own_exec_body",
        "quoted_body",
        "end_pattern",
    ],
)
def test_a_subclass_with_other_lines_cannot_tell_until_it_says_so(name):
    changed = type("Changed", (ZephyrFrame,), {name: getattr(ZephyrFrame, name)})
    assert follow_command(changed(), m=M) is None
    stated = type("Stated", (changed,), {"tells_command_over": True})
    assert follow_command(stated(), m=M) is not None
