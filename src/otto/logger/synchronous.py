"""``synchronous.log``: a run's ``verbose.log`` with each lane's lines together.

``verbose.log`` is in time order, so the lines of hosts otto reached at once
alternate. This module rewrites it grouped by lane
(``otto.fan_out``): a title naming the run, then one section per
lane, each section in time order. Nothing is added or dropped; a line only
loses its lane tag, which its section's heading states instead.

:func:`write_synchronous_log` is the one function that builds the file. The
CLI calls it when a run's log files are closed, and ``otto log sort`` calls it
on a run directory whose run ended before that (a crash, a kill), so the two
produce the same file from the same ``verbose.log``. It reads only files in
the run directory, which is what makes that true.
"""

from pathlib import Path

from ..layout import SYNCHRONOUS_LOG, VERBOSE_LOG, command_file
from .formatters import LANE_SEPARATOR, MAIN_LANE, split_lane

_UNKNOWN = "unknown"


def lane_heading(lane: str) -> str:
    """Return the line that opens *lane*'s section of ``synchronous.log``.

    >>> from otto.logger.synchronous import lane_heading
    >>> lane_heading("router1/app")
    '==== LANE: router1/app ===='
    """
    return f"==== LANE: {lane} ===="


def group_by_lane(lines: "list[str]") -> "dict[str, list[str]]":
    """Group ``verbose.log`` *lines* by lane, each lane's lines in the order given.

    A line without a lane tag joins the lane of the line before it, so nothing
    is lost from a file a crash cut short. A file whose first line has no lane
    tag was written by an otto from before lanes: every line of it is in the
    main lane, unchanged, and a message that starts with a bracketed word
    (``[1/2] Compiling``) is not read as a lane. The lanes come back in section order: the
    main lane first, then each lane in order of its first line, with a nested
    lane directly after the lane it was started in.

    >>> from otto.logger.synchronous import group_by_lane
    >>> grouped = group_by_lane(
    ...     [
    ...         "d t [INFO ] [b] one",
    ...         "d t [INFO ] [a/x] two",
    ...         "d t [INFO ] [main] three",
    ...         "d t [INFO ] [a] four",
    ...         "d t [INFO ] [b] five",
    ...     ]
    ... )
    >>> list(grouped)
    ['main', 'b', 'a', 'a/x']
    >>> grouped["b"]
    ['d t [INFO ] one', 'd t [INFO ] five']
    """
    if not lines or split_lane(lines[0]) is None:
        # otto writes the tag on every line, so a first line without one
        # means none of the file has them.
        return {MAIN_LANE: list(lines)} if lines else {}
    grouped: dict[str, list[str]] = {}
    lane = MAIN_LANE
    for line in lines:
        tagged = split_lane(line)
        text = line
        if tagged is not None:
            lane, text = tagged.lane, tagged.text
        grouped.setdefault(lane, []).append(text)

    # A lane sorts by where each of its ancestors, then itself, first appeared.
    first_seen: dict[str, int] = {}
    for position, name in enumerate(grouped):
        parts = name.split(LANE_SEPARATOR)
        for depth in range(1, len(parts) + 1):
            first_seen.setdefault(LANE_SEPARATOR.join(parts[:depth]), position)

    def section_order(name: str) -> "list[int]":
        if name == MAIN_LANE:
            return [-1]
        parts = name.split(LANE_SEPARATOR)
        return [
            first_seen[LANE_SEPARATOR.join(parts[:depth])] for depth in range(1, len(parts) + 1)
        ]

    return {name: grouped[name] for name in sorted(grouped, key=section_order)}


def _title(run: Path, lines: "list[str]", lanes: "list[str]") -> "list[str]":
    """Return the lines that head ``synchronous.log``: what ran, which run, when, which lanes."""
    try:
        command = command_file(run).read_text(encoding="utf-8").strip() or _UNKNOWN
    except OSError:
        command = _UNKNOWN
    # A log line starts with its date and time; the first line is the run's start.
    started = " ".join(lines[0].split(" ")[:2]) if lines else _UNKNOWN
    return [
        f"TITLE: {command}",
        f"Run: {run.parent.name}/{run.name}",
        f"Started: {started}",
        f"Lanes: {', '.join(lanes) if lanes else 'none'}",
    ]


def synchronous_text(run: Path, verbose_text: str) -> str:
    """Return the text of ``synchronous.log`` for the run directory *run*.

    *verbose_text* is the run's ``verbose.log``. The title is built from it
    and from the run's ``command`` file alone, never from the clock or the
    process, so the same directory always gives the same text.
    """
    # On "\n" alone: a message may hold another line separator, and the
    # file's lines are the ones its writer ended.
    lines = verbose_text.split("\n")
    if lines[-1] == "":
        lines.pop()
    grouped = group_by_lane(lines)
    out = _title(run, lines, list(grouped))
    for lane, lane_lines in grouped.items():
        out += ["", lane_heading(lane), *lane_lines]
    return "\n".join(out) + "\n"


def write_synchronous_log(run: Path) -> Path:
    """Write ``<run>/synchronous.log`` from ``<run>/verbose.log`` and return its path.

    An existing ``synchronous.log`` is replaced. The whole of ``verbose.log``
    is held in memory while it is regrouped. The title names *run* by its last
    two path parts, so pass the directory itself, not a relative spelling such
    as ``.``.

    Raises:
        OSError: ``verbose.log`` cannot be read (a ``FileNotFoundError`` when
            the directory has none), or ``synchronous.log`` cannot be written.
    """
    text = (run / VERBOSE_LOG).read_text(encoding="utf-8", errors="replace")
    target = run / SYNCHRONOUS_LOG
    target.write_text(synchronous_text(run, text), encoding="utf-8")
    return target
