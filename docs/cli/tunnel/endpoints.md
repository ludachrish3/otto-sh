# Endpoints & host requirements

*Reference.*

Which hosts may be a tunnel's endpoints or relay hops, Docker containers
included, and what every chain host needs installed. To build a tunnel, see
{doc}`add`.

## Host requirements

Every host in a tunnel's chain, the two ends and every middle hop, runs
`socat` processes, so each needs:

- **`socat`** on its `PATH`, to carry the traffic;
- **`bash`**, which otto uses to launch each process under a tagged process
  name (`exec -a`), the tag that lets `list` and `remove` find it again.

Before it starts anything, `add` checks both on every chain host (`command
-v socat` and `command -v bash`). A host without them fails the whole `add`
with an error naming the host. otto installs nothing.

Whether otto treats a host as able to run tunnel processes at all is its
[`has_bash`](../../configuration/lab/host-fields.md#common-optional) field,
not its host class. It defaults to `true` for Unix hosts (including the
built-in `local` host and Docker containers) and `false` for embedded
targets, and you can set it per host in `lab.json` for a host that differs
from the norm:

```json
{ "ip": "10.10.200.40", "os_type": "unix", "has_bash": false }
```

`has_bash` decides two things:

- a host declared `"has_bash": false` cannot be part of a tunnel path, and
  `add` refuses it before contacting anything (`host 'dut' cannot be part of
  a tunnel path (has_bash=False) — …`);
- discovery (`list` and `remove`) scans only `has_bash` hosts, so it never
  runs `ps` on a device that has no shell for it.

`add` still checks the tools live on every chain host, whatever `has_bash`
says.

A host that cannot run a shell can still be a tunnel's destination: deliver
to it with `--dest` (see [Relaying with `--dest`](add.md#relaying-with---dest)).
otto starts nothing on a `--dest` host.

## Firewalls between hops

Each hop sends traffic to the next on two **carrier ports**, drawn at random
from above each host's ephemeral port range (see
[Previewing: `--dry-run`](index.md#previewing---dry-run)). A firewall between
two hops must pass the tunnel's protocol on those ports. A UDP tunnel's
carrier ports are UDP, so a firewall that passes only TCP breaks a UDP tunnel
while a TCP one works. `otto tunnel check` finds this: its `segment` rows use
the tunnel's own protocol (see {doc}`check`).

## Docker container endpoints

A Docker container host may be a tunnel's endpoint, the first or last
`--hosts` entry, but never a middle hop, and its neighbor in the chain must
be its own parent host (the `docker_capable` host that runs it):

```console
$ otto --lab unix tunnel add --hosts test2,test1@eth2,test1.compose.web --port 8080
```

Here `test1.compose.web` is a container whose parent is `test1`, so the chain
is valid. `add` refuses any other placement:

```text
container 'test1.compose.web' can only be a tunnel endpoint, not a relay hop
container 'test1.compose.web' must neighbor its parent host 'test1' in the chain (got 'test2')
```

Docker is a testing aid, never a requirement, and no tunnel command ever
starts a container. `add` needs a container endpoint to be running already,
and refuses one that is not:

```text
container 'test1.compose.web' is not running — tunnel commands never start containers; run `otto docker compose up` for project 'compose' first
```

`list` and `remove` look at a declared but stopped container read-only and
treat it as carrying no tunnel processes, so scanning a lab never starts a
Docker stack as a side effect.

A container entry never takes `@iface`: containers have no modelled
`interfaces`. otto reads the container's address through its parent with
`docker inspect` when the tunnel is added. The container's two processes
launch through the container's own command execution (a `docker exec` by way
of the parent). Containers have no systemd user manager, so the launch always
uses the `setsid` fallback rather than `systemd-run --user` (see
[Old-OS portability](portability.md#old-os-portability)).

## See also

- {doc}`add`, which enforces these rules.
- {doc}`check`, which proves the tools and firewalls on a path.
- {doc}`../docker/index`, to start the containers a tunnel uses.
- {doc}`../../configuration/lab/host-fields`, for `has_bash`.
