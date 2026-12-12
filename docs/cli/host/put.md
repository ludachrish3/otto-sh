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
([Remote path completion](../shell-completion.md#remote-path-completion)).

Without `-r`, create `DEST` before the transfer: do not rely on it being
created. What a transfer to a missing `DEST` does depends on the protocol. Over
ftp, sftp, nc, the shell transfer and an embedded console it fails that file; a
local host creates the directory, and scp may write a file named like it. `-r`
creates directories only for directory sources; it is not the remedy for a
missing `DEST` of a plain file.

| Option | Default | Description |
| ------ | ------- | ----------- |
| `--mode TEXT` | backend default | **`put` only.** Octal permission bits for the uploaded file(s) — `755`, `0644`, `0o4755`. Always read as octal, never decimal |
| `--user NAME` | none | Transfer as this owner. What each host family does with it — elevate and chown, authenticate as them, ignore it, or refuse — is declared per family in {doc}`families`. Whether `--user` works on your kind of host, and how otto becomes that user, is in {doc}`users`: what otto did when run against simulated hosts, not yet measured on a real one. |
| `-r`, `--recursive` | off | Transfer each directory among `SRC...` as a tree, landing under `DEST` with its own name. Without it a directory source is refused. Semantics (layout, result shape, symlinks, dry run): {ref}`recursive-transfers` |
| `--concurrent` / `--no-concurrent` | on | Move several files at once, up to the transfer protocol's `max_concurrent_transfers`; `--no-concurrent` moves one file at a time. Every file is attempted either way: {ref}`concurrent-transfers` |

(put-user-elevation)=
### `--user` on a unix host

`--user root` uses root's own credential when the host has one and that
login works. When the server refuses root's credential (`PermitRootLogin
prohibit-password`, the OpenSSH default, with a password credential) or the
host has no `root` credential, the put **elevates**, and so does `--user`
naming a login with no direct credential of its own. Only that refusal
elevates: any other failure to log in as root (an unreachable host, a
timeout, a `--hop` that refuses its own login) fails the put
as it is. Elevating opens no SSH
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
  moved into. That needs an `mv` with `-T`: on BusyBox before 1.33, which
  has none, a `--user root` put is refused, saying so, before anything is
  copied (a `get`, and a put as any other user, work there).
- For any other user, root gives the file to that user and their primary
  group, readable by them alone, and the user writes it into `DEST`
  themselves (root's `su` to them). With `--mode`, each file is readable
  by its owner alone while its bytes are written, a file already there
  included, so a `--mode 600` key is never readable by others, and gets the
  full mode (`setuid` included) once written. A file already there that
  they may write but not `chmod` is refused, left as it was. It is written
  in place, so a process that opened it before the put still reads the new
  bytes through that open file, and where `DEST` has a default ACL, the
  ACL decides who may open a new file in the moment before its first
  `chmod`. Their own permissions decide whether and where it lands: a
  `DEST` they cannot write,
  or a symbolic link of theirs pointing somewhere they cannot write, is
  refused. With `-r` the user creates the tree's directories with
  `mkdir -p`, so the ones created are theirs. Each step as that user runs in
  a session of its own (`setsid`, which the host must have), with no
  terminal: nothing it runs can reach the login's, and an interrupt or
  timeout kills it rather than leaving it running.

Root changes the owner or mode of nothing outside its own directory. Once
made, the directory is removed afterwards, whether the transfer succeeded,
failed or was interrupted, as long as the removal finishes within the
interrupt's teardown deadline (a second Ctrl-C, or the deadline running out,
abandons it). The inbox is emptied by its owner first. If that fails (a
refused `su`, or a directory its owner cannot remove), root removes the
rest but never recurses into a directory someone else made: that one is
left in `/tmp` and named in a warning. Nothing reaps `otto-xfer-root-*`
directories later, so remove a leftover one by hand. Two files with the
same name are refused rather than one overwriting the other.

A step run as the `--user` account is bounded, so that account cannot hold
the transfer: 120 seconds plus one second for every 512 KiB of the file it
writes or copies. A step still running then is killed and that file fails,
and the shell that runs it as root kills it 30 seconds later even when
otto's own interrupt does not reach that shell. A destination name that is
there and is not a regular file (a FIFO, a device, a directory) is refused
before anything is opened. The tree walk of a recursive transfer, root's
included, has the same bound as any otto command (30 seconds), as a login's
own walk does. Root's own copy and move of a `--user root` put are not
bounded: no other account can hold them.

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
