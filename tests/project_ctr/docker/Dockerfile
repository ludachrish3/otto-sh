# Two stages of one Ubuntu, the machine's own architecture (naming no platform): `compiler`
# builds the --coverage product (tests/project_ctr/build.sh), and `runtime` runs it, so the
# dynamically linked binary otto stages into the running container finds the glibc it was linked
# against. The base is named by its multi-platform index digest, so both stages are the same
# Ubuntu on an x86_64 runner and on an aarch64 bed. Deliberately no GCOV_PREFIX_STRIP: the
# counters keep their full /build/... object paths under GCOV_PREFIX, and otto's pairing matches
# that path's tail to the notes file.
ARG BASE=ubuntu:22.04@sha256:f8094bc50f643efc04935a4bc01e4050c7e117cfaefc6653c8215aa876f7762f

FROM ${BASE} AS compiler
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends gcc libc6-dev \
 && rm -rf /var/lib/apt/lists/*

FROM ${BASE} AS runtime
LABEL org.otto-sh.fixture="project_ctr"
CMD ["sleep", "infinity"]
