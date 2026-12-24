#!/bin/bash
# Docker engine + compose v2 so otto's docker container hosts can use this host as their
# parent. `docker.sh install|start [HOST]`: the dev VM runs it too and names no host. All
# three Unix test hosts (test1/test2/test3) get docker, so the docker e2e suite can lease
# whichever is free and run against its own daemon, spreading the docker chain off a single
# host. A host advertises itself as a docker parent via `docker_capable: true` in
# tests/_fixtures/lab_data/tech1/lab.jsonnet. See _lib.sh for install, start and reruns.
set -euo pipefail
# shellcheck source=_lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_lib.sh"

role_packages() {
    # Install docker engine + compose v2 plugin from Ubuntu's repos.
    # `docker-compose-v2` provides `docker compose` (v2 plugin) which
    # is the spelling otto uses; the legacy `docker-compose` binary
    # is intentionally not installed. `docker-buildx` makes `docker
    # build` use BuildKit: without it docker falls back to the
    # deprecated legacy builder, prints a DEPRECATED warning into every
    # build (and so into the docs captures), and keeps no BuildKit cache
    # for `docker buildx du` / `docker builder prune --filter id=` to
    # list or prune, which the docker quickstart's capture teardown uses.
    bed_apt_install docker.io docker-compose-v2 docker-buildx
}

role_install() {
    local groups
    role_packages

    # Let the `vagrant` user (the credential otto authenticates as)
    # talk to the docker socket without sudo. Otto authenticates as
    # `vagrant` per tests/_fixtures/lab_data/tech1/lab.jsonnet.
    groups=" $(id -nG vagrant) "
    [[ $groups == *" docker "* ]] || usermod -aG docker vagrant

    bed_enable docker
}

role_start() {
    bed_up docker
    # The images the docker tests start or build on (`images` of hosts.json): each daemon pulls
    # what it lacks, so a rebuilt VM and a fresh container get them by themselves, and a rerun
    # pulls nothing. The dev VM names no host and holds none of these.
    if [ -n "$BED_HOST" ]; then
        # In a variable first: a bed_get that fails inside the `for` would read as no images.
        local image images
        images=$(bed_get "host.$BED_HOST.images")
        for image in $images; do
            docker image inspect "$image" >/dev/null 2>&1 ||
                docker pull "$image" >/dev/null || bed_fail "could not pull the image $image"
        done
    fi
}

bed_dispatch "$@"
