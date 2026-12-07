# otto host get

*Reference.*

Copy files from a host to your machine with `otto host <id> get`, and what
happens to `/proc` and `/sys` files and to file modes. To copy files to a host,
see {doc}`put`.

```bash
otto --lab my_lab host router1 get /var/log/syslog ./logs/
```

Multiple remote paths are supported:

```bash
otto --lab my_lab host router1 get /var/log/syslog /var/log/auth.log ./logs/
```
Arguments mirror {doc}`put` — see its argument table.

`--user root`, or `--user` naming a login with no direct credential, reads
by elevating, as `put` does ({ref}`put-user-elevation`): root copies each
source into a fresh directory only root can write (the login can reach
into it but not list it), gives each copy to the login with mode 0600, and
the login fetches it from there. A relative source is read from that user's home, a `--user` naming no
account is refused even for an absolute source, and
`-r` lists the tree as root, so a tree only root can read is fetched whole.
The result is keyed by the sources as you typed them. The read is root's,
not that user's: their own permissions are not checked, and a symbolic link
is followed. A source that is not a regular file (a device, a FIFO) is
refused, and two sources with the same name are refused rather than one
overwriting the other.

```bash
otto --lab my_lab host router1 get --user root /etc/shadow ./backup/
```

## Pseudo-files and file modes

- **`/proc` and `/sys` files arrive empty** over the default `scp` transfer
  and over `nc`, and `get` still reports success
  ([why](../../configuration/host-options.md#what-a-get-can-fetch)); the
  `shell` transfer reads them, and the `local` host copies with Python's
  `shutil.copy2` rather than a transfer. Or read them through the shell:
  `otto --lab my_lab host router1 read-file /proc/version`, or
  `otto --lab my_lab host router1 exec 'cat /proc/version'`.
- **The exec bit is dropped.** Over `scp`, a fetched file takes your local
  default mode, not the remote one, unless the host sets
  `"scp_options": {"preserve": true}`
  ([SFTP, SCP, FTP, Netcat](../../configuration/host-options.md#sftp-scp-ftp-netcat)).
