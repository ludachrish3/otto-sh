# otto host get

*Reference.*

Copy files, such as a log file, from a host to your machine with
`otto host <id> get`, and learn what happens to `/proc` and `/sys` files and to
file modes. To copy files to a host, see {doc}`put`.

## Synopsis

```text
Usage: otto host [host_id] get [OPTIONS] {src_files}... {dest_dir}
```

```console
$ otto --lab example_lab host local get /tmp/demo/dest/app.conf /tmp/demo/back
localhost app.conf ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 8/8 bytes ? 0:00:00
Download complete.

Output directory: /tmp/scratch-home/otto-xdir/host/20261207_043622_449_get
```

## Arguments and options

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `SRC_FILES...` (argument, required) | one or more remote paths | none | The files on the host to download, separated by spaces. They complete against the host itself ([Remote path completion](../shell-completion.md#remote-path-completion)). A directory needs `-r`. |
| `DEST_DIR` (argument, required) | local path | none | The local directory the files land in. |
| `--user NAME` | text | the connection's own login | Read as this user, with their permissions. On a unix host, root whose own login is refused, or a login with no direct credential, is reached by elevating; any other login is authenticated as them. See "Ownership with `--user`" below. |
| `-r`, `--recursive` / `--no-recursive` | flag | `--no-recursive` | Download each directory among the sources as a tree, under `DEST_DIR` with its own name. Without it, a directory source is refused. |
| `--concurrent` / `--no-concurrent` | flag | `--concurrent` | Move several files at once, up to the transfer protocol's `max_concurrent_transfers`. `--no-concurrent` moves one file at a time. Every file is attempted either way ({ref}`concurrent-transfers`). |
| `-h`, `--help` | flag | off | Print the help and exit. |

`get` has no `--mode`; see [File modes](#file-modes).

## Examples

Copy a log file to your laptop:

```console
$ otto --lab bench1 host router1 get /var/log/syslog ./logs
```

Copy several files at once:

```console
$ otto --lab bench1 host router1 get /var/log/syslog /var/log/auth.log ./logs
```

Copy a whole directory, which lands as `./logs/log`:

```console
$ otto --lab bench1 host router1 get -r /var/log ./logs
```

Read a file only root can read, as a login that can read it:

```console
$ otto --lab bench1 host router1 get /var/log/secure ./logs --user admin
```

Fetch through a jump host, over SFTP:

```console
$ otto --lab bench1 host --hop jumpbox --transfer sftp router1 get /var/log/syslog ./logs
```

Create `DEST_DIR` before the transfer, as for {doc}`put`; see
[The destination directory](put.md#the-destination-directory).

## Pseudo-files and file modes

### `/proc` and `/sys` files

**`/proc` and `/sys` files arrive empty** over the default `scp` transfer and
over `nc`, and `get` still reports success
([why](../../configuration/host-options.md#what-a-get-can-fetch)). The `shell`
transfer reads them correctly, and the `local` host copies with Python's
`shutil.copy2` rather than a transfer protocol. You can also read such a file
through the shell instead:

```console
$ otto --lab bench1 host router1 read-file /proc/version
$ otto --lab bench1 host router1 exec 'cat /proc/version'
$ otto --lab bench1 host --transfer shell router1 get /proc/cpuinfo ./info
```

The last form works only when `shell` is in the host's `valid_transfers`.

### File modes

**The executable bit is dropped.** Over `scp`, a fetched file takes your local
default mode, not the remote one, unless the host sets
`"scp_options": {"preserve": true}`
([SFTP, SCP, FTP, Netcat](../../configuration/host-options.md#sftp-scp-ftp-netcat)):

```json
{
    "ip": "10.10.200.12",
    "scp_options": {"preserve": true}
}
```

## Ownership with `--user`

As {doc}`families` declares, `get --user` reads as that user on a unix host,
is accepted and ignored on a container, and is refused on embedded and local
hosts. On a unix host it never works over the `ftp` backend, which
authenticates with its own credentials.
Whether `--user` works on your kind of host, and how otto becomes that user, is in
{doc}`users`: what otto did when run against simulated hosts, not yet measured on a real one.

Any other login with a direct credential, and root with a working login, is
authenticated on a connection of their own. Root whose own login is refused,
root with no credential, and a login with no direct credential are reached by
elevating, as `put` does ({ref}`put-user-elevation`). Either way the read is
*that user's*, with their permissions: `get --user alice /etc/shadow` fails
as it would for alice.

When `get` elevates:

- The user copies each source (a regular file only) into an inbox only they
  can write. The inbox is inside a fresh directory only root can write, which
  the login can reach into but not list. The copy is made with `umask 077`
  and then mode 0600, so no copy is ever readable by anyone else.
- Root takes each copy out of the inbox and gives it to the login with mode
  0600. The login fetches it from there.
- With `-r`, the tree is listed as that user.
- A relative source is read from that user's home. A `--user` naming no
  account is refused, even for an absolute source.
- The result is keyed by the sources as you typed them.
- A source that is not a regular file (a device, a FIFO) is refused. Two
  sources with the same name are refused rather than one overwriting the
  other.
- Every file is copied into `/tmp` on the way and fetched from there. The
  transfer needs room in `/tmp` for the whole batch (often a `tmpfs`, held in
  memory) until it is fetched.

Read root's shadow file on a host that refuses root logins:

```console
$ otto --lab bench1 host router1 get --user root /etc/shadow ./backup
```

## From Python

`get` is {meth}`~otto.host.unix_host.UnixHost.get`:

```python
from pathlib import Path

res = await host.get(src_files=[Path("/var/log/syslog")], dest_dir=Path("./logs"))
if not res:
    print(res.msg)
```

{doc}`put` has a complete instruction that uploads and downloads.

## See also

- {doc}`put`: copy files to a host.
- {doc}`../../configuration/host-options`: transfer options in `lab.json`.
- {ref}`the run tree <run-tree>`: where `get-logs` puts a host's logs.
