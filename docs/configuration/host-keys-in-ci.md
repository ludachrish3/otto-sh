# SSH host keys in CI

*How-to guide.*

Decide how otto checks SSH host keys on a CI runner, so that a rebuilt lab
neither fails every job nor goes unchecked. For the host-key settings
themselves, see {ref}`host-key-settings`.

## Why CI needs a decision

otto checks each host's SSH key against a `known_hosts` file, and records an
unknown key there, under the host's ID, the first time it connects
({ref}`host-key-settings`). On your own machine that works like `ssh` does. On
a CI runner, where the runner keeps its home directory decides what goes
wrong:

- **A home that persists between jobs** keeps `~/.ssh/known_hosts` too. After
  the lab is rebuilt, its old entries are still there, and every rebuilt host
  is refused as a changed key. The job fails with a message such as:

  ```text
  SSH host key for router1 (10.10.200.12) refused: Host key is not trusted for host 10.10.200.12 with alias router1. /home/runner/.ssh/known_hosts holds a different key for router1; if the host's key really changed, run `otto host router1 forget-key`
  ```

- **A home that is fresh for each job** has the opposite gap: every key is
  accepted at first use, so nothing is ever checked against a known key.

Choose one of the three setups below. Each is a `[host_preferences]` entry in
the project's `.otto/settings.toml` ({ref}`host-preferences`), so it applies
to every host the project touches. Use a narrower selector than `".*"` to
cover only some hosts.

## Option 1: a workspace file

Use this for a runner whose home persists. Point `known_hosts` at a path
inside the job's workspace:

```toml
[host_preferences.".*".ssh_options]
known_hosts = "ci/known_hosts"
```

The file starts empty with each fresh workspace, so a rebuilt lab is simply
recorded again. A relative path is resolved against the current working
directory, not the project root and not otto's output directory (`--xdir`),
so run otto from the workspace root, or write an absolute path.

## Option 2: a pre-seeded file

Use this to check every key against a known one. Commit a `known_hosts` file
that holds each host's key under its host ID, and point `known_hosts` at it:

```toml
[host_preferences.".*".ssh_options]
known_hosts = "/srv/ci/acme/known_hosts"
```

The simplest way to produce the file is to let otto record it once. Point
`known_hosts` at a writable copy, run any command that connects to each host,
and commit what it recorded:

```console
$ otto --lab acme-bench host router1 exec true
$ otto --lab acme-bench host dut1 exec true
```

If you start from `ssh-keyscan` instead, rewrite the address at the start of
each line to the host ID: `router1` for port 22, `[router1]:2222` for another
port. otto ignores entries written under an address.

```text
router1 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI...
[dut1]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI...
```

The file may be read-only: otto writes only to record a host that has no
entry, so a key that differs from the file fails the job instead of being
accepted. When a host's key really changes, update the committed file, or run
`otto host <id> forget-key` against a writable copy and record the new key
({ref}`forget-key`).

## Option 3: no checking

Use this for a throwaway lab rebuilt for each job. It turns checking off for
every host in the project:

```toml
[host_preferences.".*".ssh_options]
verify_host_key = false
```

With checking off, connections neither read nor write the file, and otto gives
no warning. To turn it off for one host only, use that host's ID as the
selector:

```toml
[host_preferences."router1".ssh_options]
verify_host_key = false
```

## Related settings

`known_hosts` and `verify_host_key` are described in full under
{ref}`host-key-settings`. A `[host_preferences]` value wins over the same key
in a host's `lab.json` entry ({doc}`precedence`).
