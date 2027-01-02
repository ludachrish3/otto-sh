# Contributing

Before changing code, start at {doc}`architecture/index` — it has one design
page per functional area, mirroring the CLI Reference's commands, and each page
ends with a "Where the code lives" section pointing at the modules that
implement it.

## Development environment

Vagrant can be used to develop and test changes to `otto`. After
[installing Vagrant](https://developer.hashicorp.com/vagrant/install), run
`vagrant up` from the repository root.

### The VMs

The `Vagrantfile` defines five machines on a private `10.10.200.0/24`
network:

| VM       | IP              | `autostart` | Purpose                                                   |
|----------|-----------------|-------------|-----------------------------------------------------------|
| `dev`    | `10.10.200.100` | yes         | Development VM - develop and run the test suite here      |
| `test1`  | `10.10.200.11`  | no          | SSH + SCP test host; console server for `test2` and `bb1350`; hop to the BusyBox guests |
| `test2`  | `10.10.200.12`  | no          | Telnet + netcat test host, with a serial console served by `test1` |
| `test3`  | `10.10.200.13`  | no          | Docker-capable test host                                  |
| `zephyr` | `10.10.200.14`  | no          | Zephyr RTOS test bed (7 QEMU instances) + the chaos reboot guest + SSH hop to them |

The `zephyr` VM — otto knows it as the host `test4` — runs **seven** Zephyr
QEMU instances concurrently, spanning three Zephyr versions and two
transports. All of them are reached through its SSH hop (`10.10.200.14`).

It also hosts the Ubuntu chaos reboot guest, an eighth QEMU instance that the
reboot chaos reboots so no lab VM has to be: see
{doc}`architecture/subsystems/chaos-guest`.

**Four x86 instances are networked.** Each lives on its own QEMU-internal
`/30` so the host VM's routing table holds a distinct route per TAP (a shared
`/24` overlaps and the kernel picks one TAP for all of them, making the rest
unreachable):

| Zephyr instance | IP           | /30 subnet      | Zephyr | Filesystem                      | systemd unit                        |
|-----------------|--------------|-----------------|--------|---------------------------------|-------------------------------------|
| `zephyr37_fat`  | `192.0.2.1`  | `192.0.2.0/30`  | 3.7    | FAT on a RAM disk               | `zephyr-qemu-v3_7_fat_ram.service`  |
| `zephyr37_lfs`  | `192.0.2.5`  | `192.0.2.4/30`  | 3.7    | LittleFS on the flash simulator | `zephyr-qemu-v3_7_lfs.service`      |
| `zephyr27_fat`  | `192.0.2.13` | `192.0.2.12/30` | 2.7    | FAT on a RAM disk               | `zephyr-qemu-v2_7_fat_ram.service`  |
| `zephyr44_lfs`  | `192.0.2.29` | `192.0.2.28/30` | 4.4    | LittleFS on the flash simulator | `zephyr-qemu-v4_4_lfs.service`      |

**Three ARM `mps2_an385` instances are serial.** QEMU bridges each console to
a telnet port on the hop's loopback (`127.0.0.1`), so they need no TAP and no
`/30`; the address below is identity, not a route. otto reaches them over the
`console` term, which tunnels into `test4` and dials that port there. A
checkout from before the console term dials the guest's own address through
the hop instead, and cannot reach these three:

| Zephyr instance  | Address      | Console port | Zephyr | Sample                 | systemd unit                     |
|------------------|--------------|--------|--------|------------------------------|----------------------------------|
| `zephyr37_nofs`  | `192.0.2.37` | `2325` | 3.7    | `shell_module` (no `fs`)     | `zephyr-qemu-no_fs_arm.service`  |
| `zephyr37_llext` | `192.0.2.33` | `2323` | 3.7    | `shell_loader` (LLEXT)       | `zephyr-qemu-cov.service`        |
| `zephyr44_llext` | `192.0.2.34` | `2324` | 4.4    | `shell_loader` (LLEXT)       | `zephyr-qemu-cov44.service`      |

The two `_llext` guests run the stock LLEXT `shell_loader` sample, into which
an instrumented `.llext` is loaded at runtime; that is what backs embedded
coverage. Every other guest runs `shell_module`. Building that extension
needs the embedded-gcov submodule initialized first; `tests/project3/product/README.md`
has the command and the rest of its setup.

To change a guest, add one, or move a Zephyr release or an SDK, follow "Changing the guests" in
`tests/firmware/zephyr/README.md`. See that file in the repository for the per-config
overlay layout.

### Serial consoles

Five bed hosts have a serial console that otto reaches over the `console`
term ({ref}`console-term`):

| Host | Console server : port | What answers Enter |
|------|-----------------------|--------------------|
| `test2` | `test1:4001` | agetty: `test2 login:` |
| `bb1350` | `test1:2450` (loopback) | BusyBox getty on the guest's second serial port, `ttyS1`: `bb1350 login:` |
| the three ARM Zephyr guests | `test4`, on the ports in the table above (loopback) | the Zephyr shell; no login |

`test2`'s console is a virtual null-modem, because VirtualBox offers no
usable UART to the arm64 guests; the lab is built the same way on an x86_64
host. `test2` runs a getty on a pseudo-terminal
and listens for its far end on `10.10.200.12:4102` (socat); `test1` dials
that into a pseudo-terminal of its own, which `ser2net` serves on port 4001,
one client at a time, on every address. Start the two VMs in either order:
`test1` re-dials until `test2` answers. A session left logged in on the line
ends if the link drops. `bb1350`'s console is described with the BusyBox bed
({doc}`architecture/subsystems/busybox-bed`).

Only `dev` starts on a bare `vagrant up` (the rest are `autostart: false`).
Bring the others up explicitly when you need them:

```bash
vagrant up                              # dev VM only
vagrant up test1 test2 test3 zephyr     # the test hosts
vagrant ssh                             # connect to dev (the default)
```

Develop and test from the `dev` VM — integration and end-to-end tests
assume connectivity to the test hosts.

Each VM gets 900 s to come up before `vagrant up` gives up on it, more than
Vagrant's own 300 s, because several VMs booting at once (especially on a host
that is itself a VM) can take longer than that to reach SSH. Set `OTTO_LAB_BOOT_TIMEOUT` (seconds) to change
it, for example `OTTO_LAB_BOOT_TIMEOUT=1800 vagrant up test1 test2`.

### Files required at provision time

The Unix hosts `test1` to `test3` (and what `zephyr` shares with them) are
provisioned by the scripts in `scripts/bed/provision/`, which the `Vagrantfile`
runs through the `/vagrant` synced folder. The guests that run inside `test1`
(BusyBox) and `zephyr` (the Zephyr guests and the reboot guest) are set up by the
scripts in `scripts/bed/guests/`, run the same way; `kmodcov.sh` there installs the
[old-kernel guests](architecture/subsystems/kmodcov-guests.md) in `test1` and starts none.
What differs per host is
`scripts/bed/hosts.json`, which the `Vagrantfile` reads with Ruby's own JSON (no
Python is needed on the host machine) and the scripts read through
`scripts/bed/hosts.py`; the file's fields are described in that module's
docstring. A missing field or an unknown role stops that host's `vagrant`
command, naming the host and the field.

Each script takes `install` or `start` and can be run again: a run that changes
nothing writes no file and restarts no unit. A script needs the `vagrant` login,
with passwordless sudo, on the machine it runs on, and it says so when that is
missing. It refreshes apt's package lists itself before it installs anything.
The `install` and `start` of a guest script also refuse to run on a machine that is not a host
of the bed: they read the machine's own name and look it up in `scripts/bed/hosts.json` before
they change anything, so a developer's machine (the `dev` VM included) is never rewritten by
one. `packages` does not ask, because an image build runs it under any name and it installs
distribution packages only.

The Zephyr firmware build may run on any machine, because a runner's firmware job is not a
bed host. `--out` says only where the finished firmware goes: the build also keeps its
workspaces, SDKs, virtual environments and build directories in your home directory. It
marks the ones it makes. When it would have to change a directory of one of those names that
has no mark and is not empty, it stops first and names it; an SDK that already has the
toolchains it needs is used as it is. `--adopt` takes unmarked directories over and resets
them, so only the VMs' own provisioners pass it, and it is refused on a machine that is not
a bed host.

The host machine's directory is usually a copy, not a checkout. Everything any
VM's provisioning reads comes with these two commands, run together, in this order, in
the checkout that has the change, for a first copy and for an update alike, whole and
never file by file. The first copies everything and deletes nothing:

```bash
rsync -a --relative Vagrantfile .nvmrc scripts tests/_ambient_env.py tests/_fixtures tests/firmware HOST:/path/to/otto-sh/
```

The second also deletes, and only inside `scripts/bed` and `tests/firmware/zephyr`. Without
it, a script or a Zephyr patch deleted in the checkout would stay in the copy and the guests
would still use it (the firmware build applies every patch it finds):

```bash
rsync -a --delete --relative scripts/bed tests/firmware/zephyr HOST:/path/to/otto-sh/
```

A file deleted elsewhere in the checkout stays in the copy until it is removed by hand.
Loading the `Vagrantfile`, and every command for another VM, keep working
whatever the copy lacks. A `scripts/bed/hosts.json` that is missing, unreadable
or of the wrong shape (not an object, or `host` not an object) makes it warn and
define no `test1` to `test4`; a bad row (a missing field, an unknown role, an id
that is not a plain word) warns, naming the host and the field, and leaves only that
host out. Asking Vagrant for the host it did not define says it does not exist,
right after the warning. Provisioning a VM needs the files its own provisioners
read, `dev` included (`docker.sh` and `_lib.sh`): each provisioner
checks them first and, if one is missing, fails that provisioning alone, naming the
file and the copy commands above.

The rest of the provisioning is inline shell in the `Vagrantfile`. The `zephyr` VM's
build and guest set-up read files from the checkout through the `/vagrant` synced folder.
These **must be present in your local checkout before `vagrant up zephyr`** (a fresh
`git clone` has them all; the copy commands above bring them too, because together they
copy `scripts` and `tests/firmware` whole). This matters mainly if you iterate on overlays from
outside the host checkout; see the next subsection. Each provisioner checks the files it
reads first, and names the one that is missing.

| File                                                                | Used for                                                          |
|---------------------------------------------------------------------|-------------------------------------------------------------------|
| `Vagrantfile`                                                       | The provisioning definition itself                                |
| `scripts/bed/hosts.json`, `scripts/bed/hosts.py`                    | The per-host table the `Vagrantfile` and the scripts read         |
| `scripts/bed/provision/*.sh`                                        | What a Unix bed host is, run by the `Vagrantfile` in the guest    |
| `scripts/bed/guests/*.sh`, `scripts/bed/guests/qemu_guest.py`       | The guests: the BusyBox bed on `test1`; the Zephyr firmware build, the Zephyr guests and the reboot guest on `zephyr`; the kernel-module guests on `test1` and `test2`; the old-kernel guests on `test1`, installed and not started (`_lib.sh` is the library of all five scripts that set up guests, `_kvm.sh` of the four whose guests can run on KVM, `_seed.sh` of the three that take downloaded files, `_ubuntu.sh` of the two that start an Ubuntu guest) |
| `scripts/build_busybox_guest_images.py`, `tests/_ambient_env.py`, `tests/_fixtures/busybox.py`, `tests/_fixtures/busybox_pins.json` | The BusyBox image builder and what it imports |
| `tests/_fixtures/kmodcov_guests.py`, `tests/_fixtures/kmodcov_guest_pins.json`, `scripts/kmodcov_guests/recipe.json` | The old-kernel guests: the helper that says what each one is and fetches its images, their hashes, and the recipe they were built from |
| `scripts/bed/zephyr_guests.py`, `scripts/bed/zephyr_guests.json`    | The Zephyr guests' table (the `Vagrantfile` reads the JSON too) and its reader |
| `scripts/render_chaos_guest_seed.py`                                | The Ubuntu guests' seed, unit and image pin, and the reboot guest's wrapper |
| `tests/firmware/zephyr/common/otto-overlay.conf`                    | Shared Kconfig overlay of the four x86 builds (the ARM builds do not read it) |
| `tests/firmware/zephyr/common/otto-overlay-v3_7.conf`               | Zephyr 3.7 supplement of the x86 builds (a required input: the table names it) |
| `tests/firmware/zephyr/common/otto-overlay-v4_4.conf`               | Zephyr 4.4 supplement of the x86 build (a required input)         |
| `tests/firmware/zephyr/configs/v3_7_fat_ram/{overlay.conf,app.overlay}` | 3.7 FAT-on-RAM-disk Kconfig delta + devicetree (RAM disk node) |
| `tests/firmware/zephyr/configs/v3_7_lfs/{overlay.conf,app.overlay}` | 3.7 LittleFS delta + devicetree (flash simulator + fstab)         |
| `tests/firmware/zephyr/configs/v2_7_fat_ram/{overlay.conf,app.overlay}` | 2.7 FAT-on-RAM-disk delta + devicetree                        |
| `tests/firmware/zephyr/configs/v4_4_lfs/{overlay.conf,app.overlay}` | 4.4 LittleFS delta + devicetree                                   |
| `tests/firmware/zephyr/configs/cov_an385/overlay.conf`              | ARM LLEXT base delta (the guests `cov` and `cov44` share it)      |
| `tests/firmware/zephyr/configs/v3_7_no_fs_arm/overlay.conf`         | ARM no-filesystem delta (graceful-degradation target)             |
| `tests/firmware/zephyr/patches/*.patch`                             | Zephyr source patches, applied to each workspace                  |
| `tests/firmware/zephyr/snmp_agent/`                                 | Out-of-tree SNMP-agent module, registered on the x86 builds       |
| `tests/firmware/zephyr/ext_svc/`                                    | Out-of-tree module registered on the ARM builds                   |

`test3` also runs a second `vsftpd`, beside the one on port 21: the
conformance bed's ftp server that shows each login only its own directory
tree. A script in the checkout,
`tests/_fixtures/guest/ftp_jail.sh`, provisions it and states its port and
paths. On a `test3` built before the script existed, run
`vagrant provision test3 --provision-with "test3 ftp-jail"`; it restarts
only that server, and only when a file of it changed, never the guest.

The `zephyr` VM builds **unmodified** Zephyr samples seven times, once per
guest. The four x86 guests build `samples/subsys/shell/shell_module`, layering
`common/otto-overlay.conf`, the per-version supplement of 3.7 and 4.4 (a required input),
and the per-config `overlay.conf` via `-DEXTRA_CONF_FILE="a;b;c"`, with the matching
`app.overlay` via `-DEXTRA_DTC_OVERLAY_FILE=` where the config ships one. The
three ARM guests build from a single `overlay.conf` and no devicetree overlay:
the units `cov` and `cov44` (both built from `configs/cov_an385`) build
`samples/subsys/llext/shell_loader`, and `no_fs_arm` (`configs/v3_7_no_fs_arm`) builds
`shell_module`. The ARM builds do not read the shared overlay. otto ships no firmware code — the overlays
only flip standard Zephyr Kconfig options (shell backend, networking, runtime
stats, filesystem), the same way a Unix host needs an `sshd_config`. If any
overlay is missing, the build stops before it downloads anything and names the
file.

The lab definition `tests/_fixtures/lab_data/tech1/lab.jsonnet` is rendered and
read by otto at **runtime** (not provision time); it must be present to target
the test hosts but is not needed for `vagrant up` itself. It is a Jsonnet entry,
never raw JSON: its Ubuntu VMs come from one function, and every script and test
reads it through otto (`scripts/_lab_document.py`, `tests/_fixtures/labdata.py`).

### Rebuilding a test host

Rebuild `test3`, `test2` and `test1` from the base box one VM at a time, in that
order: `test1` is last because it runs the BusyBox guests, which
take the longest to come back. Finish one before starting the next. While one half of
the console pair (`test1` serves, `test2` hosts) is down, the other keeps retrying and
reconnects by itself. Each step says where it is typed: in a shell on the `dev` VM, in
the checkout, or on the host machine (the one that runs Vagrant).

:::{warning}
`vagrant destroy` without a VM name destroys every VM, `dev` included, and `dev`
cannot be rebuilt. Always name the VM: `vagrant destroy -f test3`.
:::

**Before anything is destroyed**

1. In a shell on the `dev` VM, in the checkout, take the bed hold and keep that
   shell open until the last step: `make bed-lease PURPOSE="rebuilding test hosts"`
   ([The bed lease](#the-bed-lease) says what the hold is). No lane starts on a host
   you are rebuilding while it lasts.
2. All three test hosts must be up, so that the key clean-up and the health check can
   reach them. On the host machine, `vagrant status` lists `test1`, `test2` and
   `test3` as running; in the holding shell, `make vm-health BED_LABS=unix` reports
   every host of the unix lab.
3. In the holding shell, copy the tree with the command above, so the host directory
   holds the current scripts.

**For each VM, `test3` first**

4. On the host machine, `vagrant destroy -f <vm>` and `vagrant up <vm>`; a rebuild is
   one `up`, in the order the `Vagrantfile` gives. If an apt step fails because the box
   was still running its own apt job, run `vagrant provision <vm>`. The provisioning
   also downloads the docker images the host's tests use (its `images` row in
   `scripts/bed/hosts.json`) and fails naming the image if a download does.
5. A rebuilt VM has new ssh host keys and new network hardware addresses, and the other
   machines still remember the old ones. An old key is refused or warned about. An old
   hardware address loses the first packets sent to the VM: the health check can report it
   `UNREACHABLE`, and a tunnel test that sends UDP through it fails. Clear both, with the
   values for the VM you rebuilt:

   | Rebuilt | `mgmt` | `data` | `others` |
   | --- | --- | --- | --- |
   | `test3` | `10.10.200.13` | `192.168.1.13` | `test1 test2` |
   | `test2` | `10.10.200.12` | `192.168.1.12` | `test1 test3` |
   | `test1` | `10.10.200.11` | `192.168.1.11` | `test2 test3` |

   In the holding shell (here `test3` was rebuilt):

   ```bash
   vm=test3 mgmt=10.10.200.13
   ssh-keygen -R "$vm"; ssh-keygen -R "$mgmt"
   sudo ip neigh flush to "$mgmt"
   ```

   When `test1` was rebuilt, also run `ssh-keygen -R bb1350-qemu` in the holding shell: the
   BusyBox guest that serves ssh gets a new key with it, and otto refuses to log in to the
   guest while the old one is recorded.

   On the host machine, set the same values:

   ```bash
   vm=test3 mgmt=10.10.200.13 data=192.168.1.13 others="test1 test2"
   ```

   If you ssh to the VM from the host machine, also run
   `ssh-keygen -R "$vm"; ssh-keygen -R "$mgmt"` there. Leave the `data` address out: it is a
   network between the VMs only, and on your own network the same address can be another
   machine.

   In the same shell, clear the other two test hosts, which remember both addresses. The
   tunnel tests keep their keys in `~/.ssh/otto-tunnel.known_hosts`
   ([the tunnel carriers' page](cli/tunnel/carriers.md) has the message):

   ```bash
   for other in $(echo $others); do
       vagrant ssh "$other" -c "sudo ip neigh flush to $mgmt && sudo ip neigh flush to $data || exit 1; f=~/.ssh/otto-tunnel.known_hosts; [ -e \$f ] || exit 0; for a in $vm $mgmt $data; do ssh-keygen -R \$a -f \$f || exit 1; ssh-keygen -F \$a -f \$f; [ \$? -eq 1 ] || exit 1; done" \
           && echo "$other: clean" || echo "$other: NOT clean"
   done
   ```

   Each host must print `clean`. A host with no key file has only its addresses to clear.
6. In the holding shell, `make vm-health BED_LABS=unix` must report every host of
   the unix lab clean before the next VM is started.

**At the end**

7. In the holding shell, `make vm-health BED_LABS=unix,busybox` also checks the BusyBox
   guests, which run on `test1`. When it is clean, release the hold:
   `make bed-release` (or end the shell).

(the-module-guests)=
### The module guests

A kernel module is loaded in two Ubuntu QEMU guests and nowhere else: `ubumod1-qemu` behind `test1` and
`ubumod2-qemu` behind `test2`. Nothing loads one on `test1` to `test4`. The lab `modules` holds the
guests, and the whole bed includes it. Both beds run the same guests. They differ in one thing,
whether the guest's systemd unit is enabled:

- On a runner it is enabled, so the guests start with the bed ([The host image for a
  runner](#the-host-image-for-a-runner)).
- On the local bed it is not enabled, so a guest is **on demand**: `make vm-health` shows `on demand`
  and passes. Those VMs have no `/dev/kvm`, so a guest is emulated and a start takes minutes.

Every start gives the guest a new disk, so no module or file of an earlier run is in it.

**What to run.** Nothing, for a lane. Each lane whose tests load a module in these guests
(`make coverage-bed-modules` and the others that select such a test) starts both after its first
reap and returns to its tests when both are ready. A green local lane stops them again at its end.
A failed lane leaves them running, and the next reap whose view holds the lab `modules` stops
them. `make kmodcov` is the exception: its compiler tests stop both as soon as they end, green or
not, because the old-kernel guests that follow need the memory. `make kmodcov-nightly` and
`make kmodcov-nightly-job` start neither: they load only in old-kernel guests. On a runner they keep running. By hand, under the bed lease ([The bed lease](#bed-lease)):

```bash
make bed-lease PURPOSE="module guests"
make module-guests      # returns when both guests are ready
make bed-reap           # stops them
make bed-release
```

**Headers.** `make module-guests` also unpacks the guests' kernel headers (two pinned packages;
`scripts/bed/kernel_headers.py`) into `${XDG_CACHE_HOME:-~/.cache}/otto-bed/`, in a directory named
after the architecture and the pins. Nothing is installed. The tests build their modules against that
directory. You may delete it: the next start makes it again.

**What goes wrong.**

- A module test says no guest is up and names `make module-guests`: the lane did not start them. Run
  the command above.
- `make module-guests` says a unit is not installed and names a `vagrant provision` command. First
  bring the host machine's copy up to date ([Files required at provision
  time](#files-required-at-provision-time)): an old `Vagrantfile` has no such provisioner. Then run
  the command on the host machine for the VM it names:
  `vagrant provision test1 --provision-with module-guest`, or the same for `test2`. Do it while the
  bed is free, because it stops a module guest that runs. It installs the VM's missing QEMU packages
  and downloads the guest's image (about 600 MB); it starts no guest and needs no reboot. `vagrant up`
  of a rebuilt VM does this too.
- `make module-guests` says a guest failed or was not ready in time. It prints the end of the guest's
  console and of its unit's journal. The whole console is
  `/home/vagrant/bed-guest-ubumod1/console.log` on `test1` (`ubumod2` on `test2`).
- A guest died during a lane: the lane's last reap fails it, naming the guest ([The bed
  reap](#bed-reap)).
- An old-kernel guest of `make kmodcov` is running on the hop: the module guests never run beside
  one, and `make module-guests` refuses and names it. `make bed-reap` does not stop an old-kernel
  guest. On the hop (`test1`), stop it with `sudo systemctl stop 'kmodcov-guest@<name>'`, where
  `<name>` is the guest the refusal names (`kg2625-64`, say).

### The host image for a runner

On a GitHub-hosted runner `test1`, `test2` and `test3` are containers of one image,
`scripts/bed/image/Dockerfile`. A job fetches the one that `main` published for exactly this
checkout's inputs, and builds it from the checkout (a minute or two) when there is none
([Ready-made images](#ready-made-images)). Either way it is the image of the code under test. The
build runs `scripts/bed/provision/*.sh packages`, which installs each role's packages;
at boot `otto-bed.service` runs the host's own `install` and `start`, for the row of
`scripts/bed/hosts.json` that the run file `/etc/otto-bed/run` names (`test4`'s
hostname is `zephyr`, so the hostname is no key). The unit reads `active`
once every role is done (for a docker host that includes pulling its `images`), and the
journal says which role a stuck boot is in.
`scripts/bed/runner_bed.py` builds it and brings the hosts up.

**Nothing a host's systemd starts can load a kernel module.** The image starts systemd through
`setpriv`, without `CAP_SYS_MODULE`. The kernel then refuses a module load or
unload ("Operation not permitted") for every process that host's systemd started, and for what they
start, root and `sudo` included: every ssh, telnet and console login, every service and every
nested container, so a product, a raw command, a clean-up or a docs capture all meet it. The
kernel judges the host that runs the command, so the module guests behind `test1` and `test2` are
unaffected: they are where the modules load on a runner. The runner loads its own modules
(`runner_bed.py`, before the containers start) outside the containers, and a module the kernel
loads by itself (a netem qdisc, an `ifb` device, a nested Docker's) is not a load by a process, so it
still works. Systemd's own `CapabilityBoundingSet=` would break that: systemd also writes it to
the kernel's module loader (`kernel.usermodehelper.bset`), which all containers and the runner
share. **A `docker exec`
from the runner is outside it**: only the bed's own tooling does that, and a test reaches a bed
host through otto, whose commands run inside. Only the runner image has the setting; the local
bed's VMs are not provisioned with it (a unit test fails the day a provisioning script spells it),
and the module guests behind them are what load modules there. The lane
`make coverage-bed-modules` holds it up on a runner: `test_module_loading_refused_e2e.py` tries a
guest's own module on `test1` over ssh and expects the refusal, and loads the same file on
`ubumod1`. It reads the guest's unit file state on the hop, and runs only where the unit is
`enabled` (a runner's): on the local bed the guests are on demand and it is skipped, saying so.
A query that fails or answers nothing fails it, so a runner that lost the setting is not skipped.

The Dockerfile has a `base` stage (systemd, the tools, `base.sh`'s packages, the login, the
units, `boot.sh` and the setting that keeps a module from loading, below) and six targets:

- `host` is `base` and every role's packages, the image above: `test1` to `test3`.
- `busybox` is `host` and the BusyBox guest script's files and packages: `test1` when it runs that
  script.
- `modules` is `busybox` and the kernel-module guest script's files and packages (`ubuntu_modules.sh`
  and the launcher `qemu_guest.py` that its unit runs): `test1` and `test2` when the view names the
  lab `modules`. BusyBox is beside it so that `test1` can run both. A view that does not name
  `modules` builds and runs exactly the targets it always did.
- `kmodcov` is `host` and the old-kernel guest script's files and packages (`kmodcov.sh` and
  Ubuntu's QEMU): `test1` when the view names the lab `kmodcov` and no other lab with guests there.
- `chaos` is `base` and the Zephyr and reboot guest scripts' files and packages, without the SDK's
  QEMU: `test4` in a view that has no Zephyr guest (`make chaos`), which has no firmware directory.
  That host has no role in `hosts.json` and so none of a role's packages: the bed reap reads a host
  with the docker command as a docker host.
- `zephyr` is `chaos` and the SDK's `qemu-system-i386`: `test4` when it runs the Zephyr guests. The
  firmware job's directory (`--firmware`) holds the SDK's host tools, which `zephyr_build.sh build`
  downloaded once and holds to the checksum of `scripts/bed/zephyr_guests.json`; `up` gives that
  directory to `docker build` as the build context `firmware`, and the image build runs
  `zephyr_build.sh qemu` on it, checking the checksum again. No lane downloads the QEMU, and the
  tarball is not in a layer. The two images have two tags, `runner-chaos` and `runner-zephyr`.

`target_of` in `runner_bed.py` chooses a host's target from its roles and its guest scripts, by no
name, and refuses a combination no target serves; `up` builds each target its view needs once.
What a VM's box and its global provisioner give every test host (timezone, locale, the `python`
link, `make`, `tree`, `nc`, vi editing mode, the `vagrant` login's groups) is in `base.sh`, so a
container gets the same from the same lines.

`up` and `diagnostics` read `BED_LABS` (default `unix`) and work on the hosts the view holds and the
hosts its guests hop through: `busybox` and `kmodcov` are `test1`, `modules` is `test1` and `test2`, `chaos` and
`embedded` are `test4`. The run file
mounted in each container holds the host's id and the guest scripts it runs, in order, from the lab
file's own membership (`scripts/bed/guest_scripts.py`). `boot.sh` runs each one's `install` and then
`start` after the host's roles, with `BED_KVM=1` for the reboot guest, which needs `/dev/kvm` on the
runner and fails naming it when it is missing, and the host's key in `BED_KEY`, by which a host finds
its one module guest (the table in `scripts/render_chaos_guest_seed.py`; a module guest on a runner needs
KVM and fails the same way). The BusyBox guests run on KVM too, unless `BED_ACCEL=tcg` asks for
emulation; on the local bed they are emulated. A view with Zephyr guests takes `up --firmware DIR`,
the firmware job's directory: `zephyr_build.sh verify` checks it against this checkout's inputs
before anything starts, and it is mounted read-only where `zephyr.sh` looks for it. A view with
BusyBox, reboot or module guests takes `up --guest-files DIR` the same way (see [The bed on
GitHub](#the-bed-on-github)): `up` refuses the view without it, and refuses it for a view with no
such guest and no old kernel named (below).

The old-kernel guests (the lab `kmodcov`) are on demand, as on the local bed: `kmodcov.sh` installs
them, its `start` checks that they are there and starts none, and `up` does not wait for them. They
run on KVM unless `BED_ACCEL=tcg` asks for emulation, with one fixed CPU and vendor for each
architecture, so that a guest is the same on every runner. `BED_KMODCOV_KERNEL=<kernel>`, an entry of
`kernels` in `scripts/kmodcov_guests/recipe.json` such as `kg313-64`, has `up` install that kernel's
guests alone; empty or unset it is every guest. `up` refuses a name that is no kernel, and a kernel
for a view that holds none of its guests, before anything starts. With a kernel named,
`up --guest-files DIR` takes the directory `guest_files fill --kernel <kernel>` made: it is checked and
mounted read-only as the other guests' is, and the container downloads nothing. Without it the
container downloads its guests' images itself.

`up` then waits for every other guest, about 300 s at most: a login or shell prompt, finished cloud-init
for an Ubuntu guest (read from the console file of this boot only: a module guest's unit start moves
the old log to `console.log.N`, and the reboot guest's wrapper truncates its file), and an answer to `sysUpTime` from each declared SNMP agent. A guest that is not
ready ends `up` naming it, with the last lines of each unit of its kind. An Ubuntu guest is watched
until the last guest is ready, and one whose unit is `failed` or `inactive`, whose unit systemd has
restarted, or whose console says `Kernel panic` ends `up` at once, with its console. `diagnostics`
saves those journals for each host that runs guests, and every console file of each Ubuntu guest.

When every guest is ready, `up` writes `reports/bed/run/bed.json` (`scripts/bed/bed_file.py`), and
`run` passes its path to the lane as `OTTO_BED_FILE`. The conformance tests read there which
guests have [copies](#copies-of-a-guest), and two facts: that the bed belongs to this run alone,
so that each guest's console has a lock of its own, and whether the BusyBox and Ubuntu guests are emulated and so slow each other down on one processor.
The Zephyr guests are emulated on every bed, and take no lock for it. The file also holds the kernel
`BED_KMODCOV_KERNEL` named, empty when it named none. Without the file, as on the
local bed, one lock covers all consoles, and the tests of the BusyBox guests take turns.

After the lane, `run` reads the unit of each BusyBox guest. One that ended or was restarted during
the lane turns the job red, whatever the tests said: a guest that systemd starts again answers like
a healthy one, and a crash would pass unseen.

(copies-of-a-bed-guest)=
### Copies of a guest

A bed on a runner can start several copies of one BusyBox guest, so that tests of it run side by
side instead of one after the other. A copy is a whole guest: its own QEMU process, network
interface, address and serial console. All copies boot one image. Only `bb1350` has copies, and
only in `conformance-bed-guests`, where the whole lane waited for the checks that reach it. The
local bed has one guest of each. (The `copy 1` in a job's name is something else: how often the
job is repeated.)

`BED_COPIES=bb1350=4` asks for them. The lane's record in `RUNNER_LANES`
(`scripts/bed/hosted.py`) sets it, with the number of pytest workers in the same record. By hand,
export it before `up`. The addresses, interface names and console ports of the copies are computed
in one place, `scripts/bed/guest_copies.py`. Only one guest of a run may have copies, because two
guests' copies would be given the same addresses. Copy 1 is the guest the lab file names, with its
usual unit on `test1`, `busybox-qemu-1.35.0`. Copy 2's unit is `busybox-qemu-1.35.0-2`, and its
console port is the next one. `lab_health` and the bed reap read the lab file, so they see copy 1
alone; `up` waits for every copy itself.

A conformance item leases one copy for its whole life: a free one if there is one, and copy 1 last.
The items that make a login through an `otto` process of their own take copy 1 and no other, because that
process reads the lab file, whose address is copy 1's. An item that opens the guest without a lease
fails with a message that says so. To see which copy a failed item used, read its report (`guest
copy`) or its `guest_copy` property in the JUnit file. `guest-leases-<worker>.jsonl`, beside the
records of the run, has the wait and the hold of every lease.

### The bed on GitHub

The `bed` workflow runs the lab bed on a GitHub runner, in two parts. Three Unix lanes run
when `ci.yml` calls it for a diff that needs them (`bed-lanes / <lane> (copy 1)` in the CI run),
each in a job of its own with its own bed (`test1` to `test3` as containers): `coverage-bed-unix`,
`conformance-bed-unix` and `stability-tunnel` (once, two cycles). A red job names its lane. The
guests lanes (below) are called the same way.

The guests part is three jobs. `firmware` builds the seven Zephyr firmware images from the
checkout (about nine minutes cold) and keeps them as the artifact `firmware` of the run.
`guest-files` keeps the files the guests download when they start (below) as the artifact
`guest-files`. `guests-lane` runs the lanes that need the QEMU guests (`conformance-bed-guests`,
`coverage-bed-guests`, `coverage-bed-modules`, `docs-captures-check`, `stability-unix`,
`stability-embedded` and the guests lanes of [the nightly](#the-nightlys-bed-lanes)) in the containers of the labs each
names, from those artifacts; it fetches and passes only the directories its lane's view needs, with
`up --firmware` and `up --guest-files`, which check each directory against the checkout before any
container starts. The Unix jobs do not wait for them.

Docker Hub is not asked on every run. The job `base-images` keeps the images the bed and its
tests pull (the `images` of each host, the base of each Dockerfile the bed builds, and the
registry image itself) as a registry's store in the Actions cache, under a hash of
`python -m scripts.bed.base_images names`, and verifies it after a restore and a fill alike: the
manifests, attestations, configs and layers by their digests, and `registry.tar` only for being
there. Every lane job fetches it and brings the bed up with `up --images`, which serves it as
the mirror of the runner's Docker and of each container's before anything is built. After the
bed is ready it fails on a 404 the registry gave for a digest or a listed tag of a repository it
holds (Docker's lookups of optional signatures are not counted), and when no container asked the
registry for one of the hosts' `images`. A red `base-images` job turns every lane job red, not
skipped, as a red `firmware` job does for the guests lanes.
The names must be Docker Hub's, since that is what the mirror serves; the fill refuses any other.

`--images` changes the machine's Docker configuration and restarts Docker, so it is for a
runner, not a workstation. Docker Hub is asked when a name changes, when the entry has expired,
or when the mirror lacks something; until then a tag keeps the image it had when it was stored,
and a changed name refills the whole store. The store is cached under
`bed-images-<runner OS>-<architecture>-<hash>`. A pull request can read the entries of `main` but
its own are its own, so a push to `main` runs `admission`, `base-images`, `firmware` and
`guest-files` alone to fill `main`'s. After each landing that changes a name, the push fills the new entry, and a pull request
opened before it fills from Docker Hub once. A failed request there turns `base-images` and every
lane red. The guard after bring-up covers the bring-up, not the pulls a test makes later.
By case:

- Red at the fill: Docker Hub failed. Re-run the failed jobs.
- Red at the verify after a restore: a re-run restores the same entry. Find its id with
  `gh cache list --key <key>` (the key is in the restore step's log) and run
  `gh cache delete <id>`, so that the entry of `main` is not deleted with it. Then re-run.
- Red in a lane with "the registry answered 404": the store lacks something a pull fetched. The
  request is in `runner/registry-log.txt` of the lane's diagnostics: add the name to the host's
  `images`, or extend the walk of `scripts/bed/base_images.py`.
- Red in a lane with "no container asked the mirror for `<name>`": the containers' Docker went
  to Docker Hub, or pulled nothing. Check that `/etc/docker/daemon.json` in the container names the
  mirror, and that the address in it answers from inside the container.

### The guests' downloads

While a bed comes up, the BusyBox guests download a kernel and its modules (apt), dropbear's
tarball, two `libcrypt` debs and their pinned BusyBox binaries, and the reboot guest downloads its
pinned cloud image (about 600 MB). On a runner none of that goes to other people's servers: the
job `guest-files` keeps those files as a directory in the Actions cache, and `up --guest-files DIR`
mounts it read-only into the containers that run those guest scripts, at the `guest_files_dir` of
`scripts/bed/hosts.json`. With the directory there, `scripts/bed/guests/_seed.sh` makes each guest
script copy every file from it, held to its pin or to its sum in `manifest.sha256`, and a file that
is not there fails the bring-up naming it: nothing is downloaded in its place, and `apt-get update`
is not run. A container of the runner's bed that does not find the directory fails too, never
downloads. A machine that is no such container (a VM of the local bed) downloads as before, the same
files in the same order.

`python -m scripts.bed.guest_files` has three verbs. `names` prints what decides each file: its
name, its pin and the URLs it comes from, and a hash of the text of the guest scripts' download
functions (not of this module's code: the content is pinned), sorted; the cache key `bed-guest-files-<runner OS>-<architecture>-<hash>` is the hash of that text, so
a changed pin (in `tests/_fixtures/busybox_pins.json`, the dropbear pin, or the pins of the cloud image and its kernel's headers) or a
changed URL or recipe is a new key, and there is no fallback key. `fill --out DIR` downloads every file with
the guest scripts' own `fetch` verbs and the BusyBox builder's `--fetch`, and the two headers packages
itself (from Ubuntu's archive, or from Launchpad, which keeps a package the archive dropped), then
writes the manifest last. `verify --dir DIR` checks that the names are this checkout's, that the manifest is
what `fill` writes for the files it lists (sorted, once each, LF-ended) and lists exactly the files
there with their sums, that every file is one the names ask for, that every pinned file is its pin, and that each deb is there once
(the kernel's image and modules of one version). It runs after a restore and after a fill alike, and
`up` runs it again before anything starts. The kernel and `libcrypt` debs are unpinned on purpose: they
are the archive's current ones on the day the entry is filled. The key does not name that day: an
entry that is gone (unused for a week, or evicted for room) is refilled under the same key with
the archive's current debs, and a pull request's own entry may differ from `main`'s. One run is
consistent, since it takes one directory, whole. The artifact is stored uncompressed, and uploaded only when a guests lane will take it; a push to
`main` fills `main`'s entry.

The job of a lane with one old kernel ([The old kernels' jobs](#the-old-kernels-jobs)) takes none of these files. It
fetches its own, with the same verbs and `--kernel <kernel>`: what the guests of that kernel boot from,
the build tree and the kernel configuration of each of them, and the compilers their modules are
built with, each from this project's releases and held to its pin in `tests/_fixtures/kmodcov_guest_pins.json`. They are kept in
the cache under `kmodcov-files-<runner OS>-<architecture>-<kernel>-<hash>`, one entry a kernel of 100 to 260 MB,
and checked after a hit as after a download. The one directory serves every user of it: `up` mounts
it into the container, `scripts/stage_kmodcov_inputs.sh` sets up from it, before the bed comes up,
the trees and compilers the runner builds with, and the tests read a guest's configuration there
(`OTTO_KMODCOV_GUEST_CACHE`) and download nothing (`OTTO_KMODCOV_NO_PULL=1`).

A download that the network broke is tried three times. A file that is not its pin fails the job
before any guest starts, naming it and both hashes. A cache entry that comes back damaged does not
fail the job: `fill --kernel` keeps what is whole, fetches again what is missing or wrong, and puts
a warning on the job's page with the key of the entry. Delete that entry (`gh cache delete <key>`):
GitHub never writes an entry twice, so every later run would fetch those files again. The fill
deletes no file it does not know: a directory that holds any other file is refused, unchanged, so
the cache that all checkouts share cannot be given to `--out`.

A red `guest-files` job turns every `guests-lane` job red, not skipped, as a red `firmware` job
does. By case:

- Red at the fill: a download failed (the Ubuntu archive, `cloud-images.ubuntu.com`, the dropbear
  site, a BusyBox mirror) or a file is not its pin. Re-run the failed jobs.
- Red at the verify after a restore: delete the entry as for the firmware (`gh cache list --key
  <key>`, then `gh cache delete <id>`), then re-run. The verify names the file.
- Red in `up` naming a file: the directory the lane downloaded is not this checkout's, or a guest
  script wants a file the fill did not make; compare `names` with the script's download functions.

What still reaches the network while a bed comes up on a runner: the bed's package for the
ready-made images, or the apt downloads of an image that is built in the lane (`docker build` in
`up`, before any guest starts); Docker Hub for a
name the base-images mirror lacks; and the reboot guest's first boot, where cloud-init installs
`packages` of `scripts/render_chaos_guest_seed.py` from the Ubuntu archive through the guest's NAT
NIC. A change that bakes those packages into the guest's image, or serves them from the runner,
takes the last one away. The QEMU of the Zephyr SDK is no longer one of them: the firmware job
downloads it once, and the image builds read it from the firmware directory. One Zephyr SDK
download is still made by the SDK itself: the `setup.sh -h` of a full SDK install (the firmware
build and `workspaces`) fetches host tools on its own. A refused download of the SDK's tarballs
that the recipe makes is not retried and says what the server answered.

Run on its own, it reports and does not block. Nothing requires it, and it is a workflow of its
own, so a red run holds no merge and no Dependabot bump. It starts on every pull request to `main`,
once `gate-admission` admits the head (the same steps as `ci.yml`'s job), and it has no lane of its own there: every lane
it can run is [hosted](#hosted-lanes) or [a nightly one](#the-nightlys-bed-lanes).
`ci.yml` also calls it for the hosted lanes a change needs: the required
`bed` check judges them, and the local gate does not require them.

`RUNNER_LANES` in `scripts/bed/hosted.py` is the one table of what it can run: each lane's key (the
oracle's exact line, or a soak's own line, which is also the command), the labs its bed holds, which of the guests'
downloads its view needs, the group of guests whose Zephyr versions it builds the coverage
products for, if any, the number of pytest workers, where one per processor is not right, and for an
old kernel's job that kernel and the job's own time limits. The workflow names no lane. Its `admission` job asks `hosted.py lanes` for the
job matrices of the run: a pull request gets every lane that is neither hosted nor
a nightly one (today none), a manual run gets every lane that is not a nightly one (only when `lanes` is left
out), a push gets none, and a call gets exactly the
lanes it lists (or one night's, for the word `nightly` or `weekly`).

`coverage-bed-modules` runs on the view `modules` alone (`test1`, `test2` and the two module guests)
and takes the guest files. Its record carries one more field, `kernel_release`, which only a lane
that builds kernel modules has: the release the module guests run, from
`scripts/render_chaos_guest_seed.py` (`module_kernel_release`). The job then installs `gcc-13` and
`kmod` through `scripts/ci_apt_install.sh`, and unpacks the two headers packages of that release from the
guest files into the user's cache (`scripts/bed/kernel_headers.py`; nothing is installed), so that the tests
build their modules for the guests' kernel and not the runner's. The release is never written in the workflow. `docs-captures-check` has the field too: it
loads the kernel quickstart's module on the first of those guests, in one bed with the BusyBox and
Zephyr guests.

`coverage-bed-guests` also builds the coverage products (`tests/project3/product/build.sh`), and
`docs-captures-check` the embedded quickstart's; no other lane builds for Zephyr. Their jobs alone
have what the build needs: the job's checkout takes the embedded-gcov submodule for these lanes
only, and `ready_images.py workspaces <group>` puts the workspaces, virtual environments and SDKs of
the group of the lane's record under `install_root` of `scripts/bed/zephyr_guests.json`, where the
tests and the lab file's toolchains look (not under the runner's `$HOME`). It fetches the ready-made
ones ([Ready-made images](#ready-made-images)), and otherwise makes them with the one installer,
`zephyr_build.sh workspaces <group>` of `scripts/bed/guests`, the script the `firmware` job runs.
None of it is in the Actions cache: an entry of several GB would crowd the 10 GB that cache has in
all. The step has a 40-minute limit and the job 190 minutes, against 153 for the other guests jobs
(the Unix jobs have 108, and [an old kernel's job](#the-old-kernels-jobs) has a limit of its own). A piece that is missing fails where it is first needed, naming it, and
never turns into a skipped test.

(ready-made-images)=

#### Ready-made images

The workflow `bed-images.yml` makes the bed's parts and keeps them in one private package,
`ghcr.io/ludachrish3/otto-sh-bed`. A part is one of the six image targets of
`scripts/bed/image/Dockerfile` (`host`, `busybox`, `modules`, `kmodcov`, `chaos`, `zephyr`) or the Zephyr
workspaces, virtual environments and SDKs of a group that a lane builds products for
(`workspaces-arm`). A tag is `<part>-<key>`. The key is a hash of what decides the content, and
`scripts/bed/ready_images.py` computes it: for an image, the Dockerfile and every file it copies;
for workspaces, the recipe, the versions, the SDKs, the patches, the install root and the Python.
A key that cannot be computed is an error that names the input, never a key that leaves one out.

**What `main` publishes, and when.** The workflow runs on every push to `main`, every night at
04:30 UTC, and by hand (it takes no input). Each part has a job and a runner of its own, and the
job makes the part from the checkout of `main`, never from a run's cache or artifact. A part is
made once for each key and is never replaced. A run with no new key makes nothing. The one
exception is a part that GitHub has no signature for, or one that was signed for another tag:
the next run makes it again under its tag. Each job signs the digest its own upload was given,
with GitHub's artifact attestations. The certificate names the workflow file and the branch, and
the signature stays at GitHub; it is not in the package. An image is one single-platform image
manifest with the label `sh.otto.bed.key`, pushed without Docker's attestations. Workspaces are
one `zstd` archive of the workspaces, the virtual environments, the SDKs and the CMake
registrations, and nothing else of the home they were made in. The archive lists its content in
`.otto-ready-parts.txt` (each workspace's commits, each environment's packages), and the log of
an image job prints the image's packages. A red caused by a new key is explained by comparing two
such lists. GitHub removes old logs, but `dpkg-query -W` run in the image gives its list again.

**What a lane does with them.** A lane asks for each part it needs by the key of its own checkout:
the images in `runner_bed.py up --ready`, the workspaces in a step before it. It takes a part only
when `main` signed it for that key, fetches it by its digest, and makes it itself in every other
case. A failure to reach or read the package never turns a lane red. A part that is signed and bad
does, in every lane that takes it: "Withdrawing a bad part" below is the way out. The step's summary has a line for each part:
`fetched`, or `made here:` and the reason. The fetches of a lane have eight minutes in all (three for
the images, five for the workspaces), so a slow registry never takes the time that making the parts
needs. A pull request that changes an input of a part makes that part in each of its lanes, until
`main` publishes the new one after the merge. A run whose token cannot read the package makes every
part.

When the reason is `the package has no <tag>`, the step's log shows the inputs that the key was made
from. For a pull request that changes none of them, compare that list with the one in the log of
the part's job in the last `bed-images` run: a line that differs is why. The local bed uses none of this, and neither does `up` without `--ready`.

**A red `bed-images` run.** The run is red on `main`, where it is seen. It holds up no pull
request. The job is named after the part. By case:

- `not publishing <part>: ...`: the job refused to push. It pushes only for `ludachrish3/otto-sh`
  on `refs/heads/main`, and only after it has read that the package exists and is private: the
  metadata of the package says `private`, the manifest of one tag can be read with the token, and
  the same read without a login is refused with 401 or 403. Any other answer, a 429 too, is a
  refusal. The line says which check failed. Do not make the check pass by making the package
  public (below).
- `<tag> is left as it is`: the job could not tell whether the part is signed, because a service
  did not answer, or the signature is one of another workflow or branch. It changes nothing.
  Re-run the job. If it stays red, read the log: one possible cause is that a person put
  something with a signature of a branch in the place of the part, and then the way out is to
  raise the part's number (next paragraph). A service that is down for longer is another.
- A command failed (the build, a download, the push): re-run the job. If it fails again, read the
  log: the cause may be a fault of `main`, or a server that is down for longer than the re-run.

**Withdrawing a bad part.** A part can be whole and still wrong, for example because of a fault in
that day's packages. It is not replaced by itself. Raise its number in `REVISIONS` in
`scripts/bed/ready_images.py` with a pull request. That is a new key, so `main` publishes a new
part after the merge. The bad part stays in the package, and nothing asks for its key again as
long as the number is never lowered. A number is never lowered, a revert included: to undo such
a pull request, raise the number once more.

**The package is private and must stay so.** The images hold GPL software, and a public package
would make this project a distributor of it. GitHub says a public package cannot be made private
again. A push by a workflow to a name that does not exist makes a public package (measured on
2026-12-30), so the command pushes nothing until it has read that the package exists and is
private. The check is made twice, once at the start and once after the build, right before the
upload. The time of the upload itself remains: the maintainer does not delete the package or
change who sees it while a `bed-images` run is going on. The maintainer set it up once by hand:

1. The maintainer's own token, with the right `write:packages`, pushed a first version made of
   random bytes. That created the package, private. A read without a login must be refused.
2. In the package's settings on GitHub, the project got the role Write. Not Admin: no workflow
   can then remove a version or the package.

**Who can write, and what the signature stops.** Everyone with write access to the project can
push a branch with a workflow file that asks for `packages: write`, without a merge. So the right
to write shows nothing about who made what is in the package. The signature does. Its certificate
names the workflow file and the branch it ran from, so a signature made on a branch names that
branch and does not count as one of `main`. The whole tag, part and key, is inside the signed
content (a label of an image, an annotation of the archive's manifest). A signed part can be given
the tag of another key or another part, but the check compares that tag with the one in the signed
content and refuses it: it does not count as signed for the tag it was given. The signature does not stop a person with
write access from putting something unsigned in the place of a part. The next run on `main` puts
that right, except when the content carries a signature of a branch: then it is red and names
the part, and the way out is a higher number. The signatures are in a public log that keeps them
for ever: it shows the parts' names and digests, the commit and the workflow. It does not show
the content.

**Removing old versions.** No workflow removes anything. The maintainer removes old versions on the
package's page on GitHub: everything but the newest version of each part can go, once the bed
lanes are green with that newest version. Images are pushed without Docker's attestations so that
the page has one version for each part and key, not untagged extras.

### Starting lanes by hand

Open Actions, pick `bed` and run it on a branch with `runs` set to a number
from 1 to 10. `lanes` is optional: a JSON list of lane keys, which are the lanes' local commands, or the
word `nightly` or `weekly` for all lanes of [that night](#the-nightlys-bed-lanes). Without it every copy
runs every lane but the nightly ones. Each copy runs its lanes on fresh runners (the firmware,
guest-files and base-images jobs run once, whatever `runs` is). GitHub takes at most 256 jobs in one
matrix, so the `admission` job refuses a larger run: six copies of a whole night are accepted, seven are
not. From a terminal:

```bash
gh workflow run bed.yml --ref <branch> -f runs=3 \
    -f lanes='["make coverage-bed-guests", "make stability-unix COUNT=1"]'
```

A bed with only a lane's labs serves it by hand as well: `BED_LABS=unix,busybox make stability-unix
COUNT=1`.

### The nightly's bed lanes

The nightly run (`nightly.yml`, job `bed-lanes`) starts at 06:00 UTC and calls `bed.yml` with one word:
`lanes: weekly` on Sunday and `lanes: nightly` on the other six days and when someone starts
`nightly.yml` by hand. `scripts/bed/hosted.py` expands the word to the rows of `RUNNER_LANES` marked with
it: one copy of each, on a bed of its own. Both nights have the six lanes of the table below and 33
jobs for [the old kernels](#the-old-kernels-jobs); only the old kernels' jobs differ between the two. No
other nightly test job waits for them, a red lane does not stop another, and the nightly's issue names a
red lane by its job, `bed-lanes / <lane> (copy 1)`.
A soak has a job name of its own (`-soak`), so that it shares no job or artifact with the single pass
of its target. Job times are those of the first run (2026-12-28); the step that runs one of these six
lanes has 85 minutes.

If `firmware`, `guest-files` or `base-images` is red, it is the cause of the red lanes that need it:
rerun the failed jobs. Otherwise look in the lane's artifact, which holds its log, the journals of the
hosts and guests and the JUnit files, as far as the lane got, and run the lane again alone:
`gh workflow run bed.yml -f lanes='["make chaos"]'`.

| Lane key | Labs | Downloads | Job time |
|---|---|---|---|
| `make stability-tunnel COUNT=1 CYCLES=5` | `unix` | none | 8 minutes |
| `make stability-unix COUNT=10` | `unix`, `busybox` | guest files | 13 minutes |
| `make stability-embedded COUNT=5` | `embedded` | firmware | 9 minutes |
| `make chaos` | `unix`, `busybox`, `chaos` | guest files | 14 minutes |
| `make chaos-embedded` | `embedded` | firmware | 4 minutes |
| `make console-release-bed` | `embedded` | firmware | 19 minutes |

Each lane's labs are the Makefile's list for it (`CHAOS_LABS`, `CHAOS_EMBEDDED_LABS`,
`CONSOLE_RELEASE_LABS`, and the stability lists), which a view that lacks one refuses before any
lease; with no `BED_LABS` the lanes take the whole bed. `runner_bed up` gives each host's bed
interfaces the transmit queue length of a lab VM's network card (1000), because otto refuses to
impair an interface whose length is 0, as a container's is.

### The old kernels' jobs

`otto_kmodcov` is otto's library for the coverage of kernel modules. Every night GitHub loads it into
eleven Linux kernels: eight versions from 2.6.16 to 6.17, three of them in both a 32-bit and a 64-bit
build. Each kernel runs in small QEMU guests of its own
([the guest set](architecture/subsystems/kmodcov-guests.md#the-guest-set)). Each has three jobs, so a
night has 33:

| Part | What it runs | Planned time of the tests |
|---|---|---|
| `ordinary` | the guest tests of [`make kmodcov`](developing/kmodcov-provisioning.md#what-make-kmodcov-proves) | 3 to 7 minutes |
| `gcc` | the stability lane, then the chaos lane, with modules built by gcc | 20 to 50 minutes |
| `clang21` | the same two lanes, with modules built by clang 21 | 20 to 40 minutes |

What the two lanes check is under
[What `make kmodcov-nightly` proves](developing/kmodcov-provisioning.md#what-make-kmodcov-nightly-proves).
No pull request and no release waits for these jobs.

**Names.** A lane key is `make kmodcov-nightly-job KERNEL=<kernel> PART=<part>`, and its job is
`kmodcov-<kernel>-<part>`, such as `kmodcov-kg313-64-gcc`. The kernels are the entries of `kernels` in
`scripts/kmodcov_guests/recipe.json`. On Sunday the key ends with ` WEEKLY=1` and the job's name with
`-weekly`.

**What Sunday adds.** The `gcc` and `clang21` jobs boot each debug guest twice in the stability lane, not
once. The two of `kg313-64` also have a long boot for that guest's
[memory check](developing/kmodcov-provisioning.md#the-memory-check). The `ordinary` jobs are the same on
both nights.

**To start some by hand.** One job, on a branch that is pushed:

```bash
gh workflow run bed.yml --ref <branch> \
    -f lanes='["make kmodcov-nightly-job KERNEL=kg313-64 PART=gcc"]'
```

Add ` WEEKLY=1` inside the quotes for its Sunday form, more keys to the list for more jobs, and
`-f runs=3` for three copies. For a whole night, the six other lanes included, give the word:

```bash
gh workflow run bed.yml --ref <branch> -f lanes=nightly      # or weekly
```

For the 33 jobs of a night and no other lane, let the plan write the list (`weekly=True` for Sunday's):

```bash
lanes=$(uv run python -c 'import json
from tests._fixtures.kmodcov_nightly_plan import jobs
print(json.dumps([job.command for job in jobs(weekly=False)]))')
gh workflow run bed.yml --ref <branch> -f lanes="$lanes"
```

**To see what a job runs**, without a bed or a lease. Each line is one run of pytest, a *leg*: its name,
its limit in seconds, its markers and its test modules.

```bash
make kmodcov-nightly-job-legs KERNEL=kg313-64 PART=gcc             # add WEEKLY=1 for Sunday
```

**On the local bed**, do not use `make kmodcov-nightly-job`. It is made for GitHub: its time limits are
for guests on KVM, and the local bed emulates its guests. In the last full local run (2026-12-31) the
guests of 4.4, 5.4, 6.17 and 64-bit 5.15 needed longer than these limits, so such a job would be stopped
before its end. Run the two lanes with the target whose limits are made for emulation:

```bash
make kmodcov-nightly KMODCOV_GUESTS=kg313-64,kg313-64-plain KMODCOV_COMPILER=gcc KMODCOV_BOOTS=1
```

For Sunday's form, leave `KMODCOV_BOOTS` out and, for `kg313-64`, add `KMODCOV_MEMORY_BOOT=1`. (A
plain guest then has two boots as well.) The local form of `ordinary` is `make kmodcov`.

**The plan and the limits.** `tests/_fixtures/kmodcov_nightly_plan.py` decides what each job runs and
how long it may take; the rows of `RUNNER_LANES` and the collection of the tests both come from it. A job
runs all its tests: pytest refuses an option that takes some of them, such as `-k`, and a skipped test
fails.

These jobs do not have the 85 minutes of the other lanes. A leg may take twice its planned time. The step that
runs the legs has the sum of their limits and some room, and the job has the sum of its steps' limits
and some room, from 90 to 180 minutes. So a test or a leg that hangs is stopped first, and the job still
has time to save what it has. The steps that fetch the kernel's files and bring the bed up have limits
too. Those that every lane has before its tests, such as the checkout and the download of the base
images, have none: one that hangs lasts until the job's limit ends it.

**What a job keeps.** The processor is in the artifacts' names, because GitHub gives each job one of
several models and times from two models do not compare.

| Artifact | When | What is in it |
|---|---|---|
| `bed-<job>-<processor>-copy<n>-<attempt>` | always | `junit/`, the JUnit files; `bed/lane.txt`, the output; `bed/diag/`, the journals of `test1` and the end of each guest's serial log; `kmodcov-nightly/records/`, one JSON record a test of the two lanes; `kmodcov-observations/`, the records of the `ordinary` tests |
| `bed-evidence-<job>-<processor>-copy<n>-<attempt>` | only when the job did not pass | `kmodcov-nightly/`, a directory for each boot of the two lanes; `kmodcov-guests/`, what the boots of the `ordinary` tests left |

A directory of `kmodcov-nightly/` is named after the guest, the compiler unless it is gcc, and what the
boot was for: `kg54-64--boot-1`, `kg54-64--control`, `kg54-64--clang21--full`. It has the build's output
(`build.log`), the serial log (`<guest>.serial`) and the kernel's messages (`kernel.log`). A failed test
also has `evidence/`, taken before its guest was stopped.

#### When an old kernel's job is red

1. Find the red step on the job's page.

   - **A step before "Run the lane":** no test ran. A step that was stopped at its time limit waited for
     the network: rerun the job. When the job `firmware`, `guest-files` or
     `base-images` is red, rerun the failed jobs: every guests lane waits for all three, also
     one that uses none of their files. When the kernel's own files could not be had, see
     [The guests' downloads](#the-guests-downloads). The build trees and compilers of the five 2.6 kernels
     need Docker Hub and old-releases.ubuntu.com; when one of the two is down, rerun the job later.
   - **"Run the lane", with `runner_bed:` and the reason in its last lines:** the bed is not the
     one the job needs, for example because `/dev/kvm` cannot be opened. No test ran. Rerun the job.
   - **"Run the lane", with failed tests:** go on with 2.
   - **"Run the lane", with no failed test named:** a leg was stopped at its time limit. Either the last
     test that `lane.txt` names hung, or the whole leg was slow. Compare with the same job of earlier
     nights on the same processor.

2. Download both artifacts of the job:

   ```bash
   gh run download <run id> -p 'bed-kmodcov-kg313-64-gcc-*' -p 'bed-evidence-kmodcov-kg313-64-gcc-*'
   ```

3. Read the failure of each failed test in `bed/lane.txt` or in the JUnit file. In the two lanes, its text
   says which check failed (a failure of an `ordinary` job is one of a test of `make kmodcov`, and its
   boots are in `kmodcov-guests/`):

   | The text | The check | Where to look |
   |---|---|---|
   | `the kernel lost ... KiB more than in the control boot` | memory | `memory_growth_kb` and `memory_control_kb` in the test's record (`kmodcov-nightly/records/`); then step 4 |
   | `every round lost ... bytes, and the memory check is content` | the proof of the memory check: memory was lost on purpose and the check did not see it | the same fields. Until this is fixed, a green memory check proves nothing |
   | `the leak detector reports:` | the kernel's own leak scan | the text under it: its call trace names the code that allocated the block |
   | `the leak detector does not report ...` | the proof of the leak scan, in the control boot | the directory that ends in `control` |
   | `after checkpoint ...:` and a line of the kernel | the kernel log | that line in the boot's `kernel.log`, and what stands around it |
   | `the lock prover turned itself off` | the kernel's lock checker | `kernel.log`, for the reason it gave |
   | `unit ... had a file, and after the dump it has none` | a counter file is gone in the scenario `full` | `events` in the boot's directory |
   | `counts ..., not ...` or `left other counter files than round 1` | the counts | the named round or epoch |
   | `nothing new for ... s` | the guest hung or crashed | the end of the serial log, and `evidence/` |
   | `epoch ...: no ... overlapped a dump`, or another fault that was not met | the chaos scenario never made its fault happen, so it proved nothing | `events` in the boot's directory |

   `files_lost` in the record of a `full` test is a count and never a failure: a full disk may cost a file.

4. For a memory failure, start the same job again with `-f runs=3` (and with ` WEEKLY=1` when it was
   Sunday's), and compare the records. A loss that is there every time, or grows with the rounds, is a
   leak: find it. One boot can be over its limit by chance, so the three copies may all be green. That helps to
   find the cause; the red night stays a failure.

A damaged cache entry does not turn a job red. It puts a warning on the job's page that names the entry:
delete that entry, as [The guests' downloads](#the-guests-downloads) says.

**Never raise a limit to make a job green**, neither a guest's memory allowance nor a time limit. A guest's
allowance comes from [a measurement](developing/kmodcov-provisioning.md#the-memory-check), and a new one is
a change with its own pull request and its own numbers.

The nightly's job `Old-kernel releases (pins vs GitHub)` is another check: it runs no test. When it is
red, see [Checking the releases](developing/kmodcov-provisioning.md#checking-the-releases).

### The firmware's cache

The firmware is cached under `bed-firmware-<runner OS>-<architecture>-<hash>`, where the hash
is that of `bash scripts/bed/guests/zephyr_build.sh inputs`: every file and recipe line the
firmware is built from. There is no fallback key, so a changed input is a miss and a build.
A pull request's cache belongs to that pull request: its first run builds, and later pushes
with the same inputs hit. A push to `main` builds the entry that every pull request can use, and
the daily cache prune (`actions-cache-prune.yml`) deletes an entry that nobody has used for a week.
After a restore or a build alike, `zephyr_build.sh verify` runs before the artifact is
uploaded, and a directory that does not verify fails the job naming the file; it is never
rebuilt in silence. Only a build that verified saves the cache.

A red `firmware` job turns every `guests-lane` job red (not skipped): its first step fails,
naming the firmware job's result, and the Unix jobs still run. Such a guests job has no bed, so
it keeps no artifact. Re-running only a guests lane stays red while the firmware job is red.
By case:

- Red at the build: read the job's log, fix the cause and re-run the failed jobs.
- Red at the verify after a restore: a re-run restores the same entry. Delete the entry that
  the restore step's log names, by id (`gh cache list --key <key>`, then `gh cache delete <id>`,
  so that the entry of `main` is not deleted with it), then re-run.
- To look at the files of a run that verified, download its `firmware` artifact. A run that did
  not verify uploads none: the verify step names the file that failed.

Every lane job tries to keep an artifact named `bed-<lane>-copy<n>-<attempt>` ([an old kernel's
job](#the-old-kernels-jobs) has the processor in the name, and a second artifact when it is red). It
holds the JUnit files, the lane's output (`reports/bed/lane.txt`) and `diag/`: per host the boot journal, failed
units, the container's own log, addresses, routes, peak memory and disk. The upload of that artifact and the
diagnostics step are allowed to fail without failing the job, so a red or missing artifact never
turns a green lane red, and a lane that is red stays red whatever they did. A half of the
conformance lane also keeps its records, in an artifact that the judge needs: the half is red
without them, and when a half left none, the judge stops before its lane, so that its red is
never counted as a result. A job that leaves the working tree
changed is red, but the check reads `git status`, so it does not see a file `.gitignore`
ignores: everything under `reports/` is ignored by design.

The lane step is one command, `runner_bed run --log reports/bed/lane.txt -- make <lane>`: it
copies the output to the screen and the file and returns the lane's own status, or 1 when the
lane passed and a guest did not last it, so no pipe can hide a red lane, and it has a time limit below the job's so that the diagnostics always run.
`run` also drops from the lane's environment what a lane never inherits
(`scripts.gate_tip.LANE_KNOBS`, `PYTEST_ADDOPTS` among them).

To run a lane by hand on a machine that is a runner (the hostless setup done, Docker and sudo
available), this is one sequence. It stops when `setup` or `up` fails, runs the lane with the bed
up, saves the diagnostics, takes the bed down and ends with the lane's status:

```bash
set -e
export BED_LABS=unix
bed="uv run python -m scripts.bed.runner_bed"
$bed setup
$bed up
trap '$bed down' EXIT
status=0
$bed run --log reports/bed/lane.txt -- make coverage-bed-unix || status=$?
$bed diagnostics --out reports/bed/diag || echo "the diagnostics are incomplete"
exit $status
```

When `up` fails it leaves what it made, so that you can look at it. `$bed down` removes the bed
by its names, whoever made it, so run it only when no other lane uses that bed.

The example for a guests lane is `conformance-bed-guests`. It is the same sequence with four
differences, and needs `/dev/kvm` and an x86_64 machine (`busybox.sh fetch`, which makes the guest
files, refuses any other). The view names every lab the lane needs, the firmware and the guest files
it takes are made first (outside the checkout, so the tree stays clean), and `up` is given them:

```bash
export BED_LABS=unix,busybox,embedded,chaos
sudo bash scripts/bed/guests/zephyr_build.sh packages
firmware=$(mktemp -d)
bash scripts/bed/guests/zephyr_build.sh build --out "$firmware"
guest_files=$(mktemp -d)/files
uv run python -m scripts.bed.guest_files fill --out "$guest_files"
$bed up --firmware "$firmware" --guest-files "$guest_files"
```

After `$bed down`, remove both directories: the guest files alone are about 660 MB.

### Iterating on overlays from outside the host checkout

`vagrant up zephyr` (and `vagrant provision zephyr`) run on your **host**
machine, and the `zephyr` VM's `/vagrant` synced folder maps to the
**host's** otto-sh checkout. If you edit firmware overlays from anywhere
other than the host checkout — for example, from inside the `dev` VM —
those edits do **not** reach the `zephyr` VM until they land in the host
checkout.

The sync mechanism is whatever your workflow already uses for source
control. With a shared remote: commit + push from where you edited and
pull on the host. Without one: the two copy commands above, both. Either way, on the
host:

```bash
vagrant provision zephyr
```

That rebuilds all seven images, then starts every guest whose image changed. A guest
whose image did not change is not restarted and keeps its TAP. Each guest records what
it was last started with, and a guest is restarted when that differs from what it would
be started with now.

A guest boots only from `~/firmware/<id>.elf`, the copy the build verifies. So `west build`
by hand into `~/build/<id>`, then `systemctl restart`, boots the old firmware without a
word. Build with the script, which builds the whole group from pristine sources (it is
never incremental), and then start. One group, from the host (each command names the VM):

```bash
vagrant provision zephyr --provision-with zephyr-workspace   # build the four x86 guests
vagrant provision zephyr --provision-with zephyr-qemu        # start the ones whose image changed
```

The ARM guests are `zephyr-qemu-cov-build`, then `zephyr-qemu-cov-unit`. Once the VM has
been provisioned, the same two steps can run inside it: `bash
/vagrant/scripts/bed/guests/zephyr_build.sh build x86` as `vagrant`, then `sudo bash
/vagrant/scripts/bed/guests/zephyr.sh install x86` and `sudo bash
/vagrant/scripts/bed/guests/zephyr.sh start x86`. If you give the build `--out DIR`, give
both `zephyr.sh` calls `--firmware DIR`. Do not copy an elf into `~/firmware` by hand: a
full `vagrant provision zephyr` builds again and overwrites it, and `zephyr-qemu` or
`zephyr-qemu-cov-unit` run alone refuse a file whose checksum is not the build's.

A fresh `git clone` on the host has all the files above by default — this
workflow only matters when you are iterating on overlays from a different
checkout.

## Development setup

Otto uses [uv](https://docs.astral.sh/uv/) for dependency management. Once
the repository is cloned in the dev VM:

```bash
make dev              # uv sync, git hooks, browsers, and web/ deps
source project_env    # optional: sets up usage with test projects
uv run pytest         # run the test suite
```

`make dev` places `otto` at `otto-sh/.venv/bin/otto`.

Some of the suite needs system packages that `make dev` does not install.
Provisioning the dev VM (the `dev-root` step) installs them; on a dev VM
provisioned before they were added, `vagrant provision dev` installs them. On a
machine set up another way, install them yourself:

- `strace` (≥ 5.3): the import-budget tests count file operations with it.
- `gcc-11`, `clang` and `llvm`: the kmodcov reader tests
  (`tests/unit/cov/test_kmodcov_reader.py`) build `otto_kmodcov`'s own C with
  a gcc before 12, the default gcc and clang, and read what it writes with
  each compiler's gcov.
- `libgtest-dev`: the GoogleTest product the hierarchical coverage e2e builds.
- `sshpass`: lab SSH for `make vm-health` and the integration tests' wedge
  diagnostics.

```bash
sudo apt-get install strace gcc-11 clang llvm libgtest-dev sshpass
```

The kernel-module tests need no headers package of the dev VM: they build against the
guests' headers, which [the module guests](#the-module-guests) unpack into your cache.

The test suite caches its bytecode under `$XDG_CACHE_HOME/otto/pytest-pycache`
(falling back to `~/.cache`, then the system temp dir), never in `src/otto` —
`tests/conftest.py` exports `PYTHONPYCACHEPREFIX` for you, so there is nothing
to set, and a session that does write a `__pycache__` under `src/otto` fails
with the directory named. Bytecode written into the editable tree bumps a
package directory's mtime and moves another process's file-operation counts
(#321/#343/#360/#361). That cache also lives outside the checkout, which is why
`make clean` does not empty it.

### Node (the monitor dashboard's web lane)

The monitor dashboard's frontend (`web/`) is a separate React + Vite +
TypeScript project built with Node, pinned to an exact version in `.nvmrc`
([nvm](https://github.com/nvm-sh/nvm) users: `nvm use`). CI, the dev VM and
the Read the Docs build all install exactly that version. `make dev` runs
`make web-install` (`npm ci`) so `web/node_modules` is ready. Node backs both
the dashboard build (`make web`, `web-dev`) and the TypeScript quality gates
below. Everything else — the Python test suite and every other
non-`web`/non-quality `make` target — works from a checkout with the
dashboard already built and never needs Node. Building a *wheel* from source
does need it, to build the embedded web frontends first:
`make web-install && make web && uv build --wheel`. Installing a released
version never does; the published wheels already embed the frontends.

Moving Node is a reviewed bump, never a drift: the web gates fail on any
stderr output, and a new Node release can add a deprecation warning. To bump
it, edit `.nvmrc` in a change of its own, re-provision the dev VM
(`vagrant provision dev --provision-with dev-node`), and confirm that
`make web`, `make check-ts` and `make test-ts` all pass with nothing on
stderr.

## Monitor frontend development

The dashboard's frontend is a React + Vite + TypeScript single-page app in
`web/`. Vite builds it into `src/otto/_webassets/monitor/dist/`, the *only*
frontend {class}`~otto.monitor.server.MonitorServer` serves — there is no
legacy fallback, so a checkout without a build fails loudly with a
`make web` pointer rather than silently serving something stale.

```bash
make web-install   # npm ci, from web/package-lock.json
make web-dev       # Vite dev server with hot reload; proxies /api to a
                    # running `otto monitor` (default http://127.0.0.1:8080,
                    # override with VITE_OTTO_TARGET=http://host:port)
make web           # production build: regenerates + diffs the generated
                    # wire types against the live pydantic models, builds,
                    # then gates the output against absolute http(s) URLs
                    # (labs are air-gapped)
make test-ts       # vitest — store reducers, SSE handling, chart-series
                    # grouping, per-chart series capping, etc.
```

`make web-dev`'s proxy target is a running server process — an `otto
monitor --live` collector or an `otto monitor <source>` review server both
serve `/api/*` — useful for developing against real backend responses,
live or historical. `make web` is what actually ships in the wheel.

**Behavior-spec contract.** `tests/e2e/monitor/dashboard/` is a Playwright
suite that pins the dashboard's observable surface through `data-testid`
attributes only — styling and DOM structure are free to change underneath
them. Those pins adjudicate, not this page or the source: if a doc
description and a pin ever disagree, fix the doc. Run them locally with
`make dashboard` (Chromium only — the fast
per-task check; needs `make browsers` once) or `make dashboard-all` for the
full cross-engine matrix: Chromium (Blink), Firefox (Gecko), and WebKit
(Safari). The one Safari-specific test runs on WebKit only via
`@only_browser("webkit")`. CI runs all three as a parallel per-engine
matrix, and `make release` trusts that verdict instead of running them again
(`scripts/release_stages.py` names the evidence). A failed engine job uploads the failed tests'
Playwright traces and screenshots as the `playwright-traces-<browser>`
artifact; open a trace with `npx playwright show-trace <trace.zip>` (or at
trace.playwright.dev) to step through its clicks, DOM, console and network.
Locally, `make dashboard` leaves failure screenshots in `reports/playwright/`.

A test that intercepts requests keeps its `page.route` installed until it
ends: never let a page's last route expire (`times=`) or come off
(`unroute`) mid-test. With no route left, Playwright switches the engine's
request interception off, and a request in flight across that switch can
be held in the browser and never sent (#1123). To refuse only the first
request, keep one handler that fulfils it and calls `route.continue_()` for
every later one.

### Web quality gates

`web/` carries the same lint / format / type-check / coverage discipline as
the Python side. For which tool performs each kind of check on each side,
and where each gate binds (`make` target, `nox` session, CI job), see
{doc}`architecture/quality-gates` — that page is the single inventory, so
this section stays about invocation. Every quality aspect follows the same
language-parity shape: a `-python` sub-target, a `-ts` sub-target, and a
bare umbrella that runs both:

| Aspect       | Python                    | TS                          | Both              |
| ------------ | ------------------------- | ---------------------------- | ----------------- |
| Lint         | `make lint-python`        | `make lint-ts` (Biome check + knip) | `make lint`       |
| Type-check   | `make typecheck-python`   | `make typecheck-ts`         | `make typecheck`  |
| All static   | `make check-python`       | `make check-ts`             | `make check`      |
| Autofix      | `make format-python`      | `make format-ts`            | `make format`     |
| Fast tests   | `make coverage-unit`      | `make test-ts`              | —                 |
| Coverage gate| `make coverage-python`    | `make coverage-ts` (merged vitest+e2e; unit floor: `coverage-ts-unit`) | `make coverage` |
| Everything   | `make validate-python`    | `make validate-ts`          | `make validate`   |

The umbrella targets `make validate`, `lint`, `format`, `typecheck`, and
`check` each run **both** languages via their `-python` / `-ts` sub-targets
(so `make validate` == `make validate-python` + `make validate-ts`). Bare
`make coverage` is the same shape: `coverage-python` (full pytest, 96 floor over lines and branches)
+ `coverage-ts` (merged vitest+e2e, its own floor). CI's browserless
`check-ts` job runs the reduced slice `check-ts coverage-ts-unit` — the
vitest-only floor, since it has no browsers to run the merged e2e leg.
Biome config lives in `web/biome.json`; the vitest coverage floor lives in
`web/vite.config.ts` (raise it as component test coverage grows). Install
the recommended "Biome" and "Vitest" VS Code extensions (see
`.vscode/extensions.json`) for format-on-save and an inline test runner.

One asymmetry inside that shape, because it is the kind that bites: `make
lint-python` also runs the architecture gates (`lint-arch` — tach, ast-grep,
`ast-grep test`, which runs each rule's own valid/invalid snippets from
`.ast-grep/rule-tests/`, the [duplicate-code ratchet](#duplicated-code), and
the four parse-only tests behind
[Patching lazily exported names](#patching-lazily-exported-names)), so it
matches CI's `lint-python` job, which is `nox -s lint` and has always run
them; CI runs the four import-rule tests in its `tests` job. It ran ruff only until 2026-08-10, and the difference
was invisible: a file could pass `make lint`, `make format` and every
coverage lane while still violating an architecture rule. Those rules mostly
police *test* code — deadline polls, `parents[N]` path arithmetic,
module-scope env writes — so a change that is "only a test" is the one most
exposed to them, not the least.

## Branching and commits

All work branches off `main` and lands through a pull request; the landing
steps are in [Gating a branch before it lands](#gating-a-branch-before-it-lands).

```bash
git checkout main
git pull --rebase
git checkout -b <type>/<short-description>
```

Use one of these branch prefixes:

| Prefix     | Use for                              |
|------------|--------------------------------------|
| `feature/` | New functionality                    |
| `fix/`     | Bug fixes                            |
| `chore/`   | Tooling, deps, CI, refactors         |
| `docs/`    | Documentation only                   |

Examples: `feature/add-ssh-retry-logic`, `fix/gcda-parse-error-on-empty-file`.

Keep commits focused — one logical concern per commit. Use
[Conventional Commit](https://www.conventionalcommits.org/) prefixes in
the message subject:

| Prefix      | Meaning                                     |
|-------------|---------------------------------------------|
| `feat:`     | New feature                                 |
| `fix:`      | Bug fix                                     |
| `chore:`    | No production code change                   |
| `docs:`     | Documentation only                          |
| `test:`     | Tests only                                  |
| `refactor:` | Code restructuring, no behavior change      |
| `ci:`       | CI/CD configuration                         |

A commit that removes, renames or moves a public name, or changes otto's
user-facing behavior so that an existing user has to change something (a
caller, a subclass, a script, a lab file), is a breaking change. Behavior a
user does not have to act on is not breaking, even when it shows: a
verdict that becomes more reliable, a run that takes a little longer, an
internal budget or timeout. Nor is a visual or aesthetic change (layout,
colour, styling, wrapping of otto's own output, where focus starts) that
leaves every function in place: it is a `feat:` or a `fix:`. It becomes
breaking only when functionality changes or is taken away. Neither is any
change to maintainer tooling
(`make` targets, `scripts/`, the gates, the hooks, CI), even one a
maintainer must adapt to; say what changed in the commit body instead.
A public name is any name in the `__all__` of a namespace declared in
`api/public.toml`; {doc}`api/stability` says which those are. Mark it with
`type(scope)!:` in the subject AND a `BREAKING CHANGE:` footer (below). The
`commit-msg` hook (commitlint's `breaking-change-exclamation-mark` rule, set
in `commitlint.config.mjs`) refuses one without the other as you commit.
`make check-breaking` at push and in CI stays the authority; it still counts
either one alone as a mark, since that mirrors git-cliff's census. Mark it
however small the deletion looks. A rename is a deletion and an addition
together, so it is marked too.

Every breaking mark also needs a `BREAKING CHANGE:` footer that tells users
what to do, or says plainly that nothing needs doing; `make check-breaking`
refuses a mark without one. The footer is plain Markdown: paragraphs, lists,
code, emphasis and `https` links. Anything else (raw HTML, a directive, a
heading) shows the whole footer as literal text. The
[release notes](release-notes/index.md) publish it word for word under the
release's *Breaking changes*, so write it for users, not maintainers. git-cliff
ends the footer at any line that starts with `word:` or `word #`, so rewrap a
line such as `exists: ...`; `make check-breaking` refuses a footer cut by a
line that is not a trailer.
A commit whose every scope is in `MAINTAINER_SCOPES` (`scripts/release_events.py`) is
maintainer tooling: never breaking, so `make check-breaking` refuses a mark on
it, and left out of the release notes. The scope `test` names the `otto test`
verb; work on the repository's own test harness uses the scope `tests` (or the
`test` type, which the changelog skips).

A settings or lab-file key change is breaking as well, though not yet
enforced (a later schema-diff gate). `make check-breaking`
(`scripts/check_breaking_marks.py`, run in CI) enforces the rest against the
committed golden, `tests/unit/api_snapshot/public_api.txt`. That golden is
the **API dump**: one record per public binding and its shape.

The checker regenerates each commit's dump from that commit alone and
compares it with its parent's. A dump you forgot to refresh is refused,
marked or not: run `make api-snapshot` and commit the result with the
change. Removing a namespace from `api/public.toml`, or moving one from
`stable` back to `provisional`, needs a mark too. The range you pass must end
at `HEAD`. The machinery is described in
[the public-surface declaration](architecture/quality-gates.md#the-public-surface-declaration).

`make check-breaking` also refuses a landing that counts more
[checks of a kind](#checks-of-a-kind) than its base, and one in which a conformance
promise is gone or weaker and no commit message says why
([When a promise gets weaker](#when-a-promise-gets-weaker)).

Before pushing, run what `make gate-scope` names for the diff (see
[Gating a branch before it lands](#gating-a-branch-before-it-lands)); `make all`
(`clean-dist → typecheck → coverage → docs → build`) is the release's whole
build, not the gate.

### Repairing a missing mark

A breaking commit can reach `main` without its mark, if it was pushed with
`--no-verify` or merged over a red check. `make check-breaking` flags it once,
on that push, and the next push's range starts after it. Published history is
never rewritten. Re-marking the commit would not help anyway: if it already
shipped, that release missed the bump. The repair is a **correction**: a new,
ordinary marked commit that names the commit it repairs. The release that
contains the correction takes the bump, and its notes quote the original
subject under the correction's entry.

```text
fix(api)!: record that dropping Beta broke callers

BREAKING CHANGE: `otto.Beta` is gone; import `otto.Alpha` instead.
Corrects: 3f9c2a1e5b7d4c8f0a6e2b9d1c4f7a3e5b8d0c2f feat(api): drop Beta
```

- **The correction carries the mark itself**: `type(scope)!:` or a
  `BREAKING CHANGE:` footer, and the footer is required either way (see
  above). A mark counts only where git-cliff's census
  counts it. A footer belongs in the message's last paragraph, never inside
  prose, and the type must be one the changelog keeps (see the table under
  [Version management](#version-management)). A `test!:` or `ci!:` mark bumps
  nothing. Nor does any mark in a message git-cliff cannot parse: a header
  continued on its second line, or a last footer with no value.
- **`Corrects:` is a footer in that same last paragraph.** It holds the
  repaired commit's full 40-character sha, a space, and that commit's subject
  exactly as written. Repairing several commits takes one `Corrects:` line
  each.
- **The repaired commit must be an ancestor of the correction.** A correction
  cherry-picked onto a branch that never had that commit is refused.
- **A marked commit may still be corrected**, for a second break it did not
  mark.
- **Each commit is corrected once.** If two corrections of the same commit
  meet in one history, on one branch or two, both are refused: neither counts
  as first. Check `git log --grep '^Corrects: <sha>'` before you correct.
- **Only a published commit is corrected.** A commit still on your branch is
  amended instead. `make check-breaking` keeps reporting it unmarked even when
  a correction follows it in the same range.
- **A correction repairs a missing mark, never a missing notice period.** Once
  otto has a deprecation lifecycle, removing a protected name without its
  window is reported as a breach, not corrected.

`make check-breaking` validates every correction in its range. The rules live
in `scripts/release_events.py`, which `make release` also reads (see
[the release process](release_process.md)).

### Measuring interface churn

The number of marked commits in a release says how often a break was marked,
and the marking rule has changed over time, so two eras' counts do not
compare. `scripts/interface_churn.py` measures the interface itself. It is a
report and never a gate:

```bash
uv run python scripts/interface_churn.py                        # every release, then HEAD
uv run python scripts/interface_churn.py v0.17.0 v0.18.0 HEAD   # these windows only
uv run python scripts/interface_churn.py v0.18.0 HEAD --detail --unrecorded
```

Each consecutive pair of revisions is a window, and each window is one row.
With no revisions, the windows run between the release tags that `HEAD`
contains (a tag cut on a branch that never merged is left out), then to `HEAD`.

| Column | Meaning |
|---|---|
| `commits`, `marked` | The window's commits, and those that count as breaking by today's `cliff.toml`, whatever the rule was when they landed. |
| `surface` | The sites the older golden records: every public binding, member, input and versioned format. |
| `broken`, `churn` | The older golden's sites that broke, and their share of `surface`. A site is broken when a breaking finding names it, when it gained a required input, or when its binding is gone. The findings come from the comparison `make check-breaking` runs on each commit, applied here to the window's two ends. |
| `findings`, `distinct` | Every breaking finding, and the findings left once those that differ only in namespace are merged. A gap between the two is one change seen under several namespaces: one function exported twice, or one decision restated. |
| `added` | The sites the newer golden records and the older does not. |

The recorded columns are the net difference between a window's two ends, not
an audit of marks. A name removed and restored inside one window does not
show. Neither does a change to `api/public.toml` alone, nor any change of
behaviour.

A window shows `-` in every recorded column when it is not comparable: either
revision has no golden, or the two goldens have different schemas. The cutover
to the API dump is commit `14caec5b6`, inside 0.17.0; pass it as a revision to
measure the rest of that release. Two goldens of the earlier line format are
compared by line: `surface` is the older golden's lines, `broken` the lines
gone or reworded, and `findings` and `distinct` show `-`.

`--detail` lists each window's broken sites by namespace and its distinct
findings. `--unrecorded` adds the two surfaces no golden records yet, the
command-line flags and otto's environment variables, approximated by the
distinct spellings in `src/otto` at each revision. A flag that moved between
commands, or left one of two, does not show, and a constant that only looks
like a variable name is counted.

### Gating a branch before it lands

Most changes need no local gate: GitHub runs their lanes. The one that does is a change to a test
marked `kmodcov`, because it reaches `make kmodcov`, which only the lab VMs run.

`make gate-scope` tells you which gates a commit needs. It reads the diff and
prints two command lists: one for **this commit** (`HEAD^1..HEAD`, the first
parent, so a merge counts only what it brought in) and one for the **tip**
(the merge base with `BASE`, default `origin/main`, to `HEAD`: what lands as a
whole). Only the **tip** of a landing is gated: whatever reaches `main` in one
landing, whether one commit or several that persist one by one, runs the tip
list once, on its final tip. Every commit before the tip runs only the
tests in its likely breakage areas plus ruff on the files it changed, never a
gate. The commit list is a quick check you may run while working on a commit;
it is not a landing gate. It refuses a dirty tracked tree (commit first) and a `HEAD` with no
parent (exit 2), and exits 1 when git cannot answer (a missing base, no
repository). `BASE` and `make quick`'s `PATHS` are read from the command line
only, never from the environment.

A landing is a pull request, and its checks are split by who can run them.
**The PR's CI runs everything that needs no lab**: every validation job in
`.github/workflows/ci.yml`, the hostless matrix (the `tests_hostless-3.10` …
`3.14` contexts: `tests/unit` and the no-VM e2e, one nox session per tier,
each on the Pythons [the session table](architecture/testing.md#other-axes-typescript-doctests-cross-python)
gives it; each context is a certificate over its Python's lane jobs and their
changed-test repeat jobs, and the 3.10 one also needs the coverage fold, see
[the quality-gates table](architecture/quality-gates.md#what-binds-each-gate)), the
docs build and the TypeScript gates among them; the CI column of [the
quality-gates table](architecture/quality-gates.md#what-binds-each-gate) names
them, and only the issue-filing job waits for a failed run on `main`, as
nightly's does: a failed pull request never files an issue. On a pull request
each hostless lane also has [the changed-test repeat](#the-changed-test-repeat).
**The
local tip adds only what CI cannot run**: `make check-breaking` over the landing range
(the push runs it), and the bed lanes the diff reaches that are neither
[hosted](#hosted-lanes) nor suspended: `make coverage-bed` (the bed half of
`make coverage`'s selection) or its parts that are not, and the diff's own bed lanes ([the class table](#gate-class-table) below has every
column). Today every bed lane is hosted or
suspended but one: `make kmodcov` still runs here, for a diff that changes a test marked
`kmodcov`.

**When is a local gate needed?** Only when the diff reaches that lane. A tip that
does not stamps nothing and needs no `make gate-tip` and no stamp: the pre-push hook lets
the branch through, `gate-admission` lets CI start, and once CI is green GitHub posts the
`local-gate` status itself (the `local-gate-stamp` workflow, below). The static lanes (`make check-vocabulary`, `make check-python`,
`make collect-check`), the hostless matrix, `make docs` and `make check-ts` are not local tip
lanes: CI runs each of them before anything lands (`tests_hostless-3.10`, `lint-python`,
`typecheck-python`, `docs`, `check-ts`). They stay make targets. `make check-python` before a
push is optional: it takes about a minute and finds what CI reports later. `make nox-hostless`
stays for running the matrix by hand.

The flow, from a branch whose commits are ready:

1. `make gate-scope` prints what the tip will run for your diff (commit
   first: it refuses a dirty tree).
2. `make gate-tip` runs the tip over `merge-base(main, HEAD)..HEAD`, `main`
   being `origin`'s, fetched (`BASE=` names another): the bed lanes it
   reaches ([the lease only while a bed lane runs](#the-landings-gate-is-stamped)).
   A tip with no such lane runs no lane, posts the `local-gate` status all the same, says in one
   last line that no local gate was needed, and exits 0. Each green lane is
   [stamped](#the-landings-gate-is-stamped) for the committed tree. On green it
   posts the `local-gate` status on `HEAD` when the branch is already pushed;
   on a branch's first gate GitHub does not have the commit yet, so the run
   says `local-gate not posted: push the branch, then make gate-status` and
   still exits 0: the gate passed.
3. `git push -u origin <branch>`. The pre-push hook (`.githooks/pre-push`)
   checks every branch push: it refuses a tip whose lanes are not stamped (a tip that stamps
   no lane needs none),
   runs `make check-breaking` over `merge-base..HEAD` for the checked-out
   branch, and refuses any push to `main`. Before its live check it refuses a
   dirty tracked tree or an untracked source, because that check reads the
   tree on disk, not the commit: commit or stash the edit, then push again.
   On a stamped tree it takes about 20 s: the fetch of `main` and `make
   check-breaking` over the landing range (18 s for a 13-commit landing).
4. `make gate-status` posts the `local-gate` status on `HEAD` after
   re-checking that every stamped lane is green for its tree; for a tip that stamps no lane it
   posts it all the same and says in one last line that no local gate was needed. When the pull
   request's CI run already exists it waits for that run's `gate-admission`
   job and re-runs it if it failed, because a late status starts no run by
   itself. Posting twice is harmless: GitHub keeps the latest state.
5. `gh pr create` (see [Pull requests](#pull-requests)), then wait for CI.
   Its first job, `gate-admission`, lets CI start at once for a head whose plan stamps no lane
   and for every pull request Dependabot opened ([the stamp](#dependency-updates), not this
   job, decides whether it is Dependabot's alone); for any other head it verifies [the `local-gate` status](#the-landings-gate-is-stamped) against the head. Every
   validation job waits for it. A missing or mismatched status fails it
   with the remedy: `make gate-tip` on this head, then `make gate-status`. The job runs the
   head's own code, so it decides only whether CI starts, never whether the head may merge: the
   ruleset requires the `local-gate` status, and a head that needs no local gate gets it from
   the [`local-gate-stamp` workflow](#dependency-updates), which runs `main`'s code.
   A branch forked before this flow landed does not carry the admission
   script at its head, so `gate-admission` fails with a Python error until
   the branch is rebased onto `main`.
6. The maintainer reviews the pull request and presses **Rebase and merge**
   once CI, the `local-gate` status and the `owner-approval` status are
   green. `main`'s ruleset requires all three, keeps the history linear and
   allows rebase-merge alone (squash and merge commits are off), so the
   landing commits keep their messages and the breaking marks the changelog
   reads. `owner-approval` is green at once on the maintainer's own pull
   request. On anyone else's it waits (pending, yellow) until the
   maintainer's latest review approves the head commit: a push after the
   approval waits for a new one, and an approval from anyone else does not
   count. Only the maintainer's **Request changes** turns it red. To
   approve, open the pull request's **Files changed** tab, press **Review
   changes**, choose **Approve** and submit, or run
   `gh pr review <number> --approve`. The maintainer merges; a contributor
   with write access does not press the button, even on an approved pull
   request. A pull request opened before the status landed may carry a
   failed `owner-approval` check from the old workflow, and a check and a
   status of the same name must both pass, so rebase it onto `main` before
   approving (`@dependabot rebase` for a bump): the
   rebased head gets the status alone.

`make land` runs steps 2 to 5 in one command from a feature branch: it gates,
pushes, opens the pull request as a draft (an existing one is left alone) and
runs `make gate-status`.

(landing-a-batch)=

#### Landing a batch

Several fixes can land as one pull request. A batch branch is one landing:
one commit per fix (each with its own conventional subject), one tip gate over
the final tip, one pull request and one rebase-merge. Every commit before the
tip gets only its scoped working check (the tests in its likely breakage areas
plus ruff on the files it changed), never a gate of its own. The integrator
owns the branch.

- **A red fix leaves the batch.** A fix whose own check is red is dropped
  before the tip gate and re-queued together with anything that depended on
  it. It is never carried along and never fixed in place by someone else. A
  drop after the tip gate is a new tip and needs a new gate.
- **A breaking (`!`) commit may ride a batch** when its subject is the
  changelog line, even a batch whose tip plan has a bed lane. A rebase-merge
  keeps every commit's message, and the changelog and `check-breaking-marks`
  read each one. The pull request's title and body list every `!` subject.
- **The ordering rule is a cost rule.** In a wave of landings, put those whose
  tip plan has a bed lane first and those whose plan has none after them: a
  landing whose plan has none should not merge while a landing with a bed lane
  sits between its gate and its merge, because the rebase that follows would
  re-run the bed. [The carry rule](#the-landings-gate-is-stamped) relaxes the
  rule without removing it: when every intervening landing was a tip plan
  without a bed lane, the bed stamp carries when the carry conditions hold,
  so the bed does not re-run.
- **One lease per tip gate.** Bed fixes for the same lab hosts may be grouped
  into one batch, whose single tip gate takes one [bed lease](#bed-lease)
  across its lanes. Separate landings take separate leases. No lease is held
  while waiting for CI or for the merge, and grouping a batch never narrows
  the selection the tip gate runs. The arithmetic — *n* scoped checks plus one
  tip gate instead of *n* tip gates — is priced in
  [what a gate costs](#what-a-gate-costs).

**The behind-`main` gap.** The ruleset does not require a branch to be up to
date with `main`, so a rebase-merge of a branch behind `main` lands a tree no
gate ran on: the head's commits replayed onto changes they never saw. CI on
`main` runs after the landing and catches it there (a red run files a "CI
failed on main" issue); the gap is documented rather than closed by a merge
queue because landings are rare, and the dedicated bed runner (#801) is the
structural fix. `gate-admission` compares the status's base with the merge
base it computes, never with `main`'s tip, so a branch behind `main` is still
admitted. When `main` has moved in an area your change touches, rebase onto
it and gate again before asking for the merge; a bed lane's stamp survives
that rebase only under [the carry rule](#the-landings-gate-is-stamped).

**The status is an attestation, not a proof.** Anyone with push access can
post a `local-gate` status with `gh api`, as `git push --no-verify` skips the
hook. The trust model is author honesty plus CI: the status makes the honest
path checkable, it does not prove a bed run. Posting needs write access to
the repository. A contributor with write access posts it from the dev VM
under their own `gh` login; for a pull request from a fork, the maintainer
fetches the head, runs `make gate-tip` and `make gate-status` on it, and
the status lands on the head's sha whoever posts it. CI's `gate-admission`
runs the admission script from the pull request's own head, so a fork can
edit that script to pass its own job. That buys it a CI run and nothing
more: the ruleset still requires `local-gate`, which the fork cannot post, and the
`owner-approval` status and the maintainer's press of **Rebase and merge** stand beside it.
One writer is not a local gate: the `local-gate-stamp` workflow posts the status with `main`'s
code on a head that needs none (see [Dependency updates](#dependency-updates)).

The `owner-approval` status is posted in two steps. On every pull request
event and review, `.github/workflows/owner-approval-trigger.yml` runs with no
rights and does nothing but complete. Its completion starts
`.github/workflows/owner-approval.yml`, a `workflow_run` workflow, which runs
`main`'s copy with a token that may write a status. That holds for
Dependabot's and forks' pull requests too, whose own runs get a read-only
token. It checks out `main`, runs `main`'s `scripts/owner_approval.py` and
never runs the pull request's code. The status guards against an accident,
not intent: a pull request can edit its copy of the trigger so that no status
is posted, and then it cannot merge. A pull request with a conflict with
`main` gets no status either, since GitHub runs no pull request workflow on
it, until it is rebased. Like `local-gate`, it is a commit
status, which anyone with write access can post by hand.

`main` takes no direct push, from anyone: the pre-push hook refuses it, and
`main`'s ruleset refuses it too through its `pull_request` rule, which no
actor may bypass for a push. Nothing reaches `main` but a merged pull
request, [the release](release_process.md)'s included. The one escape is
[the hotfix](#hotfix), which is still a pull request.

(dependency-updates)=

#### Dependency updates

A Dependabot pull request lands on green CI and the maintainer's approval:
nobody runs a local gate on it. The same holds for any pull request whose plan
stamps no lane. The ruleset requires the `local-gate` status on both, and the
`local-gate-stamp` workflow posts it. It runs on `workflow_run` of `ci.yml`, a
pull request's run that succeeded, with `main`'s code: it checks out `main` with
no kept credentials, fetches the head's commit as git objects (from
`refs/pull/<n>/head`, which holds a fork's head too) and never runs or checks out
the head's code. A head that moved since the run is left to its newer run. The
oracle reads sources through git and parses them; it imports none.
`scripts/local_gate_status.py stamp-ungated` decides, and stamps a SHA that heads an
open pull request against `main` in two cases: the pull request is Dependabot's alone
(Dependabot opened it, and it carries nobody else's commit), or `main`'s plan over
`merge-base(base, head)..head` stamps no lane. A Dependabot pull request with somebody
else's commits is decided by its plan like any other. It posts success with a
description that says which of the two it was, never a `v1`
description, and posts nothing when the head already carries a `local-gate` status of any
state (a red gate stays red, a green one is there already). Any other head is gated with
`make gate-tip`. When GitHub or git cannot answer, the job is red with a line that says so.

`gate-admission` runs the head's own code, so it decides only whether CI starts: a plan that
stamps no lane passes at once, and so does every pull request Dependabot opened, whoever else
pushed to it (the stamp decides whether it is Dependabot's alone); otherwise it waits for the
status as before. When a pull
request changes the lane tables, `main`'s plan may want a lane where the head's plan wants
none: CI starts, the workflow posts nothing, and the author's own `make gate-tip` posts the
status.

Until the maintainer approves the head, `owner-approval` waits, pending, and it does not fail;
each Dependabot rebase is a new head and waits for a new approval. The cost is accepted: CI runs
the [hosted lanes](#hosted-lanes) the bump selects, but no other bed lane is required before it
merges; the next `make release` certifies the rest.

A pull request is Dependabot's alone when `dependabot[bot]` opened it and every
commit it carries over the merge base is authored by Dependabot
(`not_dependabots_alone` decides; a commit list GitHub cut off does not count). A branch
someone pushed fixes onto is a landing like any other: when its plan stamps a lane it is
gated with `gh pr checkout <n>`, `make gate-tip` and `make gate-status`, then **Rebase and
merge**. Dependabot rebases its pull request on a conflict, a newer release, or an
`@dependabot rebase` comment; each rebase is a new head, judged again. A head whose CI
finished before the workflow reached `main` gets no status until CI runs again on it.

(dependency-bounds)=

Every runtime dependency in `[project] dependencies` has an upper bound,
the next version that may break, counted from the version in `uv.lock`:
below the next major from 1.0 (`requests>=2.30.0,<3`), below the next minor
in 0.x (`typer>=0.29,<0.30`). A bound may be tighter than that for a known
break, never looser, and a floor never changes with it. The bound is what
keeps a new release of a dependency from breaking an otto release that is
already published, as happened to 0.20.0.
`scripts/check_docs_dependency_table.py` fails `make docs-lint` and
`nox -s docs` on a missing or looser bound, on a locked version outside the
declared range, and on a docs table bound that differs from `pyproject.toml`.

Dependabot widens a bound when the dependency releases a version past it
(`versioning-strategy: widen` in `.github/dependabot.yml` keeps the floor and
raises the bound). Its pull request is the test that the new version works:
CI runs the hostless lanes on it, and the bound moves only when they pass.
A bump that needs code fixes takes them on its
branch, as below. Before a release, land the outstanding bound-widening pull
requests (see [Cutting a release](release_process.md#cutting-a-release)), so a
release does not ship a bound below a version that was already out and could
have been tested.

`.github/dependabot.yml` sorts the bumps into pull requests by what landing
them costs. Its comments name the members of each kind and cite the
history behind each choice:

- **A tool whose new rules fail unchanged code** comes alone on every bump,
  so it lands with the fixes it asks for.
- **A framework otto's own code is written against** comes alone. Its break
  is a product change, so check whether the fix is
  [breaking](#branching-and-commits).
- **A lockstep set** moves as one pull request, because no member can pass
  alone.
- **The routine groups** take every other patch and minor bump, one pull
  request a week each. The name says what a pull request holds:
  `routine-runtime` is the Python packages a user's install gets (their caps
  in `pyproject.toml` are widened), `routine-dev` is the Python packages only
  otto's own development uses, and `routine-web` is the dashboard's npm
  packages. A major outside a lockstep set normally comes alone, though it
  may wait while a routine pull request is open.

When a bump needs code fixes, put them on the Dependabot branch ahead of
its commit, or land them first in a pull request of your own. Dependabot
stops rebasing a branch someone else has pushed to.

(gate-class-table)=

Each changed path has a class; a diff takes the union of its paths' classes.
Every range that changes a path, whatever its classes, also runs `make
check-vocabulary` first among its per-commit lines (see
[the always lane](#the-always-lane) below), and a tip that changes what the
[hosted lanes](#hosted-lanes) run on also needs those; the table leaves both out:

| Class | Paths | This commit | Tip |
| --- | --- | --- | --- |
| `none` | `docs/superpowers/specs/`, `todo/`, `AGENTS.md` | `make check-breaking` only | `make check-breaking` |
| `docs` | `README.md`, `docs/` (not `conf.py`, `_ext/`, `examples/`) | `make docs` | `make check-breaking` (plus `make docs-captures-check` for a capture input) |
| `web` | `web/src/` (not generated `*.gen.ts`) | `make check-ts`, `make test-ts` | `make check-breaking` |
| `tests-leaf` | a test module whose tests and marks are unchanged (an added test is a leaf change unless it carries a mark), and the measured matrix of the kernel module library, over its reader modules | `make quick` over its package, ruff, `make lint-arch`; a module whose every test carries `interpreter_agnostic` runs `make quick-guards` instead of `make quick` | `make check-breaking`, and `make coverage-bed` when a changed module is in the bed half (`BED_REACH`) |
| `tests-structural` | a test module that removes or renames a test, adds a marked one, or changes a mark (its arguments too) | the leaf lines plus `make quick-guards` | as `tests-leaf` |
| `src-leaf` | one or two `src/otto/` packages | `make quick` over the package's unit and bed trees plus the tree-wide guards, ty, ruff, `make lint-arch`, `make quick-guards` | `make check-breaking`, `make coverage-bed`, the package's bed lane |
| `scripts` | `scripts/` | `make quick-guards`, ty, ruff | `make check-breaking`, and `make coverage-bed` when a changed script is one the bed half runs on (`BED_SCRIPTS`); a file under `scripts/bed/provision/`, or `hosts.json` or `hosts.py` (`PROVISION_PATHS`), also names `make coverage-bed`, `make conformance-bed` and the tunnel stability pass; a file of the guests (`GUEST_PATHS`: `scripts/bed/guests/`, `guest_scripts.py`, `provision/_lib.sh`, `zephyr_guests.py` and `.json`, `scripts/build_busybox_guest_images.py`, the reboot guest's seed renderer, and `tests/firmware/zephyr/`) names those two and the lanes that run on the guests: the Unix and embedded stability passes and the two chaos lanes |
| `workflow` | every `.github/workflows/` file except `ci.yml`, each a row in `WORKFLOW_ROWS` (a new workflow needs one) | `make quick` over the test modules that read the workflows, `make quick-guards` for those in the `interpreter_agnostic` family | `make check-breaking` |
| `escalate` | a conftest, `tests/_fixtures/`, the registry, a package `__init__`, a build file (`Makefile`, `noxfile.py`, `pyproject.toml`, CI's `ci.yml`, which decides what a pull request runs), three or more packages | the full gate, the bed lanes, plus `make quick-guards` (a build file or a `workflow` path in the diff) | `make check-breaking`, `make coverage-bed` and the bed lanes |
| `full` | any path with no row | the full gate | as `escalate` |

(the-always-lane)=

The always lane is `make check-vocabulary`: it runs
`tests/unit/test_vocabulary_guard.py`, the same test CI's `tests_hostless-3.10` job
runs, uninstrumented and serial, over every tracked file, so a docs-only diff
runs it too (`ALWAYS_GOALS` in `scripts/gate_scope.py`). It is a working check of the
commit column, never a tip lane, and it takes seconds, so a banned word fails before the push.

The static lanes are `make check-python` and `make collect-check`. They are working checks,
never tip lanes (`STATIC_GOALS`): CI runs the same commands as required checks (`lint-python`,
`typecheck-python`, `tests_hostless-3.10`), so a tip stamps neither. `make check-python` is
`make lock-check` (the lock matches `pyproject.toml`), `make lint-python` (ruff and the
architecture gates of `make lint-arch`) and `make typecheck-python`, as recipe lines in that
order; `make collect-check` imports every module under the test roots without
running one. `check-breaking` is the one live goal: it reads the landing
range, so the hook runs it at the push and CI's `lint-python` runs it over the
pull request's range. Every other tip lane is a bed lane, a function of the tree. One that is
neither hosted nor suspended is stamped; a hosted or suspended one is named and not stamped,
and `collect-check` is no lane of the tip. A tip whose diff touches `src/` or a docs capture input
(`CAPTURE_INPUTS`: the examples, the capture scripts and what they import, the Zephyr firmware, the
locked dependencies) also reaches `make
docs-captures-check`, a bed lane that is hosted. A tip that names no lane to stamp
(`Plan.needs_local_gate` is false) needs no local gate.

**`BED_REACH`** (`bed_reach()` in `scripts/gate_scope.py`) decides whether
the tip runs `make coverage-bed`, or [its parts](#the-parts-of-coverage-bed) that are not
hosted. It holds when the diff's classes include `src-leaf`, `escalate` or `full`;
when a changed script is one the bed half runs on (`BED_SCRIPTS` in the same
file: a script that a bed-half test module or a conftest above one imports,
directly or through other `tests` and `scripts` modules, and the lease and
the reap that every bed lane's recipe runs);
when a changed `tests-leaf` or `tests-structural` module is in the bed half,
that is, it lives under `tests/integration` or any of its tests carries an
`integration` or `embedded` mark (module, class, function and parameter marks
all count, so a module mixing hostless and bed tests is in the bed half); and
when the oracle recorded a reason for the diff (an unreadable `pytestmark` or
mark decorator, no surviving root, a package's test trees gone), the
conservative fallback, printed under the tip as `(bed half: <reason>)`. A
hostless unit-test change therefore does not select `make coverage-bed`.
Neither does a change to any other script: what it can break, the pull
request's CI can see. That includes `scripts/gate_tip.py`, the runner around
the lanes, and the scripts that build the web bundle. A script with a row of
its own (the capture scripts above) still selects that row's bed lane. A
bed test module's tip
runs the whole bed half, not a `make quick` over the module: coarser and
longer, the price of one lane.

The full gate is the commit column of an `escalate` or `full` commit: `make
check-python`, `make check-ts` (together, `make check`), `make docs` and `make
coverage-bed` (or its parts that are not hosted), in that order, plus the diff's bed lanes. The lint, type and
docs checks run first, so that run by hand a lint, type or docs failure costs minutes rather
than the minutes the bed half takes to reach it. The tip never runs the full
gate. Beyond the `escalate`
and `full` classes, the commit column is the full gate when a test module
carries a `stability` or `chaos` mark outside every lane's files, carries a
`pytestmark` (or a mark decorator) the oracle cannot read, or leaves no
surviving root `make quick` could run, and when a `src/otto/` path's test
trees are all gone; each reason is printed above the commands. The roots
`make quick` receives for `src/otto/` packages include integration and e2e
bed trees, which need the lab VMs: run them on the dev VM.

(gate-stability-lanes)=

**Stability lanes and the test-isolation guard (`nox-unit-repeat`).**
A package's bed lane rides every tip whose diff touches the package, beside `make coverage-bed`: `make conformance-bed`
for `src/otto/host/`, and a stability tier for `src/otto/link/`
(`stability-unix`), `src/otto/tunnel/` (`stability-tunnel`) and
`src/otto/console.py` (`stability-embedded`). The stability tiers have two more
areas, the stability test files (the files the `stability-*` Makefile targets
run) and the tunnel-stability tree, which name their lanes in both columns. So a
commit that changes only a src leaf under `src/otto/link/` runs no stability
lane before the tip. A lane that is [hosted](#hosted-lanes) runs in the pull request's `bed` check instead of
on the dev VM. The probe-line cut sweep
(`make stability-cut-sweep`) names its lane in the commit column only, as a
working check. It lives in a tree of its own, `tests/cut_sweep/`, so that no
`tests/unit` run builds its cases only to deselect them (#1399). No tip runs
it; it runs in nightly's `probe-cut-sweep` job, split into four shards
(`CUT_SWEEP_SHARD=i/4`, a round robin over the cases that
`tests/unit/host/test_cut_sweep_shards.py` proves a partition), and once by
hand before a change to it lands. Without `CUT_SWEEP_SHARD` the target runs
every case, about two hours on the dev VM, so pass `LANE_TIMEOUT=9000s` for a
full local pass. Only that target runs the sweep. Its recipe sets
`CUT_SWEEP_SHARD` (to `1/1` when you name no shard), and without that variable
the tree builds none of its cases and its tests skip with a line that names
the target. So a `pytest` run typed by hand cannot start the sweep unless
`CUT_SWEEP_SHARD` is set, whatever its `-m` expression selects, and a
path-less lane does not build the cases only to deselect them. The variable
is the whole switch, so do not leave it exported in your shell after you
reproduce one shard: every later `pytest` run that reaches `tests/cut_sweep`
and whose `-m` selects `stability` tests would run that shard. Whichever area
selects it, a
stability lane runs **once**: `make stability-<tier> COUNT=1`, and for the tunnel
tier, whose tests loop internally, `make stability-tunnel COUNT=1 CYCLES=2`, its
smoke depth. It never runs at the Makefile's soak count or depth, and a diff
outside those areas runs no stability lane at all, unless it changes what the
[hosted lanes](#hosted-lanes) run on. Outside the gate, nightly CI
soaks `stability-unit` at `COUNT=100` on every Python, and `make release-campaign`
runs `make stability COUNT=1` in each release: a single pass of the unit, unix and
embedded tiers, and the tunnel tier at its full depth (`CYCLES` 5). A
`stability-unix` soak (`COUNT=10`), an embedded one (`COUNT=5`) and a tunnel one at its full
depth run in [nightly's bed lanes](#the-nightlys-bed-lanes) on GitHub. So a regression that only
a soak shows is found at nightly, and for tunnel at release as well; never at the commit. The
test-isolation guard is never a local lane, and since #795 not a PR check either:
nightly's `unit-repeat` job runs the same session once a night.
At about an hour it was CI's longest job by a factor of two and set every
PR's wall clock, while the leak classes it was built for are restored per
test by the root conftest or purged by their fixtures; what it still catches
is the class nobody has named yet. Nightly splits it into four shards of whole
files (`--unit-repeat-shard=i/4`, a round robin over the sorted files of
`tests/unit` that `tests/unit/test_unit_repeat_shards.py` proves a partition
of), because one job ran past its two-hour bound as the tree grew (#1442). A
shard still runs each of its files twice in one process, so it sees a leak
into a later test of the same file or of a later file in the same shard, but
not one into a file another shard runs. The target stays for running it by
hand; without `--unit-repeat-shard` it runs every file. To rerun one red
nightly shard, pass its spec through nox:
`uv run nox -s tests_unit_repeat -- --unit-repeat-shard=2/4`.

Some test trees are a lane's own and are never handed to `quick`. Both `quick`
legs deselect the items of `tests/conformance/` (`make conformance`; the
bed-opener witness runs only under `make conformance-bed`), `tests/busybox/`,
the tunnel-stability tree and the chaos tree by marker (`conformance`,
`busybox`, `stability`), and browser modules, which route to `make dashboard`
by their `browser` mark, by `not browser`. `tests/integration/busybox_bed/` is
different: its items carry only `integration`, which `quick` and `make coverage`
do not exclude, so its row (`make coverage-unix` at the commit) is what keeps
it out of `quick`; at the tip it names nothing, because `make coverage-bed`
runs its `integration`-marked items. A lane row names the lanes in both
columns, even when the column is the full gate, because `make coverage`
excludes those tiers, and at the tip only its bed lanes survive; a conftest or helper inside one of those trees keeps its
own class (a conftest escalates) and adds the tree's lanes as well. A *mixed* file (a stability file that also holds
unmarked tests) runs its lane for the marked tests and `quick` over its
package for the rest, when there is a rest. A module carrying `kmodcov`,
`browser` or `busybox` runs that lane wherever it lives; a hostless module
inside the dashboard tree is a plain leaf and runs under `quick` like any other.

`tests/unit/scripts/test_gate_scope.py` keeps this honest: every tracked path has
a row, and an oracle census proves that every item pytest collects in every
test module, changed alone, is selected by a lane the oracle emits.

(gate-interrupt)=

The bed lanes take [the bed lease](#bed-lease), so a second landing's gate on the same cell waits (`BED_LEASE_WAIT`) or fails fast naming the first ([`make gate-tip` only while a bed lane runs](#the-landings-gate-is-stamped)). A gate you interrupt (Ctrl-C, or a SIGTERM to `scripts/gate_tip.py` itself) waits for the lane it was running to stop, then, when it holds the lease, reaps the bed and releases the lease itself; a second Ctrl-C kills the lane outright, and the gate reaps and releases the same way once the lane's processes are gone, or, when some outlive the kill, keeps the lease, names them and tells you to run `make bed-reap` once they are ([the bed reap](#bed-reap)).

A stamp is keyed by the committed tree, so a rebase or an amend that keeps the
tree (a reworded message, commits squashed on the branch) keeps the stamps:
`make gate-tip` on the new head finds every lane stamped and re-posts the
`local-gate` status for the new sha in seconds. A rebase onto a `main` that
moved changes the tree, and a
**bed** lane's stamp is **carried** to the new tree when all four hold:

1. `main` advanced from the base the stamp was written on.
2. Replaying the landing's patch onto the new base, as a rebase does, gives
   exactly the new tree (an amended patch, a whitespace-only amendment, or
   the same edit moved elsewhere gives another tree and refuses).
3. No red marker for the lane exists on the same patch, on any base behind
   the new one; a marker whose base cannot be placed or whose patch cannot be
   replayed refuses the carry, and a marker written before bases were
   recorded blocks only its own tree. A marker keeps the patch it went red on
   beside it (`<marker>.patch`), so it still replays once its tree is pruned;
   one without that file replays from its tree while git holds it.
4. `main`'s delta, the old base to the new one, has no bed lane by `make
   gate-scope`'s judgement, as if that delta were a landing; a plan that
   cannot be computed counts as having one. A hosted or suspended bed lane
   still counts (see "Hosted lanes" below).

Only the runner (`make gate-tip`)
carries: it writes the carried stamp, with the tree it came from recorded as
`promoted_from`, and prints `already stamped (promoted from <tree>: the
patch replays onto <new base>, main's delta <old base>..<new base> has no
bed lane)`. When no candidate carries, the runner prints `no carry: <reason>`,
the first condition the newest candidate tried failed, and the lane runs.
`--dry-run` previews a carry as `would carry (promoted from <tree>)`. The pre-push hook and `make
gate-status` never carry; they see the stamp the runner wrote, exactly.
`--timings` lists it as `promoted` ([What a gate costs](#what-a-gate-costs)).

The carry has one known false miss: a `main` edit inside the three context
lines of one of the landing's hunks, which the rebase merged cleanly, replays
to another tree and the bed lane runs again. That errs on the safe side. The
trust argument is the behind-`main` gap above, accepted one step earlier: a
rebase-merge already lands a tree no gate ran on and CI on `main` catches it,
and a carry reuses a bed run only when `main`'s delta would itself have
landed without one. CI on `main` covers its own selections; a bed-only
interaction between the landing and a bed-free delta is an accepted,
unvalidated gap until #801 gates the merge result. Either way, run `make
gate-status` after the push: the status belongs to a sha, and the old head's
does not carry over.

(the-parts-of-coverage-bed)=

### The parts of `coverage-bed`

The bed half of `make coverage`'s selection has three parts, each a lane with its
own lease, reap and stamp, so a bed that has only some of the lab's hosts can run the
part that fits it. While no part is held back the tip runs `make coverage-bed`, the whole
selection in one go, because that is faster than the three parts one after another.

**When the tip runs the parts instead.** `LANE_PARTS` in `scripts/gate_scope.py` lists
the lanes that have parts. Once one part of a lane is [hosted](#hosted-lanes) or
suspended, the tip names all the parts of that lane in place of the whole, and the
parts that are not held back run on the local bed. A lane suspended as a whole stays whole.
Today all three parts are hosted.

| Part | Selects | Needs | Lease |
|---|---|---|---|
| `make coverage-bed-unix` | the bed half without `embedded`, `bed_guests` and `bed_modules` | `test1` to `test3` | takes a `BED_LABS` view that holds `unix` (`unix`, `unix,embedded`); refuses one without it ([the bed lease](#bed-lease)) |
| `make coverage-bed-modules` | the items marked `bed_modules`: they load or unload a kernel module on a host | the two module guests, `ubumod1-qemu` behind `test1` and `ubumod2-qemu` behind `test2`, which the lane starts (`make module-guests`) | takes the lab the module hosts' definition names (`tests/_fixtures/module_hosts.py`): `modules`, on every bed; refuses a view that does not hold it |
| `make coverage-bed-guests` | the items marked `embedded` or `bed_guests`: they reach a guest outside the unix lab (the Zephyr boards, the BusyBox guests, `test4`, `ubu2404`) | `test1` to `test4`, the Zephyr boards, the BusyBox guests and `ubu2404` | takes a `BED_LABS` view that holds `unix`, `busybox`, `embedded` and `chaos`; refuses one missing any of them |

The three are disjoint and add up to the bed half, counted per leg (the parallel
leg, and the `serial_timing` twin run with `-n0`). `tests/unit/test_lane_invariants.py`
holds that over a real collection. The modules part has no `serial_timing` twin,
since no module test carries that mark, and the same file fails the day one does.

A new bed test needs no mark unless it reaches a guest or loads a module. When it does,
put `@pytest.mark.bed_guests` or `@pytest.mark.bed_modules` on it (or on its
module's `pytestmark`). A guard in the root conftest (`tests/_fixtures/bed_parts.py`)
refuses the collection, naming the test, in five cases:

- a test that names a host outside the unix lab, in its parameters, its xdist group, its
  function, a fixture it uses or a `tests/` function those call by name, without a guest mark;
- a test that carries the marks of two parts;
- a test, whatever its marks, that names a guest in none of the labs the guests part reserves
  (`GUESTS_LABS` in the Makefile). Today those are the old-kernel guests: mark such a test
  `kmodcov`, which takes it out of `coverage-bed`;
- a test without `bed_modules` that calls `insmod`, `rmmod`, `modprobe`, `.load(` or `.insmod(`, or installs a `kmod`
  product, in the same places;
- a bed test file that writes a guest name or such a command anywhere outside a docstring (a
  mapping, an f-string, a class attribute, a method, `kind="kmod"`, `{"kind": "kmod"}`) while
  none of its bed tests carries the matching mark, or that writes a guest outside `GUESTS_LABS`,
  whatever its marks. The refusal names the string and its line.
  Only a run that collects whole files on purpose judges this case: `--collect-only` with no
  node id and no `--lf` or `--ff`, as `make collect-check` does in CI's `lint-python`.

Modules load only in [the module guests](#the-module-guests): match `ubumod[12]-qemu` or take the
hosts from `tests/_fixtures/module_hosts.py`. A file that also names `test1` to `test4` in its code
is refused all the same, unless it is on the list. A file that loads elsewhere on purpose goes on
`LOADS_ELSEWHERE` in `tests/unit/test_module_destinations.py`, with its reason.

The collection guard does not read a guest that only a conftest's autouse fixture reaches, a guest or a module
command that only a shared helper's constant holds, a wrong test in a file that already has the
mark, a lab chosen by name, a `kmod` product declared in a settings file, a name built at run
time, a guest outside `GUESTS_LABS` that only a helper module without bed tests writes, or code
outside `tests/`. Such a test passes on the full bed and fails on a smaller one,
where it shows. A misplaced test fails the collection of a run that runs in one process or only
collects (`make collect-check` does, over the whole tree); under xdist it fails at setup with
the message, even when `-m` deselected it, because an exception raised at collection in a
worker would crash the controller and hide the message.

A part has its own stamp key, so a stamp or a red marker made for the whole lane
does not count for a part: a branch rebased onto the change that hosts a first part
runs the other parts of that lane once more.

(the-parts-of-conformance-bed)=

### The parts of `conformance-bed`

The host-contract conformance suite against the real bed has three parts.
`make conformance-bed-unix` and `make conformance-bed-guests` ask the hosts, each a lane with its
own lease, reap and stamp. `make conformance-results` has no bed: it judges what the two left
behind. All three run on GitHub, for a pull request and for a release, so the tip runs none of
them here. `make conformance-bed` is one run of the whole selection on the local bed, judged the
same way.

A part is a division of the suite's items by the host they reach, not by a marker
(`OTTO_CONFORMANCE_PART`, set by each target itself, which also sets
`OTTO_CONFORMANCE_CELLS=all`: a caller's value cannot narrow it). The draw and each
contract's domain decide which items exist, as in a whole run; then each item is
placed once, by one function (`part_of_item` in `tests/conformance/conftest.py`):

| Item | Part |
|---|---|
| a cell | the part of the cell's element: `unix` for a host of the lab file's `unix` lab (`test1`, `test2`, `test3`), `guests` for every other (`ubu2404` too). `test4` has no cell: it is only the hop of the Zephyr guests and of `ubu2404` (`HOPS_ONLY` in `tests/conformance/_bed.py`) |
| a leg of a cell (proxied, chained, own-credential) | its base cell's |
| a container cell, and the cell of the ftp server confined to one directory | its parent's: `alpine320-on-test3` and `centos7-on-test1` are `unix` |
| a netcat contract cell | the part of the element it names |
| the BusyBox opener witness | `guests` (it carries `bed_guests`) |
| an item with no cell (a pure control, the test2 opener witness) | `unix` |

The unix part takes a `BED_LABS` view that holds `unix`; the guests part takes one that
holds `unix`, `busybox`, `embedded` and `chaos`. The two are disjoint and add up to the whole selection, in its order
(`tests/unit/test_conformance_bed.py` holds that over real collections).

**What a run leaves, and how it is judged.** Every item on a route, the controls too, leaves one
record: what happened in its body, in its frame check, and in its setup and clean-up. The judge
(`scripts/conformance_results.py`) knows without a run which items are owed, and what
`tests/conformance/expected.toml` says of each. Each netcat check leaves a record too. What it
should find is the host's row in `tests/conformance/_nc_rungs.py`, from which the
{doc}`netcat compatibility page <cli/host/netcat-compatibility>` is made. The controls of the
netcat checks leave none: a failed one turns its job red. No item may skip on the bed: a skipped
one is an error there. A module that skips as a whole has no items, and the judge misses their
records. The results are green when:

- there is exactly one record of each owed item, all of one run per directory;
- each part of an item did what the file says: a known failure failed, what is refused was
  refused, and everything else worked;
- the job of each half was green.

A known failure that stops failing is a difference too: change or delete its entry. So is an item
that nobody ran, whatever pytest said.

On GitHub the judge takes the last green attempt of each half, so one half can be rerun by
itself, and the results are an artifact of the run
(`conformance-results-copy<n>-attempt<n>-<status>`), with a table in the job's summary. A release
carries the artifact of the commit that it was made from ([the release process](release_process.md)). No measured result is
committed.

**Accepting a change.** A change of behaviour that is wanted is an edit of
`tests/conformance/expected.toml` in the same pull request. Where a host of the bed has gained or
lost a netcat or a tool, edit its row in `tests/conformance/_nc_rungs.py` and run
`make netcat-compatibility`. A netcat check cannot be a known failure: where the tool is there and
the check fails, fix the cause, or give the table a state for it. What makes a promise weaker also
needs a line in a commit message: {ref}`When a promise gets weaker <when-a-promise-gets-weaker>`.

**What no guard reads.** An item with no cell goes to the unix part. Nothing refuses a
new one that reaches a guest and lacks `bed_guests`: the shared guard of the parts of
`coverage-bed` (`tests/_fixtures/bed_parts.py`) reads only the `integration` and
`embedded` tiers, which these items carry neither of. Mark such an item
`bed_guests(element="<the guest>")`: the name also gives it its copy of the guest and its locks.

A part has its own stamp key, as the parts of `coverage-bed` do.

(what-main-runs-after-a-landing)=

### What main runs after a landing

The CI run of a push to `main` runs every job, except when the pull request that landed has
already tested exactly the same code. Then every job after `gate-admission` is skipped, the run is
green, and its summary links the pull request's run.

"Exactly the same" is all of these. When one does not hold, or GitHub does not answer, everything
runs:

- The branch was up to date: it held the commit `main` was at before the landing, and its files are
  the ones that landed.
- The newest CI run of the pull request before it landed is green. An older green run does not count
  when a newer one is red, cancelled or still going.
- The last release was tagged before that run started: the import budget is measured against it.
- The version that landed is already tagged. A release is tagged right after it lands, and that tag
  changes what the docs job builds.
- No bed lane has [a local result](#hosted-lanes) on the branch, since `main` accepts only GitHub's.

`gate-admission` works this out from git and GitHub's records (`scripts/tested_tree.py`); nothing
the pull request's run says about itself counts. So a branch that is rebased on `main` before its
last CI run saves the second run. `make release` accepts a run that skipped its jobs by asking the
same question again and judging the pull request's run.

A run on `main` that is started again never skips. That is also the way to get a full run of a
landing that skipped. A skipped run saves no caches for later pull requests; the nightly and the next
full run do.

(when-main-goes-red)=

### When main goes red

A landing that breaks `main` turns every open pull request red with it,
because each pull request's CI tests its merge with `main`. Nobody else can
land until it is out, so the first question is never "what is the fix"; it is
"does this landing come out".

The record is the issue CI files by itself (`CI failed on main: <jobs>`). It
names the failing jobs and tests, and for each failing test file it says
whether the landing's diff holds that file (`scripts/ci_failure_report.py`
writes it, for nightly too; a nightly's issue lists the commits since the last
green nightly and attributes nothing, because several landings may sit in
between). Work from it:

1. **The failure is in the landing's diff** (the failing test, or the code it
   tests, was added or changed by the landing). The landing's author opens a
   revert pull request at once: `git revert` of the landing's commits, newest
   first, on a branch, gated and pushed like any other pull request. The
   maintainer lands it. The fix is then made on a branch and lands again
   through the normal flow, with nobody waiting on it.
2. **The failure is not in the landing's diff.** First look at the runs
   before this one: `main`'s CI runs can overlap, so landing A may break
   `main` while landing B, landed after it, goes red first. If an earlier
   landing's run on `main` is red, or still going, the failure may be that
   landing's, and its author is asked under case 1; the issue attributes
   only the failed run's own push range, never the landings before it. When
   every earlier run is green, this is an older test that fails only
   sometimes, and the landing was only the run it failed on.
   `main` is not reverted: a revert would remove work that broke nothing and
   leave the test as it is. Whoever takes the issue finds why the test fails
   and fixes that cause, with the failing run linked from the fix. A retry, a
   softened assertion and a skip are not fixes, and neither is re-running the
   job until it passes: the issue stays open until the cause is fixed.
3. **The issue cannot say** (a job that failed with no test named: a lint, the
   docs build, a timeout). Read the job's log and decide between 1 and 2 by
   the same question: did the landing's diff add or change what failed?

If the job fails only because a `Conformance-loss:` line is stale, `main` moved between the pull
request's last run and the landing in a way that changed the losses, and no test broke: nothing is
reverted, and the issue is closed once someone has read the losses that the job printed and found
them right.

Nothing reverts `main` automatically: a tool cannot tell case 1 from case 2,
and reverting on case 2 costs a landing and fixes nothing.

Case 2 is what [the changed-test repeat](#the-changed-test-repeat) exists to
prevent: it runs a new or changed test many times on its own pull request,
so that it fails there and not later, on someone else's landing.

### Hotfix

A hotfix is a pull request like any other; only its checks are skipped. It is
for extreme cases: `main` is broken for users or a release is wedged, and the
gate or CI cannot be made green in the time the fix can wait.

1. Push the branch with `git push --no-verify` (the hook's escape hatch) and
   open the pull request with `hotfix:` at the start of its title and the
   `hotfix` label.
2. The maintainer merges it with the button's "merge without waiting for
   requirements" option, which `main`'s ruleset grants the repository's
   admin role for a pull request and for nothing else (the repository's
   merge settings still make it a rebase-merge). GitHub records every bypass
   in the ruleset's rule insights, which is where the skips are counted, and
   `gh pr list --label hotfix --state merged` lists them. The push to `main`
   then runs CI as any landing does, and a red run files the "CI failed on
   main" issue.
3. Afterwards, run the ordinary gate on `main`'s tip (`make gate-tip
   BASE=<the hotfix's base>` on a branch at that tip) to learn whether the bed
   lanes pass on the hotfixed tree; the status it would post is
   informational, since the ruleset judges pull-request heads. The follow-up
   that makes the checks green lands through the normal flow. `make
   release`'s pending record requires green CI on the tip it starts from, so a
   hotfix that leaves `main` red blocks releases until that follow-up lands.

### The landing's gate is stamped

`make gate-tip` is how a branch earns its `local-gate` status. It fetches
`origin`'s `main` (`BASE=` names another base), asks the oracle for the tip
list over `merge-base(main, HEAD)..HEAD` (what `make gate-scope` prints), runs
every **stamped** lane on it in order, and on green writes a stamp for that
lane, keyed by the committed tree. A lane that already has a stamp for this
tree is skipped, so a re-run after a red lane repeats only what is missing. A
lane that goes red writes a red marker where its stamp would be. Until the
lane passes on that tree, nothing counts for it there, not even a stamp
promoted from another tree. `make gate-tip` deletes only evidence that cannot
still be true: before a lane runs, a corrupt or misnamed file at that lane's
path for the gated tree, that lane's stamps for trees git no longer holds, and
its red markers without a base on such trees. A red marker with a base stays
when its tree is pruned: it is evidence against the patch, which its
`.patch` file still replays. Every other stamp stays, whichever worktree wrote it, so two
worktrees can gate at once and you can gate a second landing before you push
the first. A lock on `otto-gate-stamps/.lock` keeps two runs from
interleaving their writes, and the pre-push check holds it shared while it
reads, so it judges one state of the store and never sees a write half done.
Only the bed lanes that are neither hosted nor suspended are stamped (the static lanes
and the vocabulary guard are CI's, and make targets for working checks). A tip with no
stamped lane runs nothing here. It skips the one **live** lane, `make check-breaking`: it depends
on the pushed range and the push runs it (`.githooks/pre-push`), so a stamp
for it would certify the wrong thing. `make coverage-bed` (or its parts that are not hosted)
is the suite lane of every `BED_REACH` tip, a pass/fail lane; `make
coverage` is never a tip lane. `uv run python scripts/gate_tip.py --dry-run`
lists the lanes without running them and `--force` re-runs lanes that are
already stamped. Every run ends with a timing table, and each stamp records
what its lane cost: see [What a gate costs](#what-a-gate-costs).

**Suspended lanes.** The owner can hold a lane back without touching the
oracle: `SUSPENDED_LANES` in `scripts/gate_scope.py` maps a lane key to its
reason, and that table is the one place that decides. The oracle still names
the lane (so `make gate-scope` and the census keep saying what a change
reaches, with the reason beside it), but the plan lists it under `suspended`
rather than `stamped`: `make gate-tip` prints it and runs nothing, writes no
stamp, the pre-push check demands none, and the `local-gate` digest omits it.
Today it holds `make chaos` and `make chaos-embedded`: they took most of a
gate's time, and [the nightly](#the-nightlys-bed-lanes) runs both on GitHub.
No pull request runs them, so what breaks one shows the next morning, and is
fixed forward. After a change to the chaos tests or to how otto reboots,
interrupts or cleans up, run them by hand, on the local bed or on GitHub
([Starting lanes by hand](#starting-lanes-by-hand)).

(hosted-lanes)=
**Hosted lanes.** `HOSTED_LANES` in `scripts/gate_scope.py` maps a lane key
to the CI job that runs it on a GitHub-hosted runner. Like a suspended lane,
the plan lists it under `hosted` rather than `stamped`: `make gate-tip` and
`make gate-scope` print it with its job, `make gate-tip` does not run it, and
the push check demands no stamp. The lease is taken per stamped bed lane that
actually runs, so a hosted lane never takes it by default (a lane asked for with `LOCAL_LANES`
takes it, see "Local evidence"). `Plan.reaches_bed` asks
whether the oracle named any bed lane at all; a hosted or suspended lane
counts. A carried stamp asks that, so a change that reaches the bed is never
carried across, whoever runs its lanes.

Today the table names `coverage-bed-unix`, `conformance-bed-unix`, `conformance-bed-guests`,
`coverage-bed-guests`, `coverage-bed-modules`, `stability-unix`, `stability-embedded`, `stability-tunnel`
and `docs-captures-check`. A lane joins it after 30 green runs in a row on fresh runners, a break on
purpose that turns it red, and a run whose every test has the outcome a local run of the same
tree has. "By case" below says when one leaves.

A range that touches what those lanes run on (`bed.yml`, its actions, `scripts/bed/` and what they call:
`HOSTED_RUN_FILES` in `scripts/gate_scope.py`) needs all of them.

Three jobs of `ci.yml` run and judge the hosted lanes. `bed-scope` needs `budget-scope` and takes
the range from it. Its workspace is the trusted commit, checked out before uv is set up: uv runs a
`.venv/bin/python` it finds in the working directory, so the head's tree is never the workspace
of a job that judges. The trusted commit is the main commit the run was merged with (the first parent of the merge
commit GitHub made for the run, which is also the main commit of the tree `bed.yml`'s own run
checks out; on a push, the commit before it), not the merge base and not `base.sha`, which can be
older than main. A run whose `github.sha` is no merge of the head is red. The
range stays merge base..head. The head is a worktree under the runner's temp directory that only
the head's own answer runs from. It asks the trusted commit's `scripts/bed/hosted.py` which hosted
lanes the range reaches, first and alone, and stores the answer; only then does the head's
`hosted.py` answer the same question. The lanes that still have to run are the union of the two
answers, and a change therefore cannot drop its own requirement by emptying `HOSTED_LANES` or
editing the verdict. A branch older than a lane's move is held to main's list: the lane runs on
GitHub although the branch was gated locally before the move, because the merged tree's `bed.yml`
leaves that lane out of its own run. A trusted commit with no `hosted.py` is red: nothing else may
judge. A head that has no `hosted.py` while its merge base has none either (a branch older
than the file) gives an empty answer and the trusted commit's list stands; a head that deleted the
file its merge base had is red. `bed-lanes` calls `bed.yml` for
the lanes that have no green evidence yet (see "Local evidence" below). `bed` always
runs, because GitHub counts a skipped job as passed. On a runner of its own, with the trusted
commit as its workspace, it takes the two stored lists, joins them with the trusted copy and judges
the run's jobs with it. The head's code can disturb what comes after it in `bed-scope`, so the list
of lanes to start is a plan and never a verdict: a needed lane it leaves out has no job, which is red
without green local evidence. `bed` is red unless `gate-admission`,
`budget-scope` and `bed-scope` succeeded, and for each needed lane when a job of the lane failed
or timed out, or when none passed and no green evidence stands in. An empty list is green: the
change needs no hosted lane. A lane's jobs are `<lane> (copy <n>)`, and one failed copy makes
the lane red. The verdict is also written to the run's summary.

**Local evidence.** Normally you do nothing: GitHub runs a hosted lane on its own. Use a local
run when GitHub cannot (an outage), or when you already ran the lane here and want that run to
count for the exact tree:

```console
$ make gate-tip LOCAL_LANES="make stability-tunnel COUNT=1 CYCLES=2;make coverage-bed-unix"
```

`make gate-scope` prints the key of a hosted lane to copy; a key that is not hosted is refused
("not a hosted lane"). Each value, separated by `;`, must be the
key of a hosted lane exactly, or a whole lane (`LANE_PARTS`: `make coverage-bed`,
`make conformance-bed`) as shorthand for its HOSTED parts: each of those runs, is stamped and is
posted under its own key (the other parts are the plan's own business), so every part keeps its own
checks. A whole lane with no hosted part, and anything else, is refused before a lane runs. The
variable counts only from the command line, as `BASE` does. The text is only compared: the line that
runs is the table's key. Such a lane takes the bed lease, runs after the plan's own lanes and is
stamped like any bed lane. Only a real run on this exact tree counts: a stamp carried or promoted from
another tree is refused as evidence and the lane runs. The conformance lanes of the bed
(`GITHUB_ONLY` in `scripts/bed/hosted.py`) take no local result, green or red: what they
measured is judged from GitHub's own run, so when one did not pass, re-run its job. A lane the plan does not name is said and not
run.

Each lane then gets one commit status named `bed-local/<lane>`, with the description
`v1 tree=<40 hex> lane=<12 hex> at=<when the run ended, UTC>`. Evidence is per lane key, exactly: a
lane's evidence is the statuses of its own context, and no other lane's result stands in for it.
`make gate-tip`, with or without `LOCAL_LANES`, and `make gate-status` post, through one path, the
stamp store's current result of this tree for every hosted lane the plan names or `LOCAL_LANES` asked
for (a green run posts `success`, a red one `failure`), so that an older result on GitHub never
outlives a newer one in the store. One rule covers both commands: when the store's current result
of any hosted lane they speak for is red, they exit non-zero and say, per lane, that it is red
here, whether GitHub got it, and that a `bed` check that is already green stays green until its
job is re-run (`gh run rerun --job <id of the bed job>`). A refused green is only said, and the lane
then runs on GitHub. `make gate-status LOCAL_LANES="..."` takes the same value as `make gate-tip`
and publishes those lanes too.
`scripts/local_gate_status.py` is the one writer and reader. The `local-gate` status does not
change and never waits for these.

A red local lane makes `make gate-tip` exit 1 (so `make land` stops), after `local-gate` went out as
usual: the plan's own lanes alone decide it, and the run says so in one line. The lanes of
`LOCAL_LANES` are not run at all when a lane of the plan is red.

On a pull request, `bed-scope` and `bed` each read every status of the head commit, for the head's
tree id as git gives it to each of them; what `bed` reads, with the trusted copy of `hosted.py` on
its own runner, decides. For a lane, the latest run
among its own statuses decides, by `at`; at the same second a failure wins. A lane stands in
without a job when that run is `success`. An attestation (the same state and `at`) is one however
often it is posted, and it counts from its earliest post. A status of another tree or another
lane's digest, or one that does not parse, counts as none; so does a success with no readable `at`
or whose `at` is later than its earliest post (a run cannot end after GitHub heard of it), while a
failure without a readable `at` stays a failure. A read GitHub refuses is red, never "no evidence".
The verdict on a push to `main` reads no status: every needed lane runs there, unless
[the pull request tested exactly this](#what-main-runs-after-a-landing). The statuses cannot tell a
clock that runs behind, or a first post long after the run, from the truth, so keep the clock of the
machine right and post at once (`make gate-status`). A red on either side is never hidden by the other: a
failed job is red whatever the evidence says, and a red local run is red whatever the job did.

A red `bed` check names each lane and says why. By case:

- A lane failed on GitHub: read its log, fix the cause and push. A rerun of a hosted lane names
  its cause on the issue; a lane that fails twice with no cause found in 30 days comes out of
  `HOSTED_LANES`.
- A failure that looks unrelated to the change: "Re-run failed jobs" re-runs the lane and `bed`,
  but the cause of a test that fails only sometimes is found and fixed. Report it as an issue,
  and never re-run until green.
- A local red that a later local green superseded: post the green with `make gate-status`, then
  re-run the `bed` job alone (`gh run rerun --job <id of the bed job>`). A job that failed on
  GitHub stays red whatever the evidence says, and "Re-run failed jobs" keeps `bed-scope`'s
  old list, so after an outage re-run all the jobs of the run instead.
- `bed` says that `budget-scope` failed: read that job's log. If it says `github.sha` is not a
  merge whose second parent is the head, push again.

A failed cache fill on `main` opens no issue; pull requests then fill their caches for
themselves.

A hosted lane's key cannot be renamed or retired in one pull request: the trusted commit still
asks for the old key and the head's table refuses it, so the called run is red. Take the mark off
in one landing, change the lane in the next, and mark it again in a third.

A push to `main` that [does not skip its jobs](#what-main-runs-after-a-landing) runs the same three
over the landing's range. A pull request can still
edit the workflows themselves, `ci.yml` and `bed.yml`, and what a lane runs: its Makefile
target, `scripts/bed/` (the runner's bring-up, and `hosted.py`'s `_record`, which names the
command a job runs). The jobs guarantee that a change cannot drop its own requirement, not that
the lane tests anything, so the guard for such a change is the owner's approval, not these jobs.

`make gate-tip` takes [the bed lease](#bed-lease) itself, immediately before
the first bed lane that will actually run, keeps it through the last, and
releases it before anything is posted. A tip with no bed lane, or one whose
bed lanes are all stamped already, takes no lease and goes green while
another landing holds the bed; `--dry-run` takes none either.

**The `local-gate` status.** On green, `make gate-tip` posts a commit status
named `local-gate` on `HEAD`; `make gate-status` posts it for a tree gated
earlier (`scripts/local_gate_status.py` is its one writer and reader). Its
description, `v1 tree=<40 hex> base=<40 hex> lanes=<12 hex>`, is 113
characters (GitHub caps a description at 140) and binds the committed tree
that was gated, the merge base the tip was planned over, and a digest of the
plan's stamped lane keys. CI's `gate-admission` checks out the pull
request's head and plans the tip over `merge-base(base, head)..head` with the
head's own oracle. It lets CI start at once when Dependabot opened the pull request or the plan stamps no lane (the
head's code decides only whether CI starts; [the stamp workflow](#dependency-updates) decides
whether a Dependabot pull request is Dependabot's alone, and GitHub posts `local-gate` for a
head that needs none once CI is green);
otherwise it waits up to five minutes for a `local-gate` success
whose tree, base and lane digest match, and a missing or mismatched status
fails it. A post is re-checked under the stamp store's
exclusive lock, refused unless every stamped lane is green for the tree, so
a status never outruns its evidence. A tip with no stamped lane posts its status all the same
(the author of a change to the lane tables may need it) and says in one last line that no
local gate was needed. `make gate-tip` exits 0 on a
green gate whose post did not land (the gate passed, and the run says
`local-gate not posted: <why>`); `make gate-status` exits 1, since posting was
its job. A hosted lane that is red here (its own `bed-local` status, see "Local evidence") makes
both commands exit non-zero, but a `local-gate` posted for the plan's own lanes stands beside it:
`make gate-tip` and `make gate-status` post it first and then exit 1, and `make gate-tip`
says `local-gate does not depend on it`. Only a red lane of the plan itself keeps it from being
posted. When a lane goes red on a tree whose `HEAD` already carries a
`local-gate` success, `make gate-tip` posts a failure over it, so the remote
evidence follows the red marker. The failure path looks at `HEAD`'s sha
only: a success posted on another sha of the same tree (a message amended
after `make gate-status`) is not flipped, though the red marker still
refuses the hook and `make gate-status` for that tree.

Stamps live under `<git common dir>/otto-gate-stamps/<tree>/`, so every
worktree of the clone shares them. They are keyed by the tree hash and not the
commit because the tree is what an amend, a squash on the branch or a rebase
that changes nothing inherits, so the gate you ran stays valid for it. The
PR's CI and the `local-gate` status are per sha, though: push the final head,
then `make gate-status`, and the head that lands is the one they are green on. A stamp is a committed-tree contract: a dirty
tracked tree, or an untracked file the lanes would import, is refused, and so
is any command-line variable other than `BASE=`, `LOCAL_LANES=` and the release's own knobs,
`BUMP=` and `NEW_VERSION=` (the Makefile's
`RELEASE_VARIABLES`, which the release's nested `make gate-tip`
inherits); `make gate-tip X=...` is refused. `BASE=` is the one control a
landing passes, and `LOCAL_LANES=` asks for more lanes, never fewer. The runner clears the environment, too: `PYTEST_ADDOPTS`, `MAKEFLAGS`, `MFLAGS`, an
environment `BASE`, `BED_LABS` and `CONFORMANCE_CELLS` (a sample is not the lane) are
cleared before a lane runs. Everything else in your environment reaches the lanes
undetected, and you are trusted on it as on intermediate commits.

No lane in a landing's gate writes a tracked file by design: `kmodcov` verifies against the committed matrix, and the release's matrix stage is the only writer (`make release-kmodcov-matrix`). A lane can still leave tracked dirt by accident (`coverage-bed` reaches the dashboard's dist rule, whose `make web` regenerates the tracked `web/src/api/*.gen.ts`; types that drifted from the API leave them changed, as would a rewritten matrix). Such a lane is not stamped: the runner names the dirty paths and refuses to stamp it, so commit the regenerated files (or find what rewrote them) and gate again.

A release's own commits add no lane. `make release` re-dates the kernel
module matrix and bumps the version in `pyproject.toml` and `uv.lock` after its
test stages have passed on the tree before them, so those edits cannot change
a test's outcome. The oracle recognises each one by its content, never by path
alone (`RELEASE_OWNED` in `scripts/gate_scope.py`):

- `pyproject.toml` must be the base file with exactly bump-my-version's
  replacement applied (`version = "OLD"` to `version = "NEW"`, which also
  moves `current_version`).
- `uv.lock` may move only otto-sh's own `version` line.
- The matrix may change only its `as_of` dates, each still a date.

Such a change is classed `none` and adds no lane, so a release branch made of
nothing else needs only `make check-breaking`, and its `make gate-tip` runs no lane. Any other edit to these files, such as a
dependency, a tool setting or a changed verdict, is classified as before: a
matrix whose verdicts improved is a `tests-leaf` change, which stamps no lane either unless a changed
module is in the bed half.

The exemption covers only those files. The release starts from `main`'s tip
exactly (`make release-preflight` refuses anything else), so no other commit
rides its range.

When the pre-push hook finds a stamped lane without a satisfying stamp it
refuses and says which, as in:

```text
gate-tip: refusing refs/heads/ssh-retry (3f9a1c2d4e5b) — its gate is not stamped on tree 7b0c91ae2d44 (range 9e1d4b7a0c33..3f9a1c2d4e5b):
  make kmodcov: no stamp
run: make gate-tip   (on commit 3f9a1c2d4e5b), then push again.
git push --no-verify skips this check; the local-gate status then stays absent and gate-admission holds the pull request's CI.
```

Each lane's reason is one of `no stamp`, `the lane went red on this tree (…)`, `unreadable stamp`, `command mismatch (…)`, `stamped for tree …, which differs from the tip's (…)` or `stamped for a different path list (…)`; the last is the moved-`main` case below. `make gate-status` refuses with the same lines, `gate-status: refusing HEAD …`.

The check fetches the remote's `main` and recomputes the tip list over the
range the push really carries, so a `main` that moved after your gate
(someone else landed) can make the list longer than the one you stamped.
`make gate-tip` fetches the same `main`, so the remedy is to run it again.

There are two ways out of a refusal: stamp the tip, or `git push --no-verify`.
The second is honest about what it skips: `make gate-status` posts no
`local-gate` status for an unstamped tip, so the pull request's
`gate-admission` fails and holds its CI (when the plan stamps a lane), and the pull
request cannot land without [the hotfix](#hotfix)'s bypass. (The
test-isolation guard is not on that list: nightly's `unit-repeat` job runs it.)

A release does not use these stamps: it always runs its own tests, and
what ties them to its commit is the commit itself (`release-preflight` refuses
a checkout that differs from it; see [the release
process](release_process.md)).

## Keeping your branch up to date

Always rebase, never merge, so history stays linear:

```bash
git checkout main
git pull --rebase

git checkout <your-branch>
git rebase main
```

A merge also costs a mark. The checker judges a merge commit against its
**first parent**, your branch. Merging `main` after a marked removal landed
there removes that name again, relative to your branch, so the merge commit
needs its own `!` or `BREAKING CHANGE:` footer. A rebase replays your commits
on top of `main`, so the question never arises.

Resolve conflicts commit by commit during the rebase
(`git add <file>` then `git rebase --continue`, or `git rebase --abort`
to start over). Push with `--force-with-lease` — it refuses to clobber
upstream commits you haven't seen:

```bash
git push origin <your-branch> --force-with-lease
```

## Pull requests

PRs target `main`. Link the related issue in the body using a closing
keyword so it auto-closes on merge:

```text
Closes #42
```

Open as a draft while work is in progress, then mark Ready for review
once its CI is green:

```bash
gh pr create --draft --base main --title "feat: add SSH retry logic"
```

The PR follows the steps in [Gating a branch before it
lands](#gating-a-branch-before-it-lands) and lands by the maintainer's
**Rebase and merge** once CI and the `local-gate` status are green. It then
closes as merged; delete the branch and pull `main`:

```bash
git checkout main
git pull --rebase
git branch -d <your-branch>
```

### PR checklist

- [ ] Commits follow the conventional commit format
- [ ] `make gate-tip` and `make gate-status` ran for this head, or the diff reaches no bed lane that needs the lab VMs (GitHub then posts `local-gate` once CI is green); its CI is green on that sha
- [ ] Branch is rebased on the latest `main`
- [ ] Related issue linked (`Closes #N`)
- [ ] Commit subject reads as the changelog entry it will become (see below)
- [ ] No manual edits to `CHANGELOG.md` or the version string

### Public API review checklist

A change to a public name (one a declared namespace's `__all__` holds,
{doc}`api/stability`) is reviewed against the calling conventions in
[Calling conventions](api/stability.md#calling-conventions):

- [ ] A new public callable is keyword-only, unless its `[symbols]` entry in
  `api/public.toml` lists positional parameters and says why.
- [ ] A new public record is `@dataclass(kw_only=True)`, and so is every
  dataclass base in its chain: `kw_only` is not inherited.
- [ ] A class otto constructs for the user is declared `construct = false`
  in its `[symbols]` entry.
- [ ] An implementer-facing member (one you write when you subclass) never
  gains a parameter without a breaking mark.

`make check-api-keywords` holds the first item mechanically
([the quality-gates table](architecture/quality-gates.md#what-binds-each-gate));
review holds the rest.

## Version management

Versioning is owned by maintainers and driven by
[`bump-my-version`](https://github.com/callowayproject/bump-my-version).
Do not hand-edit the `version` field in `pyproject.toml` — your PR will
be asked to revert the change.

The bump tool only sees what a commit says, never what it did — which is
why the breaking-change marking rule above (see "Branching and commits")
exists: an unmarked deletion cannot raise the conventional-commit census
git-cliff computes below, and would otherwise ship as a patch release.

`CHANGELOG.md` is **generated, not written**: `make changelog` regenerates
the whole file from Conventional Commit history via `cliff.toml`, so a hand
edit is erased at the next release. Your commit subject IS your changelog
entry — write it that way:

- the type picks the section, and **an unmapped type is dropped, not
  defaulted** — the config ends in a catch-all skip, so a commit that lands
  in no rule simply never appears:

  | type | section |
  | --- | --- |
  | `feat` | Added |
  | `fix` | Fixed |
  | `perf`, `refactor`, `revert` | Changed |
  | `docs` | Documentation |
  | `chore(deps…)`, `build(deps…)` | Dependencies |
  | `chore(…)` | Maintenance |
  | `ci`, `test`, `style`, `chore(release)` | *dropped* |
  | anything else — including `build(…)` with a non-`deps` scope | *dropped* |

- the scope is printed in bold before the subject, so `fix(cli): …` renders
  as **cli**: …, and a missing scope leaves the reader guessing;
- a breaking change — `type(scope)!:` or a `BREAKING CHANGE:` footer — earns
  a **BREAKING** badge. The badge is bare: the footer's TEXT is not copied
  into the bullet, because git-cliff's `breaking_description` truncates at
  the first `Token: value` continuation line and ignores every footer after
  the first, which mangled real entries. Write the footer for someone
  upgrading anyway — it is what a reader finds when the badge sends them to
  the commit.
- a correction (see [Repairing a missing mark](#repairing-a-missing-mark))
  keeps its own bullet and badge, and adds one nested line per repaired
  commit -- `corrects <original subject> (<short sha>), which broke callers
  without a mark for it` -- so the release that takes the late bump says
  which earlier entry broke callers.

The rendering is pinned by `tests/unit/test_changelog_rendering.py`, which
runs the real renderer over a synthetic git repository. The committed file is
regenerated when a release is cut (`make release` runs `make changelog` at
the new version), so between releases its `## [Unreleased]` section lags
whatever has landed since — that is expected, and a reason not to hand-patch
it.

## Running tests

For the *why* behind this taxonomy — what each kind of test is for, and a
decision guide for picking one — see {doc}`architecture/testing`; this
section stays focused on the mechanics of running them.

```bash
make coverage                 # run the full suite and enforce the coverage gate
uv run pytest -k test_host    # run a subset by keyword
```

Most make lanes stop each pytest leg after 40 minutes (`LANE_TIMEOUT`), so a
hang fails the lane instead of stalling it. `make coverage`'s two full-suite
legs stop after 60 minutes (`COVERAGE_TIMEOUT`), and `conformance-bed` and
`kmodcov` have fixed caps of their own (`CONFORMANCE_BED_TIMEOUT` and
`KMODCOV_TIMEOUT`). A slower machine raises `LANE_TIMEOUT` from the
environment ({ref}`slower-machines`). `COVERAGE_TIMEOUT` then takes the same
value, so if yours is under 60 minutes, set `COVERAGE_TIMEOUT` too.
Set on the make command line instead, like any variable there, either cap marks
that run as overridden: `make release` and `make gate-tip` refuse it outright. The caps are separate from pytest-timeout's
per-test limit (`timeout` in `pyproject.toml`).

(slower-machines)=

### On a slower machine

The suite's bounds fit the project's own dev VM. On a machine that runs otto
and the lab more slowly (a lab nested inside another VM, a busy host), raise
them from the environment, once, in a shell profile. The tests run inside the
`dev` VM, so three of them go in its `~/.bashrc` (an export on the machine you
`vagrant ssh` from does not follow you in):

```bash
# in the dev VM's ~/.bashrc
export OTTO_INIT_TIMEOUT=30          # each shell's readiness deadline (default 10, embedded 15)
export PYTEST_TIMEOUT=540            # pytest-timeout's per-test limit (default 180)
export LANE_TIMEOUT=10800s           # each make lane's per-leg cap (default 2400s);
                                     # make coverage's full-suite legs follow it
```

The fourth goes where you run `vagrant`, on the machine hosting the lab:

```bash
export OTTO_LAB_BOOT_TIMEOUT=1800    # vagrant up's wait per lab VM (default 900)
```

Scale them by how much slower the machine is; three times is a reasonable
start. Neither the Makefile nor the noxfile names them: every lane and nox
session inherits your environment, the suite's `OTTO_*` strip lets
`OTTO_INIT_TIMEOUT` through on purpose, the lab and e2e tests hand it to the
otto they run, and a lane
(`make coverage`, `make gate-tip`) still runs with it. `OTTO_INIT_TIMEOUT` is otto's
own setting, described under
[Shell readiness timeout](configuration/host-options.md#shell-readiness-timeout).
`PYTEST_TIMEOUT` is pytest-timeout's, and does not override a test's own
`@pytest.mark.timeout`: a test that trips one of those on your machine is worth
an issue. The unit tests of the readiness default ignore `OTTO_INIT_TIMEOUT`,
so they still check the 10 s otto ships with.

(bed-lease)=

### The bed lease

The lab bed is single-tenant, and the bed lease is what enforces it. Every
`make` target that touches the bed (a suite that needs the lab, the console and
guest probes, and `quick` when its `PATHS` name a tree outside `tests/unit`)
takes the cell's lease as its first step and releases it as its last; the
targets that run bed lanes with `$(MAKE)` (`release`, `stability`, `all` and
the release's matrix stage) hold it across every lane they run. `gate-tip` holds it
only while its bed lanes run: it takes the lease immediately before the first
bed lane that will actually run and releases it after the last, so a landing's
bed lanes are one hold. The census in `tests/unit/test_lane_invariants.py`
classifies every Makefile target as leased, holding, or hostless, and refuses
one it does not know. A second run on the same cell fails fast:

```text
bed-lease: tech1 is held by vagrant@otto ('gate-tip', pid 4242, since 2026-11-01T12:00:00+00:00, expires 2026-11-01T16:00:00+00:00): holder running
```

Set `BED_LEASE_WAIT=<seconds>` to queue behind it instead (the lane polls every
5 s and starts the moment the bed frees). `make bed-status` shows the same
record, `free` when nobody holds it. A nested run whose lab file declares a
resource the hold does not have is refused; take the hold again from that
checkout.

`BED_LABS` is for a machine whose bed has only some of the cell's labs (a
GitHub runner's, say). It names that **view** of the bed: the labs, from the
lab file's `labs` table, that the run may use, comma-separated (`BED_LABS=unix`).
An empty `BED_LABS` means the whole bed. `--labs` is the same setting on
`scripts/bed_lease.py` and the other scripts (there, an empty value is refused).
A lab whose `metadata` sets `requested_only: true` is in a view that names it and in no other, so
the whole bed never probes, reaps, reserves or counts its hosts. No lab of the bed sets it today:
`modules`, the two kernel-module guests, is part of the whole bed. Their units are on demand where
nothing enables them (the local bed): the health check says `on demand`, the reap stops a guest it
finds running and does not wait for one that is stopped, and a guest that a lane started and that
is no longer running in that start fails the lane's last reap (exit 3, `module guest ... ended
DURING THIS RUN`).

Only the commands that read or clean hosts, and the suites that touch only
the hosts of the labs they name, accept a view: `make bed-reap`, `make vm-health`,
`make qemu-restart`, `make console-logout`, `make lab-reachability`,
`make coverage-bed-unix`, `make conformance-bed-unix`, `make stability-tunnel`,
`make coverage-bed-modules`, `make coverage-bed-guests`, `make conformance-bed-guests`, `make stability-unix`,
`make stability-embedded`, `make chaos`, `make chaos-embedded`, `make console-release-bed`,
`make kmodcov-nightly-job`, `make docs-captures` and `make docs-captures-check`.
They touch only the view's
hosts, and the lease reserves only the view's resources. Each names the labs it
needs, and a view that holds every one serves it:

| Lane | Needs |
|---|---|
| `coverage-bed-unix`, `conformance-bed-unix`, `stability-tunnel` | `unix` |
| `coverage-bed-modules` | `modules`, the lab of the module guests, on every bed |
| `coverage-bed-guests`, `conformance-bed-guests` | `unix`, `busybox`, `embedded`, `chaos` |
| `stability-unix` | `unix`, `busybox` |
| `stability-embedded`, `chaos-embedded`, `console-release-bed` | `embedded` |
| `chaos` | `unix`, `busybox`, `chaos` |
| `kmodcov-nightly-job` | `kmodcov` |
| `docs-captures`, `docs-captures-check` | `unix`, `busybox`, `embedded` and the lab of the module hosts, as `coverage-bed-modules` |

A view that lacks any one (`BED_LABS=embedded` for `make conformance-bed-unix`, or
`BED_LABS=unix,busybox` for `make conformance-bed-guests`) is refused before any lease,
naming the labs it lacks, since it would reserve and reap the wrong hosts. The
Makefile spells each list once (`GUESTS_LABS`, `STABILITY_UNIX_LABS`,
`STABILITY_EMBEDDED_LABS`) and passes it to `scripts/bed_lease.py` as one
`--needs-lab` per lab. Every other target that takes the lease
refuses a non-empty `BED_LABS` (exported or on the command line) before it takes
the lease, and names the commands that accept one. The reason is that those suites need the whole
bed: some go through `test4`, the VM in front of the embedded and chaos guests, so
a view that left it out would run them against hosts the lease never reserved. The modules
part asks the one definition of the module hosts for its lab (the Makefile's `MODULES_LAB`, which
runs `python -m tests._fixtures.module_hosts lab` where the recipe uses it), and so takes a view
that holds the lab it will really run in: none, `modules` or `unix,modules`; `BED_LABS=unix` and
`BED_LABS=embedded` are refused because they do not hold it. A
unit-only `make quick` takes no lease and is not refused. The refusal goes away
target by target as the suites are split.

The record keeps the view and the resources it was taken with. An unknown lab
name and an empty `--labs` are refused before any record is read
(`make bed-status` and `make bed-release` ignore the setting). A nested
command may take the held view or a smaller one; a wider one is refused, naming
what was asked and what is held. A record from before this setting holds the
whole bed. A clean reap of a narrower view does not clear the failure noted by
a wider one.

The refusal lives in the make targets: calling `scripts/bed_lease.py` directly
with `--labs` can still take a narrow hold, and an older checkout that re-enters
it reads the record as the whole bed. `make gate-tip` takes the lease only when
a bed lane runs, and then always holds the whole bed: it ignores an exported
`BED_LABS` and refuses one on its command line.

The lease budgets belong to `make gate-tip`, not its lanes: it spends
`BED_LEASE_WAIT` (above) once when it takes the lease, its `BED_LEASE_TTL`
covers its whole hold, and `BED_LEASE_DRAIN` is spent once when it releases.
It passes none of the three to the lanes it runs, which re-enter the gate's
hold.

The lease belongs to the **run**: the `make` running the lane and every
process group it starts. A lane that dies mid-run (SIGKILL, a lost VM, a
closed terminal) keeps the bed only while something of it still runs; once
its workers are gone the next acquirer takes the lease over, saying whose it
was and that it was dead. A red lane does not wait for that: every step that
can fail between a lane's acquire and its release ends in `$(call bed_fail)`, which
captures the step's status, names any guest that crashed under the run
([a guest that restarted](#bed-guest-restarts)), releases the lease and exits
with that status, so
a failing `make vm-health` or `make qemu-restart` does not strand the bed (no
`make bed-release` after a red health check). That release is the ordinary
one: it drains the run's own processes first and keeps the lease, naming
them, if any are still running. A *reap* step is the exception: a failed
reap leaves the bed's state unknown, so it keeps the lease. The reap notes its
failure on the lease record and the release keeps a lease so noted, so this
holds when the reap ran in a lane nested under another (`make release-kmodcov-matrix`
running `make kmodcov`); the release says so, and `make bed-reap`
cleans the bed and frees it. A new bed target must end every other step that
can fail with `bed_fail`, and must not `exit` from inside such a step (the
shell would end before `bed_fail` runs: pass a status on with `( exit $$rc )`);
`tests/unit/test_lane_invariants.py` fails the one that does not. A green
lane's release first waits (`BED_LEASE_DRAIN`,
default 30 s) for the run's own processes to exit, and keeps the lease if any
remain, naming them: a lane cannot free a bed its own workers are still on.
A lane that merely overran its budget
(`BED_LEASE_TTL`, default four hours, in seconds; raise it in the environment
of a longer soak) is reported as overdue but is never taken from under a live
run: the eviction of a run you *know* is dead is `make bed-release`, which
names what it evicted. Launch an unattended lane under `setsid` (for
example `setsid make coverage-unix > lane.log 2>&1 &`) so its process group is
the run's own rather than the launcher's; a lease whose group is a long-lived
launcher's shell is held until that shell exits or you release it. A
`make lane 2>&1 | tee lane.log` is fine: `tee` shares make's group but is not
the run's, and the lease knows a pipeline sibling from a worker a lane left
behind (one started beside make, within two seconds of it, by make's own
parent).

`make bed-lease PURPOSE="..."` holds the bed from an interactive shell for as
long as that shell lives (a hold to keep peers off the bed while you work by
hand); the lanes you then run from it re-enter the hold. `make bed-release`
frees it. The holder is the shell that ran `make`, so from a launcher that
exits at once (an agent's command tool, a one-shot `sh -c`) the hold is dead
the moment it is taken: hold the bed from a shell that stays open.

The lease lives under `/tmp/otto-bed-lease/` on the machine the lanes run
from (`BED_LEASE_ROOT` moves it), as `<cell>.json` and, beside it,
`<cell>.reservations.json` in otto's own [JSON reservation
format](cli/reservation/json-backend.md): the holder is the owner of every
resource of the labs the run's bed has (all the cell's labs when no view is
named), so otto can read the lease without knowing the script. From a project
whose settings name the cell's lab directory and that file (the paths below are
the dev VM's; use your checkout's),

```toml
libs = ["/home/vagrant/otto-sh/tests/custom_hosts"]
init = ["custom_hosts"]

[[lab.sources]]
backend = "jsonnet"
paths = ["/home/vagrant/otto-sh/tests/_fixtures/lab_data/tech1"]

[reservations]
backend = "json"

[reservations.json]
path = "/tmp/otto-bed-lease/tech1.reservations.json"
```

(`libs` and `init` load the test suite's `custom_hosts` package, which
registers the frame the cell's embedded hosts name and the `sudo-su-shell`
login proxy its unix hosts' `mysql` user names; without it none of the
embedded, unix and busybox labs loads.)
`otto --lab unix+busybox+embedded reservation check` reports the resources of
those three labs `held: yes` to the holder of a lease that has them (the chaos
and kmodcov labs are not in that check, and a view's record lists only its own
labs' resources) and refuses anyone else, naming the holder.
otto only reads the file; the lease script (`scripts/bed_lease.py`) is the
scheduler.

(bed-reap)=

### The bed reap

A run that stops early leaves its state on the bed: the otto tunnel daemons,
`otto tunnel check` echoes (printed as `tunnel-check echo <pid>
otto-check:...`), impair timers and `tc` qdiscs a test placed, the `nc`
listeners and `/tmp/otto*` staging its hosts carry, orphan compose stacks and
e2e images on the docker parents, a half-built coverage product on this
machine, and a console a test left logged in. The bed reap
(`scripts/bed_reap.py`) removes all of it through otto's own removers, judged by the hygiene oracle's probes
(`tests/_fixtures/bed_hygiene.py`), under the lease. It never names a host:
the cell's lab file says what the bed is. It reaches the chaos guest through
its hop and waits for the guest to boot first
({doc}`architecture/subsystems/chaos-guest`).

Every lane that runs a suite on the bed runs the quick reap right after it
takes the lease and again before it releases it: whatever a predecessor left
is gone before the suite starts, and a green lane leaves none of its own. A
red lane stops at its failing step and frees the bed without its exit reap,
so the next suite lane's start reap is what collects what it left
(`vm-health`, `qemu-restart` and `console-logout` do not reap at their start). Every reap, the quick one included, brings each console that
logs in (the Unix and BusyBox consoles; a Zephyr console has no login) back to
its login prompt.

So you may stop a gate whenever its result no longer matters: a tree that a
rebase has replaced, a lane already known to be red. Interrupt it, or kill it
outright. The gates exist to defend against dirty lab state, not to be
protected from it. A stopped run that cannot release its own lease leaves it
for the next lane, which takes it over once nothing of that run still runs
([the bed lease](#bed-lease)) and reaps before its suite starts. A kill
that leaves workers running keeps the bed until you kill them too.

The hand run, for when you want the bed clean now rather than at the next
lane's start:

```text
make bed-reap
```

The hand run resets the consoles through `make console-logout`, which also
probes the Zephyr consoles (when the run's bed has the embedded lab) and prints
the health report of the run's view (the whole bed when none is named). To
recover a wedged guest, run `make bed-reap RESTART_QEMU=1`: it restarts the guests first,
as `make qemu-restart` does, and judges their consoles once they are back.

Every reap ends by printing what it did, one line each, and exits 1 unless the
last line is `bed-reap: clean`:

- `bed-reap: unresolved, left to the qdisc sweep` means the reap swept
  every affected host. The final snapshot must still confirm cleanup.
- `bed-reap: unresolved, on a host this reap does not sweep` names a host
  the sweep could not cover. The reap fails.
- `bed-reap: removed ...`: removed, nothing to do.
- `bed-reap: failed ...`: a step did not work, and the line says what to run.
  A console it could not bring to its login prompt reads `bed-reap: failed
  console <name>: <state> (...); see <what to run>`. `SILENT` or `DOWN` is a
  guest that is not answering, and `BUSY` is another client holding the
  console port; the line names the command for each. An echo that survived its kill names its pids: kill them on that
  host by hand.
- `bed-reap: unreachable <host>`: the host did not answer, so nothing on it was
  looked at.
- `bed-reap: <host> still carries ...`: what is still on that host after the
  removers ran. A qdisc tree otto did not place is reported as foreign and left
  alone: clear it by hand with `sudo tc qdisc del dev <netdev> root`.

(bed-guest-restarts)=

One more kind of line is not dirt on the bed, and fails the lane all the same
when it says `DURING THIS RUN`:

```text
bed-reap: guest unit zephyr-qemu-v4_4_lfs.service on test4 was restarted by systemd once DURING THIS RUN (up since Fri 2026-11-27 05:10:21 CST)
bed-reap:     [07:57:42.300,000] <err> os: >>> ZEPHYR FATAL ERROR 2: Stack overflow on CPU 0
bed-reap:     [07:57:42.300,000] <err> os: Current thread: 0x1842a0 (shell_telnet)
```

A bed guest that crashes is restarted by its systemd unit within seconds and
then answers every probe as healthy, so nothing else shows the crash. Each reap
reads every guest unit's restart count (`NRestarts`, which a restart by hand
sets back to 0) and keeps it on the lease record. `DURING THIS RUN` means the
count rose since this run's previous reap: a test that used that guest in
that span may have failed or slowed because of the guest, not because of the
change under test, and a test that passed did so against a guest that crashed
under the run. So the reap fails the lane: it exits 3 after the line
`bed-reap: a guest unit was restarted DURING THIS RUN: the lane fails (the bed is clean)`,
and it frees the bed first, because nothing is left on it to clean. Find the
crash in the indented lines, which are the last crash lines of the unit's
journal on the hop, then run the lane again: a restart fails one reap only. A module guest that the
lane started (`make module-guests`) and that is not running in that same start at the reap fails
it the same way, with the line `bed-reap: module guest <element> on <hop> ended DURING THIS RUN`.
The same run has the new count on its lease record, and a new run's first
look names it as `before this run`. `before this run` is printed once, by the run's first
reap that reads the unit, for a unit that had already restarted; it stays until the unit is
restarted by hand, so find the cause first
(`journalctl -u <unit>` on the hop); it fails nothing, and neither does a hop
whose units could not be read. A lane that fails for another reason prints the
same lines just before it frees the bed, so that red lane names the guest
itself (with the lab down that costs the failing lane one connection attempt
per hop, up to 10 s each when the hop does not answer).

Fix what the lines name, then run the reap again. A reap at a lane's start that
fails stops the lane before any of its tests run, so the red is the bed's, not
your change's (that includes a guest that restarted between two lanes of one
`make gate-tip`: the second lane's opening reap is a later look of the same
run). The reap refuses a bed another live run holds, and a run of your
own whose processes are still running: wait for them, or kill them, then run it
again. An interrupted `make gate-tip` runs the same reap by itself
([an interrupted gate](#gate-interrupt)).

The reap is quick when the bed is clean: a probe per host, and a probe per
console that logs in (about 2.5 s each, so about 5 s on tech1). One step is
not: the embedded coverage product (`tests/project3/product`) is rebuilt when a
declared build's directory exists without its artifact, which a `west build` cut
mid-way leaves behind, and that build takes minutes. A directory that does not
exist was never started, so it is left alone. The step runs at the start of every
lane whose view is the whole bed or holds `embedded`, whether or not that lane loads
the product, so a cut build costs the next such lane the rebuild once.

### The scoped lanes

`make quick PATHS="<dirs or files>"` runs just those paths, uninstrumented, in
two legs: a parallel leg, then the `-n0` twin for `serial_timing` tests. Random
ordering stays on. A leg that selects nothing is tolerated and printed; both
legs empty is refused, since the paths name no test. A red leg stops make with
`Error 1`; the pytest status is in the output above that line, not in make's
exit code. `make quick` without `PATHS` refuses before anything runs.

`make quick-guards` runs the repository guards: the `interpreter_agnostic`
family (build-file and lane census, API golden wiring, the script pins) over
`tests/unit`, uninstrumented and parallel. `make gate-scope` is how you learn
which of the two your diff needs. The policy is in `AGENTS.md`.

### Regression-test categories

Tests live in two orthogonal axes. **Level** is the directory a test lives in
(`tests/unit/` ⊆ `tests/integration/` ⊆ `tests/e2e/`) and is selected by *path*;
**resource** is what infrastructure a test needs (`integration` = Vagrant VMs,
`embedded` = Zephyr) and is selected by *marker*. Pick the target that matches
what you want to exercise:

| Category | How to run | VMs needed |
|----------|------------|------------|
| Unit tier only (level) | `make coverage-unit` (pinned) / `make nox-unit` (all Pythons) | none |
| Unit + integration tiers (level) | `make coverage-integration` / `make nox-integration` | full lab |
| No-testbed CI gate (tests/unit + no-VM e2e) | `make coverage-hostless` (pinned; the floor's by-hand certificate) / `make nox-hostless` (the three hostless sessions across their Pythons; no floor — see [the cross-Python matrix](architecture/testing.md#other-axes-typescript-doctests-cross-python)) | none |
| Full coverage gate (all tiers, excludes `stability`) | `make coverage` | lab VMs |
| The bed half of that gate (tests/integration plus the e2e tests marked `integration` or `embedded`), uninstrumented, pass/fail: every `BED_REACH` tip's lane, never a floor | `make coverage-bed`; [its parts](#the-parts-of-coverage-bed) `make coverage-bed-unix`, `make coverage-bed-modules`, `make coverage-bed-guests` | lab VMs (the unix part: `test1` to `test3` alone) |
| Unix VMs, incl. multi-hop (resource) | `make coverage-unix` / `make nox-unix` | test1/test2/test3 |
| Embedded / Zephyr (resource) | `make coverage-embedded` / `make nox-embedded` | zephyr VM |
| Multi-hop only | `uv run pytest -m "hops and not stability"` | three VMs |
| Stability / soak — every tier runs and the target fails at the end if any did (so `make release-campaign` can rely on it) | `make stability` (or `stability-unit` / `stability-unix` / `stability-tunnel` / `stability-embedded`) | lab VMs (`-unit` needs none) |
| Probe-line cut sweep (#853): every tail of the readiness handshake, the resync probe, the recovery probe and the exec restore line, typed into each installed interactive shell on a pty, then the line whole (`stability`-marked; nightly's `probe-cut-sweep` job; never a release stage) | `make stability-cut-sweep` (`CUT_SWEEP_WORKERS=N`, default 4; `CUT_SWEEP_SHARD=i/n` for one shard) | none |
| The #386 console-release bed proof (opt-in; `make release-campaign` runs it, and [the nightly](#the-nightlys-bed-lanes) on GitHub; what it runs: `tests/integration/host/test_console_release_bed.py`) | `make console-release-bed` | the telnet Zephyr guests and their hop |
| Chaos lane (tier 3, opt-in — interrupt/SIGKILL/reboot scenarios + BedHygiene, incl. docker kill/pause/restart/daemon-restart and privilege `as_user` interrupt) | `make chaos` / `make chaos-embedded`. On demand, and [nightly on GitHub](#the-nightlys-bed-lanes) — never part of `make release` (owner decision, 2026-10-15; see [quality gates](architecture/quality-gates.md#the-last-two-rows-are-the-point)); its reboot scenarios reboot only [the chaos reboot guest](architecture/subsystems/chaos-guest.md) behind test4, never a lab VM ([#985](https://github.com/ludachrish3/otto-sh/issues/985)). | leased unix host, incl. test3 for docker and the chaos reboot guest on test4 (+ zephyr board for the embedded leg) |
| Chaos lane, docker slice only (GitHub nightly, no lab needed) | automatic — `nightly.yml`'s `chaos-docker` job (`OTTO_CHAOS_DOCKER=loopback`) | none — loopback sshd wrapping the runner's own docker daemon |
| Host-contract conformance, hermetic venue (opt-in; also the GitHub nightly job) | `make conformance` (`OTTO_CONFORMANCE_CELLS=N\|all`) | none — loopback sshd + pinned BusyBox artifacts as subprocesses |
| Host-contract conformance, real bed venue (opt-in; the whole on the dev VM only) | `make conformance-bed` (`CONFORMANCE_CELLS=N` to sample); judged against `tests/conformance/expected.toml`. [Its parts](#the-parts-of-conformance-bed): `make conformance-bed-unix` and `make conformance-bed-guests` | full lab: test1–test4, the five BusyBox guests, the seven Zephyr guests (the unix part: `test1` to `test3` alone) |
| `otto_kmodcov` toolchain proofs (opt-in, dev VM only; `make release` runs it) | `make kmodcov` (`KMODCOV_TOOLCHAINS=gcc-9,…,clang`, `KMODCOV_CROSS_KDIR=<prepared kernel source tree>`, `KMODCOV_KERNELS=x86_64-cross,2.6.32,…,6.17` — the host's own cross build plus the kernels `scripts/provision_kmodcov_kernels.sh` provisions under `KMODCOV_KERNELS_DIR` (the script itself reads `OTTO_KMODCOV_KERNELS_DIR`), idempotently: re-runs are cheap, and a re-pin rebuilds only what it changes; `KMODCOV_GUEST_CELLS=kg2625-64-plain/gcc,…` — the guest cells, `<guest>/<gcc\|clang21>` (`gcc` is the guest kernel's era gcc), each guest booted on test1 for its own conformance tests and version controls, one at a time; empty or unset, the default set: the 22 cells of the eleven plain guests, each plain guest's `gcc` cell plus its `clang21` cell where `tests/_fixtures/kmodcov_route_support.json` records that tree's route supported; to run one cell, name it: `KMODCOV_GUEST_CELLS=kg54-64-plain/clang21 make kmodcov`; a debug guest's cell named by hand (`kg54-64/gcc`) builds and runs, but its matrix column is retired, so its records are discarded; each debug base guest also gets one round trip of the library, which this variable does not select; a guest's build tree that is missing is staged just before its cells and removed after them, `KMODCOV_STAGE_TREES=1` by default (a tree prepared from the pinned archive is used as found and never removed, and any other tree already there is refused), while a direct pytest run stages only with `OTTO_KMODCOV_STAGE_TREES=1`); verifies against `schemas/kmodcov_matrix.json` (the {ref}`compatibility matrix <kmodcov-matrix>`) and leaves the tree clean; the release certifies (`make release-kmodcov-matrix`) | test1/test2 and the twenty-eight kmodcov guests behind test1, plus gcc 9–14, clang 18, the 6.8 source tree, docker with the qemu-x86_64 binfmt (`qemu-user-static` with `binfmt-support`) and the provisioned kernel set on the dev VM |
| `otto_kmodcov` stability and chaos lanes (opt-in, dev VM only) | `make kmodcov-nightly` (`KMODCOV_GUESTS=kg54-64,…`, `KMODCOV_ROUNDS=N`, `KMODCOV_SCENARIOS=full,…`; empty or unset, everything; `KMODCOV_COMPILER=clang21`, by default gcc; `KMODCOV_BOOTS=N`, by default 2; `KMODCOV_MEMORY_BOOT=1`). [What they prove](developing/kmodcov-provisioning.md#what-make-kmodcov-nightly-proves) | the old-kernel guests behind test1 |
| One old kernel's share of a night of `otto_kmodcov` tests, as [a nightly job on GitHub](#the-old-kernels-jobs) runs it; its time limits are for guests on KVM | `make kmodcov-nightly-job KERNEL=kg313-64 PART=gcc` (`PART` is `ordinary`, `gcc` or `clang21`; `WEEKLY=1` for Sunday's form) | that kernel's guests behind test1 |
| The test runs that job makes, printed and not run | `make kmodcov-nightly-job-legs KERNEL=kg313-64 PART=gcc` | none |
| Everything (the dev-VM contract) | `make all` | lab VMs |
| Cross-Python matrix | `make nox-unit` (quick, no VMs) / `make nox` (full on 3.10 + 3.14, trimmed hostless on the middle versions) / `make nox-full` (full, all Pythons) | `nox`/`nox-full` need VMs |

`make stability-tunnel` soaks the tunnel machinery against the live bed:
add/remove churn (2- and 3-hop), concurrent populations, racing adds,
discovery-under-churn, a traffic soak, port-scoped-impairment churn,
degrade/recover cycling, and host-down health (phantom ip + SIGSTOP — no VM
is ever powered off). `COUNT=N` repeats the whole suite (default 1);
`CYCLES=N` sets each test's internal loop depth (default 5; `CYCLES=2` is the
smoke setting). These tests carry `stability + integration + hops`;
`stability-unix` excludes them via `not hops`. The no-VM collector tick soak
(`tests/unit/monitor/test_collector_tunnel_soak.py`) is marked `concurrency`
instead — it rides `make stability-unit` and stays in coverage. A marker alone
does not enroll a test in a soak: pytest-repeat multiplies everything pytest
collects before `-m` deselects, so each `--count` target names the files it
soaks, and a newly marked test needs its file added there too.
`tests/unit/test_lane_invariants.py` fails until it is. The suite also
proves the recovery contract: a degraded or uncertain tunnel is plainly visible
in `otto tunnel list` output, and misbehaving tunnels remove cleanly whenever
their hosts are reachable — including completing a partial reap after a host
returns.

`uv run pytest -k <kw>` filters any run by keyword. Clean a bed a killed or
interrupted run left dirty with `make bed-reap` ([the bed reap](#bed-reap)).
Recover a wedged embedded bed with `make qemu-restart`; probe the whole lab with
`make vm-health` (which also adds a `console` row per bed serial console that
logs in, healthy at `AT-LOGIN`; a Zephyr console gets no extra row, because its
own row is already a dial of that single-client console; that row holds the
console about 5 s for its uptime, so about 16 s for the three; and that lists,
below its table, every guest unit systemd has restarted, with the last crash
lines of its journal: [a guest that restarted](#bed-guest-restarts)), and put a
console that a run left logged in back at its login prompt with
`make console-logout`. The 3.7
guests wedge by design of two upstream Zephyr bugs that are deliberately left in
place — see "Known guest defects" in `tests/firmware/zephyr/README.md` for the
mechanism, the tell, and why silence from a console is not evidence.

#### Adding a harness environment knob

`tests/conftest.py` strips every `OTTO_*` variable and `OTTOPATH` from the
environment at import time so ambient otto *product* configuration can never
leak into a run.
Harness knobs like `OTTO_CHAOS_DOCKER`, `OTTO_CHAOS_SEED`, `OTTO_CHAOS_BED_HOST`
and `OTTO_TUNNEL_SOAK_CYCLES` are exempt — but only because they are declared in
`tests/_ambient_env.py`, which is the single source of truth for that allowlist.
One product variable is declared there too, `OTTO_INIT_TIMEOUT`, so a slower
machine's readiness deadline reaches the lab tests ({ref}`slower-machines`).

Declare a new knob there and read it with `ambient("OTTO_...")`. Reading one
straight from `os.environ` without declaring it does not raise; the variable is
simply gone by the time the reader runs, so the knob silently does nothing and
the run stays green while doing the wrong thing. That is issue #192: nightly's
`OTTO_CHAOS_DOCKER=loopback` job spent months of runtime targeting the bed host
instead, and the same bug had quietly disabled the chaos seed's reproduce path
and `make stability-tunnel CYCLES=N`.

#### Starting a pytest session from a test

A pytest session a test starts must not take its temp files from the shared
`/tmp/pytest-of-<user>`: at session finish it can delete the temp tree of a
whole pass that just finished, inside the test's budget. The nightly 3.10 leg
timed out three nights running on that (#814); the root conftest's
`_hermetic_child_temproot` fixture explains the mechanism. That fixture points
`PYTEST_DEBUG_TEMPROOT` at a directory of the test process's own, so start the
child with an env built from `os.environ`, or with `otto_subprocess_env` or
`coverage_subprocess_env` from `tests/e2e/_otto_subprocess.py`, which pass the
variable through. A child given `--basetemp`, as every `pytester` session is,
needs neither.

### Tests of our configuration

A test of a workflow, the Makefile or another configuration file is written only
when the mistake it catches would otherwise go unnoticed. A line that the pull
request's own run already proves needs no test: if it is wrong, the job that uses
it goes red on that pull request, and a test that repeats the line only has to be
edited every time the line is. Ask what a wrong line would do, not whether the job
runs.

These kinds are worth keeping:

- conditions that can switch a required check off, because GitHub counts a
  skipped required check as passed;
- lists that must hold every job, such as the `needs` of the failure report;
- steps that run only on `main`, at night or in a release, which no pull request
  tries out;
- what a green run does not show, such as that a cached file was verified or that a
  failure would have kept its logs;
- copies that must stay equal to another file: the test compares the two and does
  not spell the value;
- limits on tokens and permissions, and what runs while a token is there.

No test spells the version of an action, so a version bump by Dependabot needs no
edit to a test.

### Patching lazily exported names

Every otto package exports its public names lazily (PEP 562):
`otto.lab.get_lab` and `otto.config.load_user_settings` are resolved by the
package's `__getattr__` from its lazy table (`_LAZY_ATTRS` or `_LAZY_EXPORTS`),
and the package `__dict__` never holds them. Four rules follow, each with a
static check; the first also has a run-time backstop.

**Tests patch a name where it is defined, never on its package.**
`monkeypatch.setattr("otto.fleet.get_lab", fake)`, not
`"otto.lab.get_lab"`; `otto.session.lab.build_lab`, not
`otto.session.build_lab`. A package-level `monkeypatch` leaves the real object
cached in the package `__dict__` when it undoes, and from then on, on that xdist
worker, every `from otto.lab import get_lab` binds the cached object and a
later defining-module patch reaches nothing — the failure lands on an unrelated
test. `mock.patch` on the package does not leak, but shadows a defining-module
patch inside its block, so the rule covers it too. The lazy table in the
package's `__init__` names the defining module; a name declared through another
lazy package (`otto.app` → `otto.cli.app`) is defined one hop further
(`otto.cli.main.app`). An EAGER re-export is a different binding too:
`otto.bootstrap` binds `get_projects`, `get_ordered_projects` and `is_bootstrapped`,
which `otto.declared` defines, so a test patches `otto.declared.get_projects`
(`bootstrap` is the root's own). Its lazy `get_env` is discovery's, defined
in `otto.config.project`, so a test patches `otto.config.project.get_env`. It also
binds the error types
`otto.config.scope` defines, so a test that needs to replace
`ProjectScopeError` patches `otto.config.scope.ProjectScopeError`.
Every other module that raises or catches it imports it from there when
called, so that patch reaches every raise and `except` in otto except
`otto.bootstrap`'s own: its providing-project scope check raises through the
binding it took at import. Do not replace the class to test that check; it
raises the owner's object, so
`pytest.raises(otto.config.scope.ProjectScopeError)` catches it.
`tests/unit/test_patch_targets.py` parses every test tree,
integration and e2e included, and names the module to patch instead (its
second scan finds the eager re-exports by identity); the root
conftest's teardown hook (`tests/_fixtures/_lazy_exports.py`) catches a leak at
run time, fails the leaking test by name and evicts the cached object. Names
from a `_LAZY_ATTRS` package that a consumer binds at module level
(`otto.cli.link.find_link`) are patched on the consumer; that is correct and
leaks nothing.

**Source reads process-wide getters at call time.** The process-wide getters —
`otto.bootstrap`'s `bootstrap`, `otto.config.project`'s `discover`, `get_env` and
`discovered_teardown_deadline`, `otto.declared`'s `get_projects`,
`get_ordered_projects`, `is_bootstrapped`, `current_projects`, `current_ordered_projects`
and `compose`, `otto.registry`'s `get_completion_names` (`otto.bootstrap`
re-exports it and the first three of `otto.declared`'s), and the function entries of the
`otto`, `otto.config`, `otto.logger` and `otto.lab` lazy tables (`get_lab`,
`all_hosts`, `do_for_all_hosts`, `get_context`, `try_get_context`, ... and the
registrars, such as `register_options` and `register_cli_command`) — are
imported inside the function that uses them, from the defining module
(`from ..declared import get_projects`, `from ..fleet import get_lab`),
never at module level outside `if TYPE_CHECKING:`. A module-level binding keeps
the real function under a patch every other caller sees, so the module's tests
run the real bootstrap without anyone noticing. Classes (`Project`, `OttoContext`)
are free to import at module level: binding one defeats no patch.
`tests/unit/test_no_import_time_lazy_exports.py` flags a module-level binding
by any spelling; its `ALLOWED` table lists the sites that cannot move (a
decorator applied at import), each with its reason. A module that binds a
getter only to re-export it, listed in its `__all__` and never read by the
module itself, is not a caller and passes; a module-level import of that
re-export (`from otto.bootstrap import get_completion_names`) is flagged like
an import from the getter's owner.

**A moved name has one spelling.** When a public name moves home, its old home
is refused in every spelling — import, attribute, patch-target string,
generated code — across `src/otto` and every test tree, by
`tests/unit/test_moved_name_spellings.py`, which imports nothing it reads. A
stale import inside a broad `except` would otherwise degrade silently. For the
`otto.lab` facade it also holds the broader form of the next rule: otto's own
code may not import it in any spelling or name it in a lazy table.

**Source imports a lazily exported name from its defining module.** Code
under `src/otto` never reaches a name in a package's lazy table through that
package: `from otto.result import CommandResult`, not
`from otto.host import CommandResult`;
`from ..inventory.config import build_inventory`, not
`from ..inventory import build_inventory`, nor `inventory.build_inventory`
after `import otto.inventory as inventory`. tach maps an import to the module
it names, so a facade import declares the facade as the dependency, and the
layers and the cycle check judge an edge that is not the real one.
`tests/unit/test_internal_imports_skip_facades.py` fails on each offender and
names the module to import from, following a binding through further facades
as the first rule describes.
`uv run python scripts/facade_sweep.py --apply` re-points every `from` import,
and `uv run ruff check --select I001 --fix src/otto` and
`uv run ruff format src/otto` then sort and format what it rewrote; an
attribute read is re-pointed by hand. The rule reads lazy tables only: a name a
package's `__init__` imports eagerly and re-exports is not checked. A facade's
own `TYPE_CHECKING` block, which mirrors its lazy table for type checkers, and
the shipped examples, which are taught code, are exempt.

All four static checks run in `make lint-arch` as well as in every pytest
lane, so the per-change gate catches a violation that a targeted test run would
never select.

### Standing in for a Project

A test that needs a {class}`~otto.config.project.Project` without a project root on disk builds
one with `fake_project(name, **overrides)` from `tests/_fixtures/fake_project.py`,
never a hand-built `SimpleNamespace`. The factory returns a real `Project` with
every field at its declared default, so a reader added to `src/` tomorrow finds
the attribute it reads; a namespace carries only what its author's code path
read the day it was written, and breaks the test for an unrelated reason the
first time a patch reaches further. The module docstring records the two
incidents that made this the rule; `tests/unit/test_fake_project_fixture.py` pins
the factory against a parsed `Project`.

(embedded-coverage-bed)=
### Embedded coverage bed

`zephyr37_llext` is the embedded coverage instance: an ARM `mps2_an385` Zephyr in the
`embedded` lab, whose QEMU `-serial telnet:` bridge the `console` term reaches
by tunnelling into `test4` (`zephyr-qemu-cov.service` on the zephyr VM, set up by `scripts/bed/guests/zephyr.sh`
like the other Zephyr instances). The **dev VM runs no QEMU** — it only builds
the instrumented `.llext` extension and runs the cross-gcov report; the coverage
instance itself runs on the zephyr VM. Which host(s) coverage is collected from
is project-declared by the `[coverage].hosts` regex in `.otto/settings.toml`
(default: every host in the lab), so the `test4` hop and the plain embedded test
hosts are excluded by the pattern rather than by inference.

> **Manual-gate convention.** If a test depends on infrastructure that
> `vagrant up` does not yet reproduce (a hand-built "gate"), label it clearly as
> a manual gate and record the plan to fold it into the provisioning. A manual
> gate must not masquerade as part of the reproducible regression suite.

### Cross-version testing with nox

`make ci` runs the no-testbed CI gate under one Python (whichever uv resolves by
default). To exercise the full matrix the way CI does — Python 3.10
through 3.14 — use `nox`:

```bash
make nox-unit                      # unit level tier across all Pythons (no VMs; family on 3.10 only)
make nox-integration               # unit + integration tiers across all Pythons (full lab; family on 3.10 only)
make nox                           # tiered matrix: full suite on 3.10 (the oldest supported interpreter; uninstrumented — the floor is make coverage's); every product test, minus the interpreter_agnostic family, on 3.14 (warning canary); trimmed hostless on 3.11-3.13 (needs VMs)
make nox-full                      # every tier on all Pythons; the interpreter_agnostic family on 3.10 only (needs VMs)
uv run nox -s tests_hostless_unit-3.10  # one tier of the no-testbed CI gate under one Python (no floor)
uv run nox -s tests_unit-3.14 -- -k test_session   # forward args to pytest
uv run nox --list                  # show every available session
```

Nox sessions are defined in `noxfile.py` and use uv as the venv backend
via `nox-uv`, so each session reuses the same lockfile-resolved deps as
local development. The toolchains themselves come from
`uv python install 3.10 3.11 3.12 3.13 3.14` (run once per machine).
`make all` is unchanged and remains the dev-VM contract — `nox` covers
the cross-Python axis that `make all` doesn't.

### The changed-test repeat

A test that fails one run in fifty passes its own pull request and then fails
on `main`, under a landing that never touched it. To catch it where it is
written, a pull request's CI repeats every test file the pull request adds or
modifies.

Each hostless lane's repeat is a job of its own, beside the lane, named after
its session (`tests_changed_repeat_unit-3.12`). As a step after the lane, it
shared the lane's budget, and a pull request that touched a slow test file timed
out a leg whose every test had passed
([#1252](https://github.com/ludachrish3/otto-sh/issues/1252)). Its budget is its
own, 240 minutes to the lane's 60, because its time grows with the diff: a pull
request that changed about 250 unit test files reached the lane's 60 minutes at
83% with no test failed
([#1615](https://github.com/ludachrish3/otto-sh/pull/1615)), and one that changed
105 test files, some of them long, reached 120 minutes at 67%
([#2241](https://github.com/ludachrish3/otto-sh/pull/2241)). The
required `tests_hostless-<python>` context needs both jobs, so the required
checks are unchanged and each still covers the repeat. The browser repeat stays
a step after each engine's run in its `dashboard-e2e` job: it needs the
dashboard that job builds, and the job sets no timeout of its own.

Selection is by file: any `test_*.py` the pull request's diff adds or
modifies (a renamed file counts under its new name; a deleted one is not
run). The whole file is repeated, not only the functions that changed. Each
lane takes the files under its roots and applies its own marker expression,
so a test is repeated in the lanes that ordinarily run it:

| Session | Files under | Repeats | Runs in |
|---|---|---|---|
| `tests_changed_repeat_unit` | `tests/unit` | 20 | a job beside every Python's unit leg (on 3.10, where the unit leg is two jobs, one job repeats both) |
| `tests_changed_repeat_guards` | `tests/unit` (the `interpreter_agnostic` family) | 5 | a job beside the 3.10 guards leg |
| `tests_changed_repeat_e2e` | `tests/e2e` | 20 | a job beside the 3.10 and 3.14 e2e legs |
| `tests_changed_repeat_browser` | the two browser suites | 10 | a step of each engine's `dashboard-e2e` job |

One failure in any repeat fails the job. Nothing is retried, and the fix is
the test's cause ([When main goes red](#when-main-goes-red) says why). A
session whose lane has no changed file is skipped.

Each run first collects the changed files once, with its own marker expression
and no repeat count, and repeats only the files where that expression selects
a test. The repeat plugin multiplies a file's items while it generates them,
before the marker expression deselects any, so a file that no lane runs, like
the stability-only line-cut sweep, was built twenty times over in every worker
and ran the CI runner out of memory
([#1394](https://github.com/ludachrish3/otto-sh/issues/1394)). A run whose
expression selects no changed file is not started.

The repeats of one test are separate items, and a parallel leg spreads them
over its workers as it does any other items, so two repeats of a test can
run at the same time (nightly's repeat lanes do the same). A test that takes
a fixed port or writes a fixed path fails here; give it its own port or
path, or pin it to one worker with an `xdist_group` mark. The browser suites
are already grouped by file, so a browser file's repeats run one after
another: ten repeats of a slow file take ten times its run.

The repeat finds a test that fails only sometimes. It does not find state
leaking from one test into the next: that is the test-isolation guard's job
([nightly's `unit-repeat`](#gate-stability-lanes)).

Not repeated:

- a change to a `conftest.py`, a fixture module or a helper: only `test_*.py`
  files are selected, so the tests that use the changed fixture run once, as
  on any pull request;
- `unittest.TestCase` methods, which the repeat plugin runs once;
- `tests/busybox` and tests marked `busybox` (their job builds artifacts
  first), and tests marked `conformance`, `kmodcov`, `release_proof` or
  `stability`, which no hostless lane selects;
- the host record's generation tests (`host_record_generation`), which run in
  [their own lane](#host-record-lane): a generation is the same every
  time by construction, and one of them proves it;
- `tests/integration` and every other test that needs the lab (no CI job can
  run them);
- an existing test that a change elsewhere made unreliable (nightly's
  `unit-matrix` runs the whole suite every night).

To run a lane by hand, name the range, since a local checkout is not a
pull request's merge commit:

```bash
CHANGED_TESTS_RANGE=origin/main...HEAD uv run nox -s tests_changed_repeat_unit-3.10
CHANGED_TESTS_RANGE=origin/main...HEAD uv run nox -s tests_changed_repeat_browser-3.10 -- --browser chromium
uv run python scripts/changed_tests.py --range origin/main...HEAD tests/unit   # only list the files
```

(host-record-lane)=

### The host-record lane

The "Acting as a user" pages are built from a record committed under
`tests/unit/host_record/record/`. A harness writes it by running otto's verbs
against in-memory stand-ins for each kind of host. The unit lanes read the
committed record. They do not generate it: generating takes minutes, and it
would cost that on every Python and in every repeat. So generation is marked
`host_record_generation`, and every hostless lane and `make coverage` leave it
out (`not host_record_generation`).

One lane runs it instead: the nox session `tests_host_record`. It generates
the record again, coverage off, and fails when the result differs from the
committed files. That proves the committed record is what the code generates.

| Where | Pythons | When |
|---|---|---|
| CI's `tests_host_record-3.10` job | 3.10 | a pull request or push to `main` changes a file the record is generated from |
| nightly's `host-record` job | every supported Python | every night |
| `make host-record` (run by `make release-campaign`) | every supported Python | each release, or by hand |

`scripts/gate_scope.py` decides which files the record is generated from
(`HOST_RECORD_INPUTS`): `src/otto/`, `tests/unit/host_record/`,
`tests/unit/host/` and `tests/_fixtures/` (what the harness imports),
`tests/_ambient_env.py`, the conftests `tests/conftest.py` and
`tests/unit/conftest.py`, `pyproject.toml` and `uv.lock`, and the lane's own
definition, `noxfile.py`, `.github/workflows/ci.yml` and the
`hostless-setup` action the job uses. The CI job runs for
such a diff on a pull request and on a push to `main`, and is skipped for any
other diff. The required
`tests_hostless-3.10` context needs the job and accepts it skipped, so a
failed run blocks the pull request and a skipped one does not.

When the lane fails because the code changed what otto does, regenerate the
record and its pages, then commit both:

```bash
make host-users                       # rewrite the record and the pages built from it
uv run nox -s tests_host_record-3.10  # the lane, on one Python
```

## Documentation

### Building docs

```bash
make docs          # HTML output + doctests
make doctest       # run doctests only (from .md/.rst files)
make docs-html     # HTML only (warnings are errors)
```

`>>>` examples in `src/otto` run in `make doctest-src` (and the nox `docs`
session), which pass `--doctest-modules`; the flag is not in pytest's `addopts`.

The HTML build needs two system tools the dev environment provides:
`graphviz` (renders the architecture diagrams; provisioned on the dev VM
by the Vagrantfile) and headless Chromium (installed by `make dev` via
`make browsers`).

### Site search

The site's search is [Pagefind](https://pagefind.app), not Sphinx's built-in
index. Every HTML build ends by indexing the finished pages into
`docs/_build/html/pagefind/` (`scripts/docs_search.py`, hooked from
`docs/conf.py`), so `make docs-html`, CI and Read the Docs all build the same
search, and a result opens the section that holds the words.

Each page's **area**, which the search box's *Area* filter narrows by, is the
caption of the `docs/index.rst` toctree it sits under (*Set up a project*,
*Reference*, ...): a new page is placed by the toctree that lists it, with
nothing else to edit. Pages that record rather than explain (the Python API
reference and the pages a renderer writes, `scripts/docs_tree.py`'s
`RENDERED`) rank lower, so the page that explains a term comes before the
pages that only mention it.

`make docs-html` (and the nox `docs` session) then checks the built site's
search in headless Chromium, from the root page and from a page at every
directory depth, served under a `/en/stable/` prefix as Read the Docs serves it
(`scripts/check_docs_search.py`).

The search runs only when the site is served: a page opened from disk shows how
to serve it instead ({doc}`installation`).

### Build-time GUI media and terminal blocks

Screenshots and the animated terminal blocks are **products of the
build**, never committed. On every build, `docs/conf.py` runs two
capture scripts into `docs/_static/generated/` (gitignored):

- `scripts/capture_docs_media.py` serves the real monitor dashboard —
  through the same `DashboardHarness`/`FakeCollector` fixtures the browser
  e2e suite uses — feeds it committed `web/fixtures/` exports through the
  Import front door, and captures screenshots with headless Chromium, each
  clipped to the feature it illustrates rather than the whole page. The
  topology shot uses `web/fixtures/isp-core.json`; the fleet grid, chart,
  element and events shots use `web/fixtures/kitchen-sink.json`. The same
  script renders the fixture coverage report shared with
  `tests/e2e/cov/report_browser/` through the live report renderer and
  photographs each covapp feature — tiers, run drilldowns, context,
  product and ticket pins, the legend, asserted coverage — each still
  clipped to that feature (the `coverage-*.png` images on the `otto cov`
  pages).
- `scripts/capture_docs_termynal.py` scaffolds a demo project with
  `otto init --all` and captures every command's real `--help` output and
  the real tab-completion candidates (via typer's completion protocol),
  emitting one HTML snippet per capture. Pages pull them in with
  `{raw} html :file:` and the vendored `termynal.js` animates them.

The artifacts therefore always match the current code; a CLI or frontend
change shows up in the docs on the next build with zero manual work.

- Regeneration is stamp-cached: each script reruns only when its inputs
  change (the media capture watches `src/otto/monitor`, the coverage
  renderer, the built `src/otto/_webassets` bundles, the harness and report
  fixtures under `tests/_fixtures/`, and the `web/fixtures/` documents; the
  terminal capture watches all of `src/otto`).
  `make docs-media` forces a fresh capture of everything.
- Pages reference the generated files like any other asset; a missing
  screenshot or snippet fails the `-W` build loudly.
- `OTTO_DOCS_MEDIA=placeholder` writes tiny placeholder assets without
  running a browser or the CLI — an emergency escape hatch (e.g. a broken
  Chromium install on a docs host), not a developer convenience.

Not every terminal block is captured: no harness captures
`otto reservation check`, so the table on its CLI page is hand-written and
nothing keeps its box art in step with the code — its columns and values are
the contract.

### Images ship with the docs

Every image a page shows is a file in the tree, never an http(s) URL: the
release's offline docs tarball (see
[Offline documentation](installation.md#offline-documentation)) is read
inside an air gap, where a hotlinked image is a broken one.
`tests/unit/docs/test_docs_images_are_local.py` fails on a remote image in any
docs source. Committed artwork (the index page's hero) lives in
`docs/_static/`; anything derived from the tree is rendered at build time
into `docs/_static/generated/` instead. The overview's supported-Python badge is
one: `scripts/render_python_badge.py` draws it from `pyproject.toml`'s
`Programming Language :: Python :: 3.X` classifiers, so adding or dropping a
Python changes the badge with no docs edit.

### Dependency page gates

Two tables on {doc}`dependencies` are gated rather than hand-maintained, both
in `make docs-lint` and `nox -s docs`. `scripts/check_docs_dependency_table.py`
checks the *Direct runtime dependencies* table (floors and
[upper bounds](#dependency-bounds)) against `pyproject.toml`.
`scripts/check_docs_wheel_matrix.py` re-derives the *Native-extension
dependencies* table — the package set, each wheel-matrix label, and the
per-version wheel coverage — plus the air-gap download loop's Python list on
{doc}`installation`, from
the committed `uv.lock` and `[project] classifiers`, and fails on drift, so a
dependency that starts or stops shipping binary wheels breaks the docs build
rather than the next air-gapped install.
Its *Known gaps* claims about the Jsonnet binding are checked by
`make check-jsonnet-markers` (`scripts/check_jsonnet_markers.py`): a binary-only
`uv pip compile` per target platform and Python must install `gojsonnet` where
the page says it installs, and the documented musl gap must fail naming it. It reaches
PyPI, so it is not part of `make docs-lint` or the local gate; CI's
`lint-python` job runs it on every pull request, and
`tests/unit/test_jsonnet_markers.py` drives the same logic offline.

### Documentation layout

```text
docs/
├── overview.md               # Start here: what otto is
├── installation.md           # Start here: install flows, air-gapped, teams, offline docs
├── tasks.md                  # Start here: goals, each linked to the section that answers it
├── setup/                    # Set up a project: scaffold, products, tests, coverage
├── use/                      # Use a project: driving a project someone else set up
├── extend/                   # Extend otto: custom products, hosts, parsers, backends, library use
├── cli/                      # Reference: one page per command, mirroring otto's command tree
├── configuration/            # Reference: settings.toml, lab.json, host sources and options
├── glossary.md               # Reference: otto's core terms, each linked to its home section
├── api/                      # Reference: API (reStructuredText, auto-generated)
├── architecture/             # Developing otto: how otto is built and why
├── developing/               # Developing otto: section hub and the bed case study
├── contributing.md           # This page
└── examples/                 # checked-in example projects pages include; not Sphinx sources
```

CLI usage goes in `cli/`, on the page for the command it serves —
that tree mirrors `otto`'s own command tree, so a new subcommand gets a page
under its verb's directory and an entry in that verb's toctree.  Pages are
grouped by reader: setting up a project, including writing its tests and instructions, goes in
`setup/`; driving an existing project goes in `use/`; extending otto or using
it from Python goes in `extend/`. A page has exactly one toctree parent, and
other hubs link to it.  A new core term gets an entry in
{doc}`glossary`, and a `setup/` page links an otto-specific term with
the `term` role on its first prose use, never in a heading or in code.  API
reference pages live in `api/`. Each namespace declared in
`api/public.toml` has one page, a bare `.. automodule::` that renders its
`__all__` (the *Public API*). Every other module renders under
`api/internals/` with `:ignore-module-all:` (the *Internals*). A new
declared namespace gets a public page and a new internal module an
Internals page; `tests/unit/docs/test_api_reference_split.py` refuses
anything else.  Design rationale and subsystem
internals belong in `architecture/` — when a change alters how a
subsystem works (not just what it does), update the matching
architecture page in the same PR.

Every page is exactly one [Diátaxis](https://diataxis.fr) type, except a
section's index page, `glossary.md`, `tasks.md`, the pages under
`architecture/`, `superpowers/`, `release-notes/`, `api/` and `developing/`, and
the two maintainer pages that the Developing otto toctree also lists,
`contributing.md` and `release_process.md`.
The type is named by one line directly under the page's title, exactly
`*Tutorial.*`, `*How-to guide.*`, `*Reference.*` or `*Explanation.*`, and by
the captioned toctree that lists the page in its section index. Where a
section's toctree captions are already structural (`cli/`'s Subcommands, and
CLI topics' Every command and per-command captions, which
`tests/unit/docs/test_cli_tree.py` keeps to commands and to topics
respectively) or name an audience (the root
index's Start here), the type line alone names the type. A
**tutorial** walks a newcomer through one worked project in order. A **how-to
guide** gets a reader who knows the basics through one task. **Reference**
states rules, fields, flags and errors for lookup, with no walkthrough.
**Explanation** says why. When a page needs material of another type, link to
that type's page and do not restate it; if that page does not exist, create it
in the same change. A how-to may carry the one rule its steps depend on in a
sentence, with a link to the reference.

### A page opens with a lead line

A reader who lands on a page from search decides from its first lines whether
it is the right page. So every page in `setup/`, `configuration/`, `cli/` and
`extend/` opens with a **lead line**: its first paragraph, at most two
sentences, directly under the type line (or under the title, on a page without
one). It says:

- what the page gets a reader done, or what it lists, in the reader's terms;
- where to go instead, as a link, for the page a reader most plausibly meant
  given this page's title: "To change how one product installs on one host,
  see …". That is never a prerequisite, and never the section index except
  from an index. The wording of the pointer is free.

Background, definitions and prerequisites come after the lead line, never
before it. A section index's lead line says what its pages cover and names the
section that covers the rest.

### User pages cite only what a reader has

A page outside Developing otto must not require otto's maintainer checkout or
infrastructure: its reader has the published site, otto's shipped sources and
the example projects, nothing more. `make docs-lint` (and `nox -s docs`)
enforces it with `scripts/lint_docs_citations.py`, which skips the Developing
otto pages (`developing/`, `architecture/`, this page and
{doc}`release_process`) and generated pages. Its six rules:

- **include:** a `literalinclude` or `include` target lands in `docs/examples/` or `src/otto/`.
- **download:** a `download` target lands in `docs/examples/` or the built example archives.
- **link:** a relative link that resolves inside the checkout stays inside `docs/` or `src/otto/`.
- **path:** a path in code never names a tracked `scripts/` file and never starts in one of otto's other tracked two-level directories (such as `tests/unit/`; `docs/examples/` and `src/otto/` are the reader's), unless an example project has the same path.
- **make:** a `make` command in code names no maintainer target, such as `make kmodcov`.
- **issue:** no `(#NNN` or `issue #NNN` reference, in prose or code.

HTML comments in Markdown and comments in RST are invisible to it, so a
maintainer note can sit in one; Markdown's 4-space indented code blocks are read
as prose, a known gap, so put code in a fence. A `make -C dir` or `make -f file`
that names some other Makefile is not otto's and is never checked; `make -C .`
and `make -f Makefile` still are. A page that a pending docs track will rewrite
carries an exact ceiling of findings in `EXEMPT`: a fix lowers the ceiling, a
new finding fails, and the list only shrinks until each track lands.

### Prose lint

[Vale](https://vale.sh) checks the prose of every docs line a pull request adds
or edits. `make docs-prose` runs it locally against `origin/main` (`BASE=`
names another base), and CI's `docs` job runs it against the pull request's
base. It compares commits, so commit before you run it. Lines a change does
not touch are not judged, so a page's older findings wait until someone edits
those lines.

The rules are Google's developer style (vendored in `.vale/styles/Google/`),
less the rules `.vale.ini` turns off where otto's house style differs, plus
otto's own in `.vale/styles/otto/`. Each rule has a level: error, warning or
suggestion. For now only **errors** are reported, and any error on a changed
line fails. Warnings, then suggestions, follow by lowering `MinAlertLevel` in
`.vale.ini`, once the docs are ready for them.

The errors checked today:

- **Spelling:** a word must be in the dictionary or in otto's vocabulary,
  `.vale/styles/config/vocabularies/otto/accept.txt`. A possessive (`uv's`)
  is not spell-checked. Add a real term to the vocabulary, one per line, written
  `(?i)term` unless its case matters; put a name from code in backticks
  instead.
- **Google's and Vale's:** among them no Latin abbreviations (`for example`,
  not `e.g.`), no `-ly` adverb hyphenated to its word (`locally modified`), no
  optional plurals (`file(s)`), numbers with their units spaced (`5 s`),
  ordinals spelled out, and no word repeated (`the the`).

The warnings waiting for the next step include otto's filler words (`simply`,
`obviously`, `basically`, `of course`), sentences over 40 words, `will` for
what happens now, and first person outside the reader-voiced lists.

Passive voice is not linted: it stays a review judgement. Vale reads a
backtick fence as code, so it skips the prose in a backtick `{note}` fence. It
checks a `:::{note}` fence. A finding sits on the line its match starts on, so
a sentence that starts on an untouched line is not judged.

To fix a finding, rewrite the line. When a rule is wrong for otto across the
docs, turn it off in `.vale.ini` with a comment saying why. A section for
named pages is only for a page written in another voice, as the reader-voiced
lists in `tasks.md` and `overview.md` are.

### Measuring findability

A page can read clearly and still go unfound. A **findability study** measures
whether a reader who knows nothing about otto can reach the page that answers
a real question, using only the published site's navigation and search. It
complements a reader review of a page: that review checks the page reads
clearly, the study that a reader can find it. It is part of every change to a user page,
and it is a review step, not a CI check: the readers are a model, so a run is
judged, never gated. The final branch review checks that the table is on the
pull request; nothing else makes the step happen.

- **A pull request that adds or changes a user page** (`index.rst`, `setup/`,
  `configuration/`, `cli/`, `extend/`, `use/`, `tasks.md`, `installation.md`,
  `overview.md`, `glossary.md`) runs the tasks those pages answer, on its own
  built site, before its final review: `prepare <run> --changed origin/main`
  picks them from the committed diff. A section's index page, or
  `cli/topics.md`, which lists the CLI's topic pages, takes every task
  answered in its directory; the home page, `tasks.md` and `overview.md` take
  the whole set. A new page, other than an index or `cli/topics.md`, comes
  with a task: the question it exists to answer, in a reader's words;
  `prepare` refuses a new page no task answers. A changed page no task
  answers is listed; add its task when the change is about what a reader
  comes to that page for. A pull
  request that changes a rendered page's source (its renderer or its data) or
  a file under `docs/examples/` that pages include names the tasks of the
  pages it changes with `--task`, since those pages are not in the diff. A fix
  that changes no heading, title, lead line or link and rewrites no more than
  a sentence (a typo, a sentence's grammar) is exempt; say so in the pull
  request.
- **A restructure** (pages moved or renamed, sections regrouped, the
  navigation, theme or search changed) runs the whole set before and after,
  and compares the two runs. `prepare --changed` runs the whole set on its own
  when the branch changes `docs/conf.py`, `docs/_templates/`, `docs/_static/`,
  `docs/_ext/` or the search scripts.

A task that gives up or answers the wrong page is rerun once; a repeated miss
is a review finding, fixed before the pull request lands like any other. So is
a task that takes more than two steps over its last recorded run, on the rerun
too. Its last recorded run is the most recent table that ran it: the baseline
on #1431, or a later pull request's. A task that also misses on the base
commit's site is not this pull request's to fix: record it on the pull request
and file an issue. The places readers got stuck become the next structure and
search fixes.

The task set is `scripts/findability_tasks/`, one file per docs area: each task
is a question in a reader's own words, the pages that answer it outright, and
where it came from. A task goes in the file of the area its first answer page
is in: `cli.toml` for a `cli/` page, `start.toml` for a top-level page. The
directory's `README.md` lists the files. Two pull requests that add tasks in
different areas then never conflict. Keep the set fixed between the runs you
compare; a new task's first run is its own baseline. A pull request that adds a
task tells the other sessions at work, and they agree which lands first; the
second rebases before its gate.

1. Build the site and its search index from the commit you are measuring:
   `make docs`. A study measures the built site, so a stale build measures the
   wrong commit. Then `uv run python scripts/findability.py check` confirms the
   reader's tool still sees the sidebar and the search: a theme or Pagefind
   upgrade can change the markup it reads.
2. Prepare a new run directory:
   `uv run python scripts/findability.py prepare <run> --changed origin/main`
   for a pull request's tasks, or without `--changed` for the whole set (a
   restructure, or a baseline); `--task <id>` names tasks. It writes one wrapper
   per task, `<run>/<task id>.sh`, which runs the reader's tool with that task's
   trail, and `<run>/tasks.md`, listing each task's question and wrapper. It
   refuses a directory that already holds files, since a reused one would add
   to the old trails.
3. For each task, start one reader with the prompt below, filling in the task's
   question and wrapper from `tasks.md`. Use the same small model for every
   task and every run you compare (Haiku; Sonnet if Haiku is unavailable), and
   note which one with the table.
4. Score the run: `uv run python scripts/findability.py score <run>`. It
   prints one row per task: found, wrong, gave up or no trail; the steps taken;
   the first step that put an answer page in front of the reader; the pages
   opened; and the searches. A task over the command limit is marked. The
   trail is what is scored, never the reader's own account.
5. Record the table on the pull request (or issue) the run belongs to, with the
   reader model, the commit measured, and a note per stuck task from the
   reader's two-line account: where it looked and what misled it. When
   `prepare --changed` finds nothing to run, record "no task touched" and the
   pages it listed as uncovered.

The reader runs in a checkout, so it could read the task file and its answers;
the prompt forbids that, and a found task with no first-surfaced step (no
search or link ever showed it an answer page) is a protocol miss, not a find.

The reader's prompt, the same every run:

```text
You are new to otto, a test-automation tool, and know nothing about it.
Find the page of its documentation that answers this question:

    <the task's question>

Use only these commands, and nothing else: no other file, no source code,
no web access, no prior knowledge of otto, no other tools.

    <wrapper> search "<words>" [--area "<area>"]
    <wrapper> open <page> [--offset <n>]
    <wrapper> answer <page>

Start from the home page (open index.html) or a search, as a person on the
site would. Stop after 12 commands. When you find the page, run answer with
it; if you cannot, stop without answering. Then say in two lines where you
looked and what misled you, if anything.
```

The tool (`scripts/findability.py`) shows a reader what a person on the site
sees: the site's own search, with the sections the search box would show, and
each page's title, sidebar, contents, text and links. `make docs` runs its
`check`, so a theme or search change that blinds it fails the build.

### Docstring rules of thumb

- **New public function or class?** Add a Google-style docstring with a
  one-line summary, Args/Returns sections, and a `>>>` example if the
  function is pure and deterministic.
- **Changed a function's signature or behavior?** Update its docstring and
  any `>>>` examples to match.  Stale doctests will fail in CI.
- **Async, I/O, or nondeterministic code?** Write a docstring with `>>>`
  examples.  Also test these in `tests/unit/`.
- **Keep doctests minimal.** 2-4 lines showing the happy path is enough.
  Edge cases belong in unit tests.
- **A CLI command's help is user text.** Typer shows a command's docstring as
  its `--help`, so for a command or group callback write plain language for the
  person typing it: single backticks around a literal command or flag, no
  reStructuredText (double backticks, roles, `*emphasis*`), no references to
  specs or internals. Put developer notes in a `# Developer note:` comment
  directly below the docstring. For an `otto host` verb the docstring stays API
  documentation and `@cli_exposed(help_=...)` carries the user text.
  Typer renders help as Rich markup, so a literal `[` must be escaped: write
  `\\[coverage.tickets]` in the Python string, or the settings section name
  vanishes from the rendered help.
  `tests/unit/cli/test_help_text_user_facing.py` fails on markup in any built-in
  command's help, and on any help string that renders with words missing.

### Doctest quick reference

In Python source files (collected by pytest):

<!-- doctest-lint: ignore -->
```python
def add(a: int, b: int) -> int:
    """Add two numbers.

    >>> add(1, 2)
    3
    """
    return a + b
```

In Markdown documentation files (collected by Sphinx):

````markdown
```{doctest}
>>> from otto import Status
>>> Status.Success
<Status.Success: 0>
```
````

`doctest_global_setup` in `docs/conf.py` preloads a few names for the
function doctests autodoc renders from `src/otto`. A docs page still imports
every otto name it uses, in its own code: the docs validator
(`scripts/api_teaching.py`) refuses a page that leans on the setup
(`setup-only-name`). The setup's non-otto helpers (`run`, `GS_EXAMPLE`) need
no import.

### Downloadable example projects

A track's example project lives in `docs/examples/quickstart-<track>/`, and is
a complete project a reader can build: sources, `.otto/` settings, tests.
`make docs` (and `nox -s docs`) checks each one without a lab with
`scripts/check_docs_examples.py`: `otto --list-products`, `otto --lab <lab> -n
run install`, and, when it has a `CMakeLists.txt`, a cmake build and `ctest`.
Then, for each `[[docker.use_cases]]` name it declares, it previews `otto --lab
<lab> -n docker compose build <use-case>` and `... up <use-case>`. These come
after the build because an image's context may be a build directory. The lab is
the project's single literal `[project] lab_patterns` entry, or the only lab it
has. At build time `scripts/build_example_archives.py` packs the project's
tracked files into `docs/_static/generated/examples/<track>.tar.gz`, and the
track's page links that archive:

```text
{download}`quickstart-shell.tar.gz </_static/generated/examples/quickstart-shell.tar.gz>`
```

Only tracked files ship, so commit a file before its page relies on it being
in the download. Projects that must unpack side by side, because one loads
another's code by a relative path, ship as one archive: the script's
`BUNDLES` names each such archive and its projects. The bed case study's
`getting-started.tar.gz` is one, holding `getting-started/` and
`getting-started-inventory/`.

Each kind's worked customization ({ref}`class-entries`) sits in one of these
projects as three files: the class, its settings fragment and a
`.dry-run.out` with the `otto -n` output the page shows. The project's own
settings never load them. `tests/unit/docs/test_kind_customization_examples.py`
runs each class's hooks against its plan and fails when a `.dry-run.out` no
longer matches; after changing an example, regenerate the outputs with
`uv run python -m tests.unit.docs.test_kind_customization_examples`.

### Setup and bed-case-study captures

The `docs/setup/` and `docs/developing/bed-case-study/` pages `{literalinclude}` what they show, never
paste it: config and code fragments from the checked-in project
`docs/examples/getting-started/`, and real command output from committed text
files under `docs/examples/captures/`, produced by
`scripts/refresh_docs_captures.py` from the manifest
`docs/examples/captures.toml`. One manifest and one artifact directory serve
every example project. Labless captures
(`labless = true`) are diffed in the docs gate (`nox -s docs`,
`make docs-lint`); bed captures are
diffed by `make docs-captures-check`, which GitHub runs for every change that can move them, and
refreshed by `make docs-captures`. By hand, both need the lab VMs. What differs only from bed to
bed (a build date, a home directory, a forwarded port) is redacted, so both beds print one artifact.
The kernel quickstart loads its module where the module tests do: on the first module guest, on both beds. When the check is red on a line that your change cannot have moved (a package
update on one bed, for example), add a redaction rule for it in a pull request of its own. To refresh one: `uv run --no-sync python
scripts/refresh_docs_captures.py --only <id>`; a capture in an ordered set
(the manifest's `[ordered]` table) refreshes only with its whole set, so
name every id in it. Never edit an artifact by hand
— if a capture drifts, the page's claim drifted with it, and the fix is in
otto, the manifest's redaction rules, or the prose. A rule may change a
line's width: once every rule has run, each log line's `file.py:<n>` column is
re-padded to end at the capture's display width, where Rich put it, so a
replaced value of any width leaves that line the same. A log record that Rich
wraps onto a second row can still drift: the wrap point moves with the width
of the source column and with the raw width of any value a rule replaces in
the message. A failed refresh leaves
the captures it had already written updated and the rest stale (exit 2); fix
the cause and re-run. Every capture runs in the fixed scratch directory
`/tmp/otto-gs` (not `$TMPDIR`), so an artifact's layout is reproducible
regardless of machine or environment — don't refresh two manifests at once on
the same machine, they'd collide on it. The pages show that path in
their examples and tell readers to substitute their own. A capture whose
page's step is "add this table to your settings" can name
`settings_append = "<file>"`, a project-relative TOML fragment appended to the scratch copy's
`.otto/settings.toml` for that capture alone and restored afterwards, so
committing the table doesn't change every other capture of the project.
A doctest on these pages that calls `project.import_init_modules()` imports the
example project's init module, which registers process-global extensions — a
command frame, monitor parsers, a login proxy, a reservation backend — that
every later document in the same `sphinx-build -b doctest` process then sees.

`tests/unit/docs/test_getting_started_example.py` keeps the example project
itself loadable and its claims true: every lab loads through the same code a
user's project does; the inventory twin
(`docs/examples/getting-started-inventory/`) builds the same `unix` lab as the
inline form, compared field by field and cred by cred; and the example
reservation backend passes conformance with `expect_holders=True` and answers
the inverted `holders` query. `tests/unit/docs/test_getting_started_includes.py`
checks that every `{literalinclude}` under `docs/setup/` and `docs/developing/bed-case-study/` resolves.

Both projects' lab files are Jsonnet templates (`lab_data/lab.jsonnet`), and
the pages include them between `// doc: begin <id>` and `// doc: end <id>`
markers. `tests/unit/docs/test_getting_started_templates.py` holds each
template to the `lab.json` it replaced, kept under `tests/_fixtures/goldens/`
as `getting_started_lab.json` and `getting_started_inventory_lab.json`
(beside the bed cell's `tech1_lab.json`): the inline example renders that
document exactly, and the inventory twin
builds the labs `tests/unit/labs/test_unchanged_loading.py` recorded for the
old file, which also stays one of that test's frozen fixtures. So an edit
that changes what a template renders fails here: make it only as a
deliberate change to the example, with its golden, and expect the bed
captures that print the lab to change. The same test
renders the `jsonnet` blocks the reference pages mark
`<!-- template: <name> -->` (and the source table marked
`<!-- template-source: <name> -->`) against `goldens/pages/<name>.json`.

### Agent skills are generated

The four skills under `src/otto/.agents/skills/` are generated: edit their
templates in `scripts/agent_skills/` (and the guards in
`scripts/agent_skills/facts.toml`), never a `SKILL.md`.
`scripts/gen_agent_skills.py` expands the templates from the docs' captures,
example files and fragments (`docs/examples/agent-skills/`), so:

- After you edit a capture, an example file or a fragment a skill uses, or
  refresh the captures, run `make agent-skills` and commit the regenerated
  `SKILL.md` files. Check that each `lines=A-B` excerpt still shows what the
  skill means: its `[[excerpt]]` anchors in `facts.toml` fail
  `tests/unit/skill/test_skill_guards.py` when the lines move.
- After you edit a docs section that a `<!-- skill:derived DOC#ANCHOR -->`
  block summarises, re-read the skill's summary against the new section and
  update it if what it says changed, then run
  `uv run python scripts/gen_agent_skills.py --stamp` to record the section's
  new hash.

When a skill is out of date, `make docs-lint` fails with
`stale: src/otto/.agents/skills/<name>/SKILL.md (run make agent-skills)`. When
a summarised section changed, generation stops with `error:
scripts/agent_skills/<name>.md:<line>: docs section <DOC#ANCHOR> changed (sha
<new>, stamped <old>); review the summary, then run gen_agent_skills.py
--stamp`, and `test_derived_blocks_current` fails with `<name>.md: <DOC#ANCHOR>
changed; review the summary, then python scripts/gen_agent_skills.py --stamp`.

### Configuration and host pages

Parts of the Configuration tree and the host pages are tied to the code or to
test fixtures, so edit them with the tie in mind:

- **The inventory worked example mirrors a fixture.** The four blocks on
  `docs/configuration/adopting-an-inventory.md` marked
  `<!-- fixture: tech1-inventory/<file> -->` mirror
  `tests/_fixtures/lab_data/tech1-inventory/`
  (`tests/unit/docs/test_inventory_worked_example.py`): the three JSON blocks
  must parse to the fixture files, and the TOML block must match the fixture's
  `backend` and `supplies` (its paths differ on purpose). Exactly those four
  markers must be present; the NetBox block is unguarded.
  `tests/unit/labs/test_inventory_equivalence.py` proves the fixture's
  referenced hosts build identically to the same hosts declared inline.
- **The lab-config example is an excerpt.** The *Example* on
  `docs/configuration/lab-config.md` is taken from the document
  `tests/_fixtures/lab_data/tech1/lab.jsonnet` renders, trimmed to two
  elements, with fewer resources and host fields. Nothing compares the two, so
  keep them in step by hand. That rendered document equals
  `tests/_fixtures/goldens/tech1_lab.json`, the cell's old hand-written file
  kept byte for byte, section for section
  (`tests/unit/labs/test_testbed_templates.py`), so an edit to the bed edits
  both files in one commit.
- **The lab reference is an index plus one page per area.**
  `docs/configuration/lab-config.md` holds a minimal lab, the list of area
  pages under `docs/configuration/lab/`, and the whole-lab example. A new
  lab-data area gets its own page there, listed in the index's toctree and
  its one-line list; `tests/unit/docs/test_lab_config_split.py` checks both.
- **Every lab-data field needs a row.**
  `tests/unit/docs/test_lab_config_field_coverage.py` fails when a field of a
  lab-data spec model has no row on any page under
  `docs/configuration/lab/`, or an inventory record
  field has none in `inventory.md`'s *Record fields* table. It proves presence,
  not placement.
- **`docs/cli/host/families.md` is generated.**
  `scripts/render_support_matrix.py` renders it from the `capabilities`
  declaration on each host class (the meaning rows come from
  `src/otto/host/capability_grid.py`) on every Sphinx build. The page is
  committed, and `tests/unit/test_support_matrix.py` fails when it is not
  byte-for-byte what the tree would generate; edit the renderer or the
  declaration, then run `uv run python -m scripts.render_support_matrix`.
- **`docs/command-contracts/` is generated** by the
  same script, from the `@pytest.mark.entries(...)` marker on each command
  contract under `tests/conformance/` and every `Limitation` declared on a
  built-in command frame (`exact_output`), on the session manager's exec
  (`SESSION_EXEC_LIMITATIONS`) or on a console setting. `index.md` is the
  overview and holds everything the commands share (the sessions, what the
  promises mean, the declared exceptions, what is undefined); each command
  gets a page of its own with its sessions and promise tables. Which page an entry's promises go on is
  `ENTRY_VOICE` in the script, and a command's page words are its
  `COMMAND_PAGES` entry, so a new command is one `ENTRY_VOICE` line per entry,
  one `COMMAND_PAGES` entry and its contracts. The pages are committed and
  compared byte for byte the same way (`--check` also fails on a page no
  command generates any more): declare the limitation next to the code it
  applies to, then regenerate the pages.

### Adding a behaviour promise

A promise about what a host does is one row of the
[host conformance results](architecture/support-matrix.md). A promise about a
command also reaches the {ref}`command contract pages <command-contracts>`. **One row is
one promise, and each of its test items asks it on one route** (one host, entry, login,
transfer and so on). A test that asks two things is two rows.

1. **The row.** Add a `Surface` to `SURFACES` (`tests/_fixtures/support_matrix.py`).
2. **The words.** Add its `VOICE` entry in `scripts/render_support_matrix.py`. Where one
   entry's items ask less than another's, give that entry its own sentence in
   `entry_capabilities`, and its own reason in `reader_entry_narrowed`.
3. **The contract test**, under `tests/conformance/`. Its module's `applicable_cell` says
   which cells can be asked. Only a module that draws from them also has `applies`, the same
   rule without the draw. Its marks say which items there are:

   | Mark | One item for each |
   |---|---|
   | `entries` | way a command is sent: `run`, `exec`, `session`, `app_shell`, `login` |
   | `legs` | further login of the host: `proxied`, `chained`, `own-credential` |
   | `terminals` | value of `terminal` |
   | `landings` | way the session is set up: `own`, or `hooked` where the cell has a hook |
   | `logins` | account the call names |

   A mark only makes the items. The test passes the value on to the call itself, for example
   with `terminal_keyword(resolved)`; else the item reports a call it did not make. With
   `hooked` alone, a cell that has no hook is still asked: `applicable_cell` has to leave it out.
   A case that a mark can express is never a loop
   in the test. `user=`, `as_user()` and `sudo=` are options of a call and stay inside an item.
4. **The expected results.** Every route is expected to work. Where that is not so today, add an
   entry to `tests/conformance/expected.toml`, whose first lines explain each field:

   ```toml
   [[transfer-path-space.known_failure]]
   issue = 1671
   says  = "a get over `scp` splits a remote name with a space into two names"
   where = { transfer = ["scp"] }
   fails = ["get"]
   ```

   The name is the row's id and the kind: `known_failure` for a filed defect, `refuses` for what
   otto refuses on purpose, `not_covered` for what no test can ask, `expects` for an answer that
   differs by route. `says` is one sentence, which the results page prints. The entry
   decides, for the whole suite: a test never names an issue or a route that fails. A part that
   is expected to fail and passes turns the lane red, and so does any other part that fails.

   An item that can fail needs named parts. `asked_parts` in the module lists every part the
   item asks. Give that list to `Parts` and end the test with `finish()`, which raises what
   failed: a part missing from the list fails the item, and so does a listed part that was not
   asked. If a failed part leaves nothing to ask another from, say so with `Parts.leave`, name
   the other under `hides`, and give `Parts` the route's `known_failure(...)`
   (`tests/conformance/_promise.py`) as well. Any failed assertion in a named part counts as the known
   failure. To bind it to the defect, pass `known=` to `bounded`: whether what you saw has the
   shape of the defect.
5. **The positive control** (`@pytest.mark.positive_control("<row id>")`). It shows that the
   test's judge accepts an honest result, then refuses it with one thing wrong at a time, the
   last of several included. Check the reason of the refusal too (`assert_refused_because`):
   a judge that fails for another reason proves nothing. It is asked wherever its contract is, so
   it repeats none of the contract's `entries`, `legs`, `terminals`, `landings` and `logins` marks:
   one on a control is not read.
6. **A test only the lab can run.** Add its module to `BED_ONLY_MODULES`
   (`tests/conformance/_venue.py`), and give it a row in `SPECIAL_TREES`
   (`scripts/gate_scope.py`).
7. **The pages.** Run `uv run python -m scripts.render_support_matrix`.

The reasons behind the pieces are in the command-execution conformance design
(`docs/superpowers/specs/2026-11-13-command-execution-conformance-design.md`).

(when-a-promise-gets-weaker)=

### When a promise gets weaker

`make check-breaking` and CI compare what every route promises with the merge base
(`scripts/check_conformance_losses.py`). Each loss needs a line in a commit message. A loss is a
route or a part that is no longer asked or drawn, a part that worked and is now expected to fail,
hidden, refused or not covered, and another issue, refusal, answer or leak. For netcat, whose
promises are the rows of `tests/conformance/_nc_rungs.py`, it is also a netcat or a tool that a
host no longer has, and a host now reached directly that was reached through a hop, or the
other way round. A new route of a behaviour and a machine that were there before has to work, or
it is a loss too. So a new netcat, or a new netcat contract, on a host that lacks a tool is listed
as a loss for each check that needs the tool; the line then says that it is an addition. What a
new behaviour, machine or profile does not do is only listed.

- **Add a known failure.** File the defect and write the entry. If its routes are on `main`
  already, it needs the line: commit, run `make check-breaking`, copy the line it prints into the
  commit message, write the reason, and amend.
- **Fix one.** Delete the entry, or narrow its `where` or `fails` to what is still broken. No line
  is needed.
- **Weaken a promise on purpose.** Rebase on `main` first, because CI compares with its tip. Then
  commit, run the check and copy the line, as above.

```text
Conformance-loss: <behaviour> <number of losses> <digest>: <why this is right>
Conformance-loss: host <host> <number of losses> <digest>: <why this is right>
```

The maintainer reads the lines and the losses in the summary of CI's `lint-python` job, so write
the reason for someone who did not see the change. The line is a footer: it stands with the other
trailers, after a blank line, in a commit with a conventional subject (`test: ...`). Under any
other subject it is not read. A landing has one line for each behaviour, in any of its commits,
and a squash has to keep it. A host that no route is measured on any more has one line of its own
(the second form), for all the routes it had and for no loss of another host. The reason then says
which hosts keep what it promised. The digest is over the very losses of the whole landing, so when they
change, the line is stale and the check prints the new one.

### Declaring a limitation

Where a device or a library makes a promise impossible, declare it on its
owner, never in the docs:

- **The owner** is the command frame (`exact_output` in its own class body;
  not inherited) when the dialect causes it,
  `SESSION_EXEC_LIMITATIONS` (`src/otto/host/session.py`) when the shell
  session an `exec` is typed into does, or
  `ConsoleOptions.declared_limitations` (`src/otto/host/options.py`) when a
  console server does, keyed by the lab-data field that states it, or the
  host family's `HostCapabilities` (`sudo`, `expects`, `user_refusal`) when
  the device cannot honour a `run`/`exec` option at all.
- **The record** is a {class}`~otto.host.limitation.Limitation` with `kind`
  (`"device"` or `"library"`), `affects` (the promise, in a user's words),
  `summary` (one short line with its headline number, for the exceptions
  table), `reason` and `measured_on`.
- **The contract** asserts what holds instead in its own arm, with a witness
  that tells it apart from the ideal.
- **The voice**: the surface's `VOICE` gains a `Branch` whose `declared_by`
  names the declaration, so the page prints its reason and measurements.

The rules behind each are in the
command-execution conformance design
(`docs/superpowers/specs/2026-11-13-command-execution-conformance-design.md`),
section "A declared limitation: typed, owned, with provenance".

### Extend pages

Much of `docs/extend/` is executable, so edit it with
these ties in mind:

- **The custom-backend example runs.**
  `tests/unit/docs/test_extending_backends_example.py` finds the one
  `python` fence on `docs/extend/extending-backends.md` that defines
  `class XmodemTransfer`, `exec`s it as the page spells it, puts it through
  `assert_transfer_backend_conforms` and one real `put_files` of two files.
  Exactly one fence may define that class.
- **Imports on these pages must be public.** `scripts/api_teaching.py` is
  gated in CI; run it locally with `make check-api-teaching`. It reads
  every code block and every inline code span under `docs/` (except
  `docs/superpowers/`) and in the top-level `README.md`, and the whole of
  `docs/examples/` and `src/otto/examples/`. Among other things, it refuses:
  - an import, a dotted access or a `"module:Name"` string that names an
    undeclared path;
  - a star import;
  - a taught use of an otto underscore member;
  - a call that passes a public callable more positional arguments than
    its signature takes (the `positional-call` finding: a `Result` built with
    its status by position, once `status` is keyword-only), in a code block or
    in an inline code span
    of the prose: a sentence's `` `f(a, b)` `` teaches the shape as much as
    a fence does. Write the call as a reader must write it, or describe the
    old shape in words.

  The full list of finding kinds is in that script's module docstring.

  The docs declare nothing. To teach a new name, add it to its namespace's
  `__all__` first ({doc}`api/stability`).

## Printing to the console

### Literal text

A path, a host id, a link or tunnel id, an argv or a URL is text the reader
may copy, and Rich would change it three ways on its way to the screen: it
reads `[red]` as a style tag and deletes it, turns `:smile:` into an emoji,
and wraps a long line mid-token at the console width. Pick the helper by
what the text is:

- **`otto.console.print_literal(text, *, console=None)`** prints a line
  exactly as written, on one line, whatever the width. Use it for any line
  that carries a user's or a host's text. It prints through Rich's global
  console unless you pass `console=` (the output-directory and monitor URL
  lines pass `CONSOLE`).
- **`otto.cli.invoke.print_error`** prints the message as a `Text` in red, so
  user text in it is literal and a caller styles a part with `Text.assemble`.
  A prose line that interpolates user text is
  `rprint(Text.assemble((own, style), user))`, never `escape()` inside a
  markup string.
- **`otto.logger.relay.escape_relayed`** is for foreign text that must stay a
  markup string, because it travels through a log record or a progress
  description. A record that `log_relayed` sent also carries the text before
  escaping, as its `relayed` attribute: read that, never the message, to
  get a relayed line back as the program wrote it.

To style a prefix, build a `rich.text.Text` with `Text.assemble` and
pass that: its styles survive, and the user's text stays a plain span
(`otto.console` is internal, so the docs never teach its import line;
`check-api-teaching` holds them to `api/public.toml`):

```python
from rich.text import Text

print_literal(Text.assemble(("Wrote schemas to", "green"), " ", str(path)))
```

The four flags that make a print literal (`markup=False, emoji=False,
highlight=False, soft_wrap=True`) live only in `print_literal`. Don't spell
them at a call site: a copy that drops one (`emoji=False` was the one that
went missing) is the bug this helper exists to prevent. A CLI module imports
`otto.console` inside the function that prints, beside its other Rich
imports, so no verb's `--help` loads `rich.console`.

### Identifier columns

Every table column whose cells hold an identifier, a path, an address or a
value echoed from config is added with `otto.console.id_column(table,
header, **kwargs)`, and every cell in it goes in through
`otto.console.literal_cell(value)`. The promise is narrow: the cell is
literal (no markup, no `:emoji:` codes), and a cell too wide for its column
folds onto more lines instead of ending in "…". It does not stay on one
line; for a token that must, print it on its own line with `print_literal`.
Columns of otto's own prose keep `add_column` and their usual cells.

Rich's wrapping has two limits that apply at any width, so a reader can
still lose a character:

- a space that lands exactly on a fold is dropped (`"ab cd"` in a 2-wide
  column renders `ab` / `cd`);
- a double-width character cannot render in a column one cell wide, and is
  dropped.

`tests/unit/test_console_literal.py::test_rich_fold_limits_are_pinned` pins
both, so a Rich upgrade that changes them is noticed.

### The width default

The `otto` command's shim (`otto._shim._apply_columns_default`) sets
`COLUMNS` before the CLI imports anything that builds a Rich console: Rich
reads `COLUMNS` once, in `Console.__init__`. The rule the user sees is the
`COLUMNS` row in [Environment variables](cli/environment-variables.md);
the "is this a usable terminal" decision behind it is `otto._terminal`'s, shared
with the `CONSOLE` size pin in `otto.console` and the login's remote terminal
size. Keep both of those in that one module.

The shim sets `LINES` beside it (`_default_lines`) whenever stdout is not a
terminal: under a forced terminal with `TERM=dumb` (CI's `GITHUB_ACTIONS`),
Rich ignores `COLUMNS` unless `LINES` is a number too. An in-process test, which
skips the shim, still renders 80 columns under CI's variables.

- **In-process tests never pass through the shim.** A test that calls the
  Typer app (a `CliRunner`, an in-process `pytest.main`) gets whatever
  `COLUMNS` the worker has, not the shim's default. A test about the default
  width runs otto as a subprocess.
- **The root guard.** A test that does call `_shim.main()` in-process would
  leave `COLUMNS` set in the worker for every later test, so the root
  conftest's autouse `_restore_columns` puts it back to exactly what it was,
  absence included. Restore environment variables through
  `tests/_fixtures/env_guard.py` (`preserved_env_var`, `preserved_timezone`)
  rather than a hand-rolled save-and-restore.
- **Width tests run otto through `run_otto`.** It builds the child's
  environment from scratch, so `TERM` is absent unless a test passes one,
  and it attaches stdin to `/dev/null`, so the child sees no terminal on any
  descriptor. A test that needs the old narrow width passes
  `extra_env={"COLUMNS": "80"}`.

## Coverage reports

### From pytest

```bash
make coverage
```

Any `make coverage-*` target writes the HTML report to `reports/coverage/html`
on its final pytest leg. A bare `pytest` run prints the `term-missing`
console report only. Nox sessions run with coverage off and print none
(the instrumented hostless sessions on the primary Python write a partial
report and enforce no floor; the CI floor is judged on their fold, see the
coverage-floors note at the top of `noxfile.py`). The
HTML tree is asked for per lane, not by `pyproject.toml`'s `addopts`, so the
release legs (the ones the census in `tests/unit/test_lane_invariants.py`
enumerates) do not each rewrite it.

The report shows line and branch coverage, not which tests covered each line.
Runs record no per-test contexts (`--cov-context=test`). Contexts made the
coverage data about 100 times larger, and coverage's reporting step copies
all of the data into memory on each report call. That ran `make release`'s
coverage lane out of memory on the dev VM (#1422).
`tests/unit/test_coverage_floors.py` pins that contexts stay off.

### Manually

```bash
uv run coverage run --source=otto -m otto <subcommand> [args]
uv run coverage html  # writes to reports/coverage/html (see .coveragerc)
```

## Type checking

`ty` (from astral) is being trialled as a replacement for pyright. The
project keeps a `[tool.pyright]` block for Pylance/VS Code, while
`[tool.ty]` drives the CLI checker and the optional ty language server.

```bash
make typecheck     # run ty check against src/ with all rules at error
```

Config lives under `[tool.ty.*]` in `pyproject.toml`. ty is pinned to an
exact version (see the `ty==` pin in `pyproject.toml`) because its 0.0.x
releases allow breaking diagnostic changes between any two versions —
floating the pin would cause unannounced CI churn.

Work the count down with per-line `# ty: ignore[rule-name]` suppressions
(justified in the surrounding context) or by fixing the underlying type.
Do not silence rules globally in `[tool.ty.rules]` — an individual
demotion there needs to be defensible in review.

Use `uv run ty explain rule <name>` for the full rationale and examples
behind any diagnostic.

For VS Code: install the "Astral ty" extension (Ctrl+Shift+P → Extensions
→ search "ty"). It reads `[tool.ty]` from `pyproject.toml`, so LSP
diagnostics and `make typecheck` stay in sync.

## Performance reports

```bash
uv run pyinstrument -o profile.txt -m otto <subcommand> [args]
```

### The import budget

Every command's startup cost is gated in file operations, per surface and per
Python minor. What is counted, how the ceilings and target ratios work, and
the bytecode cache the harness keeps (including how to clear it) are on
[Startup performance on network filesystems](architecture/startup-performance.md#what-holds-these-numbers-in-place).
The workflow:

```bash
make profile                              # enforce the ceilings (scripts/import_budget.py --check)
uv run python scripts/import_budget.py    # print the table, gated and tracked surfaces, without checking
uv run python scripts/import_budget.py --report-json budget.json   # the same, with full breakdowns
make import-snapshot                      # regenerate every minor's ceilings file
make import-snapshot ONLY=help_project_warm   # rewrite only these surfaces' entries
```

- **A release compares against the previous tag, not just the ceilings.**
  `make budget-delta` (a stage of `make release`, after `web-install`)
  measures the nearest tag and HEAD on every nox interpreter, the primary
  first, each in a pristine worktree with its own runtime-only venv, with
  the tip's `import_budget.py` as the one instrument. It judges every
  minor, whatever an earlier one found, then stops once if a surface costs
  more file operations
  than it did at the tag — growth the 10 % headroom would have let through.
  Approvals live in the committed
  `tests/unit/import_budget/approved_growth.json`; see
  [the release process](release_process.md#the-import-budget-delta).
  `BUMP=` and `NEW_VERSION=` stay the release's only command-line knobs.
  A stop's tables name the paths that moved under each grown bucket
  (`FileOps.by_path` in `scripts/import_budget.py`); the paths attribute
  only, and no verdict reads them. Growth or a bucket shuffle is
  measured a second time before it counts, a third when the second
  disagrees, and a minor that never reproduces itself stops as
  inconclusive, naming the surfaces; the tables shown are the deciding
  pair's, or every pair's, labelled, for a minor that stayed
  inconclusive. One operation can land in a different bucket from run to
  run, so two measurements agree when their totals match and no bucket
  moved by more than two, and a move that small is no shuffle; growth
  itself is exact. A reproduced shuffle is judged by the surface's
  approval as growth is: when every bucket that rose is within the entry
  for that surface and minor, it is approved growth beside declines and
  is reported, not a stop; a rise into a bucket no entry approves, or a
  rise beyond what its entry approves, stops and prints the entry it
  warrants. The base's records are cached under
  `reports/budget/<tag>/` of the checkout that measured them (per
  checkout, like every `reports/`) and reused while their measured tree,
  interpreter version and instrument (the harness, the `scripts/uv_env.py`
  it loads and `tests/_fixtures/`, at the tip) still match;
  the tip's are cached the same way under its measured tree (the committed
  tree minus the approvals file), so a commit that edits only the approvals
  file is judged without measuring. Exit 0 is accepted (nothing grew, or every growth is approved);
  exit 1 is a policy stop; exit 2 is invalid evidence or an operational
  failure (a failed sync or measurement, a malformed approvals file, a git
  or filesystem error); the status is the
  worst over the minors. Surfaces the tag cannot run
  (a verb added since, or a run that did not end as the surface expects at
  the tag — its reason is printed) are listed, not judged. The one exception
  is the generated project itself: when its dispatch surface cannot run at the
  tag, every project-based surface is listed with it and the run **stops**
  (exit 1), because no project surface was judged at all. No approval lifts
  that stop; the fix is to make the project load on both sides. Its lab is
  `tests/_fixtures/budget_project_lab.json`, a file of its own that holds only
  fields the previous release also reads (never the bed's lab, which gains
  fields that release cannot read): a deliberate breaking change to lab fields
  edits it in the same pull request. A base whose project did not run is
  never reused from the cache. Each step's elapsed seconds are in
  `reports/budget/run.log`. Each side and minor is measured in
  `$TMPDIR/otto-budget-delta/<side>-<minor>/` (two worktrees and a venv,
  about half a gigabyte, removed before and after every measurement); the
  harness's bytecode cache, `~/.cache/otto/import-budget-pycache`, persists
  and holds one mirror per side and minor. The holder is one per box and per
  `<side>-<minor>`, shared by every checkout of the repository, so two
  releases must not run `make budget-delta` at the same time on one machine:
  each would remove the other's venv, and the loser fails loudly with status
  2, never with a wrong verdict.
- **A pull request runs the same delta in CI.** `budget-scope` asks
  `scripts/gate_scope.py --budget-eligible` whether the diff can move the
  budget (a class that can move a count, or a change to the approvals file)
  and resolves the base with `import_budget_delta.py base-tag --rev
  <merge-base>`. Only then do the `import-budget-delta (<minor>)` legs run,
  each `import_budget_delta.py measure --base-rev <merge-base>` with the
  base's records cached; each uploads its records as the `budget-<minor>`
  artifact (the other environment's numbers for a local run). The oldest and
  the newest supported Python run first. Those between them run only when one
  of the two fails, so that you see every result in one run, or when the
  change touches the approvals file (`--budget-every-python`): an approval
  can name one Python, and the release judges all of them. Read the results of
  the others before you rerun a failed job: on a pull request that leaves the
  approvals file unchanged, they are skipped once the rerun of the first two
  passes, and growth that only they showed no longer fails the check. A run on
  `main` that needs the budget measures every Python. Growth on a Python
  between the two alone can therefore stay unseen until the release; if your
  change depends on the Python version, run `make budget-delta`, which
  measures them all. The one required context is `import-budget`: it accepts a
  skipped leg only when `budget-scope` said that it is not needed. CI runners
  are x86 and the dev VM is ARM64, so each environment compares the tag with
  the tip on itself; one approval applies to both.
- **The measured venv holds otto's runtime dependencies only.** The gating
  test, `--check` and `--update` measure `.venv-budget/<minor>/` of the
  checkout (gitignored), which the harness builds on first use with `uv
  sync --frozen --no-default-groups --python <minor>`: otto installed
  editable, as a user installs it, and no development group. The delta
  syncs its own holder venv the same way. The dev venv would count what
  users never pay for: pytest loads every installed plugin (hypothesis,
  playwright, xdist, cov, repeat) into each `otto test` surface, and the
  headroom would move with dev-tool versions (#1150). The next run
  re-syncs the venv, so a lock change is picked up. `.venv-budget/` is
  safe to delete: the next run rebuilds it. `make clean` leaves it, as it
  leaves `.venv`. `--python PATH` measures the given interpreter as it
  is, for a one-off comparison.
- **Regenerate every interpreter at once.** `make import-snapshot` rewrites
  every `tests/unit/import_budget/ceilings/<major>.<minor>.json` in one run,
  each minor measured in its own runtime-only venv. It first looks up every
  minor's interpreter (`uv python find --system`); when one is missing it
  names it and writes nothing, and it writes no file until every minor has
  measured clean. A new minor first needs a file of its own in that
  directory (any content; the run replaces it). The next Python's file,
  read by nightly's `python-canary`, is regenerated with the rest.
  The run needs an interpreter for every minor that has a ceilings file,
  the next Python's included (`uv python install <minor>` adds one), and
  takes about 30 minutes, measuring the minors one after another.
  `--update` moves ceilings only: a `target_ratio` breach stays red.
- **Add or re-baseline one surface without touching the rest.** `make
  import-snapshot ONLY=<key>[,<key>...]` measures only the named surfaces,
  in every minor, and writes their entries into each ceilings file. Every
  other entry stays byte for byte as it was. A named surface with a
  `target_ratio` also measures `version_project`, the ratio's floor, but
  does not write it. An unknown or tracked key, or a file that is not its
  minor's ceilings, refuses the run before anything is measured.
- **A new completion site needs a map entry, and sometimes a surface.**
  `tests/unit/import_budget/test_completion_coverage.py` fails, naming the
  site, until `SITE_PROFILES` or `HANDOVER_SITES` in
  `scripts/import_budget.py` sends it to a gated surface. A new site of an
  existing kind the shim answers needs nothing. Which map a site belongs in,
  and when a site needs a surface of its own, is on
  [Shell completion and the shim](architecture/subsystems/completion.md#adding-a-completion-site).
- **A new surface is listed where the harness's tests pin the set, and
  baselined in every minor.** Add it to `SURFACES` in `scripts/import_budget.py`, to
  `KNOWN_SURFACES` and, when it runs in the generated project,
  `REPO_SURFACES` in `scripts/import_budget_delta.py`, and to the surface set
  `test_surfaces_table_well_formed` (`tests/unit/import_budget/`) pins.
  Then record it with `make
  import-snapshot ONLY=<key>`, which writes its entry into every minor's
  ceilings file: a gated surface missing from one fails by name.
- **A regeneration locks in declines; a raise needs a reason.** `make
  import-snapshot` writes every surface as measured. Before committing,
  restore the committed entry of each surface where any gated counter
  (`file_ops`, `workspace`, and a TAB's `cache_read_bytes` and
  `cache_io_calls`) rose, unless the commit message says which
  surface grew, by how much, and why the verb needs it; the failure's
  breakdown names what grew. The decision is per gated counter, and an
  entry is kept or taken whole. The same holds for raising a
  `target_ratio`.
- **An advisory `NOTE` is an invitation, not a failure.** It says a counter
  now sits well under its ceiling; regenerate to pin the saving.

### Where the test suite's time goes

Every `make` test target writes JUnit XML under `reports/junit/<target>/`, so
after a gate run the timings are already on disk. `scripts/junit_durations.py`
reads them:

```bash
make unit-outliers                              # the unit tree's slow tests, last coverage-python leg
make unit-outliers UNIT_OUTLIERS_THRESHOLD=0.5  # the same, at or above half a second
make unit-outliers UNIT_OUTLIERS_XML="reports/junit/coverage-unit/coverage-unit.xml reports/junit/coverage-unit-serial/coverage-unit-serial.xml"  # hostless: after make coverage-unit
uv run python scripts/junit_durations.py --by-file reports/junit/coverage-python/*.xml  # per module
uv run python scripts/junit_durations.py --top 40 reports/junit/coverage-python/*.xml   # slowest cases
```

The suite's time splits by venue, and the split is what [the landing's
tip](#gating-a-branch-before-it-lands) is built on: the pull request's CI runs
the hostless half and the bed half, whose three parts are all hosted. Of
`make coverage`'s 5,721 test-seconds on
2026-11-01 (22,887 tests), `tests/unit` held 3,542 and everything outside it
about 2,180, nearly all of it the bed half (the `tests/integration` tree and
the e2e tests marked `integration` or `embedded`; the hostless e2e items are
the small remainder): docker e2e 381, console e2e 344, integration/host 292,
cov e2e 251, cli e2e 215, tunnel e2e 125, busybox_bed 101, link impair 97,
host e2e 92, the rest under 70 each. `make coverage-bed`'s reports
(`reports/junit/coverage-bed/` and `coverage-bed-serial/`) measure the bed
half alone, and each part's (`coverage-bed-unix/`, `coverage-bed-modules/`,
`coverage-bed-guests/`, each with a `-serial` twin but the modules part's) its own. An escalating commit therefore runs no hostless half locally either:
its full gate ends with the bed half; `make coverage-hostless` is the
by-hand certificate when you want one, and CI owns the hostless sessions and
the fold.

`make unit-outliers` reads the two reports `make coverage` (or `make
coverage-python`) last wrote, one for the parallel leg and one for the
`serial_timing` leg, and prints how the `tests/unit` time is spread (count, summed time, nearest-rank p50/p90/p95/p99, and the share held
by tests at or above the threshold, 1 s by default), then every such test,
grouped by file, slowest file first.
A file whose source names `subprocess` or in-process pytest is marked so: a
hint at the kind of cost, read from the text, never a measurement. `make
coverage` prints the ten slowest files the same way after its Python leg, and
only when that leg passes. On a machine without the lab VMs, run `make
coverage-unit` and point `UNIT_OUTLIERS_XML` at its two reports, as above.

It is a report, never a gate: it exits 0 whatever it finds, and what it
cannot read is named and left out (a missing or malformed report, one in an
encoding it cannot read, a test time that is not a number) or quietly dropped
(the hint of a source it cannot read); a failure while reporting is logged
with its traceback, never raised. A wall-clock assertion fails on a loaded
machine with no defect behind it, so a slow test is something to read and act
on, not something to fail a build over. A JUnit
time is setup, call and teardown together; for the split, re-run the file
with pytest's `--durations=N`.

The fourth view is the lane as a whole against its tests:

```bash
uv run python scripts/junit_durations.py --lane-wall reports/junit/coverage-python/*.xml
```

prints, per report, the suite's wall (pytest's whole-session clock, the
`testsuite` element's `time`), its summed test-seconds, their ratio, and when
the suite started. The ratio is the average number of tests in flight over
the wall: how much overlap the lane got, not how busy the CPUs were (a test's
time includes its waits, so sleeps and network calls overlap too). A ratio
near the worker count says the workers stayed busy; one at or below 1 says
the lane ran one test at a time, on `xdist_group`s or on `-n0`. How far
below 1 is the prologue, collection and coverage finalisation, which are in
the wall and in no test's time: the serial `-n0` leg of `make coverage`
reads well below 1 for that reason (about 0.3x on the 4-vCPU dev VM, where
the 2026-10-31 run spent 127 s of wall on 40 s of tests). The wall is the
number to put against a stamp's `elapsed_s` below.

### What a gate costs

Every stamp records what its lane cost, so a proposed saving is argued from
numbers and not from memory. A
[lane stamp](#the-landings-gate-is-stamped) carries a `timing` object:
`started` and `finished` (UTC), `elapsed_s` (whole seconds of elapsed time,
monotonic clock), `interpreter` (the Python `gate_tip.py` itself ran under, the project venv;
a lane's own interpreters are the lane's business), `nproc` (the CPUs the
lane may run on, what `nproc(1)` prints and what `COVERAGE_WORKERS` reads)
and `junit` (the reports under `reports/junit/` the lane wrote: those new or
rewritten between the lane's start and its end). A red marker carries the
same object. A promoted stamp carries none: the lane did not run on that
tree. Timing is a report and
never evidence: the pre-push check does not read it, a stamp without it (or
with a malformed one) is evidence all the same, and a failure while
measuring leaves the lane's verdict and stamp untouched.

`make gate-tip` ends with the table for the run — elapsed, outcome
(`stamped`, `already stamped`, `red`, `not stamped`, `hosted`, `live at push`, or
`missing` in a dry run) and lane — then says what publishing did: `posted
local-gate on <sha>`, `local-gate not posted: <why>`, or, when a red run
flipped a success `HEAD` carried, `posted local-gate failure on <sha>`. On
the dev VM (measured before the Unix lanes moved to GitHub) a tip that reaches no bed lane costs nothing, and one that
reaches the bed half about 19 minutes with `COVERAGE_WORKERS=3` (`make coverage-bed`
takes 18 of them; run as parts, the unix part takes 14, the modules part 4 and the
guests part 8). A change that also reaches `make conformance-bed` adds about 44
minutes. The pre-push hook takes about 20 s on a stamped
tree. A rebase onto a moved `main` costs, for a tip with a bed lane, that lane's minutes, unless
[the carry rule](#the-landings-gate-is-stamped) holds and the bed lane is
carried: seconds.

A batch ([Landing a batch](#landing-a-batch)) is priced by those numbers: a
batch of *n* fixes costs *n* scoped working checks plus one tip gate, where *n*
separate landings cost *n* tip gates. When the batch's tip plan has a bed lane
that is one bed run and one CI run instead of *n* of each.

The stored table for any tree is one command away:

```bash
uv run python scripts/gate_tip.py --timings          # HEAD's tree
uv run python scripts/gate_tip.py --timings <rev>    # a rev, a commit id or a tree id
```

It lists every stamp and red marker the store holds for the tree, oldest
first: elapsed, outcome (`stamped`, `promoted` — the stamp came from another
tree, so no elapsed — or `red`), when it was written, and the lane.

### Register built-ins by reference

A registry's built-in entries are registered in the module that defines the
registry, as a {class}`~otto.registry.Ref` naming the implementation
(`Ref(target="otto.host.transfer.nc:NcFileTransfer")`), never by the implementation
module registering itself on import. Listing the registry then imports
nothing, and a lookup imports only the entry it names. The mechanism and its
guards are on {doc}`architecture/subsystems/registries`.

### Never branch on import state

Startup savings are structural, never conditional.

- **Allowed:**
  - declarative tables (a lazy package's `_LAZY_*` table, a registry's
    references);
  - one configuration line;
  - an override on the class that owns the behaviour;
  - deletion;
  - a function-scope import in the one function that genuinely needs a
    heavy dependency.
- **Not allowed:**
  - branching on import state: `sys.modules` probes, `try: import … except
    ImportError` for speed, or flags recording what is loaded;
  - helpers or guards whose only purpose is dodging an import.
- **A deferral must earn its place.** Each change names its measured saving
  on a gated surface. A change the ceilings cannot see is not made. An
  optimization that cannot be expressed structurally is not made.

`.ast-grep/rules/no-branching-on-import-state.yml` flags a `sys.modules`
probe; its `note:` says what it cannot see, and names the two sites it
allows by exact shape. Neither is a precedent. A new one needs a
maintainer's agreement and its own exemption in the rule.

### Import bans

The ceilings measure cost; they do not say which import caused it. Two
layers name an edge that regrows:

- **Direct edges** are ast-grep rules, run by `make lint-arch`, and name the
  offending line itself:
  `.ast-grep/rules/lazy-package-init-stays-lazy.yml` keeps every package's
  `__init__` free of eager imports, and
  `.ast-grep/rules/cli-command-no-module-scope-heavy-import.yml` keeps a short
  denylist of heavy modules off the top of `src/otto/cli/` modules. A new
  denylist entry needs a measured cut behind it; the rule's `note:` lists the
  current ones. `tests/unit/test_import_ban_rules.py` keeps that denylist in
  step with the lazy tables: a lazy name that loads a denylisted module is
  banned too.
- **Transitive edges** are rows in `IMPORT_CONTRACTS` in
  `tests/unit/test_import_contracts.py`: an import statement mapped to the
  modules it must never load. A failing row prints the chain of imports that
  loaded the module, ending at the line that imported it; the last otto frame
  in that chain is the edge to cut. `IMPORT_MUST_LOAD` in the same file is
  the positive control: what an entry must load, so that a row cannot pass
  by loading nothing at all. `IMPORT_ONLY_DECLARED` is the allowlist form,
  for a module every layer reads: importing it may load, of otto's own
  modules, only itself and what `tach.toml` declares it depends on, so a new
  import fails without anyone having thought to forbid it. tach's list says
  what a module may import anywhere, so a row names the dependencies its
  module imports only inside a function; those must not load at import, and
  every other declared dependency must.

### Duplicated code

Two kinds, caught two ways.

A block copied between modules is the textual kind, and
`scripts/check_duplicate_code.py` (`make lint-arch`, `nox -s lint`) catches
it: pylint's similarities checker reports every pair of `src/otto` modules
sharing six or more consecutive lines, comments, docstrings and imports left
out, and the gate compares the pairs against
`scripts/duplicate_code_baseline.txt`. The contract is `tach.toml`'s ratchet:
a pair the baseline does not list fails, and so does a listed pair that no
longer reports — remove its line in the same change, so the file only
shrinks. Pairs are keyed on module names, not line numbers, so an edit above
a clone does not move it out of the baseline. The remedy for a new pair is
one function the copies call; `--write` regenerates the file, and an added
line in its diff is a new clone to fold, not a baseline to accept.

The same decision computed at two entry points in different words — a
constant restated where another site calls a resolver, an open sequence
re-spelled with a subset of its steps, a command string rebuilt by hand, a
retry loop beside `otto.utils.wait_for` — is the semantic kind, and no
detector sees it. AGENTS.md's "one decision, one place" rule is the gate:
find the site that already decides it before writing, and a review names
every restatement with the existing site's path. The deadline-poll rule
(`.ast-grep/rules/no-handrolled-deadline-poll.yml`) covers the one shape of
it that an AST pattern can express: a poll whose deadline is spelled as a
`range()` count times a sleep is the same poll as a clock-spelled one, and
goes through `wait_for` / `wait_for_async` like the rest.

### Checks of a kind

Code that asks a host, a command frame or a connection which class or
registered name it has (`isinstance(host, EmbeddedHost)`, `term == "telnet"`)
is written for the kinds its author knew: a host class, frame or connection
type that a project registers lands on whichever side it happens to match,
which nobody decided. AGENTS.md's "facts, not kinds" rule says what to read
instead.

`scripts/kind_checks.py` finds these places in `src/otto` and
`tests/conformance`: a comparison, an `isinstance` or `issubclass` call, or a
`case` pattern that holds a host or frame class otto ships, an attribute of
one (`BashFrame.type_name`), a registered connection, family or frame name
as a string, or a module constant that holds one; a fact named after a kind
(`is_zephyr`, `_is_container`) in `src/otto`; and a hand-written
`applicable_cell` in `tests/conformance`. Each place is reported under its
rule id: `no-host-class-check`, `no-frame-class-check`,
`no-connection-name-compare`, `no-host-family-name-compare`,
`no-frame-name-compare`, `no-kind-named-fact` or
`no-handwritten-applicable-cell`; a comparison chain that holds a stock value
is refused as `no-chained-kind-compare`. What the check follows, and what it
does not, is the contract in its docstring.

`scripts/shrinking_rules_baseline.txt` counts today's places per rule, kind
and file. `uv run python scripts/check_shrinking_rules.py` (run by
`make lint-arch` and `nox -s lint`) compares the tree with it in both
directions and prints `shrinking rules: N places known, nothing new` when
they agree. `--write` rewrites the list from the tree. `--against REF`
compares the list with the list at the merge base of REF and HEAD:
`make check-breaking`, the pre-push hook and CI run it, and no rule may count
more places of a kind than there, or a rule and kind the list there lacks. A
place may move between files.

When the check fails:

- A new place is printed with its rule's message. Read a named fact instead
  (for a host, a field or property with a default that the host entry, the
  OS profile and the host class can override; for a frame or a connection, a
  property of its class), and add it to the class that owns it if it is
  missing. Never raise a count.
- A value that only shares a stock spelling (a dial mode, a product's kind,
  a host id) is no check of a kind: add a row with its reason to `NOT_A_KIND`
  (by what the other operand ends in) or `NOT_A_KIND_BINDINGS` (a module
  constant, for the strings it names) in `scripts/kind_checks.py`.
- A place that has gone prints the line to write: lower the list in the same
  change, by hand or with `--write`, and review the diff.
- A file the check cannot read or analyse is named with its error, and the
  check fails until the file parses.

The check does not see a lookup keyed by a kind (`{"ssh": f}[host.term]`,
`.get(host.term)`), a method on a kind's name (`host.term.startswith("ssh")`)
or a class's name compared as a string (`type(host).__name__ == "UnixHost"`):
review owns those.

A change to the check's tables, its exclusions or its reach is a change of
policy, and the pull request that makes it says so. A change that makes the
check find places it did not find before also raises `FINDER_VERSION` in
`scripts/kind_checks.py`, which is the list's first line: `make lint-arch`
refuses a list of another version, and `--against` does not compare lists
written by different finder versions, so the change can land with its new
places in the list. CI prints a warning on the pull request when it skips
that comparison.

## AI-Assisted Contributions

AI coding tools (e.g., GitHub Copilot, Claude, Cursor) are permitted for
contributions to otto. If your PR contains AI-assisted code, please note it
in the PR description. Regardless of how code was generated, contributors
are responsible for understanding, testing, and owning what they submit.

AI-assisted commits carry an `Assisted-by:` trailer naming the model that
actually produced the work — the trailer is a per-commit provenance claim, so a
stale or approximate name defeats its purpose. An AI agent writes the trailer
into the commit message itself; nothing adds it for you.

### Review tiers

AI-assisted work is reviewed in tiers, and the tier is a property of the whole
landing:

- **Full tier.** Every landing gets a design review by two independent models,
  a plan check, an implementation review per task and a final branch review by
  two models.
- **Batch tier.** A batch of XS/S changes gets one design check per batch
  plan, the implementation review per fix and one final branch review of the
  batch. A change is XS/S when it is under about two hundred changed lines in
  one package, has no public-API or breaking change, and has no bed lane in
  its own plan.

The tier is decided from the whole landing, not per fix, and is independent of
the gate class: a landing's gate says what must run, its tier says how it is
reviewed.
