host.transfer
=============

This namespace is for authors of a file-transfer backend: the base classes
otto's own ``scp``, ``sftp``, ``ftp``, ``nc``, ``shell``, ``console`` and
``tftp`` backends build on, the registry a new backend joins with
``register_transfer_backend``, and helpers for file modes and progress bars.
It also states, once, the rules every backend follows when ``put`` and
``get`` copy a directory tree or several files at once.

.. rubric:: Example

Validate a mode the way ``put(..., mode=...)`` does, then build the one
``chmod`` a backend runs for a batch:

.. code-block:: python

   from pathlib import Path

   from otto.host.transfer import chmod_command, parse_file_mode

   parsed = parse_file_mode(value="755")
   assert parsed.is_ok, parsed.msg      # "999" fails: digits must be 0-7
   print(parsed.value)                  # 493, that is 0o755

   print(chmod_command(mode=parsed.value, paths=[Path("/opt/app/run.sh"), Path("/opt/app/my tool")]))
   # chmod 755 -- /opt/app/run.sh '/opt/app/my tool'

Copy a directory tree to a host from a test, one file at a time:

.. code-block:: python

   from pathlib import Path

   from otto.lab import get_host


   async def test_config_tree_lands():
       router = get_host("router1")
       result = await router.put(Path("build/config"), Path("/opt/app"), recursive=True, concurrent=False)
       assert result.is_ok, result.msg  # the files are now under /opt/app/config/

.. rubric:: See also

- :doc:`../../extend/extending-backends`: write and register a transfer
  backend.
- :doc:`../../cli/host/put` and :doc:`../../cli/host/get`: ``otto host put``
  and ``otto host get``.
- :doc:`../../configuration/host-options`: ``scp_options``, ``sftp_options``
  and the other per-protocol options.

.. _recursive-transfers:

Recursive transfers
--------------------

``put`` and ``get`` copy a directory tree when called with
``recursive=True`` (``-r`` or ``--recursive`` on the CLI). Without the flag,
``put`` refuses a directory source before any byte moves, on every backend,
and the error names the path. ``get`` cannot cheaply check a remote source
first, so a directory handed to a non-recursive ``get`` fails with the
backend's own error instead. The rules:

* **The layout is ``cp -r``'s.** A source directory lands *under* ``dest_dir``
  with its own name: ``put(Path("build"), Path("/opt"), recursive=True)``
  produces ``/opt/build/...``. There is no rsync-style trailing-slash rule: to
  copy a directory's contents, pass the contents.
* **The result is nested.** The top-level ``value`` is keyed by each source
  exactly as passed. A directory entry's own ``value`` maps each file's path,
  *relative to that directory*, to its per-file outcome. The entry's status
  is the first non-ok status among them (``Skipped`` counts as ok), the same
  rule the top level uses. A missing or unreadable source, a failed remote
  listing, or a directory skeleton that could not be created is one error
  entry with an empty mapping.
* **Empty directories are created.** ``mode`` applies to files only;
  directories keep ``mkdir``'s default bits. ``user`` means what it means for
  a file transfer, and the directories are created by the same identity: as
  ``user`` when one is given, so the files and directories have one owner; as
  ``root`` inside a container; as the connection's login otherwise. A bad
  ``mode`` is refused before any directory is created.
* **Symbolic links.** A link to a directory *inside* the tree is skipped: it
  is neither recreated nor followed. A link to a file is copied by content.
  A link passed as a top-level source is followed.
* **Names containing a newline.** ``get`` refuses the whole tree, naming the
  file, because the remote listing is line-oriented. ``put`` has no such
  rule, because it walks the local tree.
* **Dry run.** ``put`` previews the destination of every file (the local walk
  asks the host nothing, and an empty directory has nothing to preview).
  ``get`` reports one ``NotRun`` entry per source, since listing a remote tree
  would mean running a command.
* **Embedded hosts** refuse ``recursive=True`` with ``NotImplementedError``.

Every unix backend (``scp``, ``sftp``, ``ftp``, ``nc``, ``shell``) supports
recursion, with its usual progress bars, ``mode`` and ``user`` handling. On
the host, a recursive ``put`` runs one batched ``mkdir -p`` for the whole
skeleton and then the ordinary per-directory transfers; a recursive ``get``
runs one listing command per source, creates the local skeleton, then runs
the ordinary per-directory transfers.

.. _concurrent-transfers:

Concurrent transfers
--------------------

``put`` and ``get`` move the files of one call concurrently by default
(``concurrent=True``, ``--concurrent`` on the CLI) and one at a time with
``concurrent=False`` (``--no-concurrent``). The rules:

* **The flag sets how many files are in flight, nothing more.** With
  ``concurrent=True`` a backend may have up to its protocol's
  ``max_concurrent_transfers`` files in flight; with ``False``, exactly one.
  Every source is attempted in both modes and gets its own entry: no source
  is ``Skipped`` because another failed. The only ``Skipped`` a transfer
  produces is for the other sources of a non-recursive ``put`` that was handed
  a directory (:ref:`recursive-transfers`).
* **The limit is per protocol and per connection.** ``scp_options``,
  ``sftp_options`` and ``nc_options`` each carry ``max_concurrent_transfers``.
  ``None`` (``null`` in lab data) picks a limit that fits a default OpenSSH
  server, described in :ref:`the host-options guide <transfer-channel-budget>`.
  ``shell``, ``ftp``, the embedded ``console`` and ``tftp`` backends, and local
  copies move one file at a time; they accept ``concurrent=True`` and still
  move one at a time.
* **One limit per transfer object.** Overlapping calls on one host (the levels
  of a recursive transfer, or your own ``asyncio.gather`` of several ``put``
  calls) share it, so together they never exceed it. Three hosts each
  receiving a tree have three independent limits, and a ``user=`` transfer
  runs on its own SSH connection with a limit of its own. The ``scp`` and
  ``sftp`` default claims only half of the connection's usable channels,
  leaving the rest for whatever else you run on that connection meanwhile:
  your own ``exec`` calls, a transfer on another backend, an interactive
  session.
* **Containers** pass ``concurrent`` on to the copy through the parent host;
  the ``docker cp`` step is one command per file. Every file that reached the
  parent is copied, and a failed ``docker cp`` affects that file's entry only.
* **Trees.** With ``concurrent=True`` every directory level is started
  together and the backend's limit applies to the whole tree; with ``False``,
  levels and files go one at a time.
* **Cancellation stops the batch.** A cancellation (Ctrl-C, an
  ``asyncio.timeout``) cancels the files in flight and waits for each to
  clean up before it propagates, so nothing keeps running behind it. A
  cancelled file gets no entry and nothing is retried; with
  ``concurrent=False``, files not yet reached are never started.
* **Dry run** is unchanged: every entry is ``NotRun`` and nothing is sent.

``scp`` and ``sftp`` batches larger than the limit queue rather than fail, and
the ``ftp``, ``shell``, ``console`` and local backends do not stop at the first
failed file.

The module
----------

.. automodule:: otto.host.transfer
