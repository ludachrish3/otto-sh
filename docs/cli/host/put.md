# otto host put

*Reference.*

Copy files from your machine to a host with `otto host <id> put`. To copy
files back, see {doc}`get`.

```bash
otto --lab my_lab host router1 put firmware.bin /tmp/
```

Multiple source files are supported:

```bash
otto --lab my_lab host router1 put config.yaml license.key /opt/app/
```

File transfers default to SCP. To use a different backend (SFTP, FTP, or the
custom netcat backend), see {doc}`Connection control <connections>` for the per-invocation
`--transfer` override and {doc}`netcat` for the netcat backend.
## Arguments

```text
otto host <HOST_ID> put SRC... DEST
otto host <HOST_ID> get SRC... DEST
```

`SRC...` is one or more source paths (space-separated); `DEST` is the
destination directory.  For `put`, sources are local paths; for `get`, sources
are remote paths.  The remote side of each — `get`'s sources and `put`'s
destination — completes against the host itself
([Remote path completion](../shell-completion.md#remote-path-completion)),
and it is never checked against your own machine's filesystem:
`put --user root app.conf /root/` is attempted even where your local `/root`
is unreadable.
The remote side is read the way the host's shell reads one word, on every
transfer protocol: a leading `~` or `~name` is a home directory, `*`, `?` and
`[...]` match names on the host, and a backslash makes the next character
literal. A space, `;` or `$` is part of the name and never runs anything. Quote
the path for your own shell so it reaches otto unexpanded:

```console
$ otto host web1 get '~/core' ./out
$ otto host web1 get '/var/log/app/*.log' ./logs
$ otto host web1 put ./app.conf '~deploy/etc'
```

Each match of a glob is its own entry in the result, and a glob that matches
nothing fails that source while the others still transfer. In `put`'s `DEST`
a glob must match exactly one path, and one that matches nothing is used as
written. A host's `default_dest_dir` of `~/drop` is still your home's `drop`.
Embedded hosts and the `ftp` transfer have
no shell that sees the transfer's files, so they refuse a path that needs
expanding. `--no-expand` sends the path as
written, for a file whose name holds one of these characters. The full rules:
{ref}`remote-path-expansion`.

Without `-r`, create `DEST` before the transfer: do not rely on it being
created. What a transfer to a missing `DEST` does depends on the protocol. Over
ftp, sftp, nc, the shell transfer and an embedded console it fails that file; a
local host creates the directory, and scp may write a file named like it. `-r`
creates directories only for directory sources; it is not the remedy for a
missing `DEST` of a plain file.

Every source lands in `DEST` under its own basename, so two sources that share
one (`/var/log/a/app.log` and `/var/log/b/app.log`) would overwrite each other.
Such a batch is refused before anything moves: each colliding source is an
error naming the others, and the rest are skipped. Transfer same-named files in
separate calls, each with its own `DEST`. The check covers plain files only:
with `-r`, two directory sources that share a name (`a/conf` and `b/conf`) are
merged into one `DEST/conf`, where a file present in both trees overwrites the
other.

| Option | Default | Description |
| ------ | ------- | ----------- |
| `--mode TEXT` | backend default | **`put` only.** Octal permission bits for the uploaded file(s) — `755`, `0644`, `0o4755`. Always read as octal, never decimal |
| `--user NAME` | none | Transfer as this owner. What each host family does with it — authenticate as them, chown after the fact, ignore it, or refuse — is declared per family in {doc}`families` |
| `-r`, `--recursive` | off | Transfer each directory among `SRC...` as a tree, landing under `DEST` with its own name. Without it a directory source is refused. Semantics (layout, result shape, symlinks, dry run): {ref}`recursive-transfers` |
| `--concurrent` / `--no-concurrent` | on | Move several files at once, up to the transfer protocol's `max_concurrent_transfers`; `--no-concurrent` moves one file at a time. Every file is attempted either way: {ref}`concurrent-transfers` |
| `--expand` / `--no-expand` | on | Expand a leading `~`, globs and backslash escapes in the remote path on the host, as its shell would; `--no-expand` sends the path as written: {ref}`remote-path-expansion` |

On a unix host the transfer rides that user's own connection, so a `DEST` that
is still relative once
[`default_dest_dir`](../../configuration/lab/host-fields.md#common-optional) has been
applied lands in *their* home directory, not the login user's.

The mode is applied after the bytes land, in one batched `chmod` covering the
whole transfer.  Hosts whose transfer backend has no permission model
(embedded `console`/`tftp`) reject `--mode` before transferring anything.

```console
$ otto host web1 put ./app.bin /opt/bin --mode 755
```

```console
$ otto host web1 put -r ./build /opt
$ otto host web1 get -r /var/log ./logs
```
The same argument shapes apply to {doc}`get`.

## From Python

From an instruction or a test, `put` and `get` map to
{meth}`~otto.host.unix_host.UnixHost.put` and
{meth}`~otto.host.unix_host.UnixHost.get`:

```python
from pathlib import Path

# Upload
res = await host.put(
    src_files=[Path("firmware.bin")],
    dest_dir=Path("/tmp"),
)
if not res:
    logger.error(f"upload failed: {res.msg}")

# Download
res = await host.get(
    src_files=[Path("/var/log/syslog")],
    dest_dir=Path("./logs"),
)
if not res:
    logger.error(f"download failed: {res.msg}")
```

`put` takes an optional `mode` -- the permission bits the uploaded files
should end up with:

```python
res = await host.put(
    src_files=[Path("app.bin")],
    dest_dir=Path("/opt/bin"),
    mode=0o755,
)
```

If the transfer succeeds but the batched `chmod` fails, those
files are reported as errors that still carry their destination path -- so a
caller can tell "never arrived" apart from "arrived with the wrong
permissions".

```{note}
`put` and `get` are available on all host types, with per-class semantics:
{class}`~otto.host.local_host.LocalHost` copies files within the local
filesystem, {class}`~otto.host.unix_host.UnixHost` transfers between the
local machine and the remote host, and `EmbeddedHost` provides its own
console/tftp transfer path; see {doc}`embedded`.

`mode` follows the same split: it is honoured by
{class}`~otto.host.local_host.LocalHost`, every
{class}`~otto.host.unix_host.UnixHost` backend (`scp`, `sftp`, `ftp`, `nc`),
and `DockerContainerHost`.  `EmbeddedHost` has no permission model -- a FAT or
LittleFS device has no permission bits to set -- so passing `mode` to one
fails before any bytes move rather than being silently ignored.
```
