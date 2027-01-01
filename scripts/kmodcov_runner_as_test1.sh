#!/usr/bin/env bash
# Throwaway: make this hosted machine play test1 for the given guests, with KVM and a pinned CPU.
#   scripts/kmodcov_runner_as_test1.sh <guest>...
set -euo pipefail
here=$(pwd)
for d in "$here" "$(dirname "$here")" "$(dirname "$(dirname "$here")")" "$HOME"; do sudo chmod o+rx "$d"; done
id vagrant >/dev/null 2>&1 || sudo useradd -m -s /bin/bash vagrant
echo 'vagrant:vagrant' | sudo chpasswd
echo 'vagrant ALL=(ALL) NOPASSWD:ALL' | sudo tee /etc/sudoers.d/vagrant >/dev/null
sudo chmod 755 /home/vagrant
sudo install -d -o "$(id -un)" -g "$(id -gn)" /home/vagrant/build /home/vagrant/build/kmodcov-kernels
sudo ln -sfn "$here" /vagrant
printf 'PasswordAuthentication yes\nListenAddress 10.10.200.11\n' | sudo tee /etc/ssh/sshd_config.d/00-probe.conf >/dev/null
sudo ip addr add 10.10.200.11/32 dev lo
sudo systemctl restart ssh
sudo chmod 666 /dev/kvm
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
sudo bash "$RUNNER_TEMP/provision-guests.sh"
for g in "$@"; do
  sudo sed -i -e 's/^exec qemu-system-i386 \\$/exec qemu-system-i386 -accel kvm -cpu qemu32,vendor=GenuineIntel \\/' \
    -e 's/^exec qemu-system-x86_64 \\$/exec qemu-system-x86_64 -accel kvm -cpu qemu64,vendor=AuthenticAMD \\/' \
    "/home/vagrant/kmodcov-guests/$g/run.sh"
  grep -n '^exec' "/home/vagrant/kmodcov-guests/$g/run.sh"
done
