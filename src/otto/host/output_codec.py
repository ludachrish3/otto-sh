"""How otto decodes the bytes a host's command prints into text.

One decision for every reader of command output, so no two sessions can decode
the same bytes differently: UTF-8, with a byte that is not valid UTF-8 replaced
(U+FFFD) instead of raised. The contract it serves is
:ref:`command-output-contract`.

A leaf on purpose: it imports none of otto's modules but the leaf
``otto.cancel_safe``, so a light module such as
:mod:`otto.host.console` can use it without loading the session layer.
"""

import asyncio
import codecs
import functools
import re
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from typing_extensions import final

from ..cancel_safe import cancel_until_done

OUTPUT_ENCODING = "utf-8"
"""The encoding otto decodes a command's output bytes with.

The readers that turn a command's output bytes into text use it: through
:func:`output_decoder`, the ssh, telnet and local shell sessions and the
interactive bridge; and the console login client's line reads.
"""

READ_CHUNK = 2**16
"""How many bytes a shell session's reader asks its stream for at a time.

The ssh and local shell sessions' :class:`PatternReader` both read this
much, so a long line arrives in a few reads, not one read per byte.
"""

OUTPUT_ERRORS = "replace"
"""How a byte that is not valid :data:`OUTPUT_ENCODING` is decoded: replaced
with U+FFFD, never raised (:ref:`command-output-contract`). asyncssh's own
default is ``strict``, which turns such a byte into a ``ProtocolError``, so a
channel that reads output passes this explicitly."""


def output_decoder() -> codecs.IncrementalDecoder:
    """Return a fresh decoder for one output stream that arrives in pieces.

    A multi-byte character can be split across two reads (a one-byte read
    always splits it). Decoding each read on its own turns the halves into
    U+FFFD; this decoder holds an incomplete tail until the next read
    completes it. Hold one per stream, for the stream's life.
    """
    return codecs.getincrementaldecoder(OUTPUT_ENCODING)(errors=OUTPUT_ERRORS)


def held_bytes(decoder: codecs.IncrementalDecoder) -> bytes:
    """Return the incomplete character *decoder* is holding, as bytes.

    A stream handed on from a decoding reader to a byte-level one carries these
    after the decoded text, so the character is completed downstream instead of
    being lost.
    """
    held, _flag = decoder.getstate()
    return held


@final
@dataclass(frozen=True, kw_only=True)
class ReadMatch:
    r"""What one read through a pattern consumed, and where and how the pattern matched.

    The reader that found the match hands it out, so no caller works it out
    again from the text: the text holds only what the read consumed, and a
    search over it alone can find another alternative (``A\Z`` and ``A``
    on ``"AB"`` match differently once the ``B`` is cut off).
    """

    data: str
    """The text consumed, the match included; what ``read_transport_until`` returns."""
    start: int
    """Where the match begins in :attr:`data`; it ends where :attr:`data` ends."""
    names: frozenset[str]
    """The pattern's named groups that took part in the match."""

    @classmethod
    def from_match(cls, match: "re.Match[str]", *, before: str = "") -> "ReadMatch":
        """Build the read that *match*, searched over the unread text, ended.

        :attr:`data` is the text searched up to the match's end,
        :attr:`start` the match's start, and :attr:`names` the named groups
        that took part (:func:`match_names`). *before* is unread text that
        came before the text searched (a reader that searched only its
        newest part): it leads :attr:`data` and offsets :attr:`start`.
        """
        return cls(
            data=before + match.string[: match.end()],
            start=len(before) + match.start(),
            names=match_names(match),
        )


_OTTO_GROUP = re.compile(r"sentinel|newline|expect_\d+")
"""The group names otto's own parts of a session read's pattern take."""


def _otto_groups_in(pattern: "re.Pattern[str]") -> list[str]:
    """Return the named groups of *pattern* that otto's own read takes (:data:`_OTTO_GROUP`).

    The one decision of which names a caller's prompt may not define: the
    read that joins a prompt to otto's parts refuses them, and so does an
    application shell's class where it is defined.
    """
    return sorted(name for name in pattern.groupindex if _OTTO_GROUP.fullmatch(name))


def match_names(match: "re.Match[str] | re.Match[bytes]") -> frozenset[str]:
    """Return the named groups of *match*'s pattern that took part in *match*."""
    return frozenset(name for name, value in match.groupdict().items() if value is not None)


def match_ending_at_end(pattern: "re.Pattern[str]", text: str) -> "re.Match[str] | None":
    """Return the leftmost match of *pattern* that ends exactly at the end of *text*, or ``None``.

    How a read's match is reconstructed when its reader handed out only the
    text it consumed (see :class:`ReadMatch`): the text ends where the match
    ended. It is the reader's match unless two alternatives start at the same
    place and differ only in what follows the match, which the text no
    longer holds.
    """
    # The leftmost match, when it ends at the end, is the one the scan
    # below finds first: a full match at an earlier start would have been
    # found there by the search, and the same alternative wins at the same
    # start.
    match = pattern.search(text)
    if match is not None and match.end() == len(text):
        return match
    return _scanned_match_ending_at_end(pattern, text)


def _scanned_match_ending_at_end(pattern: "re.Pattern[str]", text: str) -> "re.Match[str] | None":
    """:func:`match_ending_at_end` by one ``fullmatch`` per start, leftmost first."""
    for start in range(len(text) + 1):
        match = pattern.fullmatch(text, start)
        if match is not None:
            return match
    return None


def reconstructed_match(pattern: "re.Pattern[str]", data: str) -> ReadMatch:
    """Return the :class:`ReadMatch` of a read that returned only *data*.

    :func:`match_ending_at_end`; failing that (a reader that returned more
    than it matched), the leftmost match anywhere in *data*; failing that, a
    match at the end with no names.
    """
    exact = match_ending_at_end(pattern, data)
    if exact is not None:
        return ReadMatch.from_match(exact)
    match = pattern.search(data)
    if match is None:
        return ReadMatch(data=data, start=len(data), names=frozenset())
    # More than the match was returned: the read's data is all of it.
    return ReadMatch(data=data, start=match.start(), names=match_names(match))


@functools.lru_cache(maxsize=64)
def _continuing(held: bytes) -> re.Pattern[bytes]:
    r"""Return a byte pattern for the next byte after *held*, an incomplete character.

    It matches that byte when it continues the character, and otherwise matches
    the empty string in front of it, so a byte-pattern reader takes a
    continuation and leaves any other byte unread. Which bytes continue *held*
    is the codec's answer (complete, or still a valid incomplete prefix), not a
    table kept here. The second alternative is the lookahead ``(?=[\s\S])``,
    not a bare empty one, so that it matches only once a byte has arrived: on
    an empty buffer the read waits for that byte instead of matching nothing
    at once and flushing a character whose continuation is still in transit.
    """
    allowed = []
    for value in range(256):
        candidate = held + bytes([value])
        try:
            candidate.decode(OUTPUT_ENCODING)
        except UnicodeDecodeError as exc:
            if exc.reason != "unexpected end of data":
                continue
        allowed.append(b"\\x%02x" % value)
    continuation = b"[" + b"".join(allowed) + b"]|" if allowed else b""
    return re.compile(rb"\A(?:" + continuation + rb"(?=[\s\S]))")


async def finish_character(
    decoder: codecs.IncrementalDecoder,
    read_until: Callable[[re.Pattern[bytes]], Awaitable[bytes]],
) -> str:
    """Finish the character a read left split, and return its text.

    A reader that stops where a *byte* pattern matched can stop inside a
    multi-byte character, so the decoded text lacks the end of the match. This
    reads the rest of that character with *read_until*, a byte-pattern read
    with :meth:`asyncio.StreamReader.readuntil` semantics (telnetlib3's
    ``readuntil_pattern``): it consumes through the match and raises
    :exc:`asyncio.IncompleteReadError` at end of stream.

    It takes only bytes that continue the character, one per read, at most
    three. A byte that cannot continue it is left unread for the stream's next
    read, and the incomplete character shows as U+FFFD; so does one cut off by
    end of stream. It waits for those bytes to arrive, so a peer that sends a
    character's first byte and then falls silent holds the read until the
    caller's timeout, which every read of a session has.
    """
    text = ""
    while held := held_bytes(decoder):
        try:
            byte = await read_until(_continuing(held))
        except asyncio.IncompleteReadError:
            byte = b""
        if not byte:
            return text + decoder.decode(b"", final=True)
        text += decoder.decode(byte)
    return text


MAX_SEPARATOR_LEN = 256
"""How far back, in characters, a chunked read of a BOUNDED pattern looks into text it searched.

The window of the optimisation :func:`bounded_pattern` states the contract of.
"""


_BOUNDED_PATTERNS: "weakref.WeakSet[object]" = weakref.WeakSet()


def bounded_pattern(pattern: "re.Pattern[str]") -> "re.Pattern[str]":
    """Return *pattern*, recorded as one otto built whose context fits :data:`MAX_SEPARATOR_LEN`.

    **Every pattern otto waits for, its own or a caller's, on every
    transport, matches exactly as one** :meth:`re.Pattern.search` **over all
    the output not yet matched would**: the same match, and nothing after it
    consumed. That is otto's one match type.

    Recording a pattern here changes only how much work the reader does to
    find that match, never which match it finds: a reader of a chunked
    stream may resume each search :data:`MAX_SEPARATOR_LEN` characters
    before where the last one ended, instead of from the start of the
    unmatched text, so a long line costs work in proportion to its length,
    not its length times its number of chunks. The result is identical
    because of what a recorded pattern must be: made wholly of otto's own
    parts (a session's end marker, a newline, a run of whole lines), with no
    anchor or lookaround reaching back past :data:`MAX_SEPARATOR_LEN`
    characters, and every match found once its first
    :data:`MAX_SEPARATOR_LEN` characters have arrived. Such a match begins
    inside the resumed window, and no search before it could have matched.
    A match may run on past that length over what has already arrived, as a
    run of lines does, when each tail of it longer than
    :data:`MAX_SEPARATOR_LEN` holds a match with the same end: the telnet
    read takes a long match in parts. A pattern that includes a caller's
    part is never passed here.

    The one way a reader learns that a pattern may be searched so: the code
    that BUILDS the pattern states it, here, and nothing inspects a
    pattern's source.
    """
    _BOUNDED_PATTERNS.add(pattern)
    return pattern


def is_bounded(pattern: "re.Pattern[str]") -> bool:
    """Whether *pattern* was recorded by :func:`bounded_pattern`."""
    return pattern in _BOUNDED_PATTERNS


class PatternReader:
    """What a session's reader has read from a byte stream and not yet matched.

    The one reader a session uses to wait for a pattern on a stream it reads
    in chunks: the ssh and local shell sessions and both interactive-bridge
    adapters. It reads whatever *read_remote* returns (a chunk, of any size)
    and decodes it with one held :func:`output_decoder`. The match is the one
    :func:`bounded_pattern` states, whatever its chunk sizes.

    A match is consumed (like :meth:`asyncio.StreamReader.readuntil`): a later
    read only sees what came after it, and what was read past the final match
    is handed on by :meth:`take_residual` when automation ends.
    """

    def __init__(self, read_remote: Callable[[], Awaitable[bytes]]) -> None:
        self._read_remote = read_remote
        # The unmatched text is ``"".join(self._head) + self._tail``: the tail
        # holds what the next search can still reach (the window and what
        # arrived since), the head what lies before it. Kept apart so a long
        # line is copied once, not once per chunk.
        self._head: list[str] = []
        self._tail = ""
        # Chunks can split a multi-byte character; the held decoder joins it.
        self._decoder = output_decoder()
        # The failure a read started by a pull (_pull_buffered) ended with:
        # the next read raises it, so it is never lost or replaced.
        self._failed: BaseException | None = None

    @property
    def unmatched(self) -> str:
        """The text read and not yet matched."""
        return "".join(self._head) + self._tail

    async def read_until(self, pattern: re.Pattern[str]) -> str | None:
        """Return the text through *pattern*'s first match, consuming it.

        ``None`` at end of stream, with the decoder flushed into
        :attr:`unmatched`, as every output reader does.
        """
        matched = await self.read_match(pattern)
        return None if matched is None else matched.data

    async def read_match(self, pattern: re.Pattern[str]) -> ReadMatch | None:
        """:meth:`read_until`, with the match that ended the read (:class:`ReadMatch`)."""
        if self._head:
            self._tail = self.unmatched
            self._head = []
        windowed = is_bounded(pattern)
        start = 0
        while True:
            match = pattern.search(self._tail, start)
            if match is not None:
                matched = ReadMatch.from_match(match, before="".join(self._head))
                self._head = []
                self._tail = self._tail[match.end() :]
                return matched
            # One character more than the window stays in the tail, so the
            # next search starts past the tail's first character: ``^`` and a
            # lookbehind see the real character before the window.
            # A caller's pattern keeps the whole text and is searched from its
            # start again: its context is not otto's to bound.
            if windowed:
                keep = MAX_SEPARATOR_LEN + 1
                if len(self._tail) > keep:
                    self._head.append(self._tail[:-keep])
                    self._tail = self._tail[-keep:]
                start = max(0, len(self._tail) - MAX_SEPARATOR_LEN)
            chunk = await self._next_chunk()
            if not chunk:
                self._tail += self._decoder.decode(b"", final=True)
                return None
            self._tail += self._decoder.decode(chunk)

    async def read_transport_until(self, pattern: re.Pattern[str]) -> str:
        """:meth:`read_until`, raising at end of stream as a session read does.

        The session hook's contract
        (:meth:`otto.host.session.ShellSession.read_transport_until`): end of
        stream raises :exc:`asyncio.IncompleteReadError` carrying the
        unmatched text.
        """
        return (await self.read_transport_match(pattern)).data

    async def read_transport_match(self, pattern: re.Pattern[str]) -> ReadMatch:
        """:meth:`read_match`, raising at end of stream as :meth:`read_transport_until` does."""
        matched = await self.read_match(pattern)
        if matched is None:
            raise asyncio.IncompleteReadError(self.unmatched.encode(OUTPUT_ENCODING), None)
        return matched

    def take_unmatched(self) -> str:
        """Return and clear the text read and not yet matched, keeping the decoder.

        A character the last read left split stays in the decoder, so the
        next read completes it. After a command's timeout that next read is
        the recovery's, whose text is dropped: the taken text then ends one
        character short, with no replacement character.
        """
        text = self.unmatched
        self._head = []
        self._tail = ""
        return text

    async def _next_chunk(self) -> bytes:
        """Read one chunk, raising first a failure a pull's read ended with."""
        failed, self._failed = self._failed, None
        if failed is not None:
            raise failed
        return await self._read_remote()

    async def take_buffered(self) -> str:
        """Return and clear the unmatched text, with what the stream already holds, never waiting.

        The bounded pull first, then :meth:`take_unmatched`. A
        cancellation of the caller is raised with everything still in the
        reader: nothing was taken.
        """
        await self._pull_buffered()
        return self.take_unmatched()

    async def peek_buffered(self) -> str:
        """Return the unmatched text, with what the stream already holds, consuming nothing.

        The bounded pull, then :attr:`unmatched`: what the stream held
        is now the reader's, and the next read sees all of it, in order.
        """
        await self._pull_buffered()
        return self.unmatched

    async def _pull_buffered(self) -> None:
        """Add what the stream already holds to the unmatched text, never waiting for bytes.

        One turn of the event loop is given first, so bytes the transport
        already delivered reach the stream; then one read of the stream is
        started and given one more turn, in which a stream that already
        holds bytes returns them. A read that has not returned by then is
        cancelled until it has finished
        (``cancel_until_done``), as a timed-out
        read is, so nothing it would have read is lost: the next read gets
        it. A chunk the read returned is decoded onto the unmatched text, as
        a read does, also when the caller is cancelled meanwhile (that
        cancellation is raised once the read has finished). A read that
        fails adds nothing, and its failure (a dropped connection) is kept
        for the next read, which raises it: a stream that hands a failure
        out once (asyncssh's reader) would otherwise leave that read at the
        end of the stream, with the wrong reason.
        """
        await asyncio.sleep(0)
        if self._failed is not None:
            # A failure is already waiting for the next read: nothing more is pulled.
            return
        read = asyncio.ensure_future(self._read_remote())
        try:
            await asyncio.sleep(0)
        finally:
            try:
                if not read.done():
                    await cancel_until_done(read)
            finally:
                # Also on a second cancel: the chunk is the reader's either way.
                self._tail += self._read_text(read)

    def _read_text(self, read: "asyncio.Future[bytes]") -> str:
        """Return the decoded chunk a finished *read* returned; ``""`` when it returned none."""
        if not read.done() or read.cancelled():
            return ""
        if (failed := read.exception()) is not None:
            # A pulled read that timed out read nothing: kept, it would make the
            # next read fail as if the stream had. Only a pull (_pull_buffered)
            # comes here; an ordinary read does not swallow its TimeoutError.
            # Any other failure is the stream's, and the next read raises it.
            if not isinstance(failed, (TimeoutError, asyncio.TimeoutError)):
                self._failed = failed
            return ""
        chunk = read.result()
        return self._decoder.decode(chunk) if chunk else ""

    def take_residual(self) -> bytes:
        """Return and clear whatever was read past the last match, as bytes.

        The bytes of a character the last read left split are still in the
        decoder, not the text: they follow it, so the raw pump's next bytes
        complete the character instead of arriving without their start.
        """
        residual = self.unmatched.encode(OUTPUT_ENCODING) + held_bytes(self._decoder)
        self._head = []
        self._tail = ""
        self._decoder = output_decoder()
        return residual
