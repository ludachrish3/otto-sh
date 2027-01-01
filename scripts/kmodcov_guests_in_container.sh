#!/usr/bin/env bash
# Throwaway: install the given old-kernel guests in the bed's own test1 container, with the
# provisioning of the Vagrantfile, KVM and a pinned CPU.
#   scripts/kmodcov_guests_in_container.sh <guest>...
set -euo pipefail
python3 - "$@" > "$RUNNER_TEMP/provision-guests.sh" <<'PY'
import re, sys
text = open("Vagrantfile").read()
body = re.search(r'name: "kmodcov-guests".*?<<-SHELL\n(.*?)\n\s*SHELL\n', text, re.S).group(1)
body = body.replace("\\\n", " ").replace("\\\\", "\\")
rows = {r.split(":")[0]: r for r in re.findall(r'"(kg[^"\s]+)"', body)}
chosen = " ".join(f'"{rows[g]}"' for g in sys.argv[1:])
body, n = re.subn(r'for entry in .*?; do', lambda _: f"for entry in {chosen}; do", body, count=1, flags=re.S)
assert n == 1
print(body)
PY
docker exec test1 mkdir -p /vagrant
git archive HEAD | docker exec -i test1 tar -x -C /vagrant
docker exec test1 sh -c 'ls -l /dev/kvm; chmod 666 /dev/kvm; systemctl is-system-running; ip -br addr; df -h /home/vagrant'
docker exec -i test1 bash -s < "$RUNNER_TEMP/provision-guests.sh"
for g in "$@"; do
  docker exec test1 sed -i -e 's/^exec qemu-system-i386 \\$/exec qemu-system-i386 -accel kvm -cpu qemu32,vendor=GenuineIntel \\/' \
    -e 's/^exec qemu-system-x86_64 \\$/exec qemu-system-x86_64 -accel kvm -cpu qemu64,vendor=AuthenticAMD \\/' \
    "/home/vagrant/kmodcov-guests/$g/run.sh"
  docker exec test1 grep -n '^exec.*-accel kvm' "/home/vagrant/kmodcov-guests/$g/run.sh"
done
