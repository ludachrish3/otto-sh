host.transfer
=============

.. _recursive-transfers:

Recursive transfers
--------------------

``put`` and ``get`` transfer a directory tree when called with
``recursive=True`` (``-r`` / ``--recursive`` on the CLI). Without the flag,
a directory source handed to ``put`` is refused by name (the error names
the offending path), on every backend, before any byte moves; ``get``
cannot cheaply stat a remote source up front, so a directory handed to a
non-recursive ``get`` fails with the backend's own error instead. The
rules, stated once here and linked from everywhere else:

* **Layout is ``cp -r``'s.** A source directory lands *under* ``dest_dir``
  wearing its own name: ``put(Path("build"), Path("/opt"), recursive=True)``
  produces ``/opt/build/...``. There is no rsync trailing-slash rule; to
  transfer a directory's contents, pass the contents.
* **The result is nested.** The top-level ``value`` is keyed by each source
  exactly as passed. A directory entry's own ``value`` maps each file's path
  *relative to that directory* to its per-file outcome; the entry's status
  is the first non-ok among them (``Skipped`` counts as ok), the same rule
  the top level uses. A missing or unreadable source, a failed remote
  listing, or a skeleton that could not be created is one error entry with
  an empty mapping.
* **Empty directories are created.** ``mode`` applies to files only —
  directories keep ``mkdir``'s default bits. ``user`` means exactly what it
  means for a file transfer, and the directories are created by that same
  identity — as ``user`` when one is given, so the skeleton is owned by
  whoever lands the files; by ``root`` inside a container; by the
  connection's login identity otherwise. A bad ``mode`` is refused before
  any directory is created, on every family.
* **Symlinks.** A symlink to a directory *inside* the tree is skipped
  entirely — neither recreated nor descended; a symlink to a file is
  copied by content (its target's bytes). A symlink passed as a top-level
  source is followed.
* **Names containing a newline.** On ``get``, a name containing a newline
  refuses the whole tree by name — the remote listing is line-oriented.
  ``put`` has no such rule; its local walk needs no line-oriented listing.
* **Dry run.** ``put`` previews the destination of every file (the local
  walk asks the host nothing; an empty directory has nothing to preview);
  ``get`` reports one ``NotRun`` entry per source, since enumerating a
  remote tree would be a command.
* **Embedded hosts** refuse ``recursive=True`` with ``NotImplementedError``.

Recursion is implemented once, above every transfer backend, in each
direction: ``put`` reduces a tree to one batched remote ``mkdir -p`` plus
the ordinary per-level puts; ``get`` issues one listing command per source,
creates the local skeleton with an ordinary ``mkdir``, then runs the
ordinary per-level gets. Every unix backend (``scp``, ``sftp``, ``ftp``,
``nc``, ``shell``) and every POSIX family carries it with its own progress
bars, ``mode`` batching and ``user`` handling unchanged.

.. _remote-path-expansion:

Remote path expansion
---------------------

The remote side of a transfer -- each ``get`` source and the ``put``
destination -- is read the way the host's shell reads one word, on the
``scp``, ``sftp``, ``nc`` and ``shell`` transfers, in containers and on the
local host:

* **Home directories.** A leading ``~`` or ``~/...`` is the home directory
  of the user the transfer runs as (``user=``/``--user`` included; in a
  container, the user the landed files are chowned to); ``~name`` and
  ``~name/...`` are *name*'s. A ``~name`` for no such user stays as written,
  and so does an all-digit one (``~0``), which bash would read as its
  directory stack. A ``~`` anywhere but the start is an ordinary character.
* **Globs.** ``*``, ``?`` and ``[...]`` in a ``get`` source match names on the
  host, as the shell matches them: ``*`` skips names starting with ``.``, and
  a pattern that matches nothing but is itself the name of a file (``app[1].log``
  with no ``app1.log``) names that file. Each match is its own entry in the
  result, keyed by the absolute path matched; a pattern that matches nothing
  is an error entry keyed by the pattern, and the other sources still
  transfer. In a ``put`` destination a glob must match exactly one path; one
  that matches nothing is the path as written, as the shell leaves it, so a
  directory the transfer is about to create may hold ``*``, ``?`` or ``[``.
* **Backslash.** A backslash makes the next character literal:
  ``get(Path(r"logs/a\*b"), ...)`` (``get 'logs/a\*b'`` on the CLI) fetches
  the file named ``a*b``, and ``\~x`` is a file named ``~x``. In a glob,
  a backslash that is itself part of a name (``\\``), a trailing
  backslash, or one inside ``[...]`` is an error entry: shells disagree on
  what such a pattern matches (BusyBox ash before 1.29 among them), so send
  that name as written with ``expand=False``.
* **Nothing else.** A space, ``;``, ``$`` or ``$(...)`` is part of the name.
  The match runs in a fixed ``sh -c`` script that receives the pattern as an
  argument, never as script text, so no path can run a command, and neither
  the login shell (zsh does not glob a parameter) nor a session's own
  options (``set -f``) changes what matches.
* **Keys.** A source without a glob is keyed as passed (``~/core``, not the
  home it expanded to), as every transfer result is. Two sources that would
  report under one key but name different files are an error entry for that
  key; transfer them in separate calls.
* **Relative paths** match where the transfer reads them: the login
  directory on a unix host, ``/`` in a container, and otto's own working
  directory on the local host (not a session's, which a ``cd`` may have
  moved). Only a relative pattern enters that directory, so a home that is
  missing or unreadable never blocks ``/var/log/*.log``. On a unix ``put``, a
  ``dest_dir`` that starts with ``~`` is expanded before ``default_dest_dir``
  would be joined to it; any other relative ``dest_dir`` is joined under
  ``default_dest_dir`` first. The default is configuration: its leading
  ``~`` (``default_dest_dir = "~/drop"``) is the home, as it always was, and
  the rest is a name, never a pattern.
* **Any name.** The host reports each match NUL-terminated, as octal bytes
  (through ``od -bv``, which POSIX and every BusyBox build carry), so a
  name may hold a newline, a carriage return or any other byte and is still
  read back whole. A ``Path`` drops a trailing ``/`` and a leading ``./``, so
  ``logs*/`` matches files as well as directories, and ``./~x`` is read as
  ``~x``: write ``\~x``.
* **expand=False** (``--no-expand``) sends every path as written. Pass it for
  names that came from the host, such as a listing or a ``glob`` result:
  those are real names, and one holding ``[`` or ``*`` must not be read as a
  pattern. ``default_dest_dir``'s leading ``~`` is still the home.
* **otto's own paths** (tree walks, log hauls, ``debug_log_globs`` entries,
  staging and install directories) are real names too. otto awaits those
  calls through ``otto.host.remote_path.literally``, which marks them with a
  context rather than a keyword: a leading ``~`` is the home, as it always
  was, and nothing else expands. Being a context, it reaches the inherited
  ``get``/``put`` through any override in between, including a custom
  family's that forwards to ``super().get(...)`` without knowing ``expand``.
  A custom family need not declare ``expand`` at all; one that does not
  never expands, and :func:`~otto.testing.assert_host_conforms` does not ask
  for it.
* **Cost.** A path with a ``~`` or a glob character costs one command on the
  host before the transfer. A path without one -- backslashes included,
  which are removed locally -- costs nothing.
* **No answer.** If the host never answers an expansion (a timeout, a dead
  session), ``get``/``put`` raise
  :class:`~otto.host.errors.HostUnreachableError` rather than report a
  missing file.
* **Dry run** previews the paths as passed: finding what a pattern matches is
  a command.
* **No shell to expand on.** An embedded host has no POSIX shell, and the
  ``ftp`` transfer logs in with its own credentials and may see another
  filesystem than the shell would: a caller's path that needs expanding is
  refused there with ``NotImplementedError`` naming the host, unless
  ``expand=False``. otto's own paths go there as written, as they always
  did.

.. _concurrent-transfers:

Concurrent transfers
--------------------

``put`` and ``get`` move the files of one batch concurrently by default
(``concurrent=True``; ``--concurrent`` on the CLI) and one at a time with
``concurrent=False`` (``--no-concurrent``). The rules, stated once here:

* **The flag is an in-flight count, nothing more.** With ``concurrent=True``
  a backend may have up to its protocol's ``max_concurrent_transfers`` files
  in flight; with ``False`` exactly one. Every source is attempted in both
  modes and answers its own entry -- no source is ``Skipped`` because a
  sibling failed. The only ``Skipped`` a transfer produces is a sibling of a
  directory handed to a non-recursive ``put`` (:ref:`recursive-transfers`).
* **The cap is per protocol and per connection.** ``scp_options``,
  ``sftp_options`` and ``nc_options`` each carry ``max_concurrent_transfers``;
  ``None`` derives a bound that fits a default OpenSSH server, described in
  :ref:`the host-options guide <transfer-channel-budget>` (``null`` when you
  spell it in lab data). ``shell``, ``ftp``,
  the embedded ``console`` and ``tftp``, and the local copy carry one file at
  a time; they accept ``concurrent=True`` and run one at a time.
* **One budget per transfer object.** Overlapping calls on one host -- the
  levels of a recursive transfer, or your own ``asyncio.gather`` of several
  ``put`` calls -- share the object's semaphore, so together they never
  exceed the cap. Three hosts each receiving a tree run three independent
  budgets, and a ``user=`` transfer is its own object on its own SSH
  connection with a budget of its own. The scp/sftp default deliberately
  claims only half the connection's usable channels: the other half is left
  for whatever else you run on that connection while the batch is in flight
  -- your own exec calls, a second transfer on another backend, an
  interactive session.
* **Containers** forward ``concurrent`` to the staging leg through the parent
  host; the ``docker cp`` leg is one command per file. Every file that
  staged is copied; a failed ``docker cp`` is that file's entry only.
* **Trees.** With ``concurrent=True`` every directory level's transfer is
  launched together and the backend's cap bounds the whole tree; with
  ``False`` levels and files go one at a time.
* **Cancellation stops the batch.** A cancellation reaching a transfer --
  a Ctrl-C, an ``asyncio.timeout`` -- cancels the files in flight and waits
  for each to finish cleaning up before it propagates, so nothing is left
  running behind it. No entry is fabricated for a cancelled file and nothing
  is retried; with ``concurrent=False`` the files not yet reached are simply
  never started.
* **Dry run** is unchanged: every entry is ``NotRun`` before any dispatch.

Two behaviours changed when this landed: ``scp`` and ``sftp`` batches larger
than the cap now queue instead of failing past a default server's
``MaxSessions``; and ``ftp``, ``shell``, ``console`` and local batches no
longer stop at the first failure.

.. automodule:: otto.host.transfer
