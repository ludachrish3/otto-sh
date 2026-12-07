# SNMP monitoring

*Reference.*

The `snmp` field of a host entry, which makes `otto monitor` poll the host's
metrics over SNMP, and the OID bundles it accepts. For what otto does with the
readings, see {doc}`../../cli/monitor/metrics`.

Add an `snmp` block to a host entry and `otto monitor` collects that host's
metrics over SNMP instead of by running shell commands. That is how otto
reaches an embedded target's metrics without competing for its single shell
session. It is not limited to embedded hosts: a Unix host may declare one
too. An embedded host with no `snmp` block cannot be monitored at all, since
otto samples only over a Unix shell or over SNMP.

## A first SNMP block

An embedded board reached through a UDP relay on its hop host:

```json
{
    "ip": "192.0.2.1",
    "os_type": "zephyr",
    "hop": "test4",
    "snmp": {
        "address": "10.10.200.14",
        "port": 16101,
        "oids": ["otto-core", "otto-net:2", "otto-fs:1", "1.3.6.1.4.1.99999.1.5.0"]
    }
}
```

`address` and `port` are the endpoint the otto machine can reach. For a
device behind a hop that is usually the local end of a UDP relay on the hop
host, not the device's own address. The block above polls otto's core
metrics, two network interfaces, one filesystem and one OID of the device's
own.

## Fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `snmp` | object | none | The SNMP polling block. Left out, the host is not polled over SNMP. |
| `snmp.address` | string | the host's `ip` | Where otto sends SNMP requests: an IP address or hostname, as `ip` takes them ({ref}`host-ip-field`), or the name of one of the host's `interfaces`, which stands for that interface's address ({doc}`network-interfaces`). |
| `snmp.port` | integer | `161` | The agent's UDP port, or the port of a relay that stands in for it. A number, never a string. |
| `snmp.community` | string | `"public"` | The SNMP community string. |
| `snmp.version` | string | `"2c"` | The SNMP version: `"2c"` or `"1"`. |
| `snmp.oids` | array of strings | `[]` | The OIDs to read on each poll: dotted OIDs, named bundles (below), or a mix. |

Labels, chart groups and units come from otto's metric descriptors, never
from lab data, so the block holds only *what* to poll and *where*.

## OID bundles

An `oids` entry that starts with a digit is a dotted OID and is polled as
written. Any other entry is one of otto's **named bundles**, which expand to a
group of related OIDs and register their chart descriptors:

| Bundle | Expands to |
|--------|------------|
| `otto-core` | The five core scalars: uptime, overall CPU, heap used, heap free and thread count. |
| `otto-net:N` | Six OIDs for each of interfaces `0` to `N-1`: bytes and packets received and sent, errors and drops. `otto-net` alone means `otto-net:1`, interface `0` only. |
| `otto-fs:N` | Two OIDs for each of filesystems `0` to `N-1`: bytes used and bytes total. `otto-fs` alone means `otto-fs:1`. |

`N` must be a positive integer. An unknown bundle name stops the monitor when
it starts, rather than silently polling nothing:

```text
Unknown SNMP OID bundle 'otto-cpu'; known bundles: otto-core, otto-fs[:N], otto-net[:N]
```

[Per-interface and per-filesystem OIDs](../../cli/monitor/metrics.md#per-interface-and-per-filesystem-oids)
lists what each expanded OID charts.

## More examples

A Unix host polled on the standard port with an SNMPv1 agent and a
private community:

```json
{
    "ip": "10.10.200.30",
    "creds": [{"login": "admin", "password": "secret"}],
    "snmp": {
        "version": "1",
        "community": "lab-ro",
        "oids": ["1.3.6.1.2.1.1.3.0", "1.3.6.1.2.1.25.1.1.0"]
    }
}
```

A board whose agent listens on its data port, named by interface:

```json
{
    "ip": "192.0.2.10",
    "os_type": "zephyr",
    "interfaces": {"mgmt": "192.0.2.10", "data": "198.51.100.10"},
    "snmp": {"address": "data", "oids": ["otto-core", "otto-net"]}
}
```
