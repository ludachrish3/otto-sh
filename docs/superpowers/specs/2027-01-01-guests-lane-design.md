# The guests lane on GitHub waits less (#1729)

## Goal

`conformance-bed-guests` is one of the longest jobs of a pull request. Most of it is waiting: one
lock covers every BusyBox guest, and another covers every console, because the lab's guests are
emulated on two small VMs and the lab is shared. Neither is true of a runner. The lane loses both
waits there, and nothing changes in what is measured or on the local bed.

## What is built

- **KVM for the BusyBox guests on a runner.** `busybox.sh` takes `BED_ACCEL` like the Ubuntu
  scripts and shares their check of `/dev/kvm` (`scripts/bed/guests/_kvm.sh`). Unset stays emulated;
  with `kvm` there is no fall back.
- **A bed file.** `runner_bed up` writes it last, when every guest is ready, and removes it before
  it starts and on `down`. It says whether the bed belongs to this run alone, whether its guests
  share a processor that they slow each other down on, and which start each guest's unit is in. The
  lane gets its path; a path that cannot be read is an error. No path is the local bed. Tests read
  these facts and never ask for the accelerator, the kind of guest or GitHub.
- **Locks by those facts.** Where the guests share no processor, no shared-processor lock is taken.
  Where the bed is the run's own, each device's console has its own lock. Everywhere else both
  stay as they are. The check that the lock is really held, and closing connections before it is
  released, stay.
- **Eight workers.** The lane's record in `scripts/bed/hosted.py` names them: its workers mostly
  wait for a guest. Sixteen made `test1`'s ssh service drop connections (`MaxStartups`).
  The guests' own ssh service, dropbear, has a limit too (five logins in progress from one address,
  by its default): a "connection closed" on `bb1350` would point there.
- **A crash is seen.** systemd starts a crashed guest again, and it then answers like a healthy one.
  `up` notes the start each BusyBox unit is in, and `run` fails the job after the lane when
  a unit is in another start, or its state cannot be read. `up` also waits for each serial console.

## What follows: four copies of `bb1350`

A bed with several copies of the busiest guest, leased by any item that needs one, comes in a pull
request of its own. Measured, the lane alone, in minutes, on two runners, each running the whole
series one after the other (processors of different jobs differ too much to compare across jobs):

| Workers | Copies | EPYC 9V45 | Xeon 8573C |
|---|---|---|---|
| 8 | 1 | 9.6 | 10.2 |
| 8 | 4 | 7.2 | 7.8 |
| 8 | 8 | 6.5 | 7.4 |
| 10 | 1 | 9.2 | 10.3 |
| 10 | 4 | 6.5 | 7.4 |
| 12 | 1 | 9.2 | 10.2 |

Every run gave the same results. On `main` the lane takes about 37 minutes, so what is built here
saves about 27 of them, and four copies save two and a half more. With them this job does not become
the longest one again when the Unix conformance job and the hostless jobs get faster.

## Also in the pull request

#2539, the limit for fetching images. Credit for #1799, whose author proposed guests on KVM.
