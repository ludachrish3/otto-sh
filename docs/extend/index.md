# Extend otto

Teach otto new products, hosts, metrics and backends, or drive hosts, tests
and coverage from your own Python code. To configure a project without writing
code, see {doc}`../configuration/index`.

The how-to guides walk through one task each: start with {doc}`python-library`
to use otto from a script, {doc}`async-patterns` to run commands concurrently,
and {doc}`custom-host-classes` or {doc}`product-providers` to add a kind of
host or product. The reference pages list the contracts a backend or a command
must meet.

```{toctree}
:caption: How-to guides
:maxdepth: 1

product-providers
custom-host-classes
extending-embedded
custom-parsers
https-clients
extending-cli
python-library
reservation-library
connection-options
sessions
drive-an-application
parse-command-output
async-patterns
```

```{toctree}
:caption: Reference
:maxdepth: 1

extending-backends
lab-source-backends
reservation-backends
inventory-backends
creds-backends
cli-exposed-verbs
extending-cli-reference
dry-run-contract
exec-reference
network-api
```
