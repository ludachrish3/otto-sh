# CLI topics

The rules and walkthroughs behind otto's commands. The first group holds what
applies to every command: the global options, environment variables, output
directories, exit codes, dry runs and project activation. Each later group
belongs to one command and explains its options in practice and how to get a
job done with it. For the commands themselves, see {doc}`index`.

```{toctree}
:caption: Every command
:maxdepth: 1

global-options
selecting-a-lab
environment-variables
shell-completion
output-directories
workspace-home
exit-codes
dry-run
projects
check-verdicts
known-good
```

```{toctree}
:caption: otto host
:maxdepth: 1

host/connections
host/netcat
host/netcat-compatibility
host/embedded
host/capabilities/index
host/capabilities/power
host/capabilities/products
host/capabilities/dev-tools
host/capabilities/files
host/capabilities/modules
host/capabilities/userland
host/capabilities/protocols
host/capabilities/privilege
host/families
host/users
host/users/unix-ssh
host/users/local
host/users/unix-telnet
host/users/unix-console
host/users/embedded-telnet
host/users/container
host/users/breaks
```

```{toctree}
:caption: otto run
:maxdepth: 1

run/defaults
run/taking-a-lab-down
```

```{toctree}
:caption: otto test
:maxdepth: 1

test/selection
```

```{toctree}
:caption: otto docker
:maxdepth: 1

docker/first-deploy
docker/use-cases
docker/deliverable
```

```{toctree}
:caption: otto link
:maxdepth: 1

link/in-path
link/port-scoped
link/safety
```

```{toctree}
:caption: otto tunnel
:maxdepth: 1

tunnel/identity
tunnel/endpoints
tunnel/portability
```

```{toctree}
:caption: otto monitor
:maxdepth: 1

monitor/live
monitor/review
monitor/export-format
monitor/dashboard
monitor/serving
monitor/tls-certificates
monitor/metrics
```

```{toctree}
:caption: otto cov
:maxdepth: 1

cov/tiers
cov/three-tiers
cov/tickets
cov/exclusions
cov/thresholds
cov/during-tests
cov/long-running
cov/store
cov/instrumenting/index
cov/instrumenting/gcc
cov/instrumenting/clang
cov/instrumenting/embedded
cov/instrumenting/embedded-reference
cov/instrumenting/kernel-modules
cov/instrumenting/kmodcov-reference
cov/instrumenting/kmodcov-matrix
cov/instrumenting/containers
```

```{toctree}
:caption: otto reservation
:maxdepth: 1

reservation/json-backend
reservation/identity
reservation/windows
reservation/skipping
```

```{toctree}
:caption: otto schema
:maxdepth: 1

schema/editors
```
