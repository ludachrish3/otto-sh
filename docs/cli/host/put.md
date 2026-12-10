# otto host put

*Reference.*

Copy one or more files, or whole directories, from your machine to a host, and
optionally set their permission bits or their owner. To copy files back from a
host, see {doc}`get`.

## Synopsis

```text
Usage: otto host [host_id] put [OPTIONS] {src_files}... {dest_dir}
```

```console
$ otto --lab example_lab host local put /tmp/demo/app.conf /tmp/demo/dest --mode 640
localhost app.conf ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 8/8 bytes ? 0:00:00
Transfer complete.

Output directory: /tmp/scratch-home/otto-xdir/host/20261207_043621_903_put
```

A progress bar shows each file as it moves, where the transfer protocol can
report progress, and `Transfer complete.` confirms the whole batch.

## Arguments and options

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `SRC_FILES...` (argument, required) | one or more local paths | none | The local files to upload, separated by spaces. A directory needs `-r`. |
| `DEST_DIR` (argument, required) | remote path | none | The directory on the host the files land in. It completes against the host itself ([Remote path completion](../shell-completion.md#remote-path-completion)). |
| `--mode TEXT` | octal permission bits | the backend's default | Permission bits for the uploaded files: `755`, `0644` or `0o4755`. Always read as octal, never as decimal. |
| `--user NAME` | text | the connection's own login | Transfer as this user. On a unix host the files land with their ownership and permissions: root whose own login is refused, or a login with no direct credential, is reached by elevating; any other login is authenticated as them. Each family elevates and chowns, authenticates as them, ignores it, or refuses: see {ref}`put-ownership-with-user`. |
| `-r`, `--recursive` / `--no-recursive` | flag | `--no-recursive` | Transfer each directory among the sources as a tree. Without it, a directory source is refused. |
| `--concurrent` / `--no-concurrent` | flag | `--concurrent` | Move several files at once, up to the transfer protocol's `max_concurrent_transfers`. `--no-concurrent` moves one file at a time. Every file is attempted either way ({ref}`concurrent-transfers`). |
| `-h`, `--help` | flag | off | Print the help and exit. |

## Examples

Upload one file:

```console
$ otto --lab bench1 host router1 put firmware.bin /tmp
```

Upload several files to one directory:

```console
$ otto --lab bench1 host router1 put config.yaml license.key /opt/app
```

Upload an executable and make it runnable in the same step:

```console
$ otto --lab bench1 host web1 put ./app.bin /opt/bin --mode 755
```

Upload a directory tree. It lands under `DEST_DIR` with its own name:

```console
$ otto --lab example_lab host local put -r /tmp/demo/tree /tmp/demo/dest
localhost a.txt ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 2/2 bytes ? 0:00:00
localhost b.txt ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 2/2 bytes ? 0:00:00
Transfer complete.
```

That creates `/tmp/demo/dest/tree/a.txt` and `/tmp/demo/dest/tree/sub/b.txt`.
Without `-r` the directory is refused:

```console
$ otto --lab example_lab host local put /tmp/demo/tree /tmp/demo/dest
/tmp/demo/tree: is a directory (pass recursive=True, or -r on the CLI, to transfer a tree)
```

Upload as another user, so the file is theirs:

```console
$ otto --lab bench1 host router1 put ./report.txt /home/alice --user alice
```

Upload over SFTP for this one call, through a jump host:

```console
$ otto --lab bench1 host --hop jumpbox --transfer sftp router1 put firmware.bin /tmp
```

Preview the transfer without moving anything:

```console
$ otto --lab example_lab -n host local put /tmp/demo/app.conf /tmp/demo/dest --mode 755
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be
         contacted.
INFO     @localhost   | [DRY RUN] PUT: /tmp/demo/app.conf -> /tmp/demo/dest (mode 0o755)
[DRY RUN] PUT: /tmp/demo/app.conf -> /tmp/demo/dest (mode 0o755)
```

## Which protocol moves the files

A unix host transfers files with its `transfer` protocol, SCP unless the lab
says otherwise. The other unix choices are `sftp`, `ftp`, `nc` and `shell`.
To use a different one for a single call, pass `--transfer`
({doc}`connections`); to change it for good, set the host's `transfer` field in
`lab.json`. The netcat backend has its own page, {doc}`netcat`. An embedded
host uses its `console` transfer ({doc}`embedded`), a container copies with
`docker cp` after staging on its parent host, and the `local` host copies on
its own filesystem.

## The destination directory

Create `DEST_DIR` before the transfer: do not rely on it being created. What a
transfer to a missing `DEST_DIR` does depends on the protocol:

- over `scp`, `sftp`, `ftp`, `nc`, the `shell` transfer and an embedded
  console, that file fails;
- the `local` host creates the directory.

`-r` creates directories only for directory sources. It is not the remedy for
a missing `DEST_DIR` of a plain file.

A relative `DEST_DIR` is resolved against the host's
[`default_dest_dir`](../../configuration/lab/host-fields.md#common-optional)
first. On a unix host with `--user`, a `DEST_DIR` that is still relative
lands in *their* home directory, not the login user's. That holds whether the
put authenticates as them or elevates ({ref}`put-user-elevation`).

## Permission bits with `--mode`

The mode is applied after the bytes land, in one batched `chmod` that covers
the whole transfer. The `local` host, every unix backend (`scp`, `sftp`, `ftp`,
`nc`) and containers honour it. An embedded host has no permission model, since
a FAT or LittleFS device has no permission bits to set, so it refuses `--mode`
before moving any bytes rather than ignoring it.

If the bytes arrive but the `chmod` fails, those files are reported as errors
that still carry their destination path, so you can tell "never arrived" from
"arrived with the wrong permissions".

An elevated `--user` put applies `--mode` itself, after the owner change, so
a `setuid` bit survives ({ref}`put-user-elevation`).

(put-ownership-with-user)=

## Ownership with `--user`

What `--user` does depends on the host family, as {doc}`families` declares.
A family elevates and chowns, authenticates as that user, ignores `--user`,
or refuses it:

- **unix**: the files land with that user's ownership and permissions. Root
  whose own login is refused, root with no credential, and a login with no
  direct credential are reached by elevating ({ref}`put-user-elevation`). Any
  other login with a direct credential, and root with a working login, is
  authenticated on a connection of their own, so the files land owned by them
  with no chown step. `--user` never works over the `ftp` backend, which
  authenticates with its own credentials.
- **container**: the files are `chown`ed to that user after they land.
- **embedded** and **local**: `--user` is refused.

Whether `--user` works on your kind of host, and how otto becomes that user, is in
{doc}`users`: what otto did when run against simulated hosts, not yet measured on a real one.

(put-user-elevation)=

### `--user` on a unix host

`--user root` uses root's own credential when the host has one and that login
works. The put **elevates** instead when root's login is refused (for example
`PermitRootLogin prohibit-password`, the OpenSSH default, with a password
credential) or the host has no `root` credential. It also elevates for
`--user` naming a login with no direct credential of its own. Elevating opens
no SSH connection as that user, so it works through a `--hop` too. The files
land with *that user's* permissions, as they would on their own login.

The bytes ride the login's own connection. They go into a fresh directory
only root can write, `/tmp/otto-xfer-root-<random>`, through an inbox in it
that only the login can write. Root takes each upload out of the inbox and
keeps it only if it is a regular file with one link. Then:

- For `--user root`, root copies it to a new file of its own and changes its
  owner to root. It applies `--mode` after that, so a `setuid` bit survives,
  and moves the file into `DEST_DIR`. That replaces the file at the
  destination name rather than writing through it: a symbolic link there is
  replaced, not followed, and the file gets a new owner and mode instead of
  keeping the old ones. A failed copy, chown or chmod leaves nothing in
  `DEST_DIR`. A destination name that is already a directory is refused
  rather than moved into.
- For any other user, root gives the file to that user and their primary
  group, readable by them alone. The user then writes it into `DEST_DIR`
  themselves (root's `su` to them) and applies `--mode`. Their own permissions
  decide whether and where it lands: a `DEST_DIR` they cannot write, or a
  symbolic link of theirs that points somewhere they cannot write, is
  refused. With `-r` the user creates the tree's directories with `mkdir -p`,
  so the ones created are theirs.

Root changes the owner or mode of nothing outside its own directory. That
directory is removed afterwards, whether the transfer succeeded, failed or was
interrupted. Two files with the same name are refused rather than one
overwriting the other.

Every file is staged in `/tmp` on the way. The transfer needs room there for
the whole batch (`/tmp` is often a `tmpfs`, held in memory), and twice a
file's size for a moment while `--user root` makes its copy. The last step is
a copy or move from `/tmp` to `DEST_DIR`, across filesystems when they differ.

Root is reached with `sudo` when the login can actually use it, else with
`su` and the password of the host's `root` credential:

- otto asks once per host and login whether `sudo` works: `sudo -n true`, or
  `sudo true` answered with the login's password. Without a password, every
  root command runs as `sudo -n`, so none waits on a prompt.
- A login that is already root needs neither.
- When neither `sudo` nor `su` works, the transfer is refused before anything
  is sent, and the message says why each one failed.
- A host that declares `userland_options.elevation` uses that mechanism and no
  other. otto still asks once, with a time limit, whether it works, so a
  prompt nobody can answer refuses the transfer up front rather than hanging
  it.

On a `console` term, an elevated put runs its transfer and its root commands
on the console's one session. A non-root user with a direct credential is
refused there.

Upload a file as root through a jump host whose target refuses root logins:

```console
$ otto --lab bench1 host --hop jumpbox web1 put --user root ./app.conf /etc/app/
```

## Directory trees with `-r`

Each directory source lands under `DEST_DIR` with its own name, and plain file
sources may be mixed in. {ref}`recursive-transfers` describes the layout, the
result's shape, how symbolic links are treated, and what a dry run shows. An
embedded host refuses `-r`.

## From Python

From an instruction or a test, `put` and `get` are
{meth}`~otto.host.unix_host.UnixHost.put` and
{meth}`~otto.host.unix_host.UnixHost.get`. Each takes a list of sources and a
destination directory, and returns a {class}`~otto.result.Result` whose truth
value says whether every file arrived:

```python
import logging
from pathlib import Path

from otto.instructions import instruction
from otto.lab import get_host

logger = logging.getLogger(__name__)


@instruction()
async def deploy_firmware():
    """Upload the firmware to router1 and fetch its syslog."""
    host = get_host("router1")

    res = await host.put(src_files=[Path("firmware.bin")], dest_dir=Path("/tmp"))
    if not res:
        logger.error(f"upload failed: {res.msg}")
        return res

    res = await host.get(src_files=[Path("/var/log/syslog")], dest_dir=Path("./logs"))
    if not res:
        logger.error(f"download failed: {res.msg}")
    return res
```

`put` takes an optional `mode`: an `int` such as `0o755`, or a string that is
always read as octal (`"755"`, `"0755"`, `"0o755"`):

```python
res = await host.put(src_files=[Path("app.bin")], dest_dir=Path("/opt/bin"), mode=0o755)
```

Both take `user=`, `recursive=` and `concurrent=` with the same meaning as the
flags above:

```python
res = await host.put(
    src_files=[Path("build")],
    dest_dir=Path("/opt/app"),
    recursive=True,
    concurrent=False,
)
```

```{note}
`put` and `get` exist on every kind of host, with per-class behaviour:
{class}`~otto.host.local_host.LocalHost` copies within the local filesystem,
{class}`~otto.host.unix_host.UnixHost` transfers between your machine and the
remote host, `DockerContainerHost` stages on its parent host and then uses
`docker cp`, and `EmbeddedHost` has its own console transfer; see
{doc}`embedded`.
```

## See also

- {doc}`get`: copy files from a host.
- {doc}`connections`: `--transfer` and `--hop`.
- {doc}`netcat`: the netcat transfer backend.
- [SFTP, SCP, FTP, Netcat](../../configuration/host-options.md#sftp-scp-ftp-netcat):
  per-protocol options in `lab.json`.
