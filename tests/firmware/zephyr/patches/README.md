# Zephyr source patches for the otto test bed

Version-prefixed patches applied to the Zephyr source trees by both
provisioners (the dev VM's `zephyrproject-v*` workspaces and the `zephyr`
VM's build trees — see the `Vagrantfile`). The apply loop globs
`${ZVER}-*.patch`, so a patch's filename prefix decides which Zephyr
version it targets, and `git apply --reverse --check` makes re-provisioning
idempotent.

otto's default is **stock Zephyr** (Kconfig/devicetree overlays only, no
firmware code). Every patch here is a deliberate, documented exception.

## `v2_7-shell-retcode.patch`

Zephyr 2.7's shell predates the `retval` command (the shell core doesn't
even track a last return value), so otto cannot read command exit codes the
way it does on 3.x. Adds a single line to the shell's command-dispatch path
printing `retCode = <n>` after every command; otto's
`ZephyrInlineRetcodeFrame` parses that in place of `retval`.

## `v3_7-e1000-rx-ring.patch`

Gives the qemu_x86 e1000 driver a multi-descriptor RX ring (stock 3.7
services a single descriptor) plus an `ETH_E1000_RX_QUEUE_SIZE` knob.

## `v2_7-fs-shell-mount-leak.patch` / `v3_7-fs-shell-mount-leak.patch`

Backport of the upstream (4.x) fix for a heap leak in the `fs` shell's
mount commands. In 2.7/3.7, `cmd_mount_fat` `k_malloc`s the mount-point
string (`mntpt_prepare()`) and never frees it when `fs_mount()` fails —
and it has no already-mounted guard, so every re-mount allocates again.
`cmd_mount_littlefs` has the guard but still leaks on a genuinely failed
mount. Zephyr 4.4 fixed both (early `-EBUSY` guard before allocating +
`k_free` on the failure path); these patches mirror that fix in each
version's local style.

This is the leak that slowly drained the FAT bed instance's 16 KB system
heap (~16 bytes per failed re-mount) until SNMP heap metrics flatlined —
diagnosed 2026-07-02 via the FAT-vs-LittleFS differential (LittleFS
instances auto-mount via `zephyr,fstab` and never see the command). otto
no longer *triggers* the failure path (its console transfer probes with a
read-only `fs statvfs` before mounting), so this patch is defense in depth
for any other shell client.

Verification (2026-07-02, dev VM, patched trees):

- 3.7: built `samples/subsys/shell/fs` for `mps2_an385` with FAT + LittleFS
  enabled; under QEMU, first `fs mount fat /RAM:` succeeds and every
  re-mount reports `FAT fs already mounted at /RAM:` **before any
  allocation**; a failing mount (unformatted disk, `-EIO`) frees its buffer
  and survives repeated invocations.
- 2.7: FAT branch compile-verified for `mps2_an385` (the bed's only 2.7
  config is FAT); the littlefs hunk is shape-identical to 3.7's
  QEMU-verified one.
- Both patches `git apply` cleanly onto pristine `v2.7.6` /
  `v3.7.2` trees (the release tags both provisioners pin) and pass the
  provisioner's reverse-check idempotency path.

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

Verification (2026-11-27 UTC, `zephyr37_fat` on the bed, each step timed):

| Sequence | Stock 3.7 | Patched |
|---|---|---|
| A client runs a command and stays connected; a second client connects | second client fails after 17.4 s (6 of 6 rounds) | 2.2 s (4 of 4) |
| The same, and the first client sends one more command at +6 s | that command gets no reply for 30 s (3 of 3) | it returns at once (4 of 4) |
| A third client holds the console; two more connect at once | 17.4 s and 32.6 s, and the holder's next command fails (3 of 3) | 2.2 s each, the holder's next command succeeds (8 of 8) |

With the patch the guest logs one `Telnet client already connected` line
for every refused connection and no `Telnet accept error` or `Out of
buffers` line. The patch applies cleanly to the `v3.7.2` tree both
provisioners use and passes the reverse-check path.

## `v3_7-shell-telnet-stale-client-event.patch`

Keeps Zephyr 3.7's telnet shell backend
(`subsys/shell/backends/shell_telnet.c`) from shutting its own server down
for good after a failed send (otto issue 1283).

When a write to the client fails, the backend closes the client socket and
forgets its descriptor. The socket service can still hold one more event for
that descriptor, now an error because it is closed. Stock 3.7 asks "is this
the client?" by comparing with the descriptor it has just forgotten, decides
the event belongs to an unknown socket, and restarts the whole server: it
closes the healthy listening socket and binds again at once. That bind can
fail with `-112` (address in use), and stock code then unregisters the
service. The guest stays up and answers ping, but accepts no telnet
connection until its unit is restarted. On the bed that happened once
(2026-11-23, `zephyr37_fat`) and turned every later test on the guest red.

This patch treated the symptom. The cause was found when the console died
again with this patch live (2026-12-14): the failed send had run on the
system work queue, which deadlocked, so the backend never told the socket
service that the client socket was gone, and the closed socket stayed in the
poll set. See `v3_7-shell-telnet-workqueue-deadlock.patch` below. This patch
stays as a second guard.

The patch makes two changes:

- an event for a descriptor that is neither listening socket nor the
  current client is dropped, so a closed client's last event no longer
  restarts the server;
- a restart whose bind returns `-EADDRINUSE` tries again for up to five
  seconds (50 tries, 100 ms apart) before it gives up.

Zephyr 4.4 has the same code in both places. Its guest is left stock: the
failure was never seen there, and its socket service does not replay events
the way 3.7's did.

Verification (2026-11-29 UTC, both 3.7 telnet guests on the bed, rebuilt
and restarted):

| Check | Stock 3.7 | Patched |
|---|---|---|
| A client asks for a lot of output and is reset mid-write, 12 rounds | server survives; failed sends logged | 6 rounds on each guest: the same |
| The same while four more clients connect, 25 rounds | server survives (58 failed sends) | 12 rounds on each guest: survives (62 failed sends in all) |
| `tests/integration/host/test_embedded_host_integration.py` | passes | 29 passed |

The fatal order itself could not be produced on demand: in 37 rounds on the
stock guest a failed send was never followed by the closed socket's event.
So the patch is verified by reading the code against the journal of the one
occurrence, and by the patched guests behaving as the stock ones did in
every case above. The patch applies cleanly to the `v3.7.2` tree both
provisioners use, on top of the other `v3_7-` patches, and passes the
reverse-check path.

## `v3_7-shell-telnet-workqueue-deadlock.patch`

Keeps Zephyr 3.7's telnet shell backend
(`subsys/shell/backends/shell_telnet.c`) from deadlocking the system work
queue when the client's connection is already gone as the backend flushes its
output (otto issue 1283, second occurrence).

The backend sends output in two ways. A full line goes out at once from the
thread that writes it, the shell thread. What is left, such as the prompt,
goes out 100 ms later from a delayed work item on the system work queue. When
that deferred send fails, the work item ends the client connection itself.
Ending a connection cancels the work item and waits until it has finished,
so here the work item waits for itself and never returns:

- the system work queue is blocked for good;
- the socket service is never told that the client socket is closed;
- the next client is accepted, but its shell output waits for the same work
  item, so it never gets a prompt;
- once the next client has filled the 512-byte receive buffer, the backend
  stops reading it and never sees it close. Every later client is refused
  with `Telnet client already connected`.

Without the `v3_7-shell-telnet-stale-client-event.patch` the closed socket's
error event restarts the server instead, which is how the first occurrence
looked (`-112`).

How to tell it from a harmless failed send in the guest's journal: when the
shell thread's own send fails, `telnet_write` logs a second line,
`Network disconnected, shutting down` or `Error N, shutting down`, and the
console survives. A `Failed to send N, shutting down` line with no second
line came from the deferred send. Both bed occurrences, 2026-11-23 and
2026-12-14 (`zephyr37_fat`), show the lone line.

With the patch, ending the connection from the system work queue cancels the
work item without waiting. On that thread the work item is either the running
call or not running at all, so there is nothing to wait for. Every other
caller still waits. Zephyr 4.4 has the same code. Its guest is left stock
because the failure has not been seen there.

Verification (2026-12-14, on the dev host, not on the bed: the
`v3_7_fat_ram` image with all the `v3_7-` patches, its addresses changed for
QEMU user networking, run under the SDK's `qemu-system-i386` with a gdb stub).
gdb stops the first deferred flush and points the client descriptor at one
that is not open, so that one send fails. Then one client sends 700 bytes and
leaves, and four new clients connect one after another:

| | Without this patch | With it |
|---|---|---|
| Guest log | `Failed to send 9, shutting down`, then `Telnet client already connected` for each new client | `Failed to send 9, shutting down`, then the 700-byte client's reset |
| The four new clients | no prompt | prompt |
| Client slot afterwards | held (descriptor 8) | free (-1) |
| System work queue thread | waiting on the backend's own cancel semaphore | idle |

The gdb script that makes the one send fail:

```text
target remote 127.0.0.1:<gdb port>
break telnet_send_prematurely
continue
set var sh_telnet->fds[2].fd = 30
delete
detach
```

It also happens without gdb, rarely. A client sends a newline, waits for it
to be echoed back, and resets its connection 115–132 ms later (1 ms steps),
just before the prompt's deferred flush. 16 more clients connect 12 ms before
each reset, so the socket service is busy refusing them when the reset
arrives. A fresh client then checks for a prompt. On the same image as above:

| | Without this patch | With it |
|---|---|---|
| Rounds | 211, then the console was dead | 400, the console survived every round |
| Failed deferred sends | 1, in round 210: that one killed the console | 2 |
| Failed sends of the shell thread itself | several, all survived | 12, all survived |

The failed deferred send in round 210 came while the socket service was ending
the same connection, and the server then restarted (`Cannot bind … (-112)`
until a retry of the other patch bound the port). After that every client
was refused with `Telnet client already connected`. On the bed, where the
guest has less CPU time, the window is wider.
The patch applies cleanly to the `v3.7.2` tree both
provisioners use, before or after the other `v3_7-` patches, and passes the
reverse-check path.
