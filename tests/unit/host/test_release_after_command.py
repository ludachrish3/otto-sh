"""A one-client line is closed when its last framed command is over, not after a pause.

After a framed command the end is an event: the answer to otto's END line and
the prompt behind it. The release closes at once when it has seen both, and
reads on for them, however long the device pauses, while they are missing. Where
otto does not know what the line will still say, only silence ends the release.

The hosts' silence is set either far longer than a test may take, so a close
that waited for it fails, or far shorter than the device's pause, so a close
that believed the pause fails.
"""

import asyncio
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

import pytest

from otto.host import telnet
from otto.host.command_frame import CommandFrame, ZephyrFrame, ZephyrSerialFrame
from otto.host.console import ConsoleClient
from otto.host.options import ConsoleOptions, TelnetOptions
from otto.host.session import TelnetSession
from otto.host.telnet import DrainEnd, ReadGateClosed, TelnetClient
from otto.utils import wait_for_async
from tests.unit.host._zephyr_peer import AFTER_END, PROMPT, ZephyrPeer, at_once

NEVER = 30.0
"""A silence no test waits out: with it, only the event can end a release."""
SHORT = 0.05
"""A silence shorter than every pause here: with it, believing a pause cuts the device off."""
PAUSE = 0.3
"""How long a stock Zephyr takes to send a lost packet again."""

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def opened(
    peer: ZephyrPeer, *, quiet: float, term: str = "telnet", frame: CommandFrame | None = None
) -> AsyncIterator[TelnetSession]:
    """A session on *peer* through the client of *term*, ready for commands."""
    extra = {"connect_minwait": 0, "connect_maxwait": 0.05}
    kwargs: dict[str, Any] = {"command_frame": frame or ZephyrFrame(), "init_timeout": 5.0}
    if term == "telnet":
        client: Any = TelnetClient(
            host="127.0.0.1",
            user="",
            password=None,
            release_quiet=quiet,
            options=TelnetOptions(
                login=False,
                port=peer.port,
                echo_negotiation_timeout=0.05,
                single_client_console=True,
                extra=extra,
            ),
        )
        kwargs["client"] = client
    else:
        client = ConsoleClient(
            host="127.0.0.1",
            port=peer.port,
            user="",
            password=None,
            release_quiet=quiet,
            options=ConsoleOptions(
                server="s",
                port=1,
                login=False,
                logout=False,
                settle=0,
                echo_negotiation_timeout=0.05,
                extra=extra,
            ),
        )
        kwargs["console_client"] = client
    await client.connect()
    session = TelnetSession(client.reader, client.writer, **kwargs)
    try:
        yield session
    finally:
        client.abort()


async def closed(session: TelnetSession, peer: ZephyrPeer) -> float:
    """Close *session*; the seconds it took, once the peer has seen the connection end."""
    loop = asyncio.get_running_loop()
    start = loop.time()
    await session.close()
    took = loop.time() - start
    await asyncio.wait_for(peer.closed.wait(), 2.0)
    return took


@pytest.fixture
def aborts(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every abort of a stream."""
    calls: list[Any] = []
    real = telnet.abort_telnet_stream

    def spy(writer: Any, transport: Any) -> None:
        calls.append(transport)
        real(writer, transport)

    monkeypatch.setattr(telnet, "abort_telnet_stream", spy)
    return calls


class TestTheEvent:
    @pytest.mark.parametrize("term", ["telnet", "console"])
    async def test_a_finished_command_closes_at_once_and_types_nothing(self, term, aborts):
        async with ZephyrPeer() as peer, opened(peer, quiet=NEVER, term=term) as session:
            peer.outputs[b"help"] = at_once(b"Available commands:\r\n")
            result = await session.run_cmd(cmd="help")
            assert result.output == "Available commands:"
            typed = bytes(peer.typed)
            assert await closed(session, peer) < 1.0
            assert peer.closed_in_silence is True
            assert bytes(peer.typed) == typed
            assert aborts == []

    @pytest.mark.parametrize("term", ["telnet", "console"])
    async def test_a_prompt_that_comes_late_is_waited_for(self, term, aborts):
        """The packet with the prompt was lost: the device sends it again after its pause."""
        async with ZephyrPeer() as peer, opened(peer, quiet=SHORT, term=term) as session:
            rest = AFTER_END.removesuffix(PROMPT)
            peer.after_end = at_once(rest, PROMPT, every=PAUSE)
            await session.run_cmd(cmd="help")
            assert await closed(session, peer) >= PAUSE / 2
            assert peer.closed_in_silence is True
            assert aborts == []

    async def test_the_answer_may_arrive_a_byte_at_a_time(self, aborts):
        async with ZephyrPeer() as peer, opened(peer, quiet=NEVER) as session:
            pieces = [AFTER_END[n : n + 1] for n in range(len(AFTER_END))]
            peer.after_end = at_once(*pieces, every=0.005)
            await session.run_cmd(cmd="help")
            assert await closed(session, peer) < 1.0
            assert peer.closed_in_silence is True
            assert aborts == []

    @pytest.mark.parametrize("ended_by", ["close", "cancel"])
    async def test_a_command_that_still_runs_is_read_to_its_end(self, ended_by, aborts):
        """The device prints, pauses, prints more, and only then runs what follows the command."""
        async with ZephyrPeer() as peer, opened(peer, quiet=SHORT) as session:
            await session.run_cmd(cmd="first")
            peer.outputs[b"slow"] = at_once(b"one\r\n", b"two\r\n", every=PAUSE)
            seen: list[str] = []
            run = asyncio.create_task(session.run_cmd(cmd="slow", on_output=seen.append))
            await asyncio.wait_for(peer.begun[b"slow"].wait(), 2.0)
            assert not run.done()
            if ended_by == "cancel":
                run.cancel()
                with suppress(asyncio.CancelledError):
                    await run
            # Under a run, the manager closes the client, not the session.
            await session._holder.close()
            with suppress(ConnectionError, asyncio.CancelledError):
                await run
            await asyncio.wait_for(peer.closed.wait(), 2.0)
            assert peer.closed_in_silence is True
            assert aborts == []

    async def test_a_line_typed_begin_first_is_followed_to_its_end(self, aborts):
        async with (
            ZephyrPeer() as peer,
            opened(peer, quiet=NEVER, term="console", frame=ZephyrSerialFrame()) as session,
        ):
            await session.run_cmd(cmd="help")
            assert await closed(session, peer) < 1.0
            assert peer.closed_in_silence is True
            assert aborts == []

    async def test_the_last_of_two_commands_decides(self):
        async with ZephyrPeer() as peer, opened(peer, quiet=SHORT) as session:
            await session.run_cmd(cmd="one")
            peer.after_end = at_once(AFTER_END, after=PAUSE)
            await session.run_cmd(cmd="two")
            await closed(session, peer)
            assert peer.closed_in_silence is True

    async def test_a_device_that_hangs_up_ends_the_wait(self):
        async with ZephyrPeer() as peer, opened(peer, quiet=NEVER) as session:
            peer.after_end = at_once(b": command", AFTER_END, every=NEVER)
            await session.run_cmd(cmd="help")
            peer.end_connection.set()
            assert await closed(session, peer) < 1.0

    async def test_an_event_that_never_comes_ends_in_an_abort(self, aborts, monkeypatch):
        """A pause is never taken for the end: the bound runs out, and the stream is aborted."""
        monkeypatch.setattr(telnet, "CONSOLE_QUIESCE_BUDGET", 0.5)
        async with ZephyrPeer() as peer, opened(peer, quiet=SHORT) as session:
            peer.after_end = at_once(b": command", AFTER_END, every=NEVER)
            await session.run_cmd(cmd="help")
            assert await closed(session, peer) >= 0.4
            assert len(aborts) == 1


class TestNoEvent:
    """What ends each of these releases is the host's silence."""

    QUIET = 0.4

    async def _silence_ended(self, session: TelnetSession, peer: ZephyrPeer) -> None:
        assert await closed(session, peer) >= self.QUIET
        assert peer.closed_in_silence is True

    async def test_a_raw_line_after_the_command(self, aborts):
        async with ZephyrPeer() as peer, opened(peer, quiet=self.QUIET) as session:
            await session.run_cmd(cmd="help")
            peer.outputs[b"more"] = at_once(b"more\r\n", b"last\r\n", every=PAUSE)
            await session.send("more\n")
            await self._silence_ended(session, peer)
            assert aborts == []

    async def test_output_nobody_asked_for_after_the_prompt(self, aborts):
        async with ZephyrPeer() as peer, opened(peer, quiet=self.QUIET) as session:
            peer.after_end = at_once(AFTER_END + b"\r\n[00:01] <inf> net: up\r\n" + PROMPT)
            await session.run_cmd(cmd="help")
            await self._silence_ended(session, peer)
            assert aborts == []

    async def test_a_prompt_inside_other_output_is_no_end(self, aborts):
        """The answer's place holds something else that ends as the prompt does."""
        async with ZephyrPeer() as peer, opened(peer, quiet=self.QUIET) as session:
            peer.after_end = at_once(b": see " + PROMPT)
            await session.run_cmd(cmd="help")
            await self._silence_ended(session, peer)
            assert aborts == []

    async def test_a_shell_that_was_opened_and_not_used(self):
        async with ZephyrPeer() as peer, opened(peer, quiet=self.QUIET) as session:
            await session._ensure_initialized()
            await self._silence_ended(session, peer)

    async def test_a_command_that_was_stopped_and_recovered_from(self):
        async with ZephyrPeer() as peer, opened(peer, quiet=self.QUIET) as session:
            await session.run_cmd(cmd="first")
            peer.outputs[b"slow"] = at_once(b"one\r\n", after=0.4)
            assert not (await session.run_cmd(cmd="slow", timeout=0.2)).is_ok
            await self._silence_ended(session, peer)

    async def test_a_frame_that_cannot_tell(self):
        class Quiet(ZephyrFrame):
            type_name = "zephyr-cannot-tell"

            def command_over(self, *, m):
                return None

        async with ZephyrPeer() as peer, opened(peer, quiet=self.QUIET, frame=Quiet()) as session:
            await session.run_cmd(cmd="help")
            await self._silence_ended(session, peer)

    async def test_what_an_expect_read_after_the_command_counts(self):
        """The caller read the prompt, not the release: the command is over all the same."""
        async with ZephyrPeer() as peer, opened(peer, quiet=NEVER) as session:
            await session.run_cmd(cmd="help")
            await session.expect(re.compile(r"~\$ "), timeout=2.0)
            assert await closed(session, peer) < 1.0


class TestTheEvidenceIsOfOneExchange:
    """What was seen of a command says nothing once more is typed or its read was given up."""

    QUIET = 0.4

    async def test_a_line_typed_after_the_close_took_the_stream_is_refused(self, aborts):
        """Nothing of it reaches the device, so the command's end still ends the close."""
        async with ZephyrPeer() as peer, opened(peer, quiet=NEVER) as session:
            peer.after_end = at_once(AFTER_END.removesuffix(PROMPT), PROMPT, every=PAUSE)
            await session.run_cmd(cmd="help")
            closing = asyncio.create_task(session._holder.close())
            await asyncio.sleep(0)
            assert session._holder.reader is None
            with pytest.raises(ReadGateClosed):
                await session.write_transport(data="more\n")
            await asyncio.wait_for(closing, 1.5)
            await asyncio.wait_for(peer.closed.wait(), 2.0)
            assert b"more" not in peer.typed
            assert peer.closed_in_silence is True
            assert aborts == []

    async def test_a_close_between_two_chunks_stops_the_command(self, aborts):
        """The rest is never typed, and of half a command nothing can tell the end."""
        async with ZephyrPeer() as peer, opened(peer, quiet=self.QUIET) as session:
            await session.run_cmd(cmd="first")
            session._write_chunk_size, session._write_chunk_delay = 8, 0.05
            begun = asyncio.Event()
            sent: list[int] = []

            def progress(so_far: int, _total: int) -> None:
                sent.append(so_far)
                begun.set()

            run = asyncio.create_task(session.run_cmd(cmd="slow", write_progress=progress))
            await asyncio.wait_for(begun.wait(), 2.0)
            took = await closed(session, peer)
            assert not (await run).is_ok
            assert sent == [8]
            assert took >= self.QUIET
            assert aborts == []

    async def test_a_pattern_refused_before_anything_was_typed_changes_nothing(self):
        async with ZephyrPeer() as peer, opened(peer, quiet=NEVER) as session:
            await session.run_cmd(cmd="help")
            with pytest.raises(ValueError, match="not a valid pattern"):
                await session.run_cmd(cmd="more", expects=[("(", "x")])
            assert await closed(session, peer) < 1.0

    async def test_a_command_that_cannot_be_encoded_changes_nothing(self):
        """Not one byte of it was written, so no reply of it can come."""
        async with ZephyrPeer() as peer, opened(peer, quiet=NEVER) as session:
            await session.run_cmd(cmd="help")
            with pytest.raises(UnicodeEncodeError):
                await session.write_transport(data="\udcff")
            with pytest.raises(UnicodeEncodeError):
                await session.run_cmd(cmd="echo \udcff")
            assert await closed(session, peer) < 1.0

    async def test_text_after_the_end_counts_whatever_the_frame_says(self):
        """A test that would answer True for ever is not asked about more than the end."""

        class Sure(ZephyrFrame):
            type_name = "zephyr-sure"

            def command_over(self, *, m):
                return lambda _text: True

        async with ZephyrPeer() as peer, opened(peer, quiet=SHORT, frame=Sure()) as session:
            await session.run_cmd(cmd="help")
            exchange = session._exchange
            assert exchange is not None
            exchange.hear("more")
            assert exchange.over(b"") is None

    async def test_a_command_after_one_whose_reply_was_never_read(self, aborts):
        """The second command's read ends at the first one's END line, and the second still runs."""

        def refuse(_sent: int, _total: int) -> None:
            raise RuntimeError("progress")

        async with ZephyrPeer() as peer, opened(peer, quiet=self.QUIET) as session:
            await session.run_cmd(cmd="first")
            peer.before_a_line = 0.15
            with pytest.raises(RuntimeError, match="progress"):
                await session.run_cmd(cmd="help", write_progress=refuse)
            await session.run_cmd(cmd="slow")
            assert not peer.silent.is_set()
            await closed(session, peer)
            assert peer.closed_in_silence is True
            assert aborts == []

    async def test_a_confirmed_recovery_makes_the_next_command_count_again(self):
        async with ZephyrPeer() as peer, opened(peer, quiet=NEVER) as session:
            await session.run_cmd(cmd="first")
            peer.outputs[b"slow"] = at_once(b"one\r\n", after=0.4)
            assert not (await session.run_cmd(cmd="slow", timeout=0.2)).is_ok
            await session.run_cmd(cmd="help")
            assert await closed(session, peer) < 1.0

    async def test_a_close_in_the_pause_after_the_last_chunk(self, aborts):
        """A paced write waits after its last piece, and the command is typed by then."""
        async with ZephyrPeer() as peer, opened(peer, quiet=SHORT) as session:
            await session.run_cmd(cmd="first")
            peer.outputs[b"slow"] = at_once(b"one\r\n", b"two\r\n", every=PAUSE)
            session._write_chunk_size, session._write_chunk_delay = 64, 0.02
            whole = asyncio.Event()

            def progress(sent: int, total: int) -> None:
                if sent == total:
                    whole.set()

            run = asyncio.create_task(session.run_cmd(cmd="slow", write_progress=progress))
            await asyncio.wait_for(whole.wait(), 2.0)
            await session._holder.close()
            with suppress(ConnectionError):
                await run
            await asyncio.wait_for(peer.closed.wait(), 2.0)
            assert peer.closed_in_silence is True
            assert aborts == []


class TestWhatAStoppedReadLeft:
    async def test_it_counts_as_heard(self):
        """A read stopped after it took text from the stream still holds that text."""
        async with ZephyrPeer() as peer, opened(peer, quiet=NEVER) as session:
            await session.run_cmd(cmd="help")
            await wait_for_async(
                lambda: bytes(session._reader._buffer) == AFTER_END,
                2.0,
                interval=0.01,
                on_timeout="the answer never came",
            )
            await session._reader.readexactly(len(AFTER_END))
            session._unreturned = AFTER_END[:5].decode()
            session._taken += AFTER_END[5:]
            assert await closed(session, peer) < 1.0


class TestTheDrainDecides:
    """The one loop that says when the device has finished, on scripted answers."""

    @staticmethod
    def _reader(*chunks: bytes) -> asyncio.StreamReader:
        reader = asyncio.StreamReader()
        for chunk in chunks:
            reader.feed_data(chunk)
        return reader

    async def _drain(
        self, reader: Any, answers: list[bool | None], *, quiet: float, left: float = 0.3
    ) -> DrainEnd:
        deadline = asyncio.get_running_loop().time() + left
        script = iter(answers)
        return await telnet._drain_to_quiet(
            reader, deadline, quiet=quiet, command_over=lambda _data: next(script)
        )

    async def test_a_command_not_over_at_the_deadline_is_not_quiet(self):
        assert await self._drain(self._reader(), [False], quiet=SHORT) is DrainEnd.DEADLINE

    async def test_a_silence_the_deadline_cut_short_is_not_quiet(self):
        assert await self._drain(self._reader(), [None], quiet=NEVER) is DrainEnd.DEADLINE

    async def test_a_line_nobody_can_judge_is_quiet_after_the_silence(self):
        assert await self._drain(self._reader(), [None], quiet=SHORT) is DrainEnd.SILENCE

    async def test_what_the_reader_still_holds_is_judged_before_the_close(self):
        """The command is over by what was read, and the device has already said more."""
        reader = self._reader(b"more")
        assert await self._drain(reader, [True, None], quiet=SHORT) is DrainEnd.SILENCE
        assert not reader._buffer

    async def test_a_line_over_from_the_start_is_not_read(self):
        assert await self._drain(self._reader(), [True], quiet=NEVER) is DrainEnd.EVENT

    async def test_a_device_that_hung_up(self):
        reader = self._reader()
        reader.feed_eof()
        assert await self._drain(reader, [False], quiet=NEVER) is DrainEnd.EOF

    async def test_a_command_over_only_when_the_time_has_run_out_does_not_count(self):
        assert await self._drain(self._reader(), [True], quiet=SHORT, left=-1) is DrainEnd.DEADLINE

    async def test_a_recognition_that_outlasts_the_deadline_does_not_count(self):
        def slow(data: bytes) -> bool:
            if data:
                time.sleep(0.1)  # the recogniser itself holds the loop
            return bool(data)

        deadline = asyncio.get_running_loop().time() + 0.05
        ended = await telnet._drain_to_quiet(
            self._reader(b"x"), deadline, quiet=NEVER, command_over=slow
        )
        assert ended is DrainEnd.DEADLINE


class TestWhichCommandsAreFollowed:
    async def test_none_on_a_line_that_serves_many(self):
        """There the release waits for nothing, so the reply is not followed either."""
        async with ZephyrPeer() as peer, opened(peer, quiet=SHORT) as session:
            session._holder.options.single_client_console = False
            await session.run_cmd(cmd="help")
            assert session._exchange is None
            assert session._holder._exchange is None

    async def test_one_whose_frame_types_more_after_end_is_not(self, aborts):
        """The inherited test would take the prompt before the added line for the end."""

        class Adds(ZephyrFrame):
            type_name = "zephyr-adds"

            def frame(self, cmd, *, m):
                return super().frame(cmd, m=m) + "kernel version\r"

        async with ZephyrPeer() as peer, opened(peer, quiet=0.4, frame=Adds()) as session:
            await session._ensure_initialized()
            peer.before_a_line = 0.15
            await session.run_cmd(cmd="help")
            await closed(session, peer)
            assert peer.closed_in_silence is True
            assert aborts == []


class TestWhatDropsTheEvidence:
    async def test_every_write_and_read_of_the_client_itself(self):
        async with ZephyrPeer() as peer, opened(peer, quiet=SHORT, term="console") as session:
            client = session.console_client
            assert client is not None
            for touch in (
                lambda: client._write(b"x"),
                lambda: client._send_naws(80, 24),
            ):
                await session.run_cmd(cmd="help")
                assert client._exchange is not None
                touch()
                assert client._exchange is None
            await session.run_cmd(cmd="help")
            await client._read_chunk(0.01)
            assert client._exchange is None

    async def test_a_new_stream_starts_without_any(self):
        async with ZephyrPeer() as peer, opened(peer, quiet=SHORT) as session:
            await session.run_cmd(cmd="help")
            client = session._holder
            client._install(client.reader, client.writer)
            assert client._exchange is None

    async def test_a_logout_is_followed_by_silence(self, monkeypatch):
        """The logout types a line of its own, so the last command's end says nothing."""
        from otto.host import console

        given: list[Any] = []

        async def release(*args: Any, command_over: Any = None, **kwargs: Any) -> None:
            given.append(command_over)

        monkeypatch.setattr(console, "release_telnet_stream", release)
        for owes in (False, True):
            async with ZephyrPeer() as peer, opened(peer, quiet=SHORT, term="console") as session:
                client = session.console_client
                assert client is not None
                await session.run_cmd(cmd="help")
                await session.expect(re.compile(r"~\$ \x1b\[m"), timeout=2.0)

                async def logout(_reader: Any, writer: Any, client: Any = client) -> None:
                    client._write(b"exit\r", writer)

                monkeypatch.setattr(client, "logout", logout)
                monkeypatch.setattr(client.options, "logout", owes)
                client._logged_in = owes
                await client.close()
        assert [over(b"") for over in given] == [True, None]
