# The lab bed on GitHub-hosted runners — design

Issue: #1047. Related: #800 (hermetic slice), #801 and #802 (a server with bed cells), #1768 and #1769 (two beds, the split bed lane).
Status: approved by the owner on 2026-12-22, with the failure rules below.

## Why

One lab bed serves every session, and every landing that reaches it waits its turn for `make gate-tip`. The goal is to take
landings off the local bed: bed tests run on GitHub-hosted runners, as many copies at once as there are pull requests, and
the local bed is left for investigations, work in progress and targeted tests.

## Decided

- x86_64 bed results are enough to land a pull request. The local bed is aarch64.
- On a runner, `test1`, `test2` and `test3` are containers, not VMs.
- Kernel-module tests move to modern Ubuntu QEMU guests, on the runner **and** on the local bed. Consistency first; speed later.
- Freeing the local bed outranks everything else when two steps compete.

## Not goals

- No change to otto itself. No DNS or DHCP support is needed: each runner is its own network, so every copy uses the bed's
  fixed addresses.
- A lab-wide DHCP or DNS service.
- Retiring the local bed or the Vagrantfile.
- A dedicated server (#801). It stays the fallback.
- Moving stability soaks (the repeated runs; the single passes a gate runs do move), `make chaos` or release campaigns. They stay local.

## What was measured (2026-12-22)

Four probe runs on standard public runners: 51125552408, 51127479094, 51129153365, and 51161996896 for the three hosts
set up by the Vagrantfile's own scripts.

| Fact | Result |
|---|---|
| x86_64 runner | 4 CPUs, 16 GB of memory, 85 GB of disk free, `/dev/kvm` present |
| arm64 runner | no `/dev/kvm` |
| systemd in a privileged container, at `10.10.200.11` | reaches `running` |
| `netem` 100 ms between two containers | 100.1 ms measured |
| VLAN between two containers | works |
| Docker inside a container: run, build, compose | works, with volumes on `/var/lib/docker` and `/var/lib/containerd` |
| Ubuntu 24.04 guest behind a container on a TAP, KVM | ssh after 15 s; reboot 14 s |
| The same guest, emulated | ssh after 103 s; reboot 117 s |
| A module built on the runner, loaded in the guest | loads; the runner's kernel is untouched |
| Interface names and static addresses | right on 20 of 20 starts, and after a restart |
| VLAN forwarding through test3 beside Docker's firewall rules | blocked by default, forwards with the two `FORWARD` rules |
| Serial console between test1 and test2 | logs in, also after either restarts |
| Telnet, the three `sudo` policies, MySQL by login proxy, FTP and the jail, `systemd-run --user` | as on the VMs |
| `arm64v8` image on the runner and inside test3 | runs, but not used: see section 3 |
| Three hosts with Docker and MySQL up | 2.3 GB used; test3 peaked at 1.75 GB |

Two requirements follow. The containers start with `net.ipv4.ip_forward=0`, because Docker sets its `FORWARD DROP` policy
only when it turns forwarding on itself. The image drops Ubuntu's `/usr/sbin/policy-rc.d`, which stops packages from
starting services.

## Approaches considered

- **A. Copy the VMs as they are.** Closest to today, but heaviest, and VM images of every host must be built and kept.
- **B. Put the guests on the runner itself.** Lightest, but a different topology, so a second lab file.
- **C. Containers for the generic hosts, QEMU guests for what needs a kernel.** Chosen: the hosts are mostly hops, and the
  same names, addresses and lab file hold.

## What holds the local bed today

Median of the last 20 stamped runs per lane, from the gate's own timing records. The stability lanes are the gate's single
passes.

| Lane | Minutes | A landing runs it when it changes |
|---|---|---|
| `conformance-bed` | 44 | `src/otto/host/`, the conformance tests |
| `coverage-bed` | 16 | most of `src/`, bed tests, bed scripts |
| `docs-captures-check` | 4 | nearly anything in `src/`, or the examples |
| `stability-tunnel` | 5 | `src/otto/tunnel/` |
| `stability-unix`, `stability-embedded` | 2 to 3 each | link, console |
| `kmodcov` | 21 (up to 99) | tests marked `kmodcov` |
| `chaos`, `chaos-embedded` | 25 and 1 | chaos tests |

Since 2026-11-22, passing stamped runs alone come to about 190 bed hours: `conformance-bed` 93 (127 runs), `coverage-bed` 71
(271 runs), `docs-captures-check` 11 (162 runs), everything else 15. The first two are 86% of it.

A change to `src/otto/host/` therefore holds the bed for about an hour, and moving `coverage-bed` alone would still leave
48 minutes of it. **Almost no `src/` landing stops needing the bed until `docs-captures-check` has moved too.**

## Design

### 1. The shape of one copy

One runner is one bed. The runner plays the dev VM: it runs pytest and answers as `10.10.200.100`.

- `test1`..`test4` are privileged systemd containers on three Docker networks: one that reaches the internet (`eth0`, the
  default route, as on the VMs), `10.10.200.0/24` (`eth1`) and `192.168.1.0/24` (`eth2`), the last two at today's addresses. Interface names are set explicitly and checked before the lane starts.
  `test4`'s hostname stays `zephyr`, which tests assert.
- QEMU guests start inside the container that replaces their VM, on TAPs, at today's addresses. The four networked Zephyr
  guests keep the SDK's own QEMU; the three serial-only ARM ones keep their consoles on `test4`'s loopback. Unit names and
  SNMP relays stay as they are. KVM is chosen per guest, only where the guest is shown to work under it.
- A job builds the Zephyr firmware from the checkout, with the scripts and pins the local VM uses, keeps it in the Actions
  cache under a hash of every input of the build, and hands the guests lanes the seven images as an artifact of the run.
  Nothing is downloaded from a published release of firmware; the toolchains and workspaces are the build job's, and a lane
  job fetches only the finished images (section 4 gives the reason).
- Paths under `/home/vagrant` that tests and lab data name exist on the runner. That is smaller than rewriting them.

### 2. One lab file, one view per job

`tests/_fixtures/lab_data/tech1/lab.jsonnet` stays the only inventory. A job names the labs it provides, and one function
derives its view. The lease, the health check, the reap and the lane selection all read that view, so a job without
Zephyr neither probes nor rebuilds it. `wip/two-beds` holds the idea; its second lab file is not carried over.

Before the health check, a job waits, with a limit, until every host and guest reports that its provisioning finished.

### 3. One provisioning source

The inline shell that sets up `test1`..`test4` moves from the Vagrantfile to scripts that both places run. Each script has
an install part, which an image build can run, and a start part, which needs systemd running. Per-host differences (sudo
policy, addresses, the FTP jail, the console) become parameters, in one JSON file that the shell, Ruby and Python can all
read. The guards that read the Vagrantfile move with them.

The runner itself also needs provisioning: the compilers, CMake, clang and Docker images the tests use. A runner fetches
and emulates nothing for ARM: a test that builds an image builds it for the machine it runs on, so each place covers its
own architecture.
Each job lists what it needs and fails before pytest if something is missing. Each host pulls the
images its tests expect to find while it is provisioned.

### 4. Images

Each job builds the host image from its own checkout, and nothing is published. The first design published images from
`main` and used them by digest. Measured, building one takes about a minute, which does not pay for a publishing job,
its token, a hash of the scripts and a pull request for every new digest. The image is also always the one the checkout
describes. The cost is that every job needs the package archive to answer. If that proves unreliable during the proving
period, publishing comes back.

Docker Hub is not asked on every run. In the first ten repeat runs one job of 42 failed because Docker Hub answered 502.
The images that the bed and its tests take from it are few and small (about 190 MB with the registry itself), so one job
keeps them in the Actions cache, under a hash of their names, and hands them to every lane as an artifact, as the firmware
job does. Docker Hub is asked when the cache has no entry for these names (a first run, a changed name, an expired entry)
or when the mirror lacks something.

They are kept as a registry's store, not as `docker save` files: a saved image loses the digest that the Dockerfiles name
their base by, and Docker then asks Docker Hub again. A pull-through registry fills the store with the image of the runner's
platform and its attestation, which the containers' newer Docker fetches too. On a lane's runner a plain
registry serves it, and the runner's Docker and each container's Docker have it as their mirror. No image name, Dockerfile
or test changes, and an image that the store lacks is still asked of Docker Hub. Bring-up fails when the registry
answered 404 for something its store is meant to hold, or when no container asked it for an image the hosts list, so such
a gap is seen on the day it appears and not on the day Docker Hub is down. A pull that a test makes later is not checked.
The local bed is unchanged. Tried with Docker Hub blocked on the runner and in every container: the whole bed came
up, the guests included.

Each kind of host has the image it needs, built from the same checkout: the plain host image for `test1` to `test3`, the
same plus the BusyBox guests' files for a `test1` that runs them, and one for `test4` that holds QEMU, the SDK's host tools
and the guest scripts. A job builds the kinds its view holds.

The firmware follows the same rule as the image: it is built, not published, so it is always the firmware the checkout
describes. A published binary would need a job, a token and a rule for which pins it was built from; the cache, keyed by a
hash of the inputs, saves the clean build of about nine minutes on every later run that can read the entry, and a restored directory is
verified against the checkout's inputs before any guest starts, so firmware from before a change is never run.
A pull request's cache belongs to that pull request: its first run builds, and later pushes with the same inputs hit. An
entry that every pull request can use is filled by the run that every push to `main` starts (`admission`, `base-images` and `firmware`).

A provisioning change selects the hosted bed jobs, and the local lanes only if it also changes the local VMs.

A pull request from a fork still needs a maintainer to gate its head before CI runs, as today, and owner approval still
guards changes to the workflows. What improves is that, for every lane that has moved, its code no longer runs on the
maintainer's bed.

### 5. The kernel-module guests

Two Ubuntu 24.04 guests, `ubumod1` behind `test1` and `ubumod2` behind `test2`, built from the reboot guest's setup and
separate from it, because a reboot would unload the modules. Two, because the tests check that each host's results are
kept apart.

- One definition holds their host ids, hops, architecture, exact kernel release and build tree. Builds, artifact reuse,
  assertions, cleanup and docs captures all read it. Today each assumes the machine's own kernel.
- They are arm64 on the local bed and amd64 on a runner. On a runner they need KVM, and fail without it; the local step
  decides how they run there.
- These move to them: `test_kmod_coverage_e2e.py`, the module cases **and the shared `rmmod` cleanup** of
  `test_install_dir_e2e.py`, `test_kmodcov_toolchains_e2e.py`, and the kernel quickstart that `docs-captures-check` runs.
- A guard then refuses any test, fixture or docs capture that loads or unloads a module on `test1`..`test4`.
- On a runner the kernel refuses it too. The runner's image starts the systemd of every host
  without `CAP_SYS_MODULE` (`setpriv`, in `scripts/bed/image/Dockerfile`), so a module
  load or unload by anything that systemd started there (an ssh login, a service, a nested container, as root or with
  `sudo`) fails with "Operation not permitted". The kernel judges the host that runs the command, so the guests behind
  `test1` and `test2` still load their modules. The runner loads its own modules outside the containers, and a module
  the kernel loads by itself (a netem qdisc, an `ifb` device, a nested Docker's) is not affected. Systemd's own
  `CapabilityBoundingSet=` is not used: systemd writes it to the kernel's module loader too, for the whole runner
  (measured: 14 of 14 runners could then create no `ifb` device, with 8 of 8 able to without it). A `docker exec` from the runner is
  outside the setting: only the bed's own tooling does that, and a test reaches a host through otto. The modules lane
  checks it: the same module is refused on `test1` over ssh and loads on `ubumod1`. The local bed does not have the
  setting until its guests exist.

Runners get them first. The local bed follows in the next step, so that work does not delay freeing it. That step also
moves what no runner lane runs yet: `test_kmodcov_toolchains_e2e.py`, the kernel quickstart and the guard over tests,
fixtures and docs captures. Until then the kernel's refusal on a runner is the only one.

### 6. Moving a lane

Lanes move one at a time, and a lane may move in parts. The parts must be disjoint and add up to today's selection, counting
module-guest tests as their own part, and a test holds that. Until a part has moved, `make gate-tip` still runs it on the local bed.

A part reports without blocking while it is proven. It moves when all of these hold:

1. **Same verdict.** Its collected, passed and skipped tests match a local run, except for a written list of differences.
   Whatever else decides the lane locally decides it there too: the support matrix check for `conformance-bed` and
   `kmodcov`, the regenerated files for `docs-captures-check`, and a clean working tree for all. Each part of
   a split lane judges its own results. That is never looser than judging them together, and it can be stricter. The committed
   matrix stays the local aarch64 bed's; a runner checks against it and never writes it.
2. **Steady.** 30 runs in a row on fresh runners are green, started by hand on `main`. A 10% flake would pass that 4% of
   the time; it would pass ten runs 35% of the time.
3. **It can fail.** A deliberate break in the code it covers turns it red.
4. Every failure on the way has a written cause and a fix.

Then, in one pull request, `gate_scope.py` marks the part as hosted, `gate-tip` stops running it and demanding its stamp, and
CI requires it. A part gets its own lane key first, because the mark applies to a whole key.
One scope calculation feeds both sides. A final job that always runs turns red if the calculation failed, or if a bed job
the change needs was skipped, cancelled or failed, because GitHub counts a skipped job as passed. The owner adds that one
job to the branch rules.

**Carried stamps.** `gate-tip` lets a bed stamp survive a rebase when the changes in between reach no bed lane. It
used to judge that by whether a bed lane was planned locally. Once lanes are hosted, that would call a real source change
harmless. "Does this change reach any bed lane?" and "does it need the local bed?" become two separate answers, and
carrying a stamp uses the first. That change comes with this document, before any lane moves.

**Local evidence for a hosted lane.** To be built before the first lane moves: a hosted lane can still be run locally, by
name. It is stamped for the exact tree and
posted as a separate status. The final job accepts it in place of the hosted result for that lane and that tree only, and
says so in its summary. A lane sent back to the local bed uses `gate_scope.py`'s hosted mark, removed by a pull request.

`local-gate` stays: every pull request still runs `make gate-tip` for the static lanes. The bed workflow has
its own copy of CI's `gate-admission` job, which checks it and keeps the exception for Dependabot, and a test holds the two
equal; `local-gate` never waits for them.

### 7. What stays on the local bed

Investigations, targeted tests, soaks, `make chaos`, `make chaos-embedded`, and one full bed run on aarch64 for each release. A fault that only
shows on aarch64 can reach `main` and be found at the next release. That is accepted.

## Order of work

Ordered by local bed minutes saved, judged from whole lanes. Step 1 measures the parts and may reorder steps 2 and 3.

1. **The Unix job.** `test1`..`test3` and what sections 2 to 4 need for them. It carries the Unix parts of `coverage-bed`
   and `conformance-bed`, and `stability-tunnel`. Module tests stay local for now.
2. **The guests job.** Zephyr, BusyBox and the reboot guest: the rest of both lanes, `stability-unix` and
   `stability-embedded`.
3. **The module guests on runners**, then the module tests and `docs-captures-check`. The captures split by quickstart: shell,
   Docker and kernel in the Unix job, embedded in the guests job, and any that span both in the guests job, which also has
   the Unix hosts. After this step an ordinary `src/` landing no longer needs the local bed. Until step 4, module tests
   target different hosts in the two places, and the guard from section 5 covers runners only.
4. **The module guests on the local bed**, so both places match.
5. **`kmodcov`**, split into its compile-only and live-guest parts.

Steps 1 and 2 may use more than one job each if a job is too slow. The free plan runs 20 jobs at once and a pull request
already starts about 54, so the number of bed jobs stays small.

## When a required bed job fails for no visible reason, or a runner is down

- A red bed job is not simply run again. The re-run names its cause: an issue for a test, or the runner fault from the log.
- During a GitHub or registry outage, a hosted lane can run on the local bed, asked for by name, and that result counts
  (section 6, "Local evidence"). If GitHub is wholly down nothing can land anyway; this is for runner and registry faults.
- A lane that fails at random twice in 30 days goes back to the local bed until the cause is fixed.

## Risks

- **Flakes.** The proving bar and the rule above are the answer. Tests with short time limits are the likeliest source.
- **Containers are not machines.** `/proc` shows the runner's CPUs, memory and modules, and the hosts share one kernel log:
  the stock `syslogd` stopped on it and hung every login, so every host runs `rsyslog`. The runner also sees the
  containers' processes, so each lane runs in a process namespace of its own. A test that needs its own kernel moves to a
  guest; it is never loosened.
- **Not yet probed in containers:** Zephyr's SNMP relays. The step that moves them checks them first.
- **Memory.** The four VMs use about 10 GB today and a runner has 16 GB. Each job records its peak.
- **Local speed.** Module tests get slower on the local bed, where guests are emulated. Accepted for now.
- **Queueing.** Open pull requests share 20 job slots. The proving period records the wait.
