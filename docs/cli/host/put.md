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
| `--user NAME` | none | Transfer as this owner. What each host family does with it — elevate and chown, authenticate as them, ignore it, or refuse — is declared per family in {doc}`families`. Whether `--user` works on your kind of host, and how otto becomes that user, is in {doc}`users`: what otto did when run against simulated hosts, not yet measured on a real one. |
| `-r`, `--recursive` | off | Transfer each directory among `SRC...` as a tree, landing under `DEST` with its own name. Without it a directory source is refused. Semantics (layout, result shape, symlinks, dry run): {ref}`recursive-transfers` |
| `--concurrent` / `--no-concurrent` | on | Move several files at once, up to the transfer protocol's `max_concurrent_transfers`; `--no-concurrent` moves one file at a time. Every file is attempted either way: {ref}`concurrent-transfers` |
| `--expand` / `--no-expand` | on | Expand a leading `~`, globs and backslash escapes in the remote path on the host, as its shell would; `--no-expand` sends the path as written: {ref}`remote-path-expansion` |

(put-user-elevation)=
### `--user` on a unix host

`--user root` uses root's own credential when the host has one and that
login works. When root's login is refused (`PermitRootLogin
prohibit-password`, the OpenSSH default, with a password credential) or the
host has no `root` credential, the put **elevates**, and so does `--user`
naming a login with no direct credential of its own. Elevating opens no SSH
connection as that user, so it works through a `--hop` too, and the files
land with *that user's* permissions, as they would on their own login.

The bytes ride the login's own connection into a fresh directory only root
can write (`/tmp/otto-xfer-root-<random>`), through an inbox in it that only
the login can write. Root takes each upload out of the inbox, keeping it only
if it is a regular file with one link. Then:

- For `--user root`, root copies it to a new file of its own, changes its
  owner to root, applies `--mode` after that (so a `setuid` bit survives),
  and moves it into `DEST`. That replaces the file at the destination name
  rather than writing through it: a symbolic link there is replaced, not
  followed, and the file gets a new owner and mode instead of keeping the
  old ones. A failed copy, chown or chmod leaves nothing in `DEST`, and a
  destination name that is already a directory is refused rather than
  moved into.
- For any other user, root gives the file to that user and their primary
  group, readable by them alone, and the user writes it into `DEST`
  themselves (root's `su` to them) and applies `--mode`. Their own
  permissions decide whether and where it lands: a `DEST` they cannot write,
  or a symbolic link of theirs pointing somewhere they cannot write, is
  refused. With `-r` the user creates the tree's directories with
  `mkdir -p`, so the ones created are theirs.

Root changes the owner or mode of nothing outside its own directory, which is
removed afterwards, whether the transfer succeeded, failed or was
interrupted. Two files with the same name are refused rather than one
overwriting the other.

Every file is staged in `/tmp` on the way, so the transfer needs room there
for the whole batch (`/tmp` is often a `tmpfs`, held in memory), and twice a
file's size for a moment while `--user root` makes its copy. The last step
is a copy or move from `/tmp` to `DEST`, across filesystems when they
differ.

Root is reached with `sudo` when the login can actually use it (otto asks
once per host and login: `sudo -n true`, or `sudo true` answered with the
login's password; without a password every root command runs as
`sudo -n`, so none waits on a prompt), else with `su` and the password of the host's `root`
credential. When neither works, the transfer is refused before anything is
sent, and the message says why each one failed. A host that declares
`userland_options.elevation` uses that mechanism and no other, but still
asks once, with a time limit, whether it works, so a prompt nobody can
answer refuses the transfer up front rather than hanging it.

A user with a direct credential who is not root, like root with a working
login, is authenticated on a connection of their own, so the files land owned
by them with no chown step.

Either way a `DEST` that is still relative once
[`default_dest_dir`](../../configuration/lab/host-fields.md#common-optional) has been
applied lands in *their* home directory, not the login user's. On a
`console` term an elevated put runs its transfer and its root commands on
the console's one session; a non-root user with a direct credential is
refused there, as before.

```console
$ otto host web1 --hop jump1 put --user root ./app.conf /etc/app/
```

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
