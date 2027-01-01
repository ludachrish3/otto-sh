# Several copies of one bed guest (#1729)

## Goal

A bed guest that holds up a lane can have copies, and a test takes any free one. The first is
`bb1350` on GitHub's runners; the Ubuntu guest of #2344 is the next. Two trial runs brought the
conformance guests job from 38 to 21 and 17 minutes with the same results (#1729).

The trial was not fully isolated: login items start an `otto` of their own, which reads the lab
file, so they used copy 1 whoever held it. Equal results did not show that. This design closes it.

Not goals: copies of `test1` to `test4`; any change to what is measured, or to what the local bed
runs; a copy chosen by worker number.

## One module, one file

`scripts/bed/guest_copies.py` holds everything about copies: it expands a guest into its copies,
lays a copy's addresses over the guest's lab entry, and writes and reads the **bed file**.
`runner_bed`, the guest scripts' table and the tests import it.

`runner_bed up` writes the bed file after every guest is ready, in one step, and removes it before it
starts and on `down`. The lane gets its path explicitly; a path that is given and cannot be read is
an error. No path (the local bed) means: one copy of each guest, today's locks. The file says:

- each copy: element, number, addresses, console port, unit;
- for each guest, whether it shares a scarce processor with others, and with which;
- whether the whole bed belongs to this run alone.

Tests read these facts. They never ask for the accelerator, the kind of guest, or GitHub.

## Copies

- **How many** stands on the lane's record in `scripts/bed/hosted.py`, beside what else the lane
  needs, and reaches the host container through its run file, as the accelerator does.
- **Copy 1 is the lab file's guest.** The others get a /30 of a reserved part of 198.51.100.0/24, a
  TAP, a console port from 2451 to 2459, and a unit and wrapper named after the copy
  (`busybox-qemu-1.35.0-2`), so that what finds the guests by `busybox-qemu-*` finds them. A test
  holds every copy's values apart from each other and from every lab entry.
- **One image.** The guest script gives each copy its address at boot, by the means of its family:
  for BusyBox a name of our own on the kernel command line, for a cloud image its seed. An image
  that finds none uses the address baked in, so a local bed works without a new provisioning. The
  hostname is the same on all copies, since it is part of what is measured.
- **Accelerator.** `busybox.sh` takes `BED_ACCEL` like the Ubuntu scripts and shares their check of
  `/dev/kvm`. Unset stays emulated. With `kvm` there is no fall back.
- **A copy that fails or restarts fails the run.** The units restart by themselves, so `up` reads
  the restart count of BusyBox units too. At the lane's end every copy's unit must be active with a
  restart count of zero that could be read; a count that cannot be read fails too. `up` also waits
  for each copy's console listener. The copy's name also keys its lookup and start records.

## The lease

One function says which guest an item uses: a cell's, a netcat item's, or the one the opener witness
names (it names none today). Part selection, lease and locks all ask it.

An autouse fixture leases a copy for the whole item, teardown included, through the existing pool
(`lease_unix_host`), before any other lock, outside the timed body. Items whose own `otto` or Python
child opens the host by the lab file ask for copy 1 alone; they are about ten of 518, under a minute of work. Before
such a child starts, the login helpers check that this process holds copy 1, since the child cannot.
Others try copy 1 last.

One function, `bed_entry`, gives the entry to open. Where a guest has copies it refuses without a lease
of this process, so an item that the fixture does not recognise fails and never shares a copy
unseen. What collection reads (the cells, their routes) comes from the lab entry by a second name.
A test allows no other reader of host entries in `tests/conformance`.

## Locks

- The lock for a scarce processor is taken by the fact in the bed file, for the guests on `test4` as
  well. Without the file, as today.
- One console lock for all becomes one for each device only when the bed belongs to the run alone.
  The local bed is shared by sessions and by the integration tests, and keeps the single lock. The check
  that the lock is really held, and closing connections before it is released, stay. Where a leased
  copy has its console to itself, the lease is that lock and no second one is taken.
- A holder that was killed can leave a console logged in, which otto refuses. The next holder resets
  that copy's console under its lease, by the reset the bed reap uses.

## Results and diagnostics

Cells, test ids, coverage and expected results keep the name `bb1350`. The copy an item ran on goes
to its failure report, the junit record and the lock log. Copies share `test1`'s ssh service, the
runner's processors and memory.

## Proof before landing

- Jobs with 1, 2, 4 and 8 copies at eight workers: wall time, waits, free memory, slowest netcat
  listener, refused ssh connections. The smallest number within a minute of the best is used.
- The results of every run equal today's.
- Tests: two processes never hold one copy; a third waits; a killed worker frees its copy and the next
  holder finds a usable console; an item without a lease is refused; a login item with copy 1 taken
  waits; a restarted copy fails `up` and the lane; without the bed file, addresses and locks are
  today's.

## Also in the pull request

#2539, the limit for fetching images. Credit for #1799, whose author proposed guests on KVM.
