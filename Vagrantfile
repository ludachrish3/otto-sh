
# TODO: Add this step to the dev README
# Must install the vagrant hostmanager plugin
# vagrant plugin install vagrant-hostmanager

# Shared Zephyr-SDK install step, used by both the dev VM (arm-zephyr-eabi, for
# building the mps2_an385 coverage product + running the cross-gcov report) and
# the zephyr VM (the cov base's arm toolchain). Returns an inline shell snippet
# that installs the given toolchain from each named SDK version, idempotently:
#   - SDK dir + toolchain present -> skip.
#   - SDK dir absent              -> download + unpack the minimal tarball, then
#                                    `setup.sh -t <toolchain> -h -c` (host tools +
#                                    register the Zephyr-SDK CMake package).
#   - SDK dir present, toolchain absent -> add just that toolchain
#                                    (`setup.sh -t <toolchain> -c`), no re-download.
#                                    This is how the zephyr VM layers
#                                    arm-zephyr-eabi onto a 0.16.8 SDK that already
#                                    carries x86_64-zephyr-elf.
# SDK install dirs are version-named (~/zephyr-sdk-<ver>), so multiple SDKs and
# toolchains coexist. The per-host-arch tarball is resolved at runtime.
def zephyr_sdk_install(toolchain, versions)
  <<-SHELL
    set -euo pipefail
    case "$(uname -m)" in
        x86_64)  SDK_HOST="linux-x86_64"  ;;
        aarch64) SDK_HOST="linux-aarch64" ;;
        *) echo "unsupported host arch $(uname -m) for Zephyr SDK" >&2; exit 1 ;;
    esac
    for ZSDK in #{versions.join(" ")}; do
        SDK_DIR="${HOME}/zephyr-sdk-${ZSDK}"
        # Toolchain layout differs by SDK release: 0.16.x is flat
        # (<sdk>/<toolchain>); 1.0+ nests it under <sdk>/gnu/<toolchain>. Locate
        # it either way so the "already present" skip works across both (else a
        # 1.0+ SDK re-downloads its toolchain on every provision). Guarded on
        # the SDK dir existing: `find` on a missing path exits 1, which under
        # `set -euo pipefail` aborts the provisioner outright — on a fresh VM
        # that killed this script here, before the install branch below could
        # ever run, and with no output at all (stderr was swallowed).
        TC_DIR=""
        if [ -d "${SDK_DIR}" ]; then
            TC_DIR="$(find "${SDK_DIR}" -maxdepth 2 -type d -name "#{toolchain}" | head -1)"
        fi
        if [ -n "${TC_DIR}" ]; then
            echo "Zephyr SDK ${ZSDK} #{toolchain} already present (${TC_DIR})."
        elif [ ! -d "${SDK_DIR}" ]; then
            echo "=== installing Zephyr SDK ${ZSDK} (#{toolchain}) ==="
            cd "${HOME}"
            SDK_TARBALL="zephyr-sdk-${ZSDK}_${SDK_HOST}_minimal.tar.xz"
            wget -q "https://github.com/zephyrproject-rtos/sdk-ng/releases/download/v${ZSDK}/${SDK_TARBALL}"
            tar xf "${SDK_TARBALL}"
            rm "${SDK_TARBALL}"
            ( cd "${SDK_DIR}" && ./setup.sh -t #{toolchain} -h -c )
        else
            echo "=== adding #{toolchain} toolchain to existing Zephyr SDK ${ZSDK} ==="
            ( cd "${SDK_DIR}" && ./setup.sh -t #{toolchain} -c )
        fi
        GCOV="$(find "${SDK_DIR}" -maxdepth 4 -name "#{toolchain}-gcov" 2>/dev/null | head -1)"
        if [ -n "${GCOV}" ]; then ls -l "${GCOV}"; else echo "WARNING: #{toolchain}-gcov not found under ${SDK_DIR}"; fi
    done
  SHELL
end

# Per-version Zephyr workspaces for *building/testing* against each
# otto-supported Zephyr version. 3.7 + 4.4 build the project3 coverage product
# (.llext); 2.7 is for testing only (it predates LLEXT, so it can't do
# coverage). One (venv, workspace) per version, mirroring the zephyr VM's
# ZEPHYR_VERSIONS table — but with no QEMU/firmware build (this only builds
# the product on demand; the instances run on the zephyr VM). Needs the
# arm-zephyr-eabi toolchains from zephyr_sdk_install + the apt build deps
# (git, cmake, ninja-build, gperf, device-tree-compiler, python3-dev/pip/venv)
# installed by the caller. First run is slow (clones Zephyr + modules per
# version); idempotent on re-provision. Shared by the dev and playground VMs.
def zephyr_workspace_matrix
  <<-SHELL
    set -e
    # version_id | release tag. Redirected heredoc (not a pipe) so the loop
    # body runs in this shell and `set -e` persists (see the zephyr VM
    # provisioner). 2.7 + 3.7 share SDK 0.16.8; 4.4 uses 1.0.1 — both
    # installed by the caller's zephyr_sdk_install step. The tags match the
    # zephyr VM table's (see there for why a tag, never an LTS branch).
    while IFS='|' read -r ZVER ZREF; do
        [ -n "${ZVER}" ] || continue
        ZWORKSPACE="${HOME}/zephyrproject-${ZVER}"
        ZVENV="${HOME}/zephyr-venv-${ZVER}"
        echo ""
        echo "### Zephyr ${ZVER} (${ZREF}) build env"

        # Neutral ground before any west command: a prior iteration leaves
        # cwd + ZEPHYR_BASE inside its own workspace, which would misdirect
        # west init/discovery for the next version.
        cd "${HOME}"
        unset ZEPHYR_BASE

        # Per-version venv keeps each LTS's west / Python deps isolated.
        if [ ! -d "${ZVENV}" ]; then
            python3 -m venv "${ZVENV}"
        fi
        # shellcheck disable=SC1091
        source "${ZVENV}/bin/activate"
        pip install --quiet --upgrade pip
        # setuptools for its distutils shim (Py3.12 dropped distutils;
        # 2.7's build scripts still import it). Harmless for 3.7/4.4.
        pip install --quiet setuptools west

        # Shallow + narrow workspace init (Zephyr CI's fast path).
        # Idempotent on .west; a partial checkout self-heals, and a workspace
        # at any other ref (cloned from a branch, or from an older pin) is
        # re-cloned at this one.
        if [ -d "${ZWORKSPACE}/.west" ] && \
           [ "$(git -C "${ZWORKSPACE}/zephyr" describe --tags --exact-match 2>/dev/null)" != "${ZREF}" ]; then
            echo "=== ${ZWORKSPACE} is not at ${ZREF}; re-cloning ==="
            rm -rf "${ZWORKSPACE}"
        fi
        if [ ! -d "${ZWORKSPACE}/.west" ]; then
            rm -rf "${ZWORKSPACE}/zephyr"
            mkdir -p "${ZWORKSPACE}"
            git clone --depth 1 --branch "${ZREF}" \
                https://github.com/zephyrproject-rtos/zephyr.git \
                "${ZWORKSPACE}/zephyr"
            west init -l "${ZWORKSPACE}/zephyr"
        fi
        cd "${ZWORKSPACE}"
        # Retry west update: it fetches ~90 modules per workspace from
        # github.com, and across three workspaces in one provision an
        # occasional transient fetch reset (early EOF / RPC failure) on a
        # single module would otherwise abort the whole run. west update
        # is idempotent — already-fetched modules are no-ops — so a retry
        # only re-attempts the module that got the hiccup. Fail hard only
        # if it is still failing after three attempts.
        for attempt in 1 2 3; do
            if west update --narrow -o=--depth=1; then
                break
            elif [ "${attempt}" -eq 3 ]; then
                echo "west update still failing after 3 attempts" >&2
                exit 1
            else
                echo "west update failed (attempt ${attempt}/3); retrying in 5s..." >&2
                sleep 5
            fi
        done
        if grep -q 'zephyr-export' zephyr/scripts/west-commands.yml 2>/dev/null; then
            west zephyr-export
        fi
        pip install --quiet -r zephyr/scripts/requirements.txt

        # Apply the per-version source patches from
        # tests/firmware/zephyr/patches/ (see its README for the
        # what/why of each). The glob is version-gated, so each
        # iteration picks up only its own ${ZVER}-*.patch set.
        # Idempotent: the reverse-check skips an already-patched tree.
        for patch in /vagrant/tests/firmware/zephyr/patches/${ZVER}-*.patch; do
            [ -f "${patch}" ] || continue
            if git -C zephyr apply --reverse --check "${patch}" 2>/dev/null; then
                echo "=== patch already applied: $(basename "${patch}") ==="
            else
                echo "=== applying patch: $(basename "${patch}") ==="
                git -C zephyr apply "${patch}"
            fi
        done
    done <<'VERS'
v2_7|v2.7.6
v3_7|v3.7.2
v4_4|v4.4.1
VERS

    echo ""
    echo "Zephyr build envs ready: ~/zephyrproject-{v2_7,v3_7,v4_4}."
    echo "Build the coverage product (3.7/4.4) — see tests/project3/product/README.md, e.g.:"
    echo '  OTTO=$PWD/.venv/bin/otto tests/project3/product/build.sh ~/build/cov_ext_app_v3_7 v3_7'
  SHELL
end

# Installs uv (and its shell completions) via the official astral.sh script.
# A plain snippet, not a standalone provisioner — the dev VM interpolates it
# into its larger "dev" step alongside unrelated git config; the playground
# VM uses it as its own provisioner since it has nothing else to bundle it
# with. Shared so the two don't carry separate copies of the same 3 lines.
def uv_install_snippet
  <<-SNIPPET
    # Install uv via the official install script
    curl -LsSf https://astral.sh/uv/install.sh | sh

    # Set up shell completions for uv and uvx
    echo 'eval "$(uv generate-shell-completion bash)"' >> ~/.bashrc
    echo 'eval "$(uvx --generate-shell-completion bash)"' >> ~/.bashrc
  SNIPPET
end

Vagrant.configure("2") do |config|

  config.vm.box = "bento/ubuntu-24.04"
  # Vagrant's own default is 300 s. Nested virtualisation with several lab VMs
  # booting at once can take longer than that to reach SSH, so the wait here is
  # longer, and OTTO_LAB_BOOT_TIMEOUT changes it.
  config.vm.boot_timeout = Integer(ENV.fetch("OTTO_LAB_BOOT_TIMEOUT", "900"))
  config.hostmanager.enabled = true
  config.hostmanager.manage_host = true
  # Keep halted machines in the generated /etc/hosts block. hostmanager drops
  # offline machines by default, so `playground` (autostart: false, and so
  # halted most of the time) would vanish from the *host's* /etc/hosts on the
  # next rewrite — any `vagrant up`/`reload`/`provision` of another VM triggers
  # one. That breaks host-side tooling that addresses the VM by name while it's
  # down: an SSH config entry (VSCode Remote-SSH reads ~/.ssh/config on the
  # host) then fails to resolve rather than failing to connect, which is a much
  # more confusing error. The entry pointing at a powered-off VM is harmless.
  config.hostmanager.include_offline = true

    config.vm.provision "shell", name: "global", keep_color: true, inline: <<-SHELL

        # Update package list
        apt update

        # Install helpful packages
        apt install -y  make      \
                        net-tools \
                        tree      \

        # Ensure python points to python3
        ln -s /usr/bin/python3 /usr/bin/python

        # Set CLI mode to vi
        echo 'set -o vi' >> /home/vagrant/.bashrc

        # Set timezone to Chicago
        sudo timedatectl set-timezone America/Chicago

        # Bound a hung shutdown to 90s instead of systemd's 30-minute default.
        #
        # VirtualBox Guest Additions (vboxadd.service / vboxadd-service.service)
        # can wedge their stop in an UNINTERRUPTIBLE D-state kernel call during
        # vboxsf teardown. SIGKILL cannot reap a D-state process, so their finite
        # TimeoutStopSec=5min does not actually bound them: systemd's only escape
        # is reboot.target's JobTimeoutSec, which defaults to 30 minutes with
        # JobTimeoutAction=reboot-force. Observed 2026-08-02 on a test VM: a
        # reboot stalled for exactly 30 minutes (sshd stopped within a second, so
        # the box answered ping but refused SSH the whole time) before systemd
        # logged "Forcibly rebooting: job timed out" and the kernel came back in
        # 7 seconds. Shortening the timeout turns that into a ~2-minute reboot
        # cycle and bounds ANY future hung shutdown, whatever unit is at fault.
        # Required by the tier-3 chaos lane's reboot scenarios (make chaos).
        mkdir -p /etc/systemd/system/reboot.target.d
        {
            echo '[Unit]'
            echo '# Managed by the Vagrantfile global provisioner (rationale there).'
            echo 'JobTimeoutSec=90'
        } > /etc/systemd/system/reboot.target.d/override.conf
        systemctl daemon-reload

        # Clean up
        apt clean
    SHELL

    config.vm.provision "shell", name: "global", privileged: false, keep_color: true, inline: <<-SHELL

        # Set CLI mode to vi for the default non-root user
        echo 'set -o vi' >> ~/.bashrc
    SHELL

    # Publicly accessible VM
    config.vm.define "dev", primary: true do |dev|

        dev.vm.provider "virtualbox" do |vb|
            # The full test/coverage + Zephyr-build workload was thrashing swap
            # at smaller sizes; this is the heaviest VM in the fleet, so it gets
            # the largest share.
            vb.memory = 8192
            vb.cpus = 4
        end

        # Set the hostname for the host machine
        dev.vm.hostname = "otto.dev"

        # Disable the default SSH forwarding rule and enable a unique one
        dev.vm.network "forwarded_port", guest: 22, host: 5678

        # Private network (shared with test VMs)
        dev.vm.network "private_network", ip: "10.10.200.100"

        # Grow the root LV before the Zephyr SDK/workspace downloads below run
        # it out of space — see grow_root_disk's own comment for the why/how.
        grow_root_disk(dev, "dev-grow-disk")

        dev.vm.provision "shell", name: "dev-root", keep_color: true, inline: <<-SHELL

            # GitHub client + coverage tools, plus the Zephyr build dependencies
            # needed to build the project3 coverage product (.llext) on this VM
            # (see the dev-zephyr-sdk / dev-zephyr-workspace provisioners below).
            # wget + xz-utils fetch/unpack the SDK toolchain; cmake .. python3-*
            # are `west build` deps — the QEMU/networking/GUI packages the zephyr
            # VM also installs are intentionally omitted (this VM only *builds*
            # the product; the coverage instance runs on the zephyr VM).
            # ruby provides `ruby -c Vagrantfile` for syntax-checking edits to
            # this file from inside the dev VM.
            # graphviz provides `dot` for the architecture-docs diagrams
            # (sphinx.ext.graphviz / inheritance_diagram in `make docs`).
            # The libatk/libx*/libgbm/libasound/libatspi block is headless
            # Chromium's runtime for the Playwright dashboard e2e suite (the
            # set `playwright install-deps chromium` reports missing on this
            # box); the browser binary itself comes from `make browsers`.
            # The gstreamer/libwoff/xvfb/fonts block below it is WebKit's
            # runtime (the dashboard e2e runs on all three engines): the
            # package list is verbatim what `playwright install-deps --dry-run
            # webkit` resolves to on ubuntu-24.04 (Playwright 1.61.0's
            # native-deps registry — its `webkit` + `tools` dependency groups),
            # minus the two packages the Chromium block above already installs
            # (libatk1.0-0t64, libgbm1) and one upstream-duplicated entry
            # (libicu74). The final libavcodec60/libgtk-3-0t64/libx11-xcb1/
            # libxcb1/libxcb-shm0/libxcursor1/libxi6/libxrender1 group is
            # Firefox's delta — Playwright 1.61.0's `firefox` group for
            # ubuntu-24.04 minus everything the Chromium+WebKit blocks already
            # cover. On a Playwright bump, regenerate each with `playwright
            # install-deps --dry-run <engine>` (on a box WITHOUT the deps — it
            # prints "All system dependencies are installed" once satisfied).
            # Browser binaries still come from `make browsers`, never from
            # provisioning.
            # zsh/ksh/mksh are TEST FIXTURES, not conveniences: otto writes a
            # history-suppression payload into whatever login shell a host
            # happens to run, and
            # tests/unit/host/test_history_suppression_portability.py
            # parametrizes over every POSIX shell present on the box. Each of
            # these three found a real defect the others could not — zsh
            # because its `command` is external-only (so the POSIX
            # de-specialization idiom is inert there), ksh because it reports a
            # readonly assignment outside the command's own redirection. bash
            # and dash are guaranteed (dash IS /bin/sh here) and busybox rides
            # in with the base image, so only these three need installing.
            # Dropping one silently narrows that matrix rather than failing.
            # qemu-user-static is a TEST FIXTURE too: the BusyBox artifact
            # matrix (tests/_fixtures/busybox.py) runs x86_64 userland.
            # Upstream publishes no aarch64 BusyBox build for ANY version, and
            # this VM's ARMv8 cores have no AArch32 EL0 — a 32-bit ARM static
            # binary fails ENOEXEC here even though CONFIG_COMPAT=y (measured,
            # not assumed). Running the x86_64 artifact under binfmt also means
            # the dev VM and CI (x86_64) exercise identical bytes rather than
            # two different builds. On an x86_64 dev VM it is harmless: the
            # artifact runs natively. The package registers its binfmt_misc
            # handlers itself at install time, so nothing else is provisioned;
            # what it DOES need is a fresh package index — installed by hand on
            # a box whose apt lists have gone stale it 404s on the .deb and
            # reads like the package does not exist. The `apt update` in the
            # global provisioner above is what makes this line safe here.
            apt install -y  gcc                   \
                            gh                    \
                            graphviz              \
                            lcov                  \
                            qemu-user-static      \
                            ruby                  \
                            zsh                   \
                            ksh                   \
                            mksh                  \
                            wget                  \
                            xz-utils              \
                            git                   \
                            cmake                 \
                            ninja-build           \
                            gperf                 \
                            device-tree-compiler  \
                            file                  \
                            libmagic1             \
                            python3-dev           \
                            python3-pip           \
                            python3-venv          \
                            libatk1.0-0t64        \
                            libxcomposite1        \
                            libxdamage1           \
                            libxext6              \
                            libxfixes3            \
                            libxrandr2            \
                            libgbm1               \
                            libasound2t64         \
                            libatspi2.0-0t64      \
                            gstreamer1.0-libav             \
                            gstreamer1.0-plugins-bad       \
                            gstreamer1.0-plugins-base      \
                            gstreamer1.0-plugins-good      \
                            libicu74                       \
                            libatomic1                     \
                            libatk-bridge2.0-0t64          \
                            libcairo-gobject2              \
                            libcairo2                      \
                            libdbus-1-3                    \
                            libdrm2                        \
                            libenchant-2-2                 \
                            libepoxy0                      \
                            libevent-2.1-7t64              \
                            libflite1                      \
                            libfontconfig1                 \
                            libfreetype6                   \
                            libgdk-pixbuf-2.0-0            \
                            libgles2                       \
                            libglib2.0-0t64                \
                            libgstreamer-gl1.0-0           \
                            libgstreamer-plugins-bad1.0-0  \
                            libgstreamer-plugins-base1.0-0 \
                            libgstreamer1.0-0              \
                            libgtk-4-1                     \
                            libharfbuzz-icu0               \
                            libharfbuzz0b                  \
                            libhyphen0                     \
                            libjpeg-turbo8                 \
                            liblcms2-2                     \
                            libmanette-0.2-0               \
                            libopus0                       \
                            libpango-1.0-0                 \
                            libpangocairo-1.0-0            \
                            libpng16-16t64                 \
                            libsecret-1-0                  \
                            libvpx9                        \
                            libwayland-client0             \
                            libwayland-egl1                \
                            libwayland-server0             \
                            libwebp7                       \
                            libwebpdemux2                  \
                            libwoff1                       \
                            libx11-6                       \
                            libxkbcommon0                  \
                            libxml2                        \
                            libxslt1.1                     \
                            libx264-164                    \
                            libavif16                      \
                            xvfb                           \
                            fonts-noto-color-emoji         \
                            fonts-unifont                  \
                            xfonts-cyrillic                \
                            xfonts-scalable                \
                            fonts-liberation               \
                            fonts-ipafont-gothic           \
                            fonts-wqy-zenhei               \
                            fonts-tlwg-loma-otf            \
                            fonts-freefont-ttf             \
                            libavcodec60                   \
                            libgtk-3-0t64                  \
                            libx11-xcb1                    \
                            libxcb1                        \
                            libxcb-shm0                    \
                            libxcursor1                    \
                            libxi6                         \
                            libxrender1                    \
                || { echo "dev-root: could not install the dev VM's packages" >&2; exit 1; }

            # Set MTU to 1350 on all ethernet interfaces to support mobile
            # connections that have a smaller MTU size
            printf '[Match]\\nType=ether\\n\\n[Link]\\nMTUBytes=1350\\n' > /etc/systemd/network/10-mtu.link

            # Test prerequisites (and curl, for the header fallback below).
            # Without these a fresh dev VM fails parts of the suite:
            #   sshpass             lab SSH for `make vm-health` and the
            #                       integration conftest's wedge diagnostics
            #   strace              the import-budget tests count file
            #                       operations with it
            #   gcc-11 clang llvm   the kmodcov reader tests build otto_kmodcov
            #                       with a gcc before 12 and with clang, and
            #                       read the result with each one's gcov
            #   libgtest-dev        the GoogleTest product of the hierarchical
            #                       coverage e2e
            # Kept apart from the list above so each failure names what it
            # stopped on; either one stops the provisioner.
            apt-get install -y curl sshpass strace gcc-11 clang llvm libgtest-dev \
                || { echo "dev-root: could not install the test prerequisites" >&2; exit 1; }

            # Kernel headers for the running kernel, which the kmod coverage
            # e2e builds its module against (KDIR=/lib/modules/<release>/build).
            # Installed on their own: the box's kernel can be older than
            # anything the archive still carries (bento/ubuntu-24.04 ships
            # 6.8.0-86, whose headers have left it), and one package with no
            # candidate makes apt refuse a whole install line. Launchpad keeps
            # every published build, so that is the fallback. The build is
            # /proc/version_signature's second field up to its flavour
            # (6.8.0-86.87 of 6.8.0-86.87-generic). The flavour deb comes
            # first because its Depends names the common headers package,
            # which is not always linux-headers-<abi> (HWE and lowlatency
            # kernels use other source names).
            kver=$(uname -r)
            if ! apt-get install -y "linux-headers-$kver"; then
                sig=$(awk '{print $2}' /proc/version_signature)
                ver=${sig%%-[a-z]*}
                arch=$(dpkg --print-architecture)
                base=https://launchpad.net/ubuntu/+archive/primary/+files
                hdr=$(mktemp -d)
                chmod 755 "$hdr"
                curl -fsSL -o "$hdr/flavour.deb" "$base/linux-headers-${kver}_${ver}_${arch}.deb" \
                    && common=$(dpkg-deb -f "$hdr/flavour.deb" Depends | tr ',' '\\n' | awk '$1 ~ /^linux-.*headers-[0-9]/ {print $1; exit}') \
                    && [ -n "$common" ] \
                    && curl -fsSL -o "$hdr/common.deb" "$base/${common}_${ver}_all.deb" \
                    && apt-get install -y "$hdr/common.deb" "$hdr/flavour.deb" \
                    || { echo "dev-root: no headers for kernel $kver in the archive or on Launchpad ($base)" >&2; rm -rf "$hdr"; exit 1; }
                rm -rf "$hdr"
            fi
        SHELL

        # Node.js, the exact version in .nvmrc, for the web/ toolchain:
        # dashboard/covapp builds (make web*, CI dashboard job) AND the TS
        # quality gates (make check-ts / validate-ts -> Biome lint+format, tsc,
        # vitest v8 coverage; CI check-ts job). Biome and vitest are npm
        # devDependencies pulled in by `make web-install` (Biome's native
        # binary rides in as an npm optionalDependency), so no extra system
        # package is needed here. Python gates never need Node. Installed from
        # NodeSource, pinned to the .nvmrc version like CI's setup-node: the
        # web gates fail on any stderr output, so a Node release that adds a
        # deprecation warning must arrive as a reviewed .nvmrc bump, not by
        # drifting in on a re-provision or an `apt upgrade` (hence the hold).
        # The script fails loudly: every step must succeed (set -e, and pipefail
        # so a failed curl can't hide behind `| bash`), and it ends by checking
        # the installed Node really is the .nvmrc version. `nodejs=<ver>-*`
        # accepts any NodeSource respin of that version.
        node_version = File.read(File.expand_path(".nvmrc", __dir__)).strip
        unless node_version.match?(/\A\d+\.\d+\.\d+\z/)
          raise "Vagrantfile: .nvmrc must hold an exact Node version like 24.18.0, got #{node_version.inspect}"
        end
        node_major = node_version.split(".").first
        dev.vm.provision "shell", name: "dev-node", keep_color: true, inline: <<-SHELL
            set -euo pipefail
            curl -fsSL https://deb.nodesource.com/setup_#{node_major}.x | sudo -E bash -
            sudo apt-get install -y --allow-downgrades --allow-change-held-packages 'nodejs=#{node_version}-*'
            sudo apt-mark hold nodejs
            got="$(node --version)"
            if [ "$got" != "v#{node_version}" ]; then
                echo "dev-node: wanted Node v#{node_version} from .nvmrc, got $got. If NodeSource no longer carries #{node_version}, bump .nvmrc." >&2
                exit 1
            fi
        SHELL

        dev.vm.provision "shell", name: "dev", privileged: false, keep_color: true, inline: <<-SHELL

            # Set the default branch name to `main` instead of `master`
            git config --global init.defaultBranch main

            #{uv_install_snippet}

            echo 'git config --global core.editor "vim"' >> ~/.bashrc
            echo 'alias gs="git status"' >> ~/.bashrc
        SHELL

        # Zephyr SDK arm-zephyr-eabi toolchains for the embedded (project3) coverage
        # bed: the cross-gcov the coverage *report* runs
        # (tests/_fixtures/lab_data/tech1/lab.jsonnet -> each host's `toolchain`) and the
        # compiler that builds the mps2_an385 coverage product on this VM. The
        # report gcov MUST be the same GCC that compiled the product's .gcno
        # (gcov's on-disk format is a GCC-internal ABI), so each Zephyr version
        # pins its own SDK: 0.16.8 for 2.7/3.7 (gcc 12.2), 1.0.1 for 4.4.
        # Installed via the shared zephyr_sdk_install helper (idempotent; defined
        # at the top of this file and shared with the zephyr VM).
        #
        # NOTE: this installs the toolchains only. *Building* the product .llext
        # additionally needs the per-version Zephyr workspaces below.
        dev.vm.provision "shell", name: "dev-zephyr-sdk", privileged: false, keep_color: true,
            inline: zephyr_sdk_install("arm-zephyr-eabi", ["0.16.8", "1.0.1"])

        # Per-version Zephyr workspace matrix (builds the project3 coverage
        # product) — see zephyr_workspace_matrix's own comment for the why/how.
        # Needs the SDKs from dev-zephyr-sdk + the apt build deps above.
        dev.vm.provision "shell", name: "dev-zephyr-workspace", privileged: false, keep_color: true,
            inline: zephyr_workspace_matrix

        # A local docker daemon so the chaos lane's loopback venue
        # (OTTO_CHAOS_DOCKER=loopback — the same slice nightly.yml's
        # chaos-docker job runs on a GitHub runner) is exercisable on the dev
        # VM instead of being certifiable only post-push. Same provisioner the
        # test VMs use, so the daemon/compose versions match the bed's.
        provision_docker(dev, "dev")
    end

    # Three interchangeable Unix test VMs — test1 / test2 / test3, named for the
    # `unix` lab host ids they serve. Identical provisioning (SSH + telnet + FTP
    # via provision_test_vm, plus docker via provision_docker), so the test suite
    # can lease whichever is free; only the name and private-network IP differ.
    # Add a peer = one row here.
    {
        "test1" => "10.10.200.11",
        "test2" => "10.10.200.12",
        "test3" => "10.10.200.13",
    }.each do |name, ip|
        config.vm.define name, autostart: false do |node|
            node.vm.network "private_network", ip: ip
            # Dedicated data-plane NIC (eth2). An *internal* network, not
            # host-only: no host adapter joins the wire, so a real
            # 192.168.1.0/24 LAN on the host can't clash and VirtualBox's
            # host-only range whitelist (/etc/vbox/networks.conf) is never
            # consulted. See provision_data_plane below for the full story.
            node.vm.network "private_network",
                ip: "192.168.1.#{ip.split('.').last}",
                virtualbox__intnet: "otto-dataplane"
            provision_test_vm(node, name)
            provision_data_plane(node, ip)
            provision_docker(node, name)
            provision_mysql(node, name)
            provision_ftp_jail(node, name) if name == "test3"

            # test2's serial console, served by ser2net on test1 over a socat
            # null-modem across the lab network (see provision_console_host).
            provision_console_server(node) if name == "test1"
            provision_console_host(node) if name == "test2"

            # test1 additionally hosts the BusyBox QEMU bed (spec
            # 2026-08-20-busybox-bed-and-tier-migration-design.md): five
            # per-milestone-version guests behind this VM as hop. TCG
            # emulation + five resident guests need headroom beyond the
            # 1552 MB test-VM default (a provider block later in the
            # define wins over provision_test_vm's).
            #
            # OTTO_TEST1_NESTED_VIRT opts test1 into VirtualBox nested
            # virtualization (issue #1729), which gives it /dev/kvm, so the
            # BusyBox guests run on KVM instead of TCG and conformance-bed
            # can narrow their shared-CPU lock. `1` turns it on, `0` turns it
            # off, and unset leaves the VM's current setting alone:
            # VirtualBox keeps it across boots (a fresh VM starts off), and a
            # customize step only runs on `vagrant up` / `vagrant reload`.
            # Opt-in and test1-only on purpose: VirtualBox's nested SVM
            # crashed the zephyr VM (guru meditation VERR_SVM_UNKNOWN_EXIT)
            # once its `-cpu max` chaos guest ran under KVM. Never give it to
            # zephyr.
            if name == "test1"
                node.vm.provider "virtualbox" do |vb|
                    vb.memory = 2560
                    case ENV.fetch("OTTO_TEST1_NESTED_VIRT", "")
                    when "1" then vb.customize ["modifyvm", :id, "--nested-hw-virt", "on"]
                    when "0" then vb.customize ["modifyvm", :id, "--nested-hw-virt", "off"]
                    when "" then nil
                    else raise "OTTO_TEST1_NESTED_VIRT must be 1, 0 or unset, not #{ENV["OTTO_TEST1_NESTED_VIRT"].inspect}"
                    end
                end
                provision_busybox_bed(node)
                provision_kmodcov_guests(node)
            end
        end
    end

    # Ubuntu VM that hosts a Zephyr instance under QEMU. otto reaches the
    # Zephyr shell by SSHing to this VM (the hop) and then telnetting to the
    # QEMU-internal IP 192.0.2.1:23.
    #
    # First provisioning is slow (~10+ min): the Zephyr SDK download is large
    # and the toolchain install runs an x86_64-zephyr-elf setup. After that,
    # `vagrant provision zephyr` re-runs only the changed steps.
    config.vm.define "zephyr", autostart: false do |zephyr|
        zephyr.vm.network "private_network", ip: "10.10.200.14"

        # Data-plane NIC (eth2, 192.168.1.14), same wire as the test peers:
        # test4 is the embedded lab's member on the shared data plane, so
        # inter-lab tunnels (e.g. unix+embedded) can bind a test4 endpoint
        # there. Internal network — see the test-VM block's comment.
        zephyr.vm.network "private_network",
            ip: "192.168.1.14",
            virtualbox__intnet: "otto-dataplane"

        # Standard SSH/telnet/FTP baseline (also sets the hostname). Lets otto
        # use this VM as the SSH hop to reach the Zephyr QEMU instance.
        provision_test_vm(zephyr, "zephyr")

        # Legacy-drop-in cleanup + eth2 assertion for the data plane above.
        provision_data_plane(zephyr, "10.10.200.14")

        # Override the 1552 MB default — Zephyr SDK install and `west build`
        # need more headroom, and one QEMU process runs per built config.
        # Sized for the multi-LTS matrix: three workspaces (2.7 / 3.7 / 4.4)
        # across two SDKs (0.16.8 for 2.7+3.7, 1.0.1 for 4.4; ~1 GB each on
        # disk, ~1.5 GB resident peak during `west build`). The builds run
        # strictly sequentially — one version, one config at a time (see the
        # zephyr-workspace loop below) — so only a single build's ~1.5 GB peak
        # is ever live at once. Steady state is the seven autostarted QEMU
        # instances: four qemu_x86 at 256 MB (v3_7 fat/lfs, v2_7 fat, v4_4 lfs)
        # plus three tiny mps2_an385 ARM serial instances (cov, cov44,
        # no_fs_arm) running on the machine's ~16 MB default — ~1.5-2 GB
        # resident all told. The chaos reboot guest (provision_chaos_guest)
        # adds one 1024 MB QEMU on top: 2.6 GB was available before it,
        # about 1 GB with it running. 4 GB / 4 vCPU comfortably covers both
        # the sequential build peak and the running instances. Specified AFTER
        # provision_test_vm so the later provider block wins.
        zephyr.vm.provider "virtualbox" do |vb|
            vb.memory = 4096
            vb.cpus = 4
        end

        # QEMU + Zephyr build dependencies. Package list mirrors the Zephyr
        # Getting Started guide for Ubuntu — but with the host's gcc-multilib
        # / g++-multilib DROPPED. Those are only needed when you build Zephyr
        # against system gcc; we install the Zephyr SDK (with its own
        # x86_64-zephyr-elf cross-toolchain) so the host gcc is irrelevant.
        # Dropping them also lets the same Vagrantfile work on arm64 hosts,
        # where the multilib packages have no installation candidate.
        # socat + libpcap-dev are pulled by net-tools' loop-* helper scripts
        # even when we use the Ethernet path.
        zephyr.vm.provision "shell", name: "zephyr-deps", keep_color: true, inline: <<-SHELL

            apt -y install  qemu-system-x86           \
                            qemu-system-arm           \
                            socat                     \
                            libpcap-dev               \
                            git                       \
                            cmake                     \
                            ninja-build               \
                            gperf                     \
                            ccache                    \
                            dfu-util                  \
                            device-tree-compiler      \
                            wget                      \
                            xz-utils                  \
                            file                      \
                            libsdl2-dev               \
                            libmagic1                 \
                            python3-dev               \
                            python3-pip               \
                            python3-venv              \
                            python3-setuptools        \
                            python3-tk                \
                            python3-wheel
        SHELL

        # Bootstrap the Zephyr workspace(s) as the unprivileged `vagrant`
        # user — west and the SDK should not be owned by root.
        #
        # Multi-LTS layout: one independent (venv, west workspace, SDK) tuple
        # per Zephyr version, driven by the ZEPHYR_VERSIONS table below.
        # Older LTSes pin different west / Python-tooling versions, so each
        # gets its own venv to avoid cross-version dependency conflicts; the
        # SDK is per-version because the contemporary SDK shipped with each
        # LTS is the known-good one for that branch's compiler flags and
        # toolchain expectations.
        #
        # Adding a new Zephyr LTS = one row in ZEPHYR_VERSIONS plus a matching
        # set of overlay configs under tests/firmware/zephyr/configs/. No
        # structural changes to this provisioner.
        zephyr.vm.provision "shell", name: "zephyr-workspace", privileged: false, keep_color: true, inline: <<-SHELL
            set -e

            # Per-version table — heredoc-fed at the bottom of the version
            # loop. Fields, pipe-separated:
            #
            #   version_id | release tag | SDK version | configs (space-sep)
            #
            # version_id  drives the workspace dir (~/zephyrproject-${ver}) and
            #             the venv dir (~/zephyr-venv-${ver}). Use an
            #             underscore-only id so it composes safely into systemd
            #             unit names downstream.
            # release tag pins the exact Zephyr release each guest runs: the
            #             one tests/conformance/_vocabulary.py's
            #             _ZEPHYR_KERNEL_VERSIONS says `kernel version` prints
            #             (tests/unit/scripts/test_lab_release_pins.py keeps the
            #             two in step). Never an LTS branch: a branch tip moves
            #             on (v3.7-branch went from 3.7.2 to 3.7.3-rc1), and every
            #             guest built from it then fails the exact-output
            #             contract. Bumping a release = this tag + that table.
            # SDK version pins the Zephyr-SDK release used for that branch.
            #             2.7 and 3.7 share 0.16.8 — the SDK is just an
            #             x86_64-zephyr-elf cross-toolchain that's forward-
            #             compatible across those branches for `qemu_x86`, and
            #             the contemporary SDK for 2.7 (0.13.x) doesn't ship the
            #             aarch64 `_minimal.tar.xz` format this loop downloads.
            #             4.4 pins 1.0.1: it declares SDK_VERSION 1.0.1 and
            #             won't accept 0.16.x. Per-version SDKs coexist (install
            #             dirs are version-named); bump here if a build surfaces
            #             a real version-incompatibility.
            #
            #             (1.14 was evaluated and dropped: its shell/fs/kernel
            #             command interface is byte-identical to 2.7 from
            #             otto's side, so it added no test coverage, and the
            #             2019-era kernel miscompiles under the SDK's gcc 12 —
            #             the era gcc 8 has no aarch64 build. See git history.)
            # configs     names the build-config directories under
            #             tests/firmware/zephyr/configs/ to build for that
            #             version. Each builds into /home/vagrant/build/${cfg}/.
            #
            # The while loop reads from a heredoc *redirected* into the loop
            # rather than from a pipe (`echo … | while read`). The redirected
            # form runs the loop body in the current shell, so `set -e` and
            # any variables set inside persist — the piped form spawns a
            # subshell that silently drops both.

            # One-time migration from the single-version layout that predates
            # the ZEPHYR_VERSIONS table (~/zephyrproject and ~/zephyr-venv were
            # 3.7-only). Renames in place to the per-version paths so the
            # 10-min `west init`+`west update` doesn't re-run on the first
            # multi-LTS provision. Safe no-op once the new paths exist.
            if [ -d ~/zephyrproject ] && [ ! -d ~/zephyrproject-v3_7 ]; then
                echo "=== migrating ~/zephyrproject -> ~/zephyrproject-v3_7 ==="
                mv ~/zephyrproject ~/zephyrproject-v3_7
            fi
            if [ -d ~/zephyr-venv ] && [ ! -d ~/zephyr-venv-v3_7 ]; then
                echo "=== migrating ~/zephyr-venv -> ~/zephyr-venv-v3_7 ==="
                mv ~/zephyr-venv ~/zephyr-venv-v3_7
            fi

            # net-tools provides net-setup.sh (creates the host-side zeth TAP)
            # and the loop-* helper scripts. Shared across all Zephyr versions
            # — shallow clone, we only need the tip.
            if [ ! -d ~/net-tools ]; then
                git clone --depth 1 https://github.com/zephyrproject-rtos/net-tools.git ~/net-tools
            fi

            # SDK tarballs are per-host-arch; resolve once for the loop.
            SDK_HOST_ARCH="$(uname -m)"
            case "${SDK_HOST_ARCH}" in
                x86_64)  SDK_HOST="linux-x86_64"  ;;
                aarch64) SDK_HOST="linux-aarch64" ;;
                *) echo "Unsupported host arch: ${SDK_HOST_ARCH}" >&2; exit 1 ;;
            esac

            while IFS='|' read -r ZVER ZREF ZSDK ZCFGS; do
                ZWORKSPACE="${HOME}/zephyrproject-${ZVER}"
                ZVENV="${HOME}/zephyr-venv-${ZVER}"
                echo ""
                echo "############################################################"
                echo "### Zephyr ${ZVER} (${ZREF}, SDK ${ZSDK})"
                echo "############################################################"

                # Reset to neutral ground before any west command. `west
                # init` aborts with "already initialized in <dir>" if the
                # *current directory* is inside an existing workspace — and
                # the prior iteration ends with cwd inside that version's
                # workspace (the build step cd's there). west also honors
                # ZEPHYR_BASE for workspace discovery, which the prior
                # iteration's `source zephyr-env.sh` sets. Clear both so each
                # version initializes against its own workspace only.
                cd "${HOME}"
                unset ZEPHYR_BASE

                # Per-version venv keeps west / Zephyr Python deps isolated.
                # Older LTSes pin older west releases with their own dep trees;
                # sharing one venv would force every version onto whichever
                # west happened to be installed last.
                if [ ! -d "${ZVENV}" ]; then
                    python3 -m venv "${ZVENV}"
                fi
                # shellcheck disable=SC1091
                source "${ZVENV}/bin/activate"
                pip install --quiet --upgrade pip
                # setuptools is required for its vendored `distutils` shim:
                # Python 3.12 (Ubuntu 24.04) removed distutils from the
                # stdlib (PEP 632), and a fresh 3.12 venv no longer bundles
                # setuptools. Older Zephyr build scripts still
                # `from distutils.version import LooseVersion`
                # (e.g. 2.7's scripts/gen_kobject_list.py), which fails with
                # ModuleNotFoundError unless setuptools provides the shim.
                # Harmless for 3.7, whose scripts no longer use distutils.
                pip install --quiet setuptools west

                # Initialize the Zephyr workspace via the shallow + narrow
                # fast path. Default `west init`/`west update` clones Zephyr's
                # full history plus every module in the manifest (every vendor
                # HAL — atmel, espressif, nordic, st, xtensa, ...) at full
                # depth, which can take 10+ minutes. The pattern below is what
                # Zephyr's own CI uses and is roughly an order of magnitude
                # faster:
                #   1. shallow-clone Zephyr itself at the pinned release tag,
                #   2. `west init -l` to register that local clone as the
                #      workspace's manifest source,
                #   3. `west update --narrow -o=--depth=1` to fetch each
                #      module as a shallow clone of just the manifest-pinned
                #      commit (--narrow skips other branches/tags).
                # `.west` presence keeps the step idempotent across re-provisions.
                # A workspace at any other ref (cloned from an LTS branch before
                # the tags were pinned, or from an older pin) would keep it
                # forever, so it is re-cloned at this one; the per-config builds
                # below are -p always, so they follow.
                if [ -d "${ZWORKSPACE}/.west" ] && \
                   [ "$(git -C "${ZWORKSPACE}/zephyr" describe --tags --exact-match 2>/dev/null)" != "${ZREF}" ]; then
                    echo "=== ${ZWORKSPACE} is not at ${ZREF}; re-cloning ==="
                    rm -rf "${ZWORKSPACE}"
                fi
                if [ ! -d "${ZWORKSPACE}/.west" ]; then
                    # The guard keys on .west, which `west init` only creates
                    # on success. A prior provision that died between
                    # `git clone` and `west init` (e.g. the cwd/ZEPHYR_BASE
                    # bug) leaves a populated zephyr/ checkout but no .west —
                    # the clone below would then fail with "destination path
                    # already exists and is not an empty directory". Wipe the
                    # partial checkout first so re-provisioning self-heals.
                    # Only the re-fetchable git clone is removed; this branch
                    # never runs against a healthy workspace (.west present).
                    rm -rf "${ZWORKSPACE}/zephyr"
                    mkdir -p "${ZWORKSPACE}"
                    git clone --depth 1 --branch "${ZREF}" \
                        https://github.com/zephyrproject-rtos/zephyr.git \
                        "${ZWORKSPACE}/zephyr"
                    west init -l "${ZWORKSPACE}/zephyr"
                fi
                cd "${ZWORKSPACE}"
                # Retry west update: it fetches ~90 modules per workspace from
                # github.com, and across three workspaces in one provision an
                # occasional transient fetch reset (early EOF / RPC failure) on a
                # single module would otherwise abort the whole run. west update
                # is idempotent — already-fetched modules are no-ops — so a retry
                # only re-attempts the module that got the hiccup. Fail hard only
                # if it is still failing after three attempts.
                for attempt in 1 2 3; do
                    if west update --narrow -o=--depth=1; then
                        break
                    elif [ "${attempt}" -eq 3 ]; then
                        echo "west update still failing after 3 attempts" >&2
                        exit 1
                    else
                        echo "west update failed (attempt ${attempt}/3); retrying in 5s..." >&2
                        sleep 5
                    fi
                done
                # `west zephyr-export` writes the Zephyr CMake package to
                # ~/.cmake/packages/Zephyr so find_package(Zephyr) resolves
                # without ZEPHYR_BASE. It's a Zephyr *extension* command from
                # the 2.x CMake-package era; both LTSes built here register it.
                # Guarded on the workspace's command registry so that adding a
                # future pre-2.0 LTS row (which lacks the command and instead
                # resolves Zephyr via the ZEPHYR_BASE that zephyr-env.sh sets in
                # the build step below) self-heals rather than aborting with
                # "unknown command zephyr-export".
                if grep -q 'zephyr-export' zephyr/scripts/west-commands.yml 2>/dev/null; then
                    west zephyr-export
                fi
                pip install --quiet -r zephyr/scripts/requirements.txt

                # Apply any per-version source patches before building. otto's
                # default is STOCK Zephyr (overlays only, no firmware code — see
                # the build comment below); the deliberate exceptions live in
                # tests/firmware/zephyr/patches/ (README there has the full
                # story per patch):
                #   - v2_7-shell-retcode: 2.7's shell predates `retval`, so a
                #     one-line patch prints `retCode = <n>` after every command
                #     for otto's ZephyrInlineRetcodeFrame to parse.
                #   - v3_7-e1000-rx-ring: multi-descriptor RX ring for the
                #     qemu_x86 e1000 driver.
                #   - v{2_7,3_7}-fs-shell-mount-leak: backport of the upstream
                #     4.x fix — the fs-shell mount commands leaked their
                #     k_malloc'd mount-point buffer on every failed mount
                #     (guard before allocating + free on failure). This is
                #     what slowly drained the FAT instance's 16 KB heap; 4.4
                #     already ships the fix upstream.
                #   - v3_7-socket-service-stale-revents: 3.7's socket service
                #     replayed a socket's old "readable" event after another
                #     socket's callback, so the telnet backend blocked reading
                #     the connected client once it had refused a second one.
                #     4.4's socket service no longer has that code.
                #   - v3_7-shell-telnet-stale-client-event: after a failed send
                #     3.7's telnet backend took the closed client socket's last
                #     event for a fatal error, restarted its server, and gave
                #     up for good when the immediate bind returned -112. The
                #     event is dropped and the bind is tried again.
                # The glob is version-gated, so each iteration finds only its
                # own version's patches.
                #
                # Idempotent: `git apply --reverse --check` succeeds only when
                # the patch is ALREADY applied, so a re-provision against the
                # persisted source tree skips it rather than failing "reversed".
                # A newly-added patch still lands because the reverse-check
                # fails on an unpatched tree. `-p always` below recompiles the
                # patched source.
                for patch in /vagrant/tests/firmware/zephyr/patches/${ZVER}-*.patch; do
                    [ -f "${patch}" ] || continue
                    if git -C zephyr apply --reverse --check "${patch}" 2>/dev/null; then
                        echo "=== patch already applied: $(basename "${patch}") ==="
                    else
                        echo "=== applying patch: $(basename "${patch}") ==="
                        git -C zephyr apply "${patch}"
                    fi
                done

                # Install the Zephyr SDK — minimal tarball plus just the
                # x86_64-zephyr-elf toolchain (all we need for qemu_x86).
                # SDK install dirs are version-named, so multiple SDKs
                # coexist without aliasing.
                SDK_TARBALL="zephyr-sdk-${ZSDK}_${SDK_HOST}_minimal.tar.xz"
                if [ ! -d "${HOME}/zephyr-sdk-${ZSDK}" ]; then
                    cd "${HOME}"
                    wget -q "https://github.com/zephyrproject-rtos/sdk-ng/releases/download/v${ZSDK}/${SDK_TARBALL}"
                    tar xf "${SDK_TARBALL}"
                    rm "${SDK_TARBALL}"
                    cd "zephyr-sdk-${ZSDK}"
                    ./setup.sh -t x86_64-zephyr-elf -h -c
                fi

                # Build a STOCK Zephyr shell sample with otto's Kconfig + DT
                # overlays layered on, once per filesystem config. otto ships
                # no firmware code — not even an empty main.c — so each build
                # is unmodified Zephyr; the only otto contribution is the
                # EXTRA_CONF_FILE / EXTRA_DTC_OVERLAY_FILE that flip standard
                # Kconfig options (telnet shell backend, networking, runtime
                # stats, filesystem). Same shape as `sshd_config` on a Unix
                # host. /vagrant is the synced share of the otto-sh checkout
                # on the host.
                #
                # The lone exception is the 2.7 source patch applied above
                # (`retCode` shell line) — a deliberate, single-line deviation
                # because 2.7's shell has no exit-code mechanism for otto to
                # read at all. 3.7 / 4.4 remain fully stock.
                #
                # Each config builds into its own dir under ~/build/. The
                # `no_fs` configs are the only ones without a DT overlay
                # (they have no filesystem at all).
                #
                # `-p always` (pristine rebuild every provision), not
                # `-p auto`, because `auto` compares the cmake configure-time
                # *arguments* — the overlay file paths — not the file
                # *contents*. An overlay edit changes the bytes inside
                # `overlay.conf` but the cmake args stay the same, so
                # `-p auto` reports "no work to do" and the binary is stale
                # (Phase 5.5 found this the hard way: IP assignments moved in
                # the overlays but the running QEMU kept the old IPs).
                # `-p always` is slower but correct. The toolchain and
                # west-managed source caches persist across runs, so the
                # rebuild is ~30 s per config on a warm VM.
                cd "${ZWORKSPACE}"
                # shellcheck disable=SC1091
                source zephyr/zephyr-env.sh

                # Pin the toolchain to THIS version's declared SDK. Multiple
                # SDKs coexist (2.7/3.7 on 0.16.8, 4.4 on 1.0.1), and Zephyr's
                # auto-detection otherwise picks the *highest* installed SDK
                # meeting the board minimum. On a first provision that happens
                # to be correct only by install order (1.0.1 isn't present yet
                # when 2.7/3.7 build); on a re-provision (all SDKs already
                # installed) 2.7/3.7 would silently build against 1.0.1 — a far
                # newer gcc than those vintages expect. Pinning makes every
                # build deterministic and matches the ZSDK column above.
                export ZEPHYR_SDK_INSTALL_DIR="${HOME}/zephyr-sdk-${ZSDK}"

                # The CMake vars that *append* otto's Kconfig + DT overlays to
                # the sample's own prj.conf/board overlay were renamed in
                # Zephyr 3.4: EXTRA_CONF_FILE / EXTRA_DTC_OVERLAY_FILE replaced
                # the older OVERLAY_CONFIG / DTC_OVERLAY_FILE. 3.7 takes the new
                # names; 2.7 predates them. Critically, the old CMake
                # *silently ignores* an unknown -D var — the build still
                # succeeds but with NONE of otto's overlays applied (no telnet
                # backend, no networking), so the QEMU instance boots a stock
                # serial shell otto can't reach. Pick the names the workspace's
                # CMake actually honors. Both varieties accept the same
                # "a;b" semicolon list, so only the var name changes.
                # (OVERLAY_CONFIG layers on top of CONF_FILE just like
                # EXTRA_CONF_FILE; the shell_module sample ships no auto-applied
                # board overlay on qemu_x86, so setting DTC_OVERLAY_FILE
                # outright is equivalent to the additive EXTRA_ form here.)
                if grep -rq "EXTRA_CONF_FILE" zephyr/cmake; then
                    conf_var="EXTRA_CONF_FILE"
                    dtc_var="EXTRA_DTC_OVERLAY_FILE"
                else
                    conf_var="OVERLAY_CONFIG"
                    dtc_var="DTC_OVERLAY_FILE"
                fi

                # The "extra modules" CMake var — which pulls in otto's SNMP-agent
                # module — was renamed across the matrix, exactly like the conf var
                # above: 2.7 only knows ZEPHYR_EXTRA_MODULES; 3.x+ added the
                # reordered EXTRA_ZEPHYR_MODULES. An unknown -D is silently ignored,
                # so passing the wrong one leaves the module unregistered — its
                # OTTO_SNMP_AGENT symbol then stays *undefined*, and the overlay
                # that assigns it aborts the build with "undefined symbol". Pick the
                # name this workspace's CMake actually honors.
                if grep -rq "EXTRA_ZEPHYR_MODULES" zephyr/cmake; then
                    mod_var="EXTRA_ZEPHYR_MODULES"
                else
                    mod_var="ZEPHYR_EXTRA_MODULES"
                fi

                # Optional per-version supplement layered between the shared
                # overlay and the per-config overlay. Holds symbols that exist
                # on this LTS but not the oldest in the matrix (e.g. the
                # SCHED_THREAD_USAGE* CPU-stat detail and the ETH_DRIVER gate on
                # 3.7/4.x). Keeps common/otto-overlay.conf a true cross-version
                # intersection so 2.7 doesn't abort on undefined symbols. Absent
                # for a version => no supplement (that's the intended 2.7 case).
                ver_overlay=""
                if [ -f /vagrant/tests/firmware/zephyr/common/otto-overlay-${ZVER}.conf ]; then
                    ver_overlay="/vagrant/tests/firmware/zephyr/common/otto-overlay-${ZVER}.conf;"
                fi

                for cfg in ${ZCFGS}; do
                    dt_flag=""
                    if [ -f /vagrant/tests/firmware/zephyr/configs/$cfg/app.overlay ]; then
                        dt_flag="-D${dtc_var}=/vagrant/tests/firmware/zephyr/configs/$cfg/app.overlay"
                    fi
                    echo "=== building zephyr config: $cfg ==="
                    # ${mod_var} pulls in otto's out-of-tree SNMP-agent module (a
                    # separate, non-contending monitoring channel — the Zephyr telnet
                    # shell allows only one session, so metrics can't ride the same
                    # console as command execution). Registering the module defines
                    # its CONFIG_OTTO_SNMP_AGENT symbol on every version; the agent is
                    # only *built* where an overlay sets it =y, which the per-version
                    # supplements do for 3.7/4.x. 2.7 leaves it off — the agent C
                    # targets the 3.0+ `zephyr/`-prefixed includes and the newer
                    # SYS_INIT signature — so there the module registers but compiles
                    # nothing.
                    west build -p always -b qemu_x86 \
                        zephyr/samples/subsys/shell/shell_module \
                        -d /home/vagrant/build/$cfg \
                        -- -D${conf_var}="/vagrant/tests/firmware/zephyr/common/otto-overlay.conf;${ver_overlay}/vagrant/tests/firmware/zephyr/configs/$cfg/overlay.conf" \
                           -D${mod_var}=/vagrant/tests/firmware/zephyr/snmp_agent \
                           $dt_flag
                done

                deactivate
            done <<EOF
v2_7|v2.7.6|0.16.8|v2_7_fat_ram
v3_7|v3.7.2|0.16.8|v3_7_fat_ram v3_7_lfs
v4_4|v4.4.1|1.0.1|v4_4_lfs
EOF
        SHELL

        # Per-config systemd units running each Zephyr image under QEMU.
        #
        # Why hand-rolled QEMU (vs `west build -t run`): running multiple
        # Zephyr instances concurrently requires each to attach to a distinct
        # TAP. Zephyr's qemu_x86 board.cmake hard-codes the TAP name (`zeth`)
        # in its QEMU args, with no Kconfig knob to override it. So otto
        # invokes qemu-system-i386 directly, parametrizing the TAP name and
        # the build directory per config. The flags below are the qemu_x86
        # invocation Zephyr 3.7 LTS uses: `-cpu qemu32,+nx,+pae` is
        # load-bearing (without PAE the guest triple-faults before the kernel
        # runs); `q35` is the PCIe-capable machine the e1000 NIC requires.
        # **Build-verify these flags on first provision** — the exact set
        # may differ slightly from what `west build -t run` would produce.
        #
        # Each instance gets its own TAP (`zeth-<id>`) created in-band by an
        # `ExecStartPre=ip tuntap add ...` (more compact and easier to
        # parametrize than net-tools' `zeth.conf`), its own host-side IP on
        # 192.0.2.0/24 (.2, .4, .6) matching the Zephyr-side IP set in its
        # config's overlay.conf (.1, .3, .5), and its own systemd unit
        # (`zephyr-qemu-<id>.service`) so any one can be restarted
        # independently — useful when iterating on a single config's overlays.
        zephyr.vm.provision "shell", name: "zephyr-qemu", keep_color: true, inline: <<-SHELL

            # `cfg:short:host_ip` per entry. The `short` is a TAP-friendly id
            # (Linux IFNAMSIZ caps interface names at 15 chars, so the long
            # cfg ids like `v3_7_fat_ram` overflow `zeth-${cfg}` — confirmed
            # by `Error: argument "zeth-v3_7_fat_ram" is wrong: "name" not a
            # valid ifname`). Build dirs and systemd unit names use the long
            # cfg id; only the kernel-visible TAP name uses the short.
            #
            # Each instance gets its own /30 subnet so the host's routing
            # table has a distinct route per TAP — instances on a shared
            # /24 produce overlapping routes, the kernel picks one, and the
            # others are unreachable. Multi-LTS /30 layout (Zephyr/host):
            #   3.7  FAT:    .1/.2    (192.0.2.0/30)
            #   3.7  LFS:    .5/.6    (192.0.2.4/30)
            #   3.7  no_fs:  migrated to ARM serial — see ARM_INSTANCES (no_fs_arm)
            #   2.7  FAT:    .13/.14  (192.0.2.12/30)
            #   4.4  LFS:    .29/.30  (192.0.2.28/30)
            # Resolve the Zephyr-SDK qemu binary ONCE here and bake the
            # absolute path into each wrapper script below. An earlier draft
            # tried to defer this to wrapper-run time (``SDK_QEMU=\$(ls
            # ...)`` inside the heredoc), but Ruby's <<-SHELL heredoc strips
            # the backslash from ``\$`` before bash ever sees it — the ``ls``
            # then ran at provision time anyway *and* the ``\$SDK_QEMU``
            # expansion in ``exec`` became ``$SDK_QEMU`` (empty), yielding
            # ``exec ""`` in the wrapper.
            SDK_QEMU=$(ls /home/vagrant/zephyr-sdk-*/sysroots/*/usr/bin/qemu-system-i386 | head -1)
            if [ -z "$SDK_QEMU" ]; then
                echo "ERROR: zephyr-sdk qemu-system-i386 not found under /home/vagrant/zephyr-sdk-*/" >&2
                exit 1
            fi

            for cfg_entry in "v3_7_fat_ram:fat:192.0.2.2"      \
                             "v3_7_lfs:lfs:192.0.2.6"          \
                             "v2_7_fat_ram:27fat:192.0.2.14"   \
                             "v4_4_lfs:44lfs:192.0.2.30"; do
                cfg=$(echo "$cfg_entry" | cut -d: -f1)
                short=$(echo "$cfg_entry" | cut -d: -f2)
                host_ip=$(echo "$cfg_entry" | cut -d: -f3)
                tap_name="zeth-${short}"

                # qemu_x86's emulated machine model differs by Zephyr era: the
                # board moved from i440FX (qemu's default `pc` machine) to `q35`
                # in Zephyr 3.0. 2.7 page-faults in early boot if launched on
                # q35 (its kernel/page-tables assume i440FX), so it must use the
                # default machine + `-no-acpi`; 3.7 and 4.4 use `q35,acpi=off`.
                # These mirror each version's own `west build -t run` flags —
                # hardcoding q35 for all silently crash-loops 2.7 at boot. (The
                # version is the `cfg` prefix; see the wiki principle
                # "delegate to the build system's run target".)
                case "$cfg" in
                    v2_7_*) machine_flags="-no-acpi" ;;
                    *)      machine_flags="-machine q35,acpi=off" ;;
                esac

                cat > /home/vagrant/run-zephyr-qemu-${cfg}.sh <<EOF
#!/usr/bin/env bash
# Launch the ${cfg} Zephyr image under QEMU on TAP ${tap_name}. Hand-rolled
# QEMU invocation (vs west build -t run) so each instance can take a
# distinct TAP — Zephyr's run target hard-codes ifname=zeth.
#
# Uses the Zephyr-SDK-bundled qemu-system-i386 (v7.0.0), not the
# apt-installed system one (v8.2.2). Something in e1000 emulation
# changed between those versions that breaks Zephyr 3.7's e1000 driver:
# the guest boots and shell_telnet inits, but ARP replies never make it
# back through to the host (TX increments, RX never moves). The SDK
# binary is what 'west build -t run' uses, and is the known-good one.
#
# The SDK qemu path is resolved at provision time (above) and baked in
# here so we never have to wrangle backslash escaping across Ruby /
# bash / heredoc layers.
#
# Flags mirror Zephyr's own qemu_x86 build verbatim, with only the TAP
# ifname diverging:
#   -m 256             Zephyr kernel + network stack + shell need ~10 MB;
#                      the rest is headroom for the FAT/RAM and LittleFS
#                      flash-sim partitions, which are both RAM-backed
#                      and sized at 100 MiB (see configs/v3_7_fat_ram/
#                      app.overlay and configs/v3_7_lfs/app.overlay).
#                      qemu_x86 is 32-bit (4 GiB max); 256 MiB is well
#                      under that and leaves room for future growth.
#   machine model    Per-version (baked in above): 3.x+ qemu_x86 is q35
#                      without ACPI; 2.7 is i440FX (qemu's default 'pc'
#                      machine) and faults on q35, so it gets -no-acpi only.
#   -chardev/-serial/-mon  Zephyr's preferred serial+monitor multiplex
#                      on stdio.
set -euo pipefail
exec ${SDK_QEMU} \\
    -m 256 \\
    -cpu qemu32,+nx,+pae \\
    ${machine_flags} \\
    -device isa-debug-exit,iobase=0xf4,iosize=0x04 \\
    -no-reboot \\
    -nographic \\
    -chardev stdio,id=con,mux=on \\
    -serial chardev:con \\
    -mon chardev=con,mode=readline \\
    -nic tap,model=e1000,script=no,downscript=no,ifname=${tap_name} \\
    -kernel /home/vagrant/build/${cfg}/zephyr/zephyr.elf
EOF
                chown vagrant:vagrant /home/vagrant/run-zephyr-qemu-${cfg}.sh
                chmod +x /home/vagrant/run-zephyr-qemu-${cfg}.sh

                cat > /etc/systemd/system/zephyr-qemu-${cfg}.service <<EOF
[Unit]
Description=Zephyr shell sample (${cfg}) under QEMU on ${tap_name}
After=network.target

[Service]
Type=simple
User=vagrant
ExecStartPre=+/bin/sh -c 'ip link del ${tap_name} 2>/dev/null; ip tuntap add ${tap_name} mode tap user vagrant && ip link set ${tap_name} up && ip addr add ${host_ip}/30 dev ${tap_name}'
ExecStart=/home/vagrant/run-zephyr-qemu-${cfg}.sh
ExecStopPost=+/bin/sh -c 'ip link set ${tap_name} down 2>/dev/null; ip tuntap del ${tap_name} mode tap 2>/dev/null; true'
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
            done

            systemctl daemon-reload

            # Clean up the legacy single-instance unit from a prior provision
            # (it was named `zephyr-qemu.service` before the multi-config
            # refactor). Safe to run when it doesn't exist.
            systemctl stop zephyr-qemu.service 2>/dev/null || true
            systemctl disable zephyr-qemu.service 2>/dev/null || true
            rm -f /etc/systemd/system/zephyr-qemu.service /home/vagrant/run-zephyr-qemu.sh

            # Stale TAPs from prior provisions — both the legacy single-
            # instance `zeth` and the pre-shortening long names from before
            # the IFNAMSIZ fix. Each `ip link del` is a no-op if absent.
            # Without this, a previously-running service holds the OLD TAP
            # name (since `systemctl enable --now` does not restart already-
            # running units to pick up an updated unit file).
            for iface in zeth                                                       \
                         zeth-v3_7_fat_ram zeth-v3_7_lfs zeth-v3_7_no_fs            \
                         zeth-fat zeth-lfs zeth-nofs                                \
                         zeth-27fat zeth-27lfs zeth-27nofs                          \
                         zeth-44fat zeth-44lfs zeth-44nofs; do
                ip link del "$iface" 2>/dev/null || true
            done

            # `restart` (not just `enable --now`) so already-running services
            # actually pick up the regenerated unit file, wrapper script, and
            # — critically — the fresh TAPs the new ExecStartPre creates.
            for cfg in v3_7_fat_ram v3_7_lfs   \
                       v2_7_fat_ram                        \
                       v4_4_lfs; do
                systemctl enable zephyr-qemu-${cfg}.service
                systemctl restart zephyr-qemu-${cfg}.service
            done
        SHELL

        # ARM mps2_an385 Zephyr beds, each driven over a QEMU `-serial telnet:`
        # bridge (NOT the in-guest NIC — the mps2 LAN9118 wedges on a multi-frame
        # `load_hex` line; see tests/project3/docs/feasibility.md "pivot to
        # serial-telnet"). Two kinds share this provisioning because they share the
        # serial-telnet transport:
        #   * coverage bases — stock LLEXT shell_loader, one per LLEXT-capable
        #     Zephyr version: `cov` (3.7) + `cov44` (4.4) = the `zephyr37_llext` /
        #     `zephyr44_llext` hosts in the `embedded` lab;
        #   * `no_fs_arm` — stock shell_module, the one Cortex-M *contract* bed
        #     (see the 2026-06-06 scope decision in
        #     docs/superpowers/plans/2026-06-05-embedded-arm-bed-migration.md).
        # otto reaches each via the test4 SSH hop, then telnets its port. Unlike
        # the x86 net beds they need no TAP / /30 / SNMP relay — the serial bridge
        # carries the whole console. Adding an instance = one row in the
        # ARM_INSTANCES table (shared by the build + unit steps below); the row's
        # `sample` + `overlay` columns select the firmware (loader vs shell_module).
        #
        # Two builds back the coverage flow, on two machines: the dev VM builds
        # the instrumented *extension* (.llext, loaded at runtime, version-matched
        # to each host's Zephyr version) and runs the cross-gcov report; THIS VM
        # builds + runs the stock *base image* the extension loads into. The split
        # mirrors the x86 beds (this VM runs images; the dev VM builds + reports).
        #
        # ARM_INSTANCES columns: id | zver | zsdk | zephyr-board | build-dir | lo-addr | port | pport | sample | overlay-config
        # `pport` is the raw-TCP *protocol* serial port (QEMU's second -serial,
        # which lands on uart1 = the zephyr,uart-pipe device); `-` = console
        # only. Raw tcp:, not telnet:, because protocol frames are binary and
        # telnet IAC-escapes 0xFF. Added for the basecamp LLEXT product
        # (todo/testbed-request.md); ports mirror the console's (23xx -> 24xx).
        # `lo-addr` no longer names the console listener (UART0's telnet now
        # binds 127.0.0.1 — see the unit step below); it carries only the lo
        # alias the raw uart1 `tcp:` protocol port (`pport`) binds to.
        # NB: lo-addr must be a *host* address — not the network/broadcast of a
        # /30 owned by a zeth-* TAP. Those route to the (linkdown) TAP rather than
        # the /32 the unit adds to lo, so TCP connects fail "Network unreachable".
        # The cov /30 is 192.0.2.32/30 (.33/.34 = cov/cov44; .35 = its broadcast),
        # so no_fs_arm uses .37, the first host of the otherwise-free 192.0.2.36/30.
        zephyr.vm.provision "shell", name: "zephyr-qemu-cov-build", privileged: false, keep_color: true, inline: <<-SHELL
            set -e

            # Both coverage images are Cortex-M, so each needs the arm-zephyr-eabi
            # toolchain in its SDK (the x86 configs fetched only x86_64-zephyr-elf).
            # The shared helper's "SDK present, toolchain absent" path layers arm
            # onto each existing SDK (0.16.8 for 3.7, 1.0.1 for 4.4). Subshell so
            # the helper's `set -u` / cwd changes don't leak into this script.
            (
            #{zephyr_sdk_install("arm-zephyr-eabi", ["0.16.8", "1.0.1"])}
            )

            # Build each instance's firmware: the `sample` column picks the Zephyr
            # sample (LLEXT shell_loader for the coverage bases, shell_module for
            # the no_fs contract host) and `overlay` picks its config delta under
            # tests/firmware/zephyr/configs/ — serial shell either way; cov_an385
            # adds MPU-off + large LLEXT buffers, v3_7_no_fs_arm the net-less
            # contract surface. No DT overlay, no SNMP, no networking: the serial
            # bridge carries the console. The Zephyr board name differs by version
            # (HWMv2 renamed it): 3.7 is `mps2_an385`, 4.4 is `mps2/an385`.
            # `-p always` for the same reason the x86 loop uses it (overlay
            # *content* edits don't move cmake args).
            # EXTRA_ZEPHYR_MODULES registers otto's ext_svc module (base-owned
            # service-thread helper for LLEXT extensions — see its README).
            # Both ARM versions are 3.x+, so no ZEPHYR_EXTRA_MODULES fallback
            # dance is needed here (unlike the x86 loop). Registering defines
            # the CONFIG_OTTO_EXT_SVC symbol on every row; only overlays that
            # set it =y (cov_an385) compile any of it.
            while IFS='|' read -r id zver zsdk board build_dir addr port pport sample overlay; do
                [ -z "$id" ] && continue
                echo "=== cov base: ${id} (zephyr ${zver}, sdk ${zsdk}, ${board}) ==="
                (
                    # shellcheck disable=SC1091
                    source "${HOME}/zephyr-venv-${zver}/bin/activate"
                    cd "${HOME}/zephyrproject-${zver}"
                    # shellcheck disable=SC1091
                    source zephyr/zephyr-env.sh
                    export ZEPHYR_SDK_INSTALL_DIR="${HOME}/zephyr-sdk-${zsdk}"
                    west build -p always -b "${board}" \
                        "zephyr/${sample}" \
                        -d "${build_dir}" \
                        -- -DEXTRA_CONF_FILE=/vagrant/tests/firmware/zephyr/configs/${overlay}/overlay.conf \
                           -DEXTRA_ZEPHYR_MODULES=/vagrant/tests/firmware/zephyr/ext_svc
                )
            done <<'ARM_INSTANCES'
cov|v3_7|0.16.8|mps2_an385|/home/vagrant/build/cov_base|192.0.2.33|2323|2423|samples/subsys/llext/shell_loader|cov_an385
cov44|v4_4|1.0.1|mps2/an385|/home/vagrant/build/cov_base_v4_4|192.0.2.34|2324|2424|samples/subsys/llext/shell_loader|cov_an385
no_fs_arm|v3_7|0.16.8|mps2_an385|/home/vagrant/build/no_fs_arm|192.0.2.37|2325|-|samples/subsys/shell/shell_module|v3_7_no_fs_arm
ARM_INSTANCES
        SHELL

        # Root step: write each cov QEMU run-script + systemd unit (the build
        # above runs unprivileged, like zephyr-workspace; unit files need root).
        zephyr.vm.provision "shell", name: "zephyr-qemu-cov-unit", keep_color: true, inline: <<-SHELL

            # apt's qemu-system-arm (8.2.2) is the binary the feasibility gate
            # proved for the serial mps2 instance. The SDK qemu was needed only
            # on x86 (its e1000 emulation differs); the serial bridge uses no
            # NIC, so the system qemu is fine here. Both versions share the QEMU
            # machine name `mps2-an385` (independent of the Zephyr board string).
            QEMU_ARM=$(command -v qemu-system-arm || true)
            if [ -z "$QEMU_ARM" ]; then
                echo "ERROR: qemu-system-arm not found (add it to zephyr-deps)" >&2
                exit 1
            fi

            # UART0 → telnet on 127.0.0.1:<port> (the console term tunnels into
            # this VM and forwards localhost:port); the lo alias ${addr} remains
            # for the raw uart1 protocol port (ports use 23xx because 23 is
            # privileged + already taken).
            while IFS='|' read -r id zver zsdk board build_dir addr port pport sample overlay; do
                [ -z "$id" ] && continue

                # Rows with a pport get a second -serial: QEMU hands -serial
                # args to the machine's CMSDK UARTs in order, so it lands on
                # uart1 — the zephyr,uart-pipe device the ext_svc accessor
                # returns. Raw tcp:, NOT telnet: — extension protocols carry
                # arbitrary binary and telnet would IAC-escape 0xFF bytes.
                proto_serial=""
                if [ "${pport}" != "-" ]; then
                    proto_serial="-serial tcp:${addr}:${pport},server=on,wait=off "
                fi

                cat > /home/vagrant/run-zephyr-qemu-${id}.sh <<EOF
#!/usr/bin/env bash
# Launch the ${id} instance (zephyr ${zver}, ${board}) under QEMU, bridging UART
# to a telnet listener on 127.0.0.1:${port} (the console term tunnels into this
# VM and forwards localhost:port). Serial-telnet (no NIC): the mps2 LAN9118
# can't receive a multi-frame load_hex line, and a serial console needs no
# in-guest networking anyway. See tests/project3/docs/feasibility.md ("pivot to
# serial-telnet"). A second -serial (raw tcp, binary-safe) bridges uart1 for
# extension protocols where the instance table defines a pport.
set -euo pipefail
exec ${QEMU_ARM} \\
    -machine mps2-an385 \\
    -display none \\
    -monitor none \\
    -serial telnet:127.0.0.1:${port},server,nowait \\
    ${proto_serial}\\
    -kernel ${build_dir}/zephyr/zephyr.elf
EOF
                chown vagrant:vagrant /home/vagrant/run-zephyr-qemu-${id}.sh
                chmod +x /home/vagrant/run-zephyr-qemu-${id}.sh

                cat > /etc/systemd/system/zephyr-qemu-${id}.service <<EOF
[Unit]
Description=Zephyr ${zver} serial-telnet instance (${board}) under QEMU
After=network.target

[Service]
Type=simple
User=vagrant
# Put the telnet listen address on lo so the hop's in-VM telnet can reach it.
ExecStartPre=+/bin/sh -c 'ip addr add ${addr}/32 dev lo 2>/dev/null; true'
ExecStart=/home/vagrant/run-zephyr-qemu-${id}.sh
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
                systemctl enable zephyr-qemu-${id}.service
            done <<'ARM_INSTANCES'
cov|v3_7|0.16.8|mps2_an385|/home/vagrant/build/cov_base|192.0.2.33|2323|2423|samples/subsys/llext/shell_loader|cov_an385
cov44|v4_4|1.0.1|mps2/an385|/home/vagrant/build/cov_base_v4_4|192.0.2.34|2324|2424|samples/subsys/llext/shell_loader|cov_an385
no_fs_arm|v3_7|0.16.8|mps2_an385|/home/vagrant/build/no_fs_arm|192.0.2.37|2325|-|samples/subsys/shell/shell_module|v3_7_no_fs_arm
ARM_INSTANCES

            systemctl daemon-reload
            # `restart` (not just `enable --now`) so a re-provision picks up a
            # regenerated unit/run-script, matching the x86 loop's behavior.
            for id in cov cov44 no_fs_arm; do
                systemctl restart zephyr-qemu-${id}.service
            done
        SHELL

        # SNMP UDP relay — bridges otto's SNMP manager to each Zephyr
        # instance's agent (UDP/161) over a channel that does NOT contend with
        # the single telnet shell session.
        #
        # Topology note: the dev VM (10.10.200.100) and this zephyr VM
        # (10.10.200.14) share the private /24, but the Zephyr instances live
        # on TAP-side /30s (192.0.2.x) that are reachable ONLY from inside this
        # VM. So a socat relay bound to this VM's private-network address lets
        # otto's pysnmp reach each agent directly over 10.10.200.0/24 — no
        # SSH-UDP tunnelling (SSH forwards TCP only). Each instance gets a
        # distinct relay port on 10.10.200.14; the host's lab data points its
        # `snmp` block at 10.10.200.14:<port>. (A general "UDP over an SSH hop"
        # otto feature — for real targets genuinely behind an SSH-only hop — is
        # tracked in todo/udp_hop_forwarding.md and would retire this relay.)
        #
        # `cfg:zephyr_ip:relay_port` — zephyr_ip is the device side of each
        # /30 (host_ip - 1; see the zephyr-qemu /30 table above).
        zephyr.vm.provision "shell", name: "zephyr-snmp-relay", keep_color: true, inline: <<-SHELL
            for relay_entry in "v3_7_fat_ram:192.0.2.1:16101"   \
                               "v3_7_lfs:192.0.2.5:16102"        \
                               "v2_7_fat_ram:192.0.2.13:16104"   \
                               "v4_4_lfs:192.0.2.29:16108"; do
                cfg=$(echo "$relay_entry" | cut -d: -f1)
                zephyr_ip=$(echo "$relay_entry" | cut -d: -f2)
                relay_port=$(echo "$relay_entry" | cut -d: -f3)

                cat > /etc/systemd/system/zephyr-snmp-relay-${cfg}.service <<EOF
[Unit]
Description=SNMP UDP relay for Zephyr ${cfg} (10.10.200.14:${relay_port} -> ${zephyr_ip}:161)
# The relay only makes sense while the instance is up; pull it along with the
# QEMU unit so a restart of the instance re-establishes the relay's peer.
After=zephyr-qemu-${cfg}.service
Requires=zephyr-qemu-${cfg}.service

[Service]
Type=simple
# UDP4-LISTEN,fork spawns a child per client so concurrent pollers don't
# serialize; -T15 reaps idle children. reuseaddr survives quick restarts.
ExecStart=/usr/bin/socat -T15 UDP4-LISTEN:${relay_port},bind=10.10.200.14,fork,reuseaddr UDP4:${zephyr_ip}:161
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
            done

            systemctl daemon-reload
            for cfg in v3_7_fat_ram v3_7_lfs   \
                       v2_7_fat_ram                        \
                       v4_4_lfs; do
                systemctl enable zephyr-snmp-relay-${cfg}.service
                systemctl restart zephyr-snmp-relay-${cfg}.service
            done
        SHELL

        # Optional TFTP path — deferred per the embedded plan but provisioned
        # for future use. Bound to zeth-v3_7_fat_ram's host side (192.0.2.2)
        # only, so it is reachable from the FAT Zephyr instance but not
        # exposed on the private network. Ordered After=/Requires= the FAT
        # service so tftpd binds after that TAP exists. (Future: a parallel
        # set of unit drop-ins per Zephyr instance, if TFTP becomes the
        # default transfer for any of them.)
        zephyr.vm.provision "shell", name: "zephyr-tftp", keep_color: true, inline: <<-SHELL

            apt -y install tftpd-hpa

            mkdir -p /srv/tftp
            chmod 777 /srv/tftp

            cat > /etc/default/tftpd-hpa <<EOF
TFTP_USERNAME="tftp"
TFTP_DIRECTORY="/srv/tftp"
TFTP_ADDRESS="192.0.2.2:69"
TFTP_OPTIONS="--secure --create --permissive"
EOF

            mkdir -p /etc/systemd/system/tftpd-hpa.service.d
            cat > /etc/systemd/system/tftpd-hpa.service.d/override.conf <<EOF
[Unit]
After=zephyr-qemu-v3_7_fat_ram.service
Requires=zephyr-qemu-v3_7_fat_ram.service
EOF

            systemctl daemon-reload
            systemctl enable tftpd-hpa
        SHELL

        provision_chaos_guest(zephyr)
    end

    # Lightweight playground VM for testing otto as a *user* would
    # experience it, rather than as a dev workstation. Deliberately thin:
    # otto itself is left for a manual pip/uv install into a venv (not
    # pre-provisioned here), so the "installing and learning otto" experience
    # isn't short-circuited by having it already set up. Same private
    # network as the dev VM (10.10.200.0/24) so it can reach
    # test1/test2/test3/zephyr; no dedicated data-plane NIC — the dev VM
    # doesn't have one either, since that NIC is only for the lab hosts otto
    # connects TO (see provision_data_plane below).
    config.vm.define "playground", autostart: false do |playground|

        playground.vm.provider "virtualbox" do |vb|
            # Zephyr SDK builds + docker workloads need more than a bare
            # 2 cpu / 1 GB box could support, so this is bumped modestly —
            # still well under the dev VM's 4 cpu / 4096 MB, which is sized
            # for the full multi-version Zephyr matrix plus the dashboard
            # e2e browser suite (neither of which run on this VM).
            vb.memory = 2048
            vb.cpus = 2
        end

        # Set directly (not via set_hostname) to match the dev VM above: both
        # workstation-style VMs are addressed from the host by name, so they
        # share an `otto.<role>` namespace. set_hostname stays for the lab
        # peers, whose names come from the loop variable. The bare
        # `playground` this replaced was too generic to sit in the host's
        # /etc/hosts, which hostmanager writes (manage_host, above).
        playground.vm.hostname = "otto.playground"

        # Private network (shared with test VMs)
        playground.vm.network "private_network", ip: "10.10.200.101"

        # Disable the default SSH forwarding rule and enable a unique one
        playground.vm.network "forwarded_port", guest: 22, host: 5679

        grow_root_disk(playground, "playground-grow-disk")

        # Compiler + Zephyr `west build` deps. Deliberately not the dev VM's
        # full dev-root list: no gh/graphviz/lcov/ruby, and none of the
        # Playwright/browser dependency wall — this VM never runs the
        # dashboard e2e suite. clang is added alongside gcc so both of
        # otto's cov collection models can be exercised here.
        playground.vm.provision "shell", name: "playground-deps", keep_color: true, inline: <<-SHELL
            apt install -y \
                gcc \
                clang \
                wget \
                xz-utils \
                git \
                cmake \
                ninja-build \
                gperf \
                device-tree-compiler \
                file \
                libmagic1 \
                python3-dev \
                python3-pip \
                python3-venv
        SHELL

        # arm-zephyr-eabi toolchains for the embedded (project3) coverage bed —
        # same versions/call as the dev VM.
        playground.vm.provision "shell", name: "playground-zephyr-sdk", privileged: false, keep_color: true,
            inline: zephyr_sdk_install("arm-zephyr-eabi", ["0.16.8", "1.0.1"])

        # Same per-version Zephyr workspace matrix as the dev VM, so this VM
        # can build the project3 coverage product (.llext) locally too.
        playground.vm.provision "shell", name: "playground-zephyr-workspace", privileged: false, keep_color: true,
            inline: zephyr_workspace_matrix

        # uv, for installing otto into a venv via pip/uv. otto itself is
        # intentionally NOT installed here; that's left as a manual step.
        playground.vm.provision "shell", name: "playground-uv", privileged: false, keep_color: true,
            inline: uv_install_snippet

        provision_docker(playground, "playground")
    end

    # Dynamically set hostname based on VM name
    def set_hostname(vm, name, domain = nil)
        base = name.gsub("_", "-")
        vm.vm.hostname = domain ? "#{base}.#{domain}" : base
    end

    # Grow the root LV + filesystem to use the full virtual disk. The
    # bento/ubuntu-24.04 box ships the root LV at only ~half its PV, so any VM
    # that builds the per-version Zephyr workspaces (~3.6 G each, x3 — see
    # zephyr_workspace_matrix) would otherwise run out of space. Steps are
    # dynamic (no hard-coded vg/disk names) and idempotent — each is a no-op
    # once at max. Shared by the dev and playground VMs (both build the
    # Zephyr workspace matrix); `name` lets each caller keep its own
    # provisioner name for `vagrant provision --provision-with`.
    def grow_root_disk(vm, name)
        vm.vm.provision "shell", name: name, keep_color: true, inline: <<-SHELL
            set -e
            apt-get install -y cloud-guest-utils >/dev/null 2>&1 || true  # growpart
            ROOT_LV="$(findmnt -no SOURCE /)"                       # /dev/mapper/<vg>-<lv>
            PV="$(pvs --noheadings -o pv_name | head -1 | tr -d ' ')" # e.g. /dev/sda3
            DISK="/dev/$(lsblk -no pkname "${PV}" | head -1)"       # e.g. /dev/sda (head -1: skip the LVM child row)
            PARTNUM="$(echo "${PV}" | grep -o '[0-9]*$')"
            echo "root LV=${ROOT_LV} PV=${PV} disk=${DISK} part=${PARTNUM}"
            if command -v growpart >/dev/null; then
                growpart "${DISK}" "${PARTNUM}" || true   # rc 2 == NOCHANGE
            fi
            pvresize "${PV}"
            lvextend -l +100%FREE "${ROOT_LV}" || true    # no-op if no free extents
            resize2fs "${ROOT_LV}"
            df -h / | tail -1
        SHELL
    end

    # Data-plane address 192.168.1.<last-octet> — a DEDICATED second NIC
    # (eth2) on the VirtualBox internal network "otto-dataplane", declared as
    # a private_network in each peer's define block (vagrant writes the
    # netplan for it; nothing to configure here). It used to be stacked onto
    # eth1 alongside the 10.10.200.x management address, which made the mgmt
    # netdev and the data plane inseparable: `otto link impair` refuses any
    # placement on the netdev carrying the management ip (the self-lockout
    # guard in src/otto/link/placement.py), so the data plane could never be
    # impaired. On its own NIC it can. otto's lab data
    # (tests/_fixtures/lab_data/tech1/lab.jsonnet) declares eth2 = 192.168.1.x
    # to match.
    #
    # This provisioner now does two things:
    #   (a) removes the stacked-address era's netplan drop-in. netplan
    #       REPLACES, not merges, per-interface address lists across files —
    #       a stale 60- file would override vagrant's own eth1 entry and put
    #       192.168.1.x on BOTH netdevs after a `vagrant reload --provision`.
    #   (b) fails the provision LOUDLY if eth2 didn't come up with the
    #       declared address — adding a NIC needs a full `vagrant reload`
    #       (halt + up), not just re-provisioning a running VM.
    def provision_data_plane(vm, mgmt_ip)
        octet = mgmt_ip.split(".").last
        vm.vm.provision "shell", name: "data plane 192.168.1.#{octet} (eth2)", keep_color: true, inline: <<-SHELL
            set -e
            if [ -f /etc/netplan/60-otto-dataplane.yaml ]; then
                rm -f /etc/netplan/60-otto-dataplane.yaml
                netplan apply
            fi
            if ! ip -o addr show dev eth2 2>/dev/null | grep -q "192.168.1.#{octet}/24"; then
                echo "ERROR: eth2 is missing 192.168.1.#{octet}/24 — the data-plane NIC" >&2
                echo "needs a full 'vagrant reload' (halt + up) to attach, not a bare" >&2
                echo "'vagrant provision'." >&2
                exit 1
            fi
            ip -o addr show dev eth2 | head -1
        SHELL
    end

    # Run common test VM provisioning steps
    def provision_test_vm(vm, name)
        set_hostname(vm, name)

        # The sudo policy of the 'test' login, per VM. Some VMs ask 'test' for
        # its password so password sudo is tested on a real sudo: test1 with
        # sudo's default timestamp, test3 asking every time. Elsewhere 'test'
        # is not a sudoer, so a refused account stays testable too.
        sudo_policy = {
            "test1" => ["test ALL=(ALL:ALL) ALL"],
            "test3" => ["Defaults:test timestamp_timeout=0", "test ALL=(ALL:ALL) ALL"],
        }.fetch(name, [])

        # The test VMs idle well under 2 GB, so reduce the amount per VM
        # to ease memory pressure on the host.
        vm.vm.provider "virtualbox" do |vb|
            vb.memory = 1552
        end

        vm.vm.provision "shell", name: "common test", keep_color: true, inline: <<-SHELL

            # install SSH and Telnet server, plus socat + python3 for the
            # `otto link` tunnel e2e (tests/e2e/test_link_tunnels_e2e.py): socat is
            # the tunnel data plane (the host-resident ingress/egress bridge otto
            # spawns), and python3 is the e2e harness's UDP listener + datagram-send
            # helper (a test-bed convenience only — never an otto host requirement).
            apt -y install  net-tools \
                            telnetd   \
                            vsftpd    \
                            socat     \
                            python3   \

            # Uncomment telnet from the inetd config file, then start and enable inetd
            sed -i 's/#<off># *//' /etc/inetd.conf
            systemctl enable --now inetutils-inetd.service

            # Enable FTP write access (needed for uploads) and disable the seccomp
            # sandbox (vsftpd 3.0.5+ on Ubuntu 24.04 blocks writes by default),
            # then start and enable vsftpd. ``restart`` (not ``enable --now``)
            # is required because the package installer above already started
            # the service with the unedited default config — ``--now`` is a
            # no-op on an already-running service, so without an explicit
            # restart the conf edits don't take effect and FTP uploads return
            # 550 Permission denied.
            sed -i 's/#write_enable=YES/write_enable=YES/' /etc/vsftpd.conf
            grep -q seccomp_sandbox /etc/vsftpd.conf || echo 'seccomp_sandbox=NO' >> /etc/vsftpd.conf
            systemctl enable vsftpd
            systemctl restart vsftpd

            # Set the vagrant user's password to 'vagrant' for SSH/telnet access
            echo 'vagrant:vagrant' | sudo chpasswd

            # Create an additional user 'test' for SSH and telnet access.
            useradd -m -s /bin/bash test
            echo 'test:Password1' | chpasswd

            # Password sudo for 'test' on some VMs (sudo_policy above):
            # 'vagrant' keeps sudo without a password everywhere, because
            # Vagrant itself needs it. Checked by visudo before it is installed,
            # so a bad line can never lock sudo; removed where no policy is set.
            rm -f /etc/sudoers.d/otto-test-password
            if [ -n '#{sudo_policy.join}' ]; then
                printf '%s\n' #{sudo_policy.map { |line| "'#{line}'" }.join(" ")} > /etc/sudoers.d/otto-test-password.new
                chmod 0440 /etc/sudoers.d/otto-test-password.new
                visudo -cf /etc/sudoers.d/otto-test-password.new \
                    && mv /etc/sudoers.d/otto-test-password.new /etc/sudoers.d/otto-test-password \
                    || { rm -f /etc/sudoers.d/otto-test-password.new; exit 1; }
            fi
        SHELL
    end

    # Install Docker engine + compose v2 so otto's docker container hosts can
    # use this VM as their parent. All three Unix test VMs (test1/test2/test3)
    # get docker, so the docker e2e suite can lease whichever is free and run
    # against its own daemon — spreading the docker chain off a single host.
    # A host advertises itself as a docker parent via `docker_capable: true` in
    # tests/_fixtures/lab_data/tech1/lab.jsonnet (flipped on for test1+test2
    # alongside the docker-e2e pooling test work).
    def provision_docker(vm, name)
        vm.vm.provision "shell", name: "#{name} docker", keep_color: true, inline: <<-SHELL

            # Install docker engine + compose v2 plugin from Ubuntu's repos.
            # `docker-compose-v2` provides `docker compose` (v2 plugin) which
            # is the spelling otto uses; the legacy `docker-compose` binary
            # is intentionally not installed. `docker-buildx` makes `docker
            # build` use BuildKit: without it docker falls back to the
            # deprecated legacy builder, prints a DEPRECATED warning into every
            # build (and so into the docs captures), and keeps no BuildKit cache
            # for `docker buildx du` / `docker builder prune --filter id=` to
            # list or prune, which the docker quickstart's capture teardown uses.
            #
            # qemu-user-static registers binfmt handlers so this daemon can run
            # an image built for another architecture: project_ctr's runtime
            # image (tests/project_ctr/build.sh) is arm64, FROM the kmodcov 5.15
            # column's Ubuntu, and the container-coverage e2e runs it here. On an
            # arm64 host it is native and the package is a no-op for it; on an
            # x86_64 host, without it, the container exits "exec format error".
            apt -y install  docker.io                \
                            docker-compose-v2        \
                            docker-buildx            \
                            qemu-user-static

            # Let the `vagrant` user (the credential otto authenticates as)
            # talk to the docker socket without sudo. Otto authenticates as
            # `vagrant` per tests/_fixtures/lab_data/tech1/lab.jsonnet.
            usermod -aG docker vagrant

            systemctl enable --now docker
        SHELL
    end

    # MySQL server + the login-proxy e2e target account (see
    # docs/superpowers/specs/2026-07-04-login-proxy-and-app-shell-design.md §14).
    # The packaged `mysql` Unix user is the proxy target: it keeps its
    # restricted shell (/bin/false) and is DenyUsers-blocked in sshd, so direct
    # SSH must FAIL — the only way to become it is a login proxy. NB: the proxy
    # must be root-mediated (`sudo su -s /bin/bash mysql`): util-linux `su`
    # silently ignores `-s` for NON-root callers when the target's shell is not
    # in /etc/shells, so a plain `su -s ... mysql` + password lands in
    # /bin/false and exits.
    # A socket-auth MySQL account for that Unix user plus an `otto_test`
    # database completes the REPL path for the AppShell e2e (become mysql ->
    # `mysql` -> REPL). All three Unix test VMs get it, matching provision_docker,
    # so the suite can lease whichever is free.
    def provision_mysql(vm, name)
        vm.vm.provision "shell", name: "#{name} mysql", keep_color: true, inline: <<-SHELL

            apt -y install mysql-server

            # Known password so a `su mysql` proxy step can exercise the
            # password expect/send path (su prompts for the TARGET user's
            # password). The nologin shell is left in place deliberately —
            # proxies must supply a shell (`su -s /bin/bash`), and the plain
            # built-in `su` proxy must NOT be able to reach this user.
            echo 'mysql:Password1' | chpasswd

            # Hard-deny remote logins: nologin already ends any session
            # immediately, but DenyUsers rejects the auth itself so the e2e
            # can assert that direct SSH login fails outright.
            grep -q '^DenyUsers mysql' /etc/ssh/sshd_config || echo 'DenyUsers mysql' >> /etc/ssh/sshd_config
            systemctl restart ssh

            # Socket-auth MySQL account for the mysql Unix user + a test
            # database it owns. auth_socket maps the connecting Unix user to
            # the same-named MySQL account, so once proxied to `mysql` the
            # bare `mysql` command drops straight into the REPL.
            systemctl enable --now mysql
            mysql <<'SQL'
CREATE USER IF NOT EXISTS 'mysql'@'localhost' IDENTIFIED WITH auth_socket;
CREATE DATABASE IF NOT EXISTS otto_test;
GRANT ALL PRIVILEGES ON otto_test.* TO 'mysql'@'localhost';
FLUSH PRIVILEGES;
SQL
        SHELL
    end

    # A second vsftpd whose logins are chrooted, beside the one on port 21: the
    # conformance bed's ftp server whose root is not the host's. The script
    # holds its port and paths and is idempotent; on a guest built before it
    # existed: `vagrant provision test3 --provision-with "test3 ftp-jail"`.
    def provision_ftp_jail(vm, name)
        vm.vm.provision "shell", name: "#{name} ftp-jail", keep_color: true,
            path: "tests/_fixtures/guest/ftp_jail.sh"
    end

    # test2's serial console, as a virtual null-modem built inside the guests.
    # On an arm64 host VirtualBox exposes no UART to the aarch64 guests (its
    # UART is an x86 16550A at I/O 0x3f8, and the guests have no ISA bus), so
    # the "cable" is socat over the lab network, and the lab is built the same
    # way on an x86_64 host so it has one shape: test2 (the console HOST)
    # holds a pty at /dev/ttyV0 with a getty on it and listens for its far end
    # on 10.10.200.12:4102; test1 (the console SERVER) dials that listener,
    # holds its own /dev/ttyV0, and serves it with ser2net on port 4001. otto
    # sees exactly what a real UART behind a console server looks like: the
    # lab data says `console_options: {"server": "test1", "port": 4001}`.
    #
    # The listener binds the lab address only, never the NAT or data-plane
    # NICs. No `fork`: a serial line has one peer. (With `fork` the pty is
    # opened once in the parent and each connection's child unlinks
    # /dev/ttyV0 on exit, so the next getty respawn waits for a link that
    # never comes back.) Without it socat exits when test1 disconnects, its
    # unit restarts and makes a new pty and link, and the getty follows. A
    # logged-in console session dies with the link; that is acceptable here.
    #
    # Both TCP ends carry keepalives. An idle console sends nothing, so a
    # hard-stopped peer (an aborted VM, `vagrant halt -f`) never produces a
    # RST: the surviving socat would hold a dead socket forever and the
    # console would go silent. With keepidle=10/keepintvl=5/keepcnt=3 the
    # peer is declared dead ~25 s into the silence, socat exits, and its
    # unit's restart recovers.
    #
    # The getty is a full instance unit, not the serial-getty@ template: the
    # template BindsTo dev-%i.device, and a socat pty link is no udev device,
    # so dev-ttyV0.device would never appear and the getty would never start.
    # It survives socat restarts by a Restart= policy rather than BindsTo: a
    # socat restart replaces the pty, agetty exits on the hangup, and
    # Restart=always brings it back once ExecStartPre sees the new link.
    # (BindsTo would stop the getty with socat, and nothing would restart it
    # after socat's own automatic restart.)
    def provision_console_host(vm)
        vm.vm.provision "shell", name: "console host", keep_color: true, inline: <<-SHELL
            set -e
            export DEBIAN_FRONTEND=noninteractive
            apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold install socat

            cat > /etc/systemd/system/console-link.service <<'EOF'
[Unit]
Description=test2 serial console: pty /dev/ttyV0 listening for test1 on 10.10.200.12:4102
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
ExecStartPre=-/bin/rm -f /dev/ttyV0
ExecStart=/usr/bin/socat -d -d pty,raw,echo=0,link=/dev/ttyV0 tcp-listen:4102,bind=10.10.200.12,reuseaddr,keepalive,keepidle=10,keepintvl=5,keepcnt=3
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF

            cat > /etc/systemd/system/serial-getty@ttyV0.service <<'EOF'
[Unit]
Description=Serial getty on the socat console pty /dev/ttyV0
Wants=console-link.service
After=console-link.service
After=systemd-user-sessions.service
Before=getty.target
Conflicts=rescue.service
Before=rescue.service
StartLimitIntervalSec=0

[Service]
ExecStartPre=/usr/bin/timeout 10 /bin/sh -c 'until [ -e /dev/ttyV0 ]; do sleep 0.2; done'
ExecStart=-/sbin/agetty -L 115200 ttyV0 vt220
Type=idle
Restart=always
RestartSec=1
UtmpIdentifier=ttyV0
KillMode=process
IgnoreSIGPIPE=no
SendSIGHUP=yes

[Install]
WantedBy=multi-user.target
EOF

            systemctl daemon-reload
            systemctl enable console-link.service
            systemctl enable serial-getty@ttyV0.service
            systemctl restart console-link.service
            systemctl restart serial-getty@ttyV0.service
        SHELL
    end

    # test1 serves test2's serial console over telnet (see
    # provision_console_host for the null-modem). The socat unit dials test2's
    # listener; test2 may boot after test1 (or be halted), so a failed dial
    # just exits and Restart=always tries again. ser2net serves the pty on
    # port 4001, bound on every address so both console dial modes ("ssh"
    # forwards localhost:4001 from inside test1, "direct" dials
    # 10.10.200.11:4001) meet one listener. max-connections 1: a serial line
    # is single-client.
    def provision_console_server(vm)
        vm.vm.provision "shell", name: "console server", keep_color: true, inline: <<-SHELL
            set -e
            export DEBIAN_FRONTEND=noninteractive
            # force-conf*: /etc/ser2net.yaml is a dpkg conffile we overwrite, and
            # DEBIAN_FRONTEND does not cover dpkg's conffile prompt, so a later
            # ser2net upgrade would otherwise stop there and abort the provision.
            apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold install socat ser2net

            cat > /etc/systemd/system/console-link.service <<'EOF'
[Unit]
Description=test2 serial console, far end: pty /dev/ttyV0 dialled to test2 at 10.10.200.12:4102
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
ExecStartPre=-/bin/rm -f /dev/ttyV0
ExecStart=/usr/bin/socat pty,raw,echo=0,link=/dev/ttyV0 tcp:10.10.200.12:4102,keepalive,keepidle=10,keepintvl=5,keepcnt=3
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF

            cat > /etc/ser2net.yaml <<'EOF'
%YAML 1.1
---
connection: &test2_console
    accepter: telnet(rfc2217),tcp,4001
    connector: serialdev,/dev/ttyV0,115200n81,local
    options:
      kickolduser: false
      max-connections: 1
EOF

            mkdir -p /etc/systemd/system/ser2net.service.d
            cat > /etc/systemd/system/ser2net.service.d/console-link.conf <<'EOF'
[Unit]
Wants=console-link.service
After=console-link.service
EOF

            systemctl daemon-reload
            systemctl enable console-link.service
            systemctl enable ser2net
            systemctl restart console-link.service
            systemctl restart ser2net
        SHELL
    end

    # BusyBox QEMU bed on test1 (spec 2026-08-20-busybox-bed-and-tier-
    # migration-design.md). Five guests, one per pinned milestone version,
    # each a tiny x86 initramfs whose userland IS the pinned artifact.
    #
    # Each guest gets a REAL NIC: its own TAP device on this VM, its own
    # /30 out of TEST-NET-2, and telnetd on the honest port 23. This is the
    # same shape the zephyr VM's instances use (see provision_zephyr_vm's
    # `-nic tap,...` wrappers and their ExecStartPre TAP lifecycle), and it
    # replaces QEMU user-mode networking (slirp) + hostfwd. slirp is a
    # USERSPACE TCP/IP stack: it terminates the host-side connection and
    # re-originates it inside the guest, so the guest's own e1000 driver
    # and kernel stack were never on the path and no Ethernet framing, MTU,
    # segmentation or window behaviour was ever exercised. A TAP puts all
    # of that back. The IMAGE is unchanged in kind — e1000.ko was already
    # in the initramfs, because slirp emulated an e1000 too; only the
    # addressing its rcS writes moved.
    #
    # /30 per guest so this VM's routing table holds one distinct route per
    # TAP; a shared /24 would overlap and the kernel would pick one, leaving
    # four guests unreachable. TEST-NET-2 (198.51.100.0/24) because the
    # zephyr VM's instances hold TEST-NET-1 (192.0.2.0/24) — the two blocks
    # can never collide. No default route is configured inside the guests,
    # so they can reach their /30 peer and nothing else: unlike slirp, this
    # arrangement gives them NO egress.
    #
    # The guests are x86. Their launchers ask QEMU for KVM first and TCG
    # second (`-accel kvm -accel tcg`): QEMU falls back to TCG by itself when
    # /dev/kvm is absent or unusable, so one launcher serves both. test1 has
    # /dev/kvm only when OTTO_TEST1_NESTED_VIRT opted it into nested
    # virtualization (see the test1 define); without it the guests run
    # under TCG, the arrangement the zephyr VM uses. On an arm64 host the
    # host VM is aarch64 and the guests are always TCG. The guest kernel
    # is Ubuntu's amd64 generic vmlinuz (through foreign-arch apt on an arm64
    # host, the stock archive on an x86_64 one; one kernel serves i686
    # userlands too via IA32 emulation) plus its e1000.ko, decompressed at
    # provision time because BusyBox insmod cannot read .ko.zst.
    def provision_busybox_bed(vm)
        vm.vm.provision "shell", name: "busybox-qemu", keep_color: true, inline: <<-SHELL
            set -e
            export DEBIAN_FRONTEND=noninteractive
            apt -y install qemu-system-x86 zstd bzip2 curl

            BED=/home/vagrant/busybox-bed
            mkdir -p "$BED"

            # Guests to restart at the end, one version per line (`all` for
            # every guest). A file rather than a shell variable, so a run
            # interrupted before the restarts leaves them pending for the
            # next run, whose own compare would find nothing changed.
            PENDING="$BED/restart-pending"

            # The guests' QEMU runs as vagrant, and /dev/kvm (present only
            # under nested virtualization) may be root:kvm 0660. A unit takes
            # its groups when it starts, so joining the group restarts every
            # guest below.
            if [ -e /dev/kvm ]; then
                echo "busybox-qemu: /dev/kvm present, the guests run on KVM"
            else
                echo "busybox-qemu: no /dev/kvm (nested virtualization off), the guests run on TCG"
            fi
            if getent group kvm >/dev/null && ! id -nG vagrant | grep -qw kvm; then
                usermod -aG kvm vagrant
                echo all >> "$PENDING"
            fi

            # The guest kernel and the dropbear libcrypt debs below are amd64
            # packages. On an x86_64 host this box is amd64 itself and its
            # stock sources already serve them; on an arm64 host it needs
            # amd64 as a foreign arch.
            if [ "$(dpkg --print-architecture)" = amd64 ]; then
                # Native. Undo the arm64 setup below if an earlier run of this
                # provisioner applied it: pinning this box's own archive to
                # arm64 makes every index fetch 404.
                sed -i '/^Architectures: arm64$/d' /etc/apt/sources.list.d/ubuntu.sources
                rm -f /etc/apt/sources.list.d/amd64-archive.sources
            else
                # amd64 foreign arch, scoped: pin the existing ports source to
                # arm64 first or `apt-get update` 404s chasing amd64 indexes
                # on ports.ubuntu.com.
                if ! grep -q '^Architectures:' /etc/apt/sources.list.d/ubuntu.sources; then
                    sed -i '/^Components:/a Architectures: arm64' /etc/apt/sources.list.d/ubuntu.sources
                fi
                dpkg --print-foreign-architectures | grep -qx amd64 || dpkg --add-architecture amd64
                cat > /etc/apt/sources.list.d/amd64-archive.sources <<'EOF'
Types: deb
URIs: http://archive.ubuntu.com/ubuntu
Suites: noble noble-updates noble-security
Components: main universe
Architectures: amd64
EOF
            fi
            apt-get update

            if [ ! -f "$BED/vmlinuz" ] || [ ! -f "$BED/e1000.ko" ]; then
                workdir=$(mktemp -d)
                (
                    # Trapped inside the subshell rather than removed after
                    # it: any failure below aborts under `set -e`, which
                    # skips a trailing rm and strands the tree in /tmp on
                    # test1. EXIT fires on the clean path too.
                    trap 'rm -rf "$workdir"' EXIT
                    cd "$workdir"
                    # `[^ :]*`, not `[^ ]*`: apt-cache prints the arch
                    # qualifier for every NON-native package, so this line
                    # reads `Depends: linux-image-6.8.0-51-generic:amd64` on
                    # an arm64 host (an amd64 one, where the package is
                    # native, prints no qualifier). Swallowing the `:amd64` would make
                    # kver `...-generic:amd64` and the download below ask for
                    # `linux-image-...-generic:amd64:amd64`, which apt cannot
                    # resolve. Kernel package names carry no colon of their
                    # own, so stopping at one is safe either way.
                    kdep=$(apt-cache depends linux-image-virtual:amd64 \
                        | sed -n 's/.*Depends: \\(linux-image-[0-9][^ :]*\\).*/\\1/p' | head -1)
                    kver=${kdep#linux-image-}
                    echo "=== fetching amd64 guest kernel ${kver} ==="
                    apt-get download "linux-image-${kver}:amd64" "linux-modules-${kver}:amd64"
                    dpkg-deb --fsys-tarfile linux-image-${kver}_*.deb \
                        | tar -xO ./boot/vmlinuz-${kver} > "$BED/vmlinuz"
                    dpkg-deb --fsys-tarfile linux-modules-${kver}_*.deb \
                        | tar -xO ./lib/modules/${kver}/kernel/drivers/net/ethernet/intel/e1000/e1000.ko.zst \
                        > "$BED/e1000.ko.zst"
                    zstd -d -f "$BED/e1000.ko.zst" -o "$BED/e1000.ko"
                )
            fi
            chown -R vagrant:vagrant "$BED"

            # dropbear 2012.55 for the bb1350 guest (spec 2026-09-23): the last
            # release with no elliptic-curve support, so the guest is a
            # SHA-1-only sshd like a real 2012-era device. Two builds from one
            # checksum-pinned tarball: a NATIVE dropbearkey to mint the host key
            # once, and a CROSS static x86_64 dropbear for the guest. The
            # checksum mirrors DROPBEAR_PIN in scripts/build_busybox_guest_images.py
            # and tests/unit/scripts/test_build_busybox_guest_images.py pins both.
            DROPBEAR_SHA256="04982af2a10b220fa940f9f72f276d612c9bb643cfbb5ee1416e5a0f00de9b0f"
            if [ ! -x "$BED/dropbear" ] || [ ! -f "$BED/dropbear_rsa_host_key" ]; then
                apt -y install build-essential gcc-x86-64-linux-gnu libc6-dev-amd64-cross autotools-dev
                tarball="$BED/cache/dropbear-2012.55.tar.bz2"
                # This block runs as root, AFTER the chown -R vagrant:vagrant "$BED"
                # above; the builder below runs as vagrant with
                # OTTO_BUSYBOX_CACHE="$BED/cache" and writes into this directory,
                # so it must be vagrant-owned on a fresh VM where nothing else
                # created it yet.
                install -d -o vagrant -g vagrant "$BED/cache"
                [ -f "$tarball" ] || {
                    curl -fsSL -o "$tarball.part" https://matt.ucc.asn.au/dropbear/releases/dropbear-2012.55.tar.bz2
                    mv "$tarball.part" "$tarball"
                    chown vagrant:vagrant "$tarball"
                }
                echo "$DROPBEAR_SHA256  $tarball" | sha256sum -c -
                workdir=$(mktemp -d)
                (
                    trap 'rm -rf "$workdir"' EXIT
                    cd "$workdir"
                    # glibc dropped crypt(); no *-amd64-cross package carries
                    # libxcrypt, so this downloads the amd64 archive's own .deb
                    # (on an arm64 host, through the foreign-arch source the
                    # kernel-fetch block above set up). Deliberately
                    # unpinned: the archive moves these debs; the build proved
                    # reproducible with libcrypt1 sha256 9474785c… and
                    # libcrypt-dev 2edff420… on 2026-09-23.
                    apt-get download libcrypt-dev:amd64 libcrypt1:amd64
                    mkdir sysroot
                    for deb in libcrypt*.deb; do dpkg-deb -x "$deb" sysroot; done
                    mkdir native cross
                    tar xjf "$tarball" -C native --strip-components=1
                    tar xjf "$tarball" -C cross --strip-components=1
                    # The packaged config.sub/config.guess are copied in because
                    # the 2012 tarball's own predate aarch64. --build below names
                    # the machine through that fresh config.guess
                    # (aarch64-unknown-linux-gnu on an arm64 host,
                    # x86_64-pc-linux-gnu on an x86_64 one) rather than the
                    # tarball's own guess. Configure cross-compiles either way:
                    # autoconf does whenever the --build and --host strings
                    # differ, and x86_64-pc-linux-gnu differs from
                    # x86_64-linux-gnu.
                    for d in native cross; do cp /usr/share/misc/config.sub /usr/share/misc/config.guess "$d/"; done
                    ( cd native && ./configure --disable-zlib && make PROGRAMS=dropbearkey )
                    ( cd cross && ./configure --build="$(./config.guess)" --host=x86_64-linux-gnu --disable-zlib \
                          LDFLAGS="-static -L$workdir/sysroot/usr/lib/x86_64-linux-gnu" \
                      && make PROGRAMS=dropbear STATIC=1 && x86_64-linux-gnu-strip dropbear )
                    install -m 0755 cross/dropbear "$BED/dropbear"
                    # Minted once and kept: a stable host key across reboots and
                    # re-provisions is what a real device looks like.
                    [ -f "$BED/dropbear_rsa_host_key" ] || native/dropbearkey -t rsa -f "$BED/dropbear_rsa_host_key"
                )
                chown vagrant:vagrant "$BED/dropbear" "$BED/dropbear_rsa_host_key"
            fi

            # Build (or refresh) the five images from the pinned artifacts.
            sudo -u vagrant env OTTO_BUSYBOX_CACHE="$BED/cache" \
                python3 /vagrant/scripts/build_busybox_guest_images.py \
                --dest "$BED" --kernel-module "$BED/e1000.ko" \
                --dropbear "$BED/dropbear" --dropbear-host-key "$BED/dropbear_rsa_host_key" \
                --emit-changed "$BED/changed.txt"

            # version:guest_ip:tap_ip:tap_name:sshd:console_port — mirrors
            # GUEST_TABLE in scripts/build_busybox_guest_images.py. Drift is
            # caught hostless: tests/unit/scripts/test_build_busybox_guest_images.py
            # reads this file and pins this table, the enable list below and
            # the wrapper/unit templates that consume it to GUEST_TABLE. Edit
            # that table and this one in the same commit, or the guard reds.
            #
            # guest_ip is not used to CONFIGURE anything here — the image's own
            # rcS writes it — but it is carried so each unit's Description and
            # each wrapper's header name the address an operator has to dial,
            # and so the guard pins that copy too.
            #
            # sshd names the guest whose image carries a dropbear
            # (scripts/build_busybox_guest_images.py GUEST_TABLE); it only
            # decorates the unit Description here — the builder decides what
            # goes in the image.
            #
            # console_port is "-" for a guest with no second UART, or the
            # loopback telnet port test1 bridges ttyS1 to (GUEST_TABLE's
            # console_port; spec 2026-09-24 §7) — bb1350's getty answers it.
            for entry in "1.16.1:198.51.100.1:198.51.100.2:bbeth-1161:none:-" \
                         "1.21.1:198.51.100.5:198.51.100.6:bbeth-1211:none:-" \
                         "1.28.1:198.51.100.9:198.51.100.10:bbeth-1281:none:-" \
                         "1.31.0:198.51.100.13:198.51.100.14:bbeth-1310:none:-" \
                         "1.35.0:198.51.100.17:198.51.100.18:bbeth-1350:dropbear:2450"; do
                ver=$(echo "$entry" | cut -d: -f1)
                gip=$(echo "$entry" | cut -d: -f2)
                hip=$(echo "$entry" | cut -d: -f3)
                tap=$(echo "$entry" | cut -d: -f4)
                sshd=$(echo "$entry" | cut -d: -f5)
                cport=$(echo "$entry" | cut -d: -f6)

                console_serial=""
                if [ "$cport" != "-" ]; then
                    console_serial="-serial telnet:127.0.0.1:${cport},server,nowait "
                fi

                wrapper=/home/vagrant/run-busybox-qemu-${ver}.sh
                cat > "${wrapper}.new" <<EOF
#!/usr/bin/env bash
# Launch the BusyBox ${ver} bed guest on TAP ${tap} (telnet ${gip}:23).
# KVM when this VM has /dev/kvm (nested virtualization, OTTO_TEST1_NESTED_VIRT),
# else TCG: QEMU tries each -accel in order, so the same script runs on any
# host. -no-reboot + panic=-1 turn a guest
# kernel panic — or any in-guest reboot — into a qemu EXIT instead of an
# endless in-place reset. That exit carries status 0: qemu forces a
# failure status only for host errors and for a pvpanic-reported panic
# under -action panic=exit-failure, and there is no pvpanic device here.
# So Restart=on-failure would leave a panicked guest DOWN, and the unit
# uses Restart=always instead. A deliberate 'systemctl stop' still
# sticks — systemd never applies Restart= to a stop it initiated.
#
# script=no,downscript=no: qemu must not run /etc/qemu-ifup. The TAP is
# created, addressed and torn down by the unit's ExecStartPre/ExecStopPost
# (which need root; the qemu process itself runs as vagrant, which is why
# the tap is made with 'user vagrant').
#
# -display none -parallel none, rather than -nographic, so ttyS0 can be put
# explicitly on -serial mon:stdio below and stays on this unit's journal,
# while ttyS1 is left free for the one guest with a console_port to bridge
# to a telnet listener via \\${console_serial} (console-term, spec 2026-09-24
# §7). -parallel none matches -nographic's own default parallel backend, so
# the guest-visible device set is otherwise identical either way.
set -euo pipefail
exec qemu-system-x86_64 \\
    -accel kvm -accel tcg \\
    -m 96 \\
    -display none \\
    -parallel none \\
    -no-reboot \\
    -serial mon:stdio \\
    ${console_serial}\\
    -kernel /home/vagrant/busybox-bed/vmlinuz \\
    -initrd /home/vagrant/busybox-bed/initramfs-${ver}.cpio.gz \\
    -append "console=ttyS0 rdinit=/init panic=-1" \\
    -nic tap,model=e1000,script=no,downscript=no,ifname=${tap}
EOF
                # Replace the wrapper only when its text changed, and restart
                # that guest below when it did: a launcher change (the -accel
                # pair, say) must reach a running guest, and an unchanged one
                # must not bounce it.
                if cmp -s "${wrapper}.new" "${wrapper}"; then
                    rm -f "${wrapper}.new"
                else
                    mv "${wrapper}.new" "${wrapper}"
                    echo "${ver}" >> "$PENDING"
                fi
                chown vagrant:vagrant "${wrapper}"
                chmod +x "${wrapper}"

                ssh_note=""
                if [ "$sshd" = dropbear ]; then ssh_note=", ssh ${gip}:22"; fi

                console_note=""
                if [ "$cport" != "-" ]; then console_note=", console 127.0.0.1:${cport}"; fi

                unit=/etc/systemd/system/busybox-qemu-${ver}.service
                cat > "${unit}.new" <<EOF
[Unit]
Description=BusyBox ${ver} bed guest under QEMU on ${tap} (telnet ${gip}:23${ssh_note}${console_note})
After=network.target

[Service]
Type=simple
User=vagrant
ExecStartPre=+/bin/sh -c 'ip link del ${tap} 2>/dev/null; ip tuntap add ${tap} mode tap user vagrant && ip link set ${tap} up && ip addr add ${hip}/30 dev ${tap}'
ExecStart=/home/vagrant/run-busybox-qemu-${ver}.sh
ExecStopPost=+/bin/sh -c 'ip link set ${tap} down 2>/dev/null; ip tuntap del ${tap} mode tap 2>/dev/null; true'
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
                # The same restart-on-change rule as the wrapper's above.
                if cmp -s "${unit}.new" "${unit}"; then
                    rm -f "${unit}.new"
                else
                    mv "${unit}.new" "${unit}"
                    echo "${ver}" >> "$PENDING"
                fi
            done

            systemctl daemon-reload
            for entry in "1.16.1" "1.21.1" "1.28.1" "1.31.0" "1.35.0"; do
                systemctl enable busybox-qemu-${entry}.service
                # Restart when the image changed, when a restart is pending
                # (its wrapper or unit changed, or vagrant joined the kvm
                # group), or when the unit is not running; leave healthy
                # unchanged guests alone (spec §6).
                if grep -qx "${entry}" "$BED/changed.txt" 2>/dev/null \
                    || grep -qx -e "${entry}" -e all "$PENDING" 2>/dev/null \
                    || ! systemctl is-active --quiet busybox-qemu-${entry}.service; then
                    systemctl restart busybox-qemu-${entry}.service
                fi
            done
            rm -f "$PENDING"
        SHELL
    end

    # The old-kernel kmodcov guests on test1 (docs/architecture/subsystems/
    # kmodcov-guests.md): twenty-eight QEMU guests, one per kernel the kmodcov
    # suite proves (from 3.13 on, each base then its kernel-gcov twin), each
    # followed by its plain build, each on its own /30 through a TAP. Booted on
    # demand by the suite through the kmodcov-guest@<id> template, never at
    # boot, so nothing here is enabled or started. Images come from the pinned
    # release only, through tests/_fixtures/kmodcov_guests.py, which reads and checks
    # tests/_fixtures/kmodcov_guest_pins.json itself: no hash is restated here.
    # Idempotent: the helper refetches only a file whose sha256 is not the pin,
    # a copy is replaced only when it differs, and a TAP is added only if absent.
    def provision_kmodcov_guests(vm)
        vm.vm.provision "shell", name: "kmodcov-guests", keep_color: true, inline: <<-SHELL
            set -e
            export DEBIAN_FRONTEND=noninteractive
            # test1 also runs the BusyBox bed's guests under QEMU: an install that
            # upgraded the qemu packages let needrestart restart them. So qemu is
            # installed only when a binary is missing, never upgraded, and
            # needrestart restarts nothing.
            export NEEDRESTART_SUSPEND=1
            if ! command -v qemu-system-x86_64 >/dev/null 2>&1 \
                || ! command -v qemu-system-i386 >/dev/null 2>&1; then
                # Its own update, so `--provision-with kmodcov-guests` works alone.
                apt-get update
                apt-get -y install --no-upgrade qemu-system-x86
            fi

            D=/home/vagrant/kmodcov-guests
            FETCH=/vagrant/tests/_fixtures/kmodcov_guests.py
            install -d -o vagrant -g vagrant "$D"

            # Adds the TAP only if absent and (re)states test1's address on it.
            # A device of that name that is not a tap owned by vagrant is refused,
            # never reused: qemu (as vagrant) could not open it anyway.
            # The template's ExecStartPre runs it too, so a guest still starts
            # after test1 reboots and its TAPs are gone.
            cat > /usr/local/sbin/kmodcov-guest-tap <<'EOF'
#!/bin/sh
# kmodcov-guest-tap <tap> <test1 address>: the guest's TAP, owned by vagrant.
set -e
if ip link show "$1" >/dev/null 2>&1; then
    # IFF_TAP is 0x0002 in tun_flags; owner is the uid the tap was made for.
    flags=$(cat "/sys/class/net/$1/tun_flags" 2>/dev/null || echo 0)
    owner=$(cat "/sys/class/net/$1/owner" 2>/dev/null || echo -1)
    if [ $((flags & 2)) -eq 0 ] || [ "$owner" != "$(id -u vagrant)" ]; then
        echo "kmodcov-guest-tap: $1 exists but is not a tap device owned by vagrant" >&2
        exit 1
    fi
else
    ip tuntap add dev "$1" mode tap user vagrant
fi
ip addr replace "$2/30" dev "$1"
ip link set "$1" up
EOF
            chmod 0755 /usr/local/sbin/kmodcov-guest-tap

            # id:test1 address:guest address:tap:console port. The lab's copy is
            # kmodcovGuests in tests/_fixtures/lab_data/tech1/lab.jsonnet;
            # tests/unit/host/test_kmodcov_guest_lab_entries.py holds the two equal.
            # Everything else about a guest (its assets, QEMU binary, memory and
            # kernel command line) the fetch helper reads from
            # scripts/kmodcov_guests/recipe.json.
            for entry in "kg2616-64:203.0.113.65:203.0.113.66:kgeth-1:2460" \
                         "kg2616-64-plain:203.0.113.193:203.0.113.194:kgeth-18:2477" \
                         "kg2616-32:203.0.113.69:203.0.113.70:kgeth-2:2461" \
                         "kg2616-32-plain:203.0.113.197:203.0.113.198:kgeth-19:2478" \
                         "kg2625-64:203.0.113.73:203.0.113.74:kgeth-3:2462" \
                         "kg2625-64-plain:203.0.113.201:203.0.113.202:kgeth-20:2479" \
                         "kg2625-32:203.0.113.77:203.0.113.78:kgeth-4:2463" \
                         "kg2625-32-plain:203.0.113.205:203.0.113.206:kgeth-21:2480" \
                         "kg2632-64:203.0.113.81:203.0.113.82:kgeth-5:2464" \
                         "kg2632-64-plain:203.0.113.209:203.0.113.210:kgeth-22:2481" \
                         "kg313-64:203.0.113.129:203.0.113.130:kgeth-6:2465" \
                         "kg313-64-gcov:203.0.113.133:203.0.113.134:kgeth-7:2466" \
                         "kg313-64-plain:203.0.113.213:203.0.113.214:kgeth-23:2482" \
                         "kg44-64:203.0.113.137:203.0.113.138:kgeth-8:2467" \
                         "kg44-64-gcov:203.0.113.141:203.0.113.142:kgeth-9:2468" \
                         "kg44-64-plain:203.0.113.217:203.0.113.218:kgeth-24:2483" \
                         "kg54-64:203.0.113.145:203.0.113.146:kgeth-10:2469" \
                         "kg54-64-gcov:203.0.113.149:203.0.113.150:kgeth-11:2470" \
                         "kg54-64-plain:203.0.113.221:203.0.113.222:kgeth-25:2484" \
                         "kg515-64:203.0.113.153:203.0.113.154:kgeth-12:2471" \
                         "kg515-64-gcov:203.0.113.157:203.0.113.158:kgeth-13:2472" \
                         "kg515-64-plain:203.0.113.225:203.0.113.226:kgeth-26:2485" \
                         "kg515-32:203.0.113.161:203.0.113.162:kgeth-14:2473" \
                         "kg515-32-gcov:203.0.113.165:203.0.113.166:kgeth-15:2474" \
                         "kg515-32-plain:203.0.113.229:203.0.113.230:kgeth-27:2486" \
                         "kg617-64:203.0.113.169:203.0.113.170:kgeth-16:2475" \
                         "kg617-64-gcov:203.0.113.173:203.0.113.174:kgeth-17:2476" \
                         "kg617-64-plain:203.0.113.233:203.0.113.234:kgeth-28:2487"; do
                IFS=: read -r id hip gip tap port <<< "$entry"
                install -d -o vagrant -g vagrant "$D/$id"
                # set -e does not see a failure inside a for list, so ask once
                # on its own first: an unknown id stops the provisioner here.
                python3 -I "$FETCH" installed-assets "$id" > /dev/null
                for asset in $(python3 -I "$FETCH" installed-assets "$id"); do
                    case "$asset" in
                        initramfs-*) dest="$D/$id/initramfs" ;;
                        *) dest="$D/$id/bzImage" ;;
                    esac
                    src=$(sudo -u vagrant python3 "$FETCH" asset "$asset")
                    # A temp name in the same directory, then a rename: a guest never
                    # boots a half-copied image.
                    if ! cmp -s "$src" "$dest"; then
                        install -m 0644 -o vagrant -g vagrant "$src" "$dest.part"
                        mv -f "$dest.part" "$dest"
                    fi
                done

                /usr/local/sbin/kmodcov-guest-tap "$tap" "$hip"
                printf 'TAP=%s\\nHOP_IP=%s\\n' "$tap" "$hip" > "$D/$id/tap.env"

                # The boot script is the fetch helper's test1_run_sh: the machine
                # the images were proven with by the build smoke, on this guest's
                # TAP, with its console on loopback and logged. Replaced the same
                # way as an image.
                python3 -I "$FETCH" run-sh "$id" "$hip" "$gip" "$tap" "$port" > "$D/$id/run.sh.part"
                if ! cmp -s "$D/$id/run.sh.part" "$D/$id/run.sh"; then
                    install -m 0755 -o vagrant -g vagrant "$D/$id/run.sh.part" "$D/$id/run.sh.new"
                    mv -f "$D/$id/run.sh.new" "$D/$id/run.sh"
                fi
                rm -f "$D/$id/run.sh.part"
                # Unchanged content skips the install, so restate owner and mode.
                chown vagrant:vagrant "$D/$id/run.sh"
                chmod 0755 "$D/$id/run.sh"
            done

            cat > /etc/systemd/system/kmodcov-guest@.service <<'EOF'
[Unit]
Description=kmodcov guest %i under QEMU on test1
After=network.target

[Service]
Type=simple
User=vagrant
RuntimeDirectory=kmodcov-guests
RuntimeDirectoryPreserve=yes
LogsDirectory=kmodcov-guests
EnvironmentFile=/home/vagrant/kmodcov-guests/%i/tap.env
ExecStartPre=+/usr/local/sbin/kmodcov-guest-tap ${TAP} ${HOP_IP}
ExecStart=/home/vagrant/kmodcov-guests/%i/run.sh
Restart=no
EOF
            systemctl daemon-reload
        SHELL
    end

    # The Ubuntu 24.04 chaos reboot guest behind test4 (#985): a QEMU guest
    # whose reboot cannot strand a hypervisor VM. Everything the guest IS (its
    # MACs, addresses, TAPs, QEMU command line, firmware, seed) is printed by
    # scripts/render_chaos_guest_seed.py; this shell only sequences the steps
    # and restates the literals a shell provisioner cannot read off the
    # renderer: the three it needs before any renderer call (the unit name,
    # the directory, the overlay size) plus the wrapper path and the overlay
    # and iso file names, each pinned against CHAOS_GUEST by
    # tests/unit/scripts/test_render_chaos_guest_seed.py. Idempotent: a re-run
    # repairs a crash between any two steps and restarts the guest only when
    # the wrapper, the unit or the seed changed.
    def provision_chaos_guest(vm)
        vm.vm.provision "shell", name: "chaos-guest", keep_color: true, inline: <<-SHELL
            set -e
            export DEBIAN_FRONTEND=noninteractive
            arch=$(dpkg --print-architecture)
            case "$arch" in
                arm64) qemu_pkg=qemu-system-arm ;;
                *) qemu_pkg=qemu-system-x86 ;;
            esac
            apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold \
                install cloud-image-utils qemu-utils "$qemu_pkg"

            # The guest's console writes to the journal: cap it.
            conf=/etc/systemd/journald.conf.d/otto-chaos.conf
            want="[Journal]
SystemMaxUse=200M"
            if [ "$(cat "$conf" 2>/dev/null)" != "$want" ]; then
                mkdir -p /etc/systemd/journald.conf.d
                echo "$want" > "$conf"
                systemctl restart systemd-journald
            fi
            journalctl --vacuum-size=200M

            D=/home/vagrant/chaos-guest
            U=chaos-qemu-ubu2404.service
            install -d -o vagrant -g vagrant "$D"
            pin=$(python3 /vagrant/scripts/render_chaos_guest_seed.py --image-pin "$arch") && set -- $pin
            url=$1; sha=$2; name=$3

            # Disk admission, before anything is downloaded or created.
            if [ ! -e "$D/$name" ] || [ ! -e "$D/ubu2404.qcow2" ]; then
                avail=$(df --output=avail -m /home/vagrant | tail -1)
                if [ "$avail" -lt 3072 ]; then
                    echo "chaos-guest: need 3072 MB free under /home/vagrant, have ${avail} MB"
                    exit 1
                fi
            fi

            if [ ! -e "$D/$name" ]; then
                curl -fL -o "$D/$name.part" "$url"
                echo "$sha  $D/$name.part" | sha256sum -c -
                mv "$D/$name.part" "$D/$name"
            else
                echo "$sha  $D/$name" | sha256sum -c - || exit 1
            fi

            # Seed, staged. A changed seed is the only way a changed identity
            # reaches the guest: stop it, drop the overlay and iso, move the
            # new seed in, rebuild the iso. A crash between any two of these
            # leaves a state the next run repairs.
            rm -rf "$D/seed.new"
            sudo -u vagrant python3 /vagrant/scripts/render_chaos_guest_seed.py --dest "$D/seed.new"
            reseed=0
            if [ ! -d "$D/seed" ] || ! diff -rq "$D/seed.new" "$D/seed" >/dev/null; then
                reseed=1
            fi
            if [ "$reseed" = 1 ]; then
                systemctl stop "$U" 2>/dev/null || true
                rm -f "$D/ubu2404.qcow2" "$D/seed.iso"
                rm -rf "$D/seed"
                mv "$D/seed.new" "$D/seed"
            else
                rm -rf "$D/seed.new"
            fi
            if [ ! -e "$D/seed.iso" ]; then
                cloud-localds -N "$D/seed/network-config" "$D/seed.iso" \
                    "$D/seed/user-data" "$D/seed/meta-data"
            fi

            if [ ! -e "$D/ubu2404.qcow2" ]; then
                qemu-img create -f qcow2 -b "$D/$name" -F qcow2 "$D/ubu2404.qcow2" 4G
            fi
            chown vagrant:vagrant "$D"/*

            python3 /vagrant/scripts/render_chaos_guest_seed.py --wrapper "$arch" > "$D/wrapper.new"
            python3 /vagrant/scripts/render_chaos_guest_seed.py --unit > "$D/unit.new"
            changed=0
            cmp -s "$D/wrapper.new" /home/vagrant/run-chaos-qemu-ubu2404.sh || {
                install -m 0755 -o vagrant -g vagrant "$D/wrapper.new" \
                    /home/vagrant/run-chaos-qemu-ubu2404.sh
                changed=1
            }
            cmp -s "$D/unit.new" "/etc/systemd/system/$U" || {
                install -m 0644 "$D/unit.new" "/etc/systemd/system/$U"
                changed=1
            }
            rm -f "$D/wrapper.new" "$D/unit.new"

            systemctl daemon-reload
            systemctl enable "$U"
            if [ "$reseed" = 1 ] || [ "$changed" = 1 ] || ! systemctl is-active --quiet "$U"; then
                systemctl restart "$U"
            fi
        SHELL
    end

    # Build and install guest additions if the kernel version changes
    # NOTE: This function is currently not used, but could be useful in the future
    # if a box's kernel updates and causes the guest additions kernel modules to
    # no longer insert into the guest OS.
    def apply_guest_additions(vm)
        vm.vm.provision "shell", name: "guest additions", keep_color: true, inline: <<-SHELL

            # Ensure packages for vbguest plugins are available
            apt -y install  build-essential           \
                            dkms                      \
                            gcc                       \
                            linux-headers-$(uname -r) \
                            make                      \
                            perl                      \

            # NOTE: The version used should match the version of your VirtualBox software
            # Possibly parameterize the provision script by grabbing the first argument and defaulting to 7.2.6
            # See https://developer.hashicorp.com/vagrant/docs/provisioning/shell#args for how to parameterize
            vbox_ver="${1:-7.2.6}"

            wget http://download.virtualbox.org/virtualbox/${vbox_ver}/VBoxGuestAdditions_${vbox_ver}.iso -P /tmp
            mount -o loop /tmp/VBoxGuestAdditions_${vbox_ver}.iso /mnt

            # Run the appropriate Linux Additions script based on the ISA
            case "$(uname -m)" in
            x86_64|i?86)
                sh -x /mnt/VBoxLinuxAdditions.run
                ;;
            aarch64|arm64)
                sh -x /mnt/VBoxLinuxAdditions-arm64.run
                ;;
            *)
                echo "Unknown or unsupported architecture: $(uname -m)"
                ;;
            esac

            /opt/VBoxGuestAdditions*/init/vboxadd setup
        SHELL
    end

end
