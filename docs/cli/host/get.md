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

`--user root` whose own login is refused, or `--user` naming a login with no
direct credential, reads by elevating, as `put` does
({ref}`put-user-elevation`): only the server refusing root's credential
elevates, and any other failure to log in as root fails the get. The read
is *that user's*, with their permissions: `get --user alice /etc/shadow`
fails as it would for alice. The user copies each source (a regular file
only) into an inbox only they can write, inside a fresh directory only root
can write (the login can reach into it but not list it), with `umask 077` and then mode 0600, so no copy is ever
readable by anyone else. Root then takes each copy out of the inbox, gives it to the login with
mode 0600, and the login fetches it from there. `-r` lists the tree as that
user.
Whether `--user` works on your kind of host, and how otto becomes that user, is in
{doc}`users`: what otto did when run against simulated hosts, not yet measured on a real one.

Each copy made as that user is bounded as a put's step is
({ref}`put-user-elevation`): 120 seconds plus one second for every 512 KiB
of the source, whose size root reads first, counting no more than the space
free where the copy lands (a sparse file can claim any size). `--user
root`'s copy is bounded too: its source can sit in a directory another
account controls, which can swap a FIFO in after the check. On a large
`/tmp`, an account stalling its own copy still holds the transfer for as
long as that space takes to fill at 512 KiB/s.

A relative source is read from that user's home, and a `--user` naming no
account is refused even for an absolute source. The result is keyed by the
sources as you typed them. A source that is not a regular file (a device, a
FIFO) is refused, and two sources with the same name are refused rather than
one overwriting the other. Every file is copied into `/tmp` on the way and
fetched from there, so the transfer needs room in `/tmp` for the whole batch
(often a `tmpfs`, held in memory) until it is fetched. The copies are
removed afterwards on the same terms as a put's
({ref}`put-user-elevation`): within the teardown deadline, and with a
directory left behind, named in a warning, when the inbox's owner put one
there or could not remove one.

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
