# Portability & host-down behavior

*Reference.*

How `otto tunnel` behaves when a host is down, and how far back its commands
work on an old OS. For what every chain host needs installed, see
{doc}`endpoints`.

`otto tunnel` is best-effort and transparent about failure, never silently
wrong:

- **`list` / discovery** shows tunnels found on every host it could reach,
  marks a tunnel's status uncertain (a trailing `?`) when a chain host
  couldn't be scanned, and names each unreachable host. It never silently
  drops a host from the picture.
- **`remove`** kills tunnels on every host it could reach, names the hosts
  it couldn't, reports any process still alive after the kill as a
  survivor, and **exits non-zero** whenever any of that happened — so a
  script checking the exit code learns the reap was incomplete instead of
  being told it succeeded while a stray process may still be running.

## Old-OS portability

Tunnel processes launch detached and owner-agnostic so they outlive the
`otto tunnel add` invocation and the SSH session that ran it — see
{doc}`../../architecture/subsystems/network` for the launch mechanism
(`systemd-run --user` versus a `setsid` fallback on hosts without a user systemd
manager, including inside Docker containers). The `socat` address forms, the
`exec -a` argv-tagging trick, and the
discovery `ps` command all stay within an old-stable portability floor
(pre-`etimes`, procps/socat compatible back to Linux 2.6.32-era
userland).

That floor is the default `socat` carrier's. The `ssh` carrier needs OpenSSH
7.6 or newer on every hop ({doc}`carriers`).

