# Endpoints & host requirements

*Reference.*

Which hosts may be a tunnel's endpoints or relay hops, Docker containers
included, and what every chain host needs installed. To build a tunnel, see
{doc}`add`.

## Docker container endpoints

A Docker container host may be a tunnel **endpoint** — the first or last
`--hosts` entry — but never an intermediate relay hop, and its chain
neighbor must be **its own parent host** (the docker-capable host that runs
it). `add` rejects any other placement or neighbor at add time, naming the
parent it expected.

Docker is a **testing aid, never a requirement**: no tunnel command ever
starts a container. `add` requires a container endpoint to already be
running (start it with `otto docker compose up` first) and fails loudly when it
isn't; `list` and `remove` probe a declared-but-down container read-only
and treat it as carrying no tunnel processes — scanning a lab never
composes a docker stack as a side effect.

A container entry never takes `@iface` — containers have no modeled
`interfaces` — its data-plane IP is instead resolved through its parent via
`docker inspect` at add time. The container's two tagged processes
launch through the **container's own** command execution (a `docker exec`
by way of the parent), and because containers have no systemd user
manager, the launch always falls back to the `setsid`-detached path (see
[Old-OS portability](portability.md#old-os-portability)) rather than `systemd-run --user`. A container endpoint works with the `ssh`
carrier only when the container runs an sshd ({doc}`carriers`).

```bash
otto --lab unix tunnel add --hosts test2,test1@eth2,test1.compose.web --port 8080
```

Here `test1.compose.web` is a container whose parent is `test1` — a valid
chain because the container neighbors its own parent.

## Host requirements

A host can only carry a tunnel process — appear in `--hosts`, or be scanned
by discovery/removal — if it has a working `bash` (for the `exec -a`
argv-tagging trick tunnel processes use to stay discoverable) and `socat`
on its `PATH`. Missing either fails `add` loudly, naming the host; there is
no auto-install. This applies to every hop in the chain, not just the
endpoints.

`socat` is the default carrier's tool. A tunnel added with `--carrier ssh`
needs `ssh`, `ssh-keygen` and a running sshd on every hop instead, and no
`socat`; see [the ssh carrier's requirements](carriers.md#requirements).

Whether a host qualifies is the
[`has_bash`](../../configuration/lab/host-fields.md#common-optional) capability, not a check against
a specific host class: it defaults to `true` for Unix hosts (including the
built-in `local` host and Docker containers) and `false` for embedded
targets, and can be overridden per host in `lab.json` for a host that
defies the norm. `add` live-checks `bash` and the carrier's tools
(`command -v`) on every chain host regardless; `has_bash` is the declared capability that
separately gates which hosts discovery (`list`, `remove`) bothers to scan
at all.

A UDP tunnel's carrier ports are UDP, so a firewall between hops must pass
UDP on them, not just TCP. With the `ssh` carrier the carrier ports listen
on loopback, and only port 22 crosses between hops. Carrier ports come from
above each host's ephemeral range — see how they are allocated under **Previewing:
`--dry-run`** in {doc}`index`.

