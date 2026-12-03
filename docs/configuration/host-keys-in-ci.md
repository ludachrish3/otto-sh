# SSH host keys in CI

*How-to guide.*

Decide how otto checks SSH host keys on a CI runner, so that a rebuilt lab
neither fails every job nor goes unchecked. For the host-key settings
themselves, see {ref}`host-key-settings`.

otto checks each host's SSH key against a `known_hosts` file and records an
unknown key there, under the host's ID, at first use ({ref}`host-key-settings`).
On a CI runner that needs a decision. A job that fails with a changed-key error
after the lab was rebuilt is the first case below.

Where the runner keeps its home directory decides the problem. A runner
whose home persists between jobs keeps `~/.ssh/known_hosts` too, so after
a lab is rebuilt its old entries are still there and every rebuilt host is
refused as a changed key. A runner whose home is fresh each job has the
opposite gap: every key is accepted at first use, so nothing is ever
checked against a known key. Choose one, in the project's `.otto/settings.toml`
({ref}`host-preferences`):

- **A workspace file**, for the persistent home. Point `known_hosts` at a
  path inside the job's workspace, for every host. The file starts empty
  with each fresh workspace, so a rebuilt lab is simply recorded again. A
  relative path is resolved against the current working directory, not
  otto's output directory (`--xdir`):

  ```toml
  [host_preferences.".*".ssh_options]
  known_hosts = "ci/known_hosts"
  ```

- **A pre-seeded file**, to check every key against a known one. Commit a
  `known_hosts` file holding each host's key under its host ID and point
  `known_hosts` at it. The simplest way to produce it is to run otto once
  against a writable copy (any command that connects to each host, such as
  `otto host <id> exec true`) and commit what it recorded. From
  `ssh-keyscan`, rewrite the address at the start of each line to the
  host ID: `router1` for port 22, `[router1]:2222` for another port. The
  file may be read-only: otto writes only to record a host that has no
  entry, so a key that differs from the file fails the job instead of
  being accepted.
- **No checking**, for a throwaway lab rebuilt for each job. This turns
  checking off for every host in the project:

  ```toml
  [host_preferences.".*".ssh_options]
  verify_host_key = false
  ```

`known_hosts` and `verify_host_key` are described under {ref}`host-key-settings`.
