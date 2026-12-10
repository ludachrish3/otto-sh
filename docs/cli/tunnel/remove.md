# otto tunnel remove

*Reference.*

Remove one tunnel by id, or every otto tunnel in the lab, and confirm its
processes are gone. To see which tunnels are live, see
{doc}`list`.

## Synopsis

```text
Usage: otto tunnel remove [OPTIONS] [tunnel_id]

Remove a tunnel by id (all hops, both directions), or all tunnels.
```

```text
otto tunnel remove <id>
otto tunnel remove --all [--yes]
```

## Examples

Remove one tunnel, on every hop and in both directions:

```console
$ otto --lab unix tunnel remove tun-48d9158aca92-6001
```

Remove every otto tunnel in the lab; otto asks first:

```console
$ otto --lab unix tunnel remove --all
Reap ALL otto tunnels? [y/N]:
```

Remove every tunnel without the question, for example in a CI cleanup step:

```console
$ otto --lab unix tunnel remove --all --yes
```

Preview what a removal would scan and kill, without contacting a host:

```console
$ otto -n --lab unix tunnel remove tun-48d9158aca92-6001
dry run tun-48d9158aca92-6001: no device was contacted — nothing was read and nothing was changed
  would: scan 4 has_bash host(s) for tagged tunnel processes: local, test1, test2, test3
  would: kill every process whose sentinel names tunnel 'tun-48d9158aca92-6001' (all hops, both directions)
  would: re-scan the hosts it killed on to verify those pids are gone
  not checked: which tunnels are live, or whether any are. …
  not checked: whether the kills land. …
```

## Arguments and options

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `<id>` | tunnel id | none | The tunnel to remove, as `otto tunnel list` shows it. Tab-completes from the ids the last `list` found. Required unless `--all` is given. |
| `--all` | flag | off | Remove every otto tunnel in the lab, whoever started it. |
| `--yes`, `-y` | flag | off | Skip the confirmation `--all` asks for. |

With `--all`, any `<id>` you also give is ignored.

## How removal works

`remove <id>` finds every process of that tunnel on every `has_bash` host in
the lab, kills them, then scans the hosts it killed on again to confirm the
processes are gone. It reads the whole lab, not just the run's scope, so a
tunnel whose hosts left the scope is still removed. On success it prints the
ids it removed:

```text
removed tun-48d9158aca92-6001
```

or `removed (none found)` when no process of that tunnel was running.

`remove --all` removes every otto tunnel it finds, not only the ones this
invocation or this user created: otto does not track who owns a tunnel (see
[Tunnel identity](identity.md#tunnel-identity)). Because that is
destructive, it asks `Reap ALL otto tunnels?` first. Any answer but yes ends
the command with exit 1 before anything is removed; Ctrl-C at the question
also ends it with nothing removed. Pass `--yes` to skip the question.

otto never trusts the kill command's own exit code. A process can still be
listed for a moment while it exits, so the second scan repeats for up to a
second before it calls anything a survivor. A kill whose processes are
already gone costs one scan.

## When removal is incomplete

`remove` exits 1 when it cannot say the tunnel is gone:

- **A survivor.** A process still running after the kill is named by host and
  process id:

  ```text
  still running after kill: test3/41822
  ```

  Kill it on that host by its process id, or run the `remove` again.

- **An unreachable host.** A host that did not answer is named, because a
  tunnel process may still run there:

  ```text
  could not reach: test3
  ```

  Run the same `remove` again once the host is back.

In both cases the ids on the `removed` line are still the tunnels it did
find and kill. See {doc}`portability` for how `otto tunnel` behaves when a
host is down.

## Errors and exit codes

| Message | Exit | Cause |
| ------- | ---- | ----- |
| `give a tunnel id or --all` | 2 | Neither an id nor `--all`. |
| none | 1 | You declined the `--all` confirmation. |
| `still running after kill: …` | 1 | A process survived the kill. |
| `could not reach: …` | 1 | A host did not answer. |

Every other run exits 0.

## See also

- {doc}`list`, to find the id.
- {doc}`add`, whose failed runs remove what they started by themselves.
- {doc}`identity`, for why `--all` removes every user's tunnels.
