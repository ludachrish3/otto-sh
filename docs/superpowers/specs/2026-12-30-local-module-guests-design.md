# The module guests on the local bed

Issue #2453. Step 4 of `2026-12-22-bed-on-github-runners-design.md`, whose section 5 says what the two guests are and
leaves to this step how they run locally.

## Goal

The kernel-module tests, the compiler tests of `make kmodcov` and the kernel quickstart's docs captures load modules in
`ubumod1` and `ubumod2` on the local bed, and nothing loads a module on `test1` to `test4`. The first and the last
already do so on GitHub.

Not goals: speed on the local bed, the old-kernel guests (#1956, #2471), the reboot guest on `test4`.

## Constraints

- `test1` and `test2` are not rebooted, and so get no more memory. They have 2325 MB and 1338 MB; 883 MB and 989 MB
  were available on 2026-12-30, on `test1` with one old-kernel guest running.
- They have no `/dev/kvm`: the guests are emulated.
- The dev VM gets no new system package.
- The maintainer runs the vagrant commands. One definition serves both beds.

## What was measured

An emulated arm64 guest from the pinned image on an arm64 runner (run 52854986151), booted, then given modules to load
and 600 MB of file reads. The most memory that QEMU held:

| Guest memory | QEMU's default code cache | 128 MB | 64 MB |
|---|---|---|---|
| 1024 MB (today) | 2268 MB | 1308 MB | 1229 MB |
| 768 MB | 2025 MB | 1055 MB | 971 MB |
| 512 MB | 1838 MB | 803 MB | **715 MB** |
| 384 MB | 1712 MB | 672 MB | 590 MB |

The guest itself uses 130 to 200 MB. The code cache made no difference in speed that is larger than the one between two
runners: the twelve guests needed 155 to 302 s from the start to the end of cloud-init's first boot. The reboot guest on
`test4`, with today's settings, boots in 130 s there.

## Decisions

1. **Size.** The module guests have 512 MB on both beds, one value in the guest table. An emulated guest also gets a
   code cache of 64 MB, which the launcher adds, since it owns `-accel`. Should a guest still make `test1` swap, 384 MB
   is the next value (590 MB in the table above). The reboot guest keeps what it has.
2. **Accelerator.** A runner's guest needs KVM and fails without it. Emulation is asked for in so many words, by the
   Vagrantfile, and by the one trial of step 1 below. Nothing falls back to it.
3. **A new disk at each start.** The unit makes the guest's overlay from the pinned image before QEMU starts, on both
   beds. A guest therefore starts as a runner's does: no module, staged file or counter of an earlier run is in it, and
   nothing has to clean it. Its ssh host key is made when it is provisioned and is in its seed, so it stays the same.
   The price is cloud-init's first boot at each start, which the 155 to 302 s of the measurement include.
4. **Provisioned, not running.** `install` leaves everything a start needs. Whether the unit is then enabled is the one
   difference between the beds, and it is read from the machine, never from a setting: a runner's is enabled and
   started with the bed, the local one is neither.
   - Enabled and stopped is a dead guest: the health check fails.
   - Not enabled and stopped is `on demand`: the health check says so and passes, and the reap does not wait for it.
   - Not enabled and running: the reap stops it and reads back that it is stopped.
   - `make qemu-restart` leaves a unit alone that is not enabled, and does not wait for it.
5. **The lane starts them, once.** `make module-guests` starts both and returns when both are ready; the lanes that
   need them call it between their first reap and their tests. No test and no parallel worker starts a guest, so one
   that dies under a test stays dead and is seen. On a runner the guests run already and it only checks them.
   - Ready is what the runner's bring-up already calls ready (`guest_ready` in `scripts/bed/runner_bed.py`), with the
     way to the host as its parameter. A unit that ends or a kernel panic is a failure at once. The upper bound is 600
     s, twice the slowest boot measured, and the runner's bring-up has the same for a guest that is emulated.
   - A module test that finds no guest fails and names `make module-guests`. That target names `vagrant provision
     test1` (or `test2`) when the unit does not exist.
   - Every target whose selection holds a module test calls it: `coverage-bed`, `make coverage` and the release's nox
     run too, just before their module tests and not at their start. A test holds the list to the selections.
   - It notes on the lease which start of each unit it made or found (systemd's `InvocationID`), beside the restart
     counts that the reap keeps there. The closing reap fails the lane when a noted guest is not running, or in another
     start, and only then stops it. So a guest that dies after its last test is seen too.
   - By hand it needs the bed's lease, as every use of the bed does.
   - Stopping is the reap's, at a lane's green end or at the next lane's start after a red one, as for all else. By
     hand: `make bed-reap`.
6. **Never beside an old-kernel guest.** `make kmodcov` stays one pytest run, since its matrix takes a compiler's
   control and its contracts from one run only. The compiler tests come first in it, and stop the module guests when
   the last of them has ended, by the function that the closing reap uses (decision 5). The start of an old-kernel
   guest refuses while a module guest runs, and `make module-guests` refuses while an old-kernel guest does; each names
   the other, so a wrong order fails and is not slow. All other lanes are kept apart by the lease on `test1` and
   `test2`. Two commands started by hand at the same moment under one lease can still pass each other's check; the
   price is a `test1` that swaps, not a wrong result, so there is no lock for it.
7. **In the bed for everyone.** The lab `modules` loses its `requested_only` mark, so a lane that names no view
   reserves the two guests like all others. With decision 4 that costs a lane that does not use them nothing.
8. **Headers.** On both beds the two pinned header packages are unpacked into the user's cache and not installed: a
   directory named after the architecture and the pins, made under another name and then renamed, so that a half-made
   one is never used. `make module-guests` does it. A runner takes the packages from its guest files, as now.
9. **One answer.** `module_hosts()` returns the guests, always, with that build tree. Its second branch (the hops, the
   running kernel) and the `guests` flag go; where a suite asks the flag today, the guests' branch stays. The compiler
   tests use it too, in place of their own `unix` and `test1`.
10. **The guard.** The products of project5 and the quickstart's bed overlay no longer match `test1` or `test2`. A test
    resolves where each kernel-module product and each such capture ends up and refuses `test1` to `test4`, so a load
    by otto's own verbs is seen as well as a spelled `insmod`. One test is let through by name:
    `test_module_loading_refused_e2e.py`, which proves the kernel's refusal on a runner. It is skipped where the units
    are not enabled (decision 4), which is the local bed: the setting would need a reboot there. It never asks the
    kernel whether to run, since a runner that lost the setting would then skip the test that is there to see it.

## Rejected

- **Guests that are always up.** 715 MB each would push `test1` further into swap (1.2 GB used already) for every other
  lane, for guests that three lanes use.
- **Tests that start the guests themselves.** Several workers would start and restart one unit, and a guest that died
  would come back without its modules.
- **More memory for the VMs.** It needs a power-off.
- **Both guests behind `test4`**, which has 1.8 GB available. Their hops would differ between the beds, and the lab
  file and the leases with them.

## Order

All of it is one pull request.

1. On GitHub: the modules lane as it is with the new size, disk and headers, and once with emulated guests, asked for
   in a trial only. A test limit that is too short under emulation is found there and raised.
2. The maintainer provisions `test1`, then `test2`, by name, when the bed is free. Neither is rebooted. Each downloads
   the image (about 600 MB; 18 GB and 20 GB are free).
3. On the local bed, from the branch: `make coverage-bed-modules`, `make docs-captures-check` and `make kmodcov`.
4. The pull request. The Makefile's `kmodcov` lane is changed in agreement with the session that works on it (#1956,
   #2471).

## Done when

The three lanes of step 3 pass with modules loaded only in the guests, the first two with the same results as on GitHub
but for the refusal test, which only a runner runs, and the kernel's count of pages swapped out on `test1` and `test2`
(`pswpout`) grows no more during the modules lane than during a run of `make coverage-bed-unix`.
