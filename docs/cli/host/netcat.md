# Netcat transfers

*Reference.*

How the netcat file-transfer backend finds a free port on the host and checks
that its listener is ready, how to pin either strategy, and what its errors
mean. Which netcat implementations work on which hosts is
{doc}`netcat-compatibility`.

Netcat (`nc`) is otto's most configurable file-transfer backend. SCP, SFTP and
FTP need neither of the two steps described here.

## Using the netcat backend

Select it for one invocation with `--transfer nc` ({doc}`connections`):

```console
$ otto --lab bench1 host --transfer nc router1 put firmware.bin /tmp
$ otto --lab bench1 host --transfer nc router1 get /var/log/syslog ./logs
```

Or make it the host's default in `lab.json`. `nc` must be in the host's
`valid_transfers` either way:

```json
{
    "ip": "10.10.200.12",
    "valid_transfers": ["nc", "scp"],
    "transfer": "nc"
}
```

otto starts the remote listener as `<exec_name> -l -p <port>` and adds no other
flag, so the netcat named in `nc_options.exec_name` must accept that form. Pick
one with the help of {doc}`netcat-compatibility`.

## Through hops

Netcat works through SSH hops, in both directions, using SSH port forwarding.
A put connects otto to a remote ``nc -l -p <port>`` listener that receives the
data. A get reverses the roles: the remote runs ``nc -l -p <port> < <file>``, and
otto connects through the port forward to read the data. The other transfer
protocols through hops are covered in {doc}`connections`.

## Port and listener strategies

A netcat transfer needs two things on the remote host: a **free port** to
listen on, and a way to **check that the listener is ready** before data is
sent. Each step has a configurable strategy, and both default to ``auto``.

**Port-finding strategies** (``nc_options.port_strategy``, default ``auto``):

| Strategy     | How it works                                                                    |
|--------------|---------------------------------------------------------------------------------|
| ``auto``     | Try each built-in strategy in order and cache the first success.                |
| ``ss``       | Parse ``ss -tln`` output to find unused ports.                                  |
| ``netstat``  | Parse ``netstat -tln`` output (fallback for hosts without ss).                  |
| ``python``   | Bind a socket to port 0 via a ``python``/``python3`` one-liner.                 |
| ``proc``     | Read ``/proc/net/tcp`` and ``tcp6`` directly (Linux-only; the last resort).     |
| ``custom``   | Run the command in ``nc_options.port_cmd``; must print a free port to stdout.   |

The auto cascade order is: ss → netstat → python → proc.

**Listener-check strategies** (``nc_options.listener_check``, default ``auto``):

| Strategy     | How it works                                                                                          |
|--------------|-------------------------------------------------------------------------------------------------------|
| ``auto``     | Probe for ss, then netstat, falling back to proc. Cache the result.                                   |
| ``ss``       | Count LISTEN sockets via ``ss -tln sport = :<port>``, asked per address family (``-4``, ``-6``).      |
| ``netstat``  | Count the port's lines in ``netstat -tln``.                                                           |
| ``proc``     | Count ``/proc/net/tcp`` and ``tcp6`` rows in LISTEN state on the port (Linux-only; the last resort).  |
| ``custom``   | Run the command in ``nc_options.listener_cmd`` with ``{port}`` placeholder. Must exit 0 if listening. |

### Listeners are counted, not just detected

The built-in listener checks count listeners on the port rather than merely
detecting one:

- A port held by more than one listener is refused, and the file is retried on
  a fresh port. The scan for that port starts at a random offset above
  ``nc_options.port``, so two scans that overlap in time rarely pick the same
  port.
- IPv4 and IPv6 listeners are counted separately and the larger count wins. A
  netcat that binds one socket of each family for its port, as ``ncat`` does,
  is one listener; two listeners of the same family share the port.
- The ``custom`` check exits 0 or 1 by its contract and cannot count, so it
  stays a presence check.

### Pinning a strategy

Set the strategy under ``nc_options`` on the host entry in ``lab.json`` when
automatic detection is not right for a particular host:

```json
{
    "ip": "10.10.200.12",
    "board": "seed",
    "transfer": "nc",
    "nc_options": {
        "port_strategy": "proc",
        "listener_check": "proc"
    }
}
```

A host with a tool of its own can use ``custom`` for either step. The port
command must print one free port; the listener command receives the port in
``{port}`` and must exit 0 when the port is listening:

```json
{
    "nc_options": {
        "port_strategy": "custom",
        "port_cmd": "/usr/local/bin/free-port",
        "listener_check": "custom",
        "listener_cmd": "/usr/local/bin/is-listening {port}"
    }
}
```

The full option list is in {doc}`../../configuration/host-options`.

### Choosing a strategy by measurement

`otto host <id> probe` runs the strategies on the host and prints the
`nc_options` fragment to paste:

```console
$ otto --lab bench1 host router1 probe
```

The pin it prints looks like this:

```text
"nc_options": {"port_strategy": "ss", "listener_check": "ss"}
```

See {doc}`Netcat strategies in the protocol survey <capabilities/protocols>`.

## When a strategy fails

Most hosts never see a failure: ``auto`` picks a tool that works and keeps
using it. A kernel built without IPv6 is supported too: its tools complain that
``/proc/net/tcp6`` is missing but still answer, and otto ignores the complaint.

### Port-finding failures

When a port-finding strategy fails under ``auto``, otto warns once and tries
the next one in the order. When a strategy that worked earlier fails later,
otto tries every other strategy in the order, so one that failed before and
works now is used again. The warning names the strategy and the option that
pins another:

```text
<host>: the netcat port finder's 'ss' rung failed (<error>); trying the next rung. Set nc_options.port_strategy to pin another.
```

If every strategy fails, the error reads ``All port-finding strategies failed
on <host>: ...`` and ends ``Set nc_options.port_strategy to pin one.``

When you pin a port strategy and it fails, the transfer fails with an error that
names the strategy, and otto does not try another strategy behind your back:

```text
The netcat port finder's pinned 'ss' rung failed on <host>: <error>. Set nc_options.port_strategy to pin another, or to auto.
```

### Listener-check failures

The listener check never falls back to another strategy, even under ``auto``.
If its tool fails, the transfer stops at once with an error that names the
strategy and ``nc_options.listener_check``. If the check prints something that
is not a count, the attempt fails with an error that quotes what came back.

### Where a transfer failed

otto waits for the remote listener and then connects to it. A failure names the
stage it happened in, and the connect stage depends on the route:

| Stage | Meaning |
| ----- | ------- |
| ``remote readiness`` | The listener check has not seen the listener yet. |
| ``connect`` | otto could not connect to the listener directly. |
| ``forwarded connect`` | otto could not connect to the listener through an SSH port forward. |

Each message names the host, the remote port and the listener check, and says
whether the listener process was still running. A ``forwarded connect``
message also names the forward's local end, ``localhost:<port>``.

### A netcat that ended early

When the netcat command ends before the transfer starts, otto stops waiting at
once and reports how it ended. A put to ``/srv/data/payload.bin`` whose netcat
is not on the host reports this, after the local file's path ``<src>``:

```text
<src>: nc put to /srv/data/payload.bin: the listener on <host> port <port> ended before the transfer started: 'nc' exited with status 127, so it was not found on the host (nc_options.exec_name names the netcat to run)
```

The status is that of the whole remote command line, not only of netcat:

| Status | Meaning | What to do |
| ------ | ------- | ---------- |
| 127 | The netcat in ``nc_options.exec_name`` is not on the host. | Install it, or point `exec_name` at the one the host has. |
| 126 | It is there but cannot be run. | Make it executable. |
| any other | The listener's (or the sender's) command ended with that status; the message names the remote file. It usually means the command's redirect failed before netcat ran. | Check that the destination directory exists and is writable, or that the source file is readable. |

Only 126 and 127 point at ``nc_options.exec_name``. An old BusyBox ``timeout``
(1.16.1 on otto's own test bed) reports a missing program as status 1, not
127, so on such a host the message does not say "not found" and otto tries
twice. On a direct get, where the host sends to otto, the message says the
sender ended without connecting. A command that failed, or gave no exit
status, is reported with its cause.

### Retries

A failed attempt is retried once on a fresh port, and the message then ends
``(two attempts were made)``. That covers a timeout, a port another listener
shares, an answer that is not a count, and a netcat that ended early with any
status other than 126 or 127.

A failure that a second attempt cannot change ends that file without a retry:

- a listener check whose tool failed;
- a netcat that exited with status 126 or 127;
- a pinned port strategy that failed;
- every port strategy failing;
- a file the backend cannot send.

## See also

- {doc}`netcat-compatibility`: which netcat works with which strategy.
- {doc}`capabilities/protocols`: measuring the strategies with `probe`.
- {doc}`../../configuration/host-options`: every `nc_options` field.
- {doc}`connections`: `--transfer` and hops.
