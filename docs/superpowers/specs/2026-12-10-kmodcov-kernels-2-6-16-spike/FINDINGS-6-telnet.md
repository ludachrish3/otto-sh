# Two telnet failures on the kmodcov guests, their causes, and the remedies

Date: 2026-12-13. Host: the aarch64 dev VM, guests under TCG (zephyr-sdk 0.16.8 QEMU 7.0), one emulator at a
time, `-smp 2,sockets=2,cores=1,threads=1`. Every statement is marked measured, read (from source) or inferred.

Evidence of the investigation: `/home/vagrant/build/kmodcov-old-kernels-spike/m9/` (tools/, logs/,
logs/batches.txt with UTC per batch). Evidence of the remedies: `/home/vagrant/build/kmodcov-smoke-13g-logs/`
(per run `.meta` with UTC and the sha256 of bzImage and initramfs, `.cmd`, `.log`, `.serial`; `batches.txt`;
`score.py`, frozen before the runs, and `score2.py`, which differs only in accepting upper-case batch names).

## What was observed

On the guests as first published (initramfs-32 `80f28f86…`, before syslogd), telnet logins failed in two ways:
- On the 2.6.16 guests, after a fixed number of logins in one boot, every new telnet login hung after the
  password and never reached a shell. ssh kept working.
- On the 32-bit guests, a login whose password was sent the moment `Password: ` arrived sometimes never reached a
  shell: the password was echoed, nothing followed, and one more line gave `Login incorrect`.

## Mechanism A: login's syslog line on a stalled serial console (2.6.16)

- **Read.** BusyBox `login` calls `syslog()` with `LOG_CONS` on every successful login (`login.c:317` in 1.21.1,
  `:403` in 1.35.0). With no syslogd there is no `/dev/log`, so the line falls back to `/dev/console`, which is
  ttyS0.
- **Measured.** On 2.6.16 under QEMU 7.0 the UART transmits nothing after getty's first prompt:
  `/proc/tty/driver/serial` reads `tx:20` for the whole boot (m9 logs e-base, f-*). FINDINGS-5 establishes why:
  every idle tty write to ttyS0 stalls until the next kernel console write.
- **Measured.** The failing login is blocked in `write_chan` (m9 `logs/d3-kg2616-32-load.log`, DIAG
  held-fail-77); the pty is not stopped and holds no data (d4, d5).
- **Measured.** Onset is deterministic: kg2616-32 gives 78 shells and the 79th blocks (d1-d5, e-base,
  f-kg2616-32-otto); kg2616-64 gives 115 (both f-kg2616-64 runs).
- **Read, against the logs.** The count is the 4095-byte transmit ring divided by the line length. The 1.21.1
  line `Mon DD hh:mm:ss login[PID]: root login on 'pts/N'\r\r\n` is 52 bytes with a 3-digit PID (78 × 52 = 4056
  fits, 79 does not). The 1.35.0 line has no timestamp: 35 bytes with a 3-digit PID, 36 with a 4-digit one. The
  PIDs pass 1000 near login 60, which gives 115.
- **Measured.** Starting syslogd before any login removed the onset: 120/120 (m9 e-kg2616-32-syslogd), against
  77 then FAIL in the boot before it without syslogd (e-base).
- **Measured once, otherwise read.** The count runs from the last kernel log line, not from boot: any kernel
  message re-arms the transmit interrupt and drains the ring (FINDINGS-5). In the control smoke on the old
  initramfs-32 (kg2616-32, n=1, `control-old-initramfs/kg2616-32-serial.log` lines 111-112), login's syslog line
  reached the serial log right before the module's `OTTO_SMOKE init` kernel line. In real use the onset count
  therefore varies.
- **Not measured.** Real 16550A hardware.

## Mechanism B: BusyBox 1.21.1 flushes input after printing `Password: ` (32-bit guests)

- **Read.** In 1.21.1, `bb_ask` (`libbb/bb_askpass.c:22-35`) prints the prompt, then calls
  `tcflush(fd, TCIFLUSH)`. 1.35.0 flushes first. A password that reaches the pty in between is discarded, and
  login waits for a line nobody sends.
- **Measured.** A gdbstub trace of a lost trial (m9 `logs/b3-trace.trace` lines 1255-1300) shows `otto\n`
  pending when login's flush runs, and an empty buffer after it. Skipping only that flush: 100/100 pass
  (b4-trace-skipflush), against 12 lost in 140 traced trials without the skip. kg2616-32 traced (i5): 14 lost,
  each with `otto\n` pending at a flush that followed `Password: `.
- **Measured, untraced.** Offset 0 under a looping dropbearkey load, 100 trials per cell: kg2616-32 8 (smp 1)
  and 4 (smp 2) lost; kg2625-32 0 and 1; every 1.35.0 guest 0. On kg2616-32 the denominators are the logins made
  before the onset of A (below), not 100: 85 and 81 if every lost trial came before it (inferred; the order was
  not checked). First login of a fresh boot at offset 0: kg2625-32 1 of
  30, kg2616-32 0 of 30 (m9 `h-*`).
- **Measured.** Through otto's own login path (otto waits `settle_before_password`, 0.05 s, after the matched
  prompt): 100/100 on kg2625-32 and 100/100 on kg2616-32 (2 boots × 50, under the onset of A); ssh 100/100 on
  each. 0/100 bounds the per-login rate below 3% at 95%; it does not rule out a rarer window.
- **Open.** The 3 of 14 rate seen in the first smoke runs on fresh boots was not reproduced. Like for like
  (kg2625-32 alone, 1 of 30) the one-sided Fisher p is about 0.088; pooled with kg2616-32 (1 of 60) it is about
  0.020. That concurrent host-key generation widened the window is inferred.
- **Measured, re-scored.** The 34 kg2616-32 trials of that table with no shell and no `Login incorrect` (STALL
  15 in the smp 1 cell, 19 in the smp 2 cell; `c-kg2616-32-smp1.log`, `-smp2.log`, scored with m9
  `tools/score.py`: PASS 77, LOST 8, STALL 15 and PASS 77, LOST 4, STALL 19) are mechanism A. Both cells stop at
  77 passes plus the keeper session, the 78-shell onset. They are not a slow shell start.

## Remedies

- **A.** The guests start BusyBox `syslogd -O /tmp/messages -s 64 -b 1` in rcS. The file is in tmpfs. It
  rotates at 64 KB and keeps one old copy, so the log holds about 128 KB at most, however many logins a boot
  sees (256 MB guests). syslogd forks before it binds `/dev/log` (read: `syslogd_main` daemonizes, then
  `do_syslogd` creates the socket, in both versions), so rcS waits for the socket, at most 5 s. BusyBox init
  runs rcS to its end before telnetd, dropbear and getty start. klogd is not started: the kernel log stays on
  the serial console, which is the diagnostic channel.
- **B.** BusyBox stays 1.21.1 on the 32-bit guests. The image smoke now logs in through otto's own telnet
  client, `otto.host.telnet.TelnetClient`, with otto's default settle, so it types the password the way otto
  does. Nothing in the smoke retries.
- **Detection.** After login the smoke checks over telnet that syslogd runs, that login's own line is in
  `/tmp/messages`, and that a `logger` line can be read back. A new `logins` subcommand makes N sequential telnet
  logins in one boot through the same path, and optionally M ssh logins after them.

## Re-measurement on the rebuilt images

Images, measured: the bzImage of every guest is unchanged by sha256. The 32-bit kernels were rebuilt from the
in-tree recipe and came out byte-identical; only their `-source.tar.xz` records changed. initramfs-32 is
`fbd63eae41f4b86b481652522a2c948c0417bc223035ea9e08bac291cef8946c` and initramfs-64 is
`b9b16ac641654a894141d0ae8d930fb30f39f8479af2f45785ef78d6b1332dd5`.

Which script made these counts:
- **The table below** (150 logins, ssh, 3 smokes and 30 fresh-boot smokes) was measured with an earlier version
  of the smoke script. That version logged in by calling `TelnetClient.connect()` with login on.
- **The current script** turns login off in `connect()`, then calls the same `TelnetClient.login()` on a reader
  that records what each read returns, so a failed login can name its stage and quote the guest's bytes. It was
  measured once per guest: 5 smokes, all passing.
- **Read, not measured:** that both versions type the same bytes at the same times. `connect()` reads
  `options.login` only to decide whether to call `login()` (`src/otto/host/telnet.py:1023`). `login()` binds the
  reader once at entry (`:1072`), and all of its writes are its own: the user, `settle_before_password()` (`:1087`,
  0.05 s at `secret_wire.py:35`), then the password.
- **Two small differences, both read:**
  - Only when the script is run from a terminal, the window-size negotiation (`telnet.py:1031`) is sent before
    `login:` is answered, not after.
  - Each read adds one Python `await`, so the password can leave microseconds later than otto's, against a 50 ms
    settle.
- Every log is under `/home/vagrant/build/kmodcov-smoke-13g-logs/`, with `batches.txt` giving the UTC time of
  each batch.

Controls on the old initramfs-32 (`80f28f86…`, kg2616-32, `control-old-initramfs/`), measured: the new smoke
fails with "system logger: syslogd not running", and `logins --count 150` fails with "login 79 of 150 failed
after 78 reached a shell".

| run | kg2616-32 | kg2616-64 | kg2625-32 | kg2625-64 | kg2632-64 |
|---|---|---|---|---|---|
| telnet logins in one boot | 150/150 | 150/150 | 150/150 | 150/150 | 150/150 |
| ssh logins after them, same boot | 50/50 | 50/50 | - | - | - |
| smoke | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 |
| fresh-boot smoke | 30/30 | - | 30/30 | - | - |

None of these runs had a serial console complaint. The smoke's own output exposed two defects in its check, both
fixed before these runs. The guest echoes the typed command, so each answer in the check is now spelled with
shell arithmetic. `pidof syslogd` misses a daemon started as `/bin/busybox syslogd`, so the check reads `ps`.

What the counts mean: 150/150 on the 2.6.16 guests goes past the old onsets of 78 and 115 (measured).
Fresh-boot passes bound the first-login loss rate through otto's path, not the raw window (inferred, as above).
