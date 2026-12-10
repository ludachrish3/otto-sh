# Portability & host-down behavior

*Reference.*

How `otto tunnel` behaves when a host is down, and how far back its commands
work on an old OS. For what every chain host needs installed, see
{doc}`endpoints`.

## When a host is down

`otto tunnel` does what it can on the hosts that answer, and says plainly
which hosts did not. It never reports a result it could not see.

- **`list`** shows the tunnels found on every host it could reach. A tunnel
  with a host it could not scan gets a trailing `?` on its status (`ok?`,
  `degraded (4/6)?`), because a missing process there is unknown, not gone,
  and the hosts it could not reach are named on a closing line:

  ```text
  partial scan — could not reach: test3
  ```

  Discovery needs only one surviving process to describe a whole tunnel, so a
  tunnel still lists when every other host in its chain is down.

- **`remove`** kills the tunnel's processes on every host it could reach,
  names the hosts it could not, names any process still alive after the kill
  as a survivor, and exits 1 whenever any of that happened. A script that
  checks the exit code learns the removal was incomplete, instead of being
  told it succeeded while a stray `socat` may still be running.

  ```console
  $ otto --lab unix tunnel remove tun-48d9158aca92-6001 && echo clean
  ```

- **`add`** needs every host in the chain. A host that does not answer fails
  the `add`, and otto removes anything it had already started.

- **`add --exist-ok`** and **`--ensure`** refuse a matching tunnel when a hop
  does not answer, since its health is unknown. Try again once every hop
  answers.

## Old-OS portability

Tunnel processes launch detached and independent of the user who started
them, so they outlive the `otto tunnel add` invocation and the SSH session
that ran it. Where the host has a systemd user manager, otto launches each
process with `systemd-run --user`; elsewhere, including inside Docker
containers, it falls back to `setsid`. `otto tunnel check` reports which
launcher each host uses on its fingerprint line (`launcher systemd-run` or
`launcher setsid`). See {doc}`../../architecture/subsystems/network` for the
launch mechanism.

The commands otto runs on the hosts stay within an old, stable floor, so
tunnels work on userlands back to the Linux 2.6.32 era:

- the `socat` address forms are ones old `socat` releases accept;
- the process tag uses `bash`'s `exec -a`;
- discovery's `ps` command avoids newer options such as `etimes` and stays
  compatible with old `procps` releases.

`otto tunnel check` times its probes with bash's `$EPOCHREALTIME`, which
needs bash 5.0 or newer. On an older bash only the timings are lost; the
tunnel itself and every payload verdict still work (see
[What each hop needs](check.md#what-each-hop-needs)).

## See also

- {doc}`endpoints`, for the tools each chain host needs.
- {doc}`list` and {doc}`remove`, whose output this page describes.
- {doc}`../known-good`, for the versions otto has been proven on.
