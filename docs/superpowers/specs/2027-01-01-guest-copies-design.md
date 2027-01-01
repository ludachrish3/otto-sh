# Four copies of `bb1350` on GitHub (#1729)

## Goal

Without the waits that the change before this one removed, one guest holds `conformance-bed-guests`
up: `bb1350`, the only BusyBox guest with a serial console. A bed on a runner gets four of it, and
a test takes any free one. The measurements are in
[the design of that change](2027-01-01-guests-lane-design.md): four copies save about two and a half
minutes of ten, and the job does not become the longest one again when others get faster.

Not goals: copies of `test1` to `test4`; any change to what is measured, or to what the local bed
runs (but for the witness's lock, below); a copy chosen by worker number.

## Copies

`scripts/bed/guest_copies.py` expands a guest into its copies and lays a copy's addresses over the
guest's lab entry. `runner_bed`, the guest scripts' table and the tests import it.

- **How many** stands on the lane's record in `scripts/bed/hosted.py`, and reaches the host container
  through its run file, as the accelerator does.
- **Copy 1 is the lab file's guest,** with the files it always had. The others get a /30 of a
  reserved part of 198.51.100.0/24, a TAP, a console port after the guest's, and a unit and wrapper
  named after the copy (`busybox-qemu-1.35.0-2`), so that what finds the guests by `busybox-qemu-*`
  finds them. A test holds every copy's values apart from each other and from every lab entry.
- **One image.** A further copy is told its address on the kernel command line. Without one the
  guest uses the address in its image. The hostname is the same on all copies, since it is part of
  what is measured.
- **The bed file** (`scripts/bed/bed_file.py`) lists the copies, and the check after the lane covers
  each one's unit. `up` waits for each copy's telnet service and serial console.

## The lease

One function says which guest an item uses: a cell's, a netcat item's, or the one the opener witness
names. Part selection, lease and locks all ask it. So the witness now takes the lock of the BusyBox
guests where they share a processor, on the local bed too: it reaches one of them like any other.

An autouse fixture leases a copy for the whole item, teardown included, through the existing pool
(`lease_unix_host`), before any other lock and outside the timed body. Items whose own `otto` opens the
host by the lab file ask for copy 1 alone, since that is what the file names; others try copy 1
last. Before such a child starts, the login helpers check that this process holds copy 1.

One function, `bed_entry`, gives the entry to open. Where a guest has copies it refuses without a
lease of this process, so an item that the fixture does not recognise fails and never shares a copy
unseen. What is only read (the cells, their routes) comes from the lab entry by a second name. A test
allows no other reader of host entries in `tests/conformance`.

The lease of a copy is its console lock too. A holder that was killed can leave a console logged in,
which otto refuses: the next holder resets it under its lease, by the reset the bed reap uses.

## Results and diagnostics

Cells, test ids, coverage and expected results keep the name `bb1350`. The copy an item ran on goes
to its failure report, the junit record and the lock log.

## Proof before landing

- Several runs of the lane on GitHub give the results of a run without copies.
- Tests: two processes never hold one copy; a third waits; a killed worker frees its copy and the next
  holder finds a usable console; an item without a lease is refused; a login item with copy 1 taken
  waits; a restarted copy fails `up` and the lane; without the bed file, addresses and locks are
  those of the local bed.
