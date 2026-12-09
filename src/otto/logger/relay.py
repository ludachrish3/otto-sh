"""Log or display text otto did not write, keeping it literal on every sink (#697).

A log record is rendered as Rich markup only when it opts in with
``extra={"markup": True}``; every other record reaches the console,
``console.log`` and ``verbose.log`` as written. Most lines that quote foreign
text therefore need nothing: they do not opt in. A line that combines otto's
own styling with foreign text -- a host's bold echo prefix and the command it
ran, its yellow output prefix and a device line -- must opt in for the style.
Then two things would alter the foreign part: a ``[word]`` Rich accepts as a
tag (``[red]``, ``[link=x]``, ``image:[sha256:abc]``) would be deleted, and a
lone ``[/x]`` would raise in the listener thread; and a colon-word such as
``root:x:0:0`` or ``:warning:`` would be read as an ``:emoji:`` code.

:func:`log_relayed` does both jobs in one place: it escapes the text and sets
``markup=True, emoji=False`` on the record, so a caller cannot relay text
without turning the emoji pass off. :func:`escape_relayed` is the pure escape,
for text that is displayed rather than logged. This is not a general logging
API: a caller who opts in to markup on its own escapes and opts out of emoji
itself.

:func:`escape_relayed` is for foreign text that must stay a markup string:
log records, and progress descriptions. Every other displayed text goes
through ``otto.console.literal_cell`` (a table cell) or
``otto.console.print_literal`` (a line).
"""

import logging


def log_lines(value: str) -> list[str]:
    r"""Return the lines the host log shows for a command whose ``output`` is *value*.

    *value* split on ``\n`` and on nothing else: a blank line, leading and
    trailing spaces and a program's own ``\r`` are kept, and an empty *value*
    has no lines. The one statement of the rule every route logs by; see
    :ref:`command-output-log`.

    >>> from otto.logger.relay import log_lines
    >>> log_lines("a\rb\n\n c "), log_lines("")
    (['a\rb', '', ' c '], [])
    """
    return value.split("\n") if value else []


def host_log_label(host: str, session: str = "") -> str:
    """Return the plain text a host log line names its writer by, after the ``@``.

    The host's name alone, or ``<host>/<session>`` for a session the user
    named, so a search for ``@<host>`` still finds every line of the host. The
    one decision of the label: the command prefix
    (:func:`host_command_prefix`) and the output prefix
    (:func:`host_output_prefix`) both take what this returns. A name that
    holds a slash is shown as written. :ref:`session-log-label` shows the
    label from a test's side.

    >>> from otto.logger.relay import host_log_label
    >>> host_log_label("router1"), host_log_label("carrier:web", "aux")
    ('router1', 'carrier:web/aux')
    """
    return f"{host}/{session}" if session else host


def host_command_prefix(label: str) -> str:
    """Return the plain text every command line logged under *label* starts with.

    The one spelling of the ``@<host>   |`` preamble; *label* is what
    :func:`host_log_label` returns. The host log adds its markup around it
    (``BaseHost._log_command``), an interactive session's own log file writes
    it as is.

    >>> from otto.logger.relay import host_command_prefix
    >>> host_command_prefix("h1/aux")
    '@h1/aux   | '
    """
    return f"@{label}   | "


def host_output_prefix(label: str) -> str:
    """Return the plain text every output line logged under *label* starts with.

    The one spelling of the ``@<host> > |`` preamble; *label* is what
    :func:`host_log_label` returns. The host log adds its markup around it
    (:func:`otto.host.host.output_log_prefix`), an interactive session's own
    log file writes it as is.

    >>> from otto.logger.relay import host_output_prefix
    >>> host_output_prefix("h1"), host_output_prefix("h1/aux")
    ('@h1 > | ', '@h1/aux > | ')
    """
    return f"@{label} > | "


def escape_relayed(text: str) -> str:
    r"""Return *text* with its brackets escaped so Rich prints them as written.

    A trailing backslash is kept single, so the result may be followed by plain
    text but never directly by a ``[`` tag. Rich's ``:emoji:`` pass is a separate
    switch: a caller that renders the result must turn it off too.
    """
    from rich.markup import escape  # function-scope: keeps `rich` off the startup graph

    # The sentinel: `escape` doubles a trailing backslash so it cannot escape
    # a tag that FOLLOWS the text -- and nothing follows here, so the doubled
    # backslash would print. Escaping one more character keeps the backslash
    # off the end, and it is sliced off again.
    return escape(text + ".")[:-1]


def log_relayed(
    logger: logging.Logger,
    level: int,
    prefix: str,
    text: str,
    *,
    extra: dict[str, object] | None = None,
    per_line: bool = False,
) -> None:
    r"""Log otto's markup *prefix* followed by *text*, which every sink shows as written.

    *prefix* is otto's own markup and is used as is: a style that runs to the
    end of the line (``"[yellow]@host > | "``). It must not carry foreign text.
    A line with no styled prefix needs no helper: log it without opting in to
    markup and it is printed as written.

    *text* is escaped (:func:`escape_relayed`) and the record is sent with
    ``markup=True, emoji=False``, so its brackets and colon-words reach the
    console and both log files as written. Escaped once and rendered once by
    each sink, so no sink shows the escape character. A ``\r`` in *text* is
    kept in the record and shown by a sink as a line break
    (:func:`~otto.logger.formatters.display_text`).

    Example, a host's output line (:func:`otto.host.host.output_log_prefix`
    is the yellow ``@<host> > |`` markup)::

        log_relayed(logger, logging.INFO, output_log_prefix(host.name), line)

    Args:
        logger: the logger to emit on.
        level: the record's level.
        prefix: otto's markup for the start of the line.
        text: the relayed text: device output, a command line, a hook's message.
        extra: record attributes besides ``markup``, ``emoji`` and
            ``relayed``, which the helper owns. ``relayed`` is the record's
            foreign text as given, before escaping, for a reader that needs
            the text rather than the markup (see "Literal text" in
            :doc:`/contributing`).
        per_line: when true, each line of *text* (split on ``\n`` only, as
            :func:`log_lines` splits a value) is a record of its own with
            *prefix* in front; a blank line is the prefix alone. *text* is
            one or more lines here, never a value: an empty value has no
            lines, and the caller does not log it.
    """
    if not logger.isEnabledFor(level):
        return
    lines = text.split("\n") if per_line else [text]
    for line in lines:
        logger.log(
            level,
            f"{prefix}{escape_relayed(line)}",
            extra={**(extra or {}), "markup": True, "emoji": False, "relayed": line},
            stacklevel=2,
        )
