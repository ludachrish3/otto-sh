# Tunnel carriers: socat and ssh

*Reference.*

The two carriers `otto tunnel add --carrier` can name, `socat` and `ssh`: what
each needs on the hops, what the `ssh` carrier sets up there, and which to
choose. To write a carrier of your own, see
[Custom tunnel carriers](../../extend/network-api.md#custom-tunnel-carriers).

A **carrier** is the program each tunnel process runs. The tunnel has the same
shape with either one: two tagged processes on every host of the path, which
`otto tunnel list` finds and `otto tunnel remove` kills. One tunnel uses one
carrier on all its hops.

## Choosing a carrier

| | `socat` (the default) | `ssh` |
| --- | --- | --- |
| Protocols | `tcp` and `udp` | `tcp` only |
| Traffic between hops | As the service sent it, not encrypted | Inside ssh, encrypted |
| Ports open between hops | The tunnel's two carrier ports | Port 22 only |
| Needs on every hop | `socat`, `bash` | `ssh`, `ssh-keygen`, `bash`, and a running sshd |
| `--idle-timeout` | Yes | No: refused |
| Ports in one `add` | 1000 | 32 |
| Changes on the hops | None | A key, `authorized_keys` lines and a known-hosts file, [kept after the tunnel is removed](#what-otto-sets-up-on-the-hops) |
| Docker container endpoints | Yes | Only when the container runs an sshd |

Choose `ssh` when:

- the traffic between hops must be encrypted;
- `socat` is not installed on the hops, and you cannot install it;
- a firewall between the hops passes only port 22. The `ssh` carrier's carrier
  ports listen on each hop's loopback, so they are never open on the network.

Stay with `socat` for a UDP service, for an idle timeout, for a path through a
host that runs no sshd (most containers), for the least overhead on each
connection, and for a host whose OpenSSH is older than 7.6.

## The ssh carrier

```bash
otto --lab unix tunnel add --hosts test1@eth2,test3@eth2,test2@eth2 --port 8080 --carrier ssh
```

Every tunnel process is one `ssh` command holding one local forward (`-L`):

| Process | Listens on | Logs in to | Hands the connection to |
| ------- | ---------- | ---------- | ----------------------- |
| ingress, on an endpoint | The endpoint's tunnel address, at `--port` | The next hop | That hop's loopback, at the carrier port |
| relay, on an intermediate hop | Its loopback, at the carrier port | The next hop | That hop's loopback, at the carrier port |
| egress, on the other endpoint | Its loopback, at the carrier port | Its own host (`127.0.0.1`) | The service: `127.0.0.1` at `--port`, or the `--dest` |

A client connects to `--port` on either endpoint, as with any tunnel. Between
two hops the bytes travel inside the ssh connection that hop's process holds,
to port 22 on the next hop. The egress logs in to its own host so that the
host's sshd makes the last connection; with `--dest`, the packet the dest
receives comes from the far endpoint's own interface, as it does with `socat`.

### Requirements

On every hop of the path:

- `ssh`, `ssh-keygen` and `bash` on the `PATH`. `add` checks all three on
  every hop and refuses, naming the host:
  `host 'test3' is missing ssh, ssh-keygen and/or bash (required for tunnels)`.
  `socat` is not needed for the tunnel. `otto tunnel check` still needs it,
  for its own probes ([What each hop needs](check.md#what-each-hop-needs)).
- OpenSSH 7.6 or newer, the first with `StrictHostKeyChecking=accept-new`.
- A running sshd on port 22, which its neighbours on the path can reach at the
  hop's tunnel address (the `@iface` address `--hosts` resolves). An endpoint's
  sshd must also answer on `127.0.0.1`.
- That sshd allows public-key login and TCP forwarding. Both are sshd's
  defaults: `PubkeyAuthentication yes` and `AllowTcpForwarding yes`.
- The same user name on neighbouring hops. A process logs in to the next hop
  as the user otto's own session uses on the hop it runs on. Where the names
  differ, or a hop's sshd listens on another port, say so in a `Host` block in
  the dialling hop's own `~/.ssh/config`, which the processes read:

  ```text
  Host 192.168.1.13
      User lab
      Port 2222
  ```

### What otto sets up on the hops

The processes log in from hop to hop without a password. `add` sets that up
before it launches anything, in three steps, each on every hop at once:

1. **A key.** Each hop gets `~/.ssh/otto-tunnel` (ed25519, no passphrase) and
   `~/.ssh/otto-tunnel.pub`, unless it has them already.
2. **Admission.** Each hop's public key is added to `~/.ssh/authorized_keys`
   on the hops that hop logs in to: its neighbours on the path, and itself
   when it is an endpoint. The line limits the key to forwarding ports:

   ```text
   command="true",no-agent-forwarding,no-pty,no-user-rc,no-X11-forwarding ssh-ed25519 AAAA… otto-tunnel
   ```

   A login with that key gets no shell and no terminal, and any command it
   asks for runs `true` instead.
3. **A login check.** Each hop makes every login its processes will make,
   with the same options, and opens one forwarded connection over it, to the
   peer's own sshd. If a login fails, or a hop's sshd refuses to forward,
   `add` refuses and launches nothing ([Troubleshooting](#troubleshooting)).

Every step is safe to repeat: a second `add` on the same path finds the key
and the lines in place, changes nothing, and only makes the login check.

**Host keys.** A process accepts a hop's host key the first time it sees it
and records it in `~/.ssh/otto-tunnel.known_hosts`, a file of its own, so your
`~/.ssh/known_hosts` is never read or changed. From then on the key must
match. An egress's login to `127.0.0.1` is not checked against the file.

**Nothing is undone by `otto tunnel remove`.** The key, the `authorized_keys`
lines and the known-hosts file stay, so the next `add` has nothing to set up.
To remove them, first remove the ssh tunnels that use the hop, then run this
on the hop:

```bash
rm -f ~/.ssh/otto-tunnel ~/.ssh/otto-tunnel.pub ~/.ssh/otto-tunnel.known_hosts
sed -i '/ otto-tunnel$/d' ~/.ssh/authorized_keys
```

A dry run changes none of this and says what a real run would do:

```console
$ otto -n --lab unix tunnel add --hosts test1@eth2,test3@eth2,test2@eth2 --port 8080 --carrier ssh
dry run test1 <-> test2: no device was contacted — nothing was read and nothing was changed
  would: build tun-f68934aae535-8080: test1@eth2 -> test3@eth2 -> test2@eth2,
    tcp:8080, delivering to 127.0.0.1 on test2
  would: carry fwd traffic on port 49152 and rev on 49153 — PROVISIONAL, see the first
    `not checked` line
  would: first create an ssh key on each hop that has none (~/.ssh/otto-tunnel), add it to
    ~/.ssh/authorized_keys on the hops that hop logs in to (its neighbours, and itself for
    an endpoint), allowed port forwarding only, and confirm each of those logins works
    without a password and may forward a port
  would: start each process below detached, with its argv[0] replaced by an `otto-tunnel:v2`
    sentinel …
  would: test2 fwd/egress: ssh -N -M -S ~/.ssh/otto-tunnel-127.0.0.1-49152 -o ControlPersist=no
    … -L 127.0.0.1:49152:127.0.0.1:8080 127.0.0.1
  would: test3 fwd/relay: ssh -N -M -S ~/.ssh/otto-tunnel-127.0.0.1-49152 -o ControlPersist=no
    … -L 127.0.0.1:49152:127.0.0.1:49152 192.168.1.12
  would: test1 fwd/ingress: ssh -N -M -S ~/.ssh/otto-tunnel-192.168.1.11-8080 -o ControlPersist=no
    … -L 192.168.1.11:8080:127.0.0.1:49152 192.168.1.13
  … (2n lines: one per process, fwd then rev)
  not checked: whether the chain hosts actually have ssh, ssh-keygen and/or bash …
```

### TCP only

ssh forwards TCP connections, so the carrier refuses the rest before any host
is contacted:

```text
carrier 'ssh' does not support protocol 'udp' (use tcp)
carrier 'ssh' cannot drop an idle connection; leave the idle timeout unset
```

`otto tunnel check` tests both protocols unless told otherwise, so name the
protocol when you check an ssh path: `--carrier ssh --protocol tcp`.

### Several ports at once

`--port` takes a list or a range with either carrier
([Several ports at once](add.md#several-ports-at-once)), and `add` sets up
the keys and checks the logins once for all of them:

```bash
otto --lab unix tunnel add --hosts test1@eth2,test3@eth2,test2@eth2 --port 8080,8443,9000-9002 --carrier ssh
```

Each port is a tunnel of its own, so each costs two `ssh` processes on every
hop, and the sshd sessions answering them: six processes and up to about
7 MB of memory per port on each hop. One `add` therefore takes at most 32 ports with
this carrier, and refuses a longer list before any host is contacted:

```text
33 ports is more than one add takes with carrier 'ssh' (32); add them in parts
```

To put more than 32 ports on a path, add them in parts: one `add` after
another, each of 32 ports or fewer. The limit is on one `add`, so check
first that the hops have the memory: 32 ports took up to 230 MB on a hop of a
three-hop path on the lab's hosts. For hundreds of ports on one path,
`socat` is the lighter carrier.

A burst logs in to each hop many times in quick succession. sshd turns away
new connections while too many are still logging in (`MaxStartups`, 10 by
default). A burst of 64 ports stayed under that on the lab's hosts; on a hop
that is slow to log in, a process turned away exits, and `add` then reports
it missing and removes every tunnel it started. Add fewer ports at a time
there.

### The control socket

Each process is the master of its own ssh connection, with a control socket
on the hop it runs on, named for the address and port it listens on:
`~/.ssh/otto-tunnel-<listen address>-<listen port>`. To ask a process whether
its connection is up, run this on its hop (the last word is a host name ssh
requires and does not use):

```console
$ ssh -S ~/.ssh/otto-tunnel-127.0.0.1-49152 -O check x
Master running (pid=20817)
```

The master stays in the foreground (`ControlPersist=no`), so the pid otto
tagged is the process that holds the listener. Killing it closes the listener
and deletes the socket.

### Listing, checking and removing

An ssh tunnel is listed and removed like any other; neither command takes
`--carrier`:

```bash
otto --lab unix tunnel check --hosts test1@eth2,test3@eth2,test2@eth2 --port 8080 --carrier ssh --protocol tcp
otto --lab unix tunnel add --hosts test1@eth2,test3@eth2,test2@eth2 --port 8080 --carrier ssh
otto --lab unix tunnel list
otto --lab unix tunnel remove tun-f68934aae535-8080
```

- **`check`** builds a throwaway tunnel with the carrier you name, so it runs
  the same setup and login check, then proves payloads cross it both ways.
- **`add`** verifies that all 2n processes came up. An ssh process listens
  only once it has logged in, so `add` waits, up to 15 seconds, until every
  process listens before it reports the tunnel added. A process whose listener
  cannot bind exits at once (`ExitOnForwardFailure=yes`), so `add` reports it
  as missing and removes what it started.
- **`list`** finds the processes by their tag. A process whose peer stops
  answering its keepalive messages (every 15 s, three unanswered) exits, and the
  tunnel then shows as `degraded`; `add --ensure` builds it again
  ([When the tunnel is already up](add.md#when-the-tunnel-is-already-up)).
- **`remove`** kills each process by pid. ssh closes its listener and deletes
  its control socket as it exits, so no process and no socket is left.

### Troubleshooting

`add` and `check` name the hop and quote what the tool said.

| Message | Cause | What to do |
| ------- | ----- | ---------- |
| `host 'test3' is missing ssh, ssh-keygen and/or bash (required for tunnels)` | One of the three is not on that host's `PATH`. | Install the OpenSSH client on the host, or use the `socat` carrier. |
| `host 'test1' cannot log in to 'test3' (192.168.1.13) over ssh with ~/.ssh/otto-tunnel and forward a port through it, which the ssh carrier needs: … Permission denied (publickey,password).` | `test3`'s sshd refused the key. It has public-key login off, reads keys from another file (`AuthorizedKeysFile`), finds the home directory or `~/.ssh` writable by others, or the user name on `test1` has no account on `test3`. | Fix the sshd setting or the permissions, or name the user in a `Host` block ([Requirements](#requirements)). |
| `… cannot log in to 'test3' (192.168.1.13) …: ssh: connect to host 192.168.1.13 port 22: Connection refused` (or `Connection timed out`) | No sshd answers on port 22 at that hop's tunnel address, or a firewall drops it. | Start sshd, have it listen on that address, open port 22 between the hops, or name its port in a `Host` block. |
| `… cannot log in to 'test1' (127.0.0.1) …` | The endpoint's sshd does not answer on its loopback. | Have sshd listen on `127.0.0.1` as well (`ListenAddress`). |
| `… cannot log in to 'test3' (192.168.1.13) …: … Host key verification failed.` | `test3` was rebuilt and has a new host key, which no longer matches the one recorded on `test1`. | On `test1`, run `ssh-keygen -R 192.168.1.13 -f ~/.ssh/otto-tunnel.known_hosts`, then add again. |
| `host 'test3' has no usable ssh key for tunnels at ~/.ssh/otto-tunnel.pub (ssh-keygen said: …)` | `ssh-keygen` could not write the key, or the `.pub` file is not a public key. | Check that `~/.ssh` is writable; delete a broken `~/.ssh/otto-tunnel` and `~/.ssh/otto-tunnel.pub`, then add again. |
| `… cannot log in to 'test3' (192.168.1.13) …: channel 0: open failed: administratively prohibited: open failed` | `test3`'s sshd accepts the key and refuses to forward: `AllowTcpForwarding no`, or a `PermitOpen` that allows no loopback address. | Allow forwarding in that hop's `sshd_config` and reload sshd, or use the `socat` carrier. |
| The add succeeds and `list` shows `ok`, but a client's connection closes at once | A hop's `PermitOpen` allows some ports and leaves the tunnel's out. The login check forwards to port 22, so it cannot see a rule about another port. | Run `otto tunnel check … --carrier ssh --protocol tcp`, which sends payloads, then widen `PermitOpen` in that hop's `sshd_config`. |
