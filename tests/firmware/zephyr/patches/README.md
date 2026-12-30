# Zephyr source patches for the otto test bed

Version-prefixed patches applied to the Zephyr source trees by two builds. The guests' firmware
build, `scripts/bed/guests/zephyr_build.sh`, resets each tree to its release tag and applies every
`<version>-*.patch` in name order (so a patch deleted here is gone from the next build). The dev
VM's `zephyrproject-v*` workspaces, set up by the `Vagrantfile`, apply them with a loop that
skips a patch already applied (`git apply --reverse --check`). Either way a patch's filename
prefix decides which Zephyr version it targets.

otto's default is **stock Zephyr** (Kconfig/devicetree overlays only, no
firmware code). Every patch here is a deliberate, documented exception:

| Patch | Why it is here |
|---|---|
| `v2_7-shell-retcode` | asked for: otto reads exit codes on 2.7 through it |
| `v2_7-shell-telnet-refuse-outside-accept` | our CI: refusing a second client crashed the guest about once in 25 |
| `v3_7-socket-service-stale-revents` | our CI: refusing a second client froze the connected client's session |

A fault of Zephyr that otto can live with is not patched here, because a user's device has it
too. An example is the `fs` shell of 2.7 and 3.7, which leaks a few bytes of the heap each time
`fs mount fat` fails, as it does on a file system that is mounted already. otto lists the root
first (`fs ls /`) and mounts only what the listing does not name.
`tests/integration/host/test_heap_watermark.py` checks on `zephyr37_fat`, the only FAT guest that
reports its heap, that nothing leaks. A patch for the leak would hide it if otto began to mount
again and again.

## `v2_7-shell-retcode.patch`

Zephyr 2.7's shell predates the `retval` command (the shell core doesn't
even track a last return value), so otto cannot read command exit codes the
way it does on 3.x. Adds a single line to the shell's command-dispatch path
printing `retCode = <n>` after every command; otto's
`ZephyrInlineRetcodeFrame` parses that in place of `retval`.

## `v2_7-shell-telnet-refuse-outside-accept.patch`

Stops Zephyr 2.7's guest from crashing when its telnet shell refuses a
second client (otto issue 1850).

2.7's telnet backend (`subsys/shell/shell_telnet.c`) runs on
`net_context`, and the TCP stack (`subsys/net/ip/tcp2.c`) calls the
backend's accept callback from `tcp_in()` on the segment that completes the
handshake, while `tcp_in()` still holds the new connection. When a client
is already connected, the callback logs `A telnet client is already in.` and
calls `net_context_put()` on the new client at once. That drops the
context's only reference, so `tcp_conn_unref()` zeroes the connection and
frees it, and `tcp_in()` goes on using it. If the completing segment also
carried data, `tcp_in()` passes it on through `tcp_data_get()`, which reads
`conn->context->recv_cb` through the zeroed pointer. The network receive
thread then faults:

```
<inf> shell_telnet: A telnet client is already in.
<err> os: Page fault at address 0x50 (error code 0x0)
<err> os: EIP: 0x0011772f            (tcp_data_get, tcp2.c:715)
>>> ZEPHYR FATAL ERROR 0: CPU exception on CPU 0
Current thread: 0x1286c0 (rx_q[0])
```

A client sends data with the handshake ACK only when its bare ACK is lost.
otto's telnet client sends option bytes at once, and 2.7's single-descriptor
e1000 RX drops one frame of such a pair now and then. On the bed that made
about one refusal in 25 fatal, and the second-open tests
(`TestSingleConsole`) refuse a client on every run.

The patch puts a refused client on a queue, and the system work queue
releases it after `tcp_in()` has finished with the connection. By then the
connection is established, so the put closes it as it closes any other, and
the client gets a FIN. That is what the 3.7 and 4.4 backends send a refused
client. Upstream never fixed 2.7. From 3.0 the TCP stack takes a reference
on the connection before it calls the accept callback, and the telnet
backend moved to sockets, where the refusal does not happen inside the
callback. The patch is the smallest change to the one caller that releases
a context inside the callback; the TCP stack is left stock.

Verification (2026-12-12, on the host: QEMU with a socket netdev and a
client that writes raw TCP segments, so it can choose whether the handshake
ACK carries data; images built from `v2.7.6` with all `v2_7-` patches
and the bed's overlays; the stock build matches the deployed image's symbol
addresses):

| Sequence | Stock 2.7 | Patched |
|---|---|---|
| A client holds the console; a second connects with data on its handshake ACK | guest crashes on the first refusal, as on the bed (6 of 6 runs) | no crash in 20 refusals, and each refused client gets a FIN |
| The same with a bare handshake ACK | no fault, but the freed connection is used (no close is sent) | no crash in 20 refusals, and each refused client gets a FIN |
| The holder runs `kernel version` after each refusal | no answer after the crash | answers 40 of 40 |

The patch applies cleanly to the `v2.7.6` tree both provisioners use, after
the other `v2_7-` patches, and passes the reverse-check path.

## `v3_7-socket-service-stale-revents.patch`

Fixes a defect in Zephyr 3.7's socket service
(`subsys/net/lib/sockets/sockets_service.c`) that froze a telnet shell
session when a second client connected to the same device.

The telnet shell backend serves one client. One service thread polls the
listening socket and the client socket and calls the backend for each one
that is ready. After every callback, 3.7 copies the service's saved events
back into the poll array, and the saved event of the client socket still
carries the "readable" flag from the last data that client sent. So after
the listening socket's callback has refused a second client, the same poll
round calls the backend's receive function for the client socket with
nothing to read. That function takes the backend's receive lock and blocks
in `recv`. Until the connected client sends something or disconnects:

- no further connection is accepted, so a refused client's next attempt
  waits unanswered;
- the shell thread cannot take the receive lock, so a command the connected
  client has already sent is never run.

The patch clears the copied-back flag. A socket that really is readable is
reported again by the next poll. Zephyr 4.4's socket service no longer has
the copy-back (it restores only the descriptor of the socket whose callback
ran), so only the 3.7 images need it. This patch is not a backport of that
change: it is the smallest edit that stops the replay. Of those, only the two that
use the telnet shell backend are affected (`v3_7_fat_ram`, `v3_7_lfs`); the
ARM instances reach their shell over an emulated serial line.

On the bed this showed as
`test_concurrent_clients_to_one_console_contend_and_recover` running past
its 30-second timeout about once in many gate runs (otto issue 1366): whether it
stalled depended on which side of the winner's first byte the loser's
connection was refused.

Verification (2026-11-27 UTC, `zephyr37_fat` on the bed, each step timed; its network driver was
patched then, and with the stock driver a new connection can take longer):

| Sequence | Stock 3.7 | Patched |
|---|---|---|
| A client runs a command and stays connected; a second client connects | second client fails after 17.4 s (6 of 6 rounds) | 2.2 s (4 of 4) |
| The same, and the first client sends one more command at +6 s | that command gets no reply for 30 s (3 of 3) | it returns at once (4 of 4) |
| A third client holds the console; two more connect at once | 17.4 s and 32.6 s, and the holder's next command fails (3 of 3) | 2.2 s each, the holder's next command succeeds (8 of 8) |

With the patch the guest logs one `Telnet client already connected` line
for every refused connection and no `Telnet accept error` or `Out of
buffers` line. The patch applies cleanly to the `v3.7.2` tree both
provisioners use and passes the reverse-check path.
