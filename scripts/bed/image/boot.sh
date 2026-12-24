#!/bin/bash
# What a container of the bed image does at boot: be the host its hostname names (the hostname
# is the host's id, test1 to test3). The unit otto-bed.service runs it once; the unit is
# `active` when every role is done, `activating` while one runs and `failed` when one did not,
# and the journal names each step as it starts (`otto-bed: <role> <install|start>`), so a wait
# that ends names the role it stopped at.
#
# The image carries every role's packages (the build ran `<script> packages`), so `install`
# here finds them and fetches nothing; it writes the host's files and enables its units, then
# `start` brings them up, base first and then the roles of hosts.json in its order, each
# script's install and then its start, as the Vagrantfile runs them on a VM. That is the whole
# of the per-host difference: one image, and the row of hosts.json the hostname selects.
set -euo pipefail

bed=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
hosts=$bed/scripts/bed/hosts.py

key=$(hostname)
roles=$(python3 "$hosts" get "host.$key.roles")

for role in base $roles; do
    for verb in install start; do
        echo "otto-bed: $role $verb"
        bash "$bed/scripts/bed/provision/$role.sh" "$verb" "$key"
    done
done
echo "otto-bed: $key done"
