# Network interfaces

*Reference.*

The `interfaces` field of a host entry: the host's named network devices and
their addresses. For the routes between hosts that name these interfaces, see
{doc}`links`.

A host's `ip` is the one address otto logs in through. A lab host often has
more: a management port and one or more data-plane ports. The optional
`interfaces` field names each network device and its address, so a
{doc}`link <links>`, an impairment or `snmp.address` can address one device
directly instead of the management `ip`.

## Fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `interfaces` | object | `{}` | A map from a network device name, such as `"eth0"` or `"enp3s0"`, to its definition. |
| `interfaces.<name>` | object or string | required | `{"ip": "10.0.0.5"}`, or the bare string `"10.0.0.5"`, which means the same object. |
| `interfaces.<name>.ip` | string | required | The interface's IPv4 or IPv6 address. Never a hostname ({ref}`host-ip-field`). |
| `interfaces.<name>.subnet` | string | none | The network the interface belongs to, in CIDR form, such as `"192.168.1.0/24"`: the network address, not a host address. It records the interface's layer-3 neighborhood for topology and reachability tooling, and when it is set, `ip` must fall inside it. |

## Examples

The short and the full form side by side:

```json
{
    "ip": "10.0.0.5",
    "interfaces": {
        "eth0": "10.0.0.5",
        "eth1": {"ip": "192.168.1.5", "subnet": "192.168.1.0/24"},
        "eth2": {"ip": "2001:db8:0:2::5", "subnet": "2001:db8:0:2::/64"}
    }
}
```

An embedded board polled over SNMP on its second port: `snmp.address` may
name an interface key, and otto sends SNMP to that interface's address
({doc}`snmp`):

```json
{
    "ip": "192.0.2.10",
    "os_type": "zephyr",
    "interfaces": {
        "mgmt": "192.0.2.10",
        "data": {"ip": "198.51.100.10", "subnet": "198.51.100.0/24"}
    },
    "snmp": {"address": "data", "oids": ["otto-core"]}
}
```

## Interfaces and link endpoints

A declared link names the interface each endpoint uses:

- With **no** `interfaces`, an endpoint needs no `interface`: otto uses the
  host's management `ip`.
- With **exactly one** entry, otto uses that interface and its address.
- With **more than one**, every link endpoint on the host must name one, or
  the load fails: `host 'r1': ambiguous interface, specify one of: eth0, eth1`.

See {ref}`lab-links` for the link fields.

## Errors

Each check names the host's element and the interface:

```text
interfaces.eth1.subnet: Value error, interface subnet '192.168.1.5/24' is not a network in CIDR form (e.g. "192.168.1.0/24" — the network address, not a host address)
interfaces.eth1: Value error, interface address '192.168.2.5' is not inside its declared subnet '192.168.1.0/24'
interfaces.eth1.ip: Value error, address 'router1.lab' is not a valid IP address
```

An IPv4 address in an IPv6 subnet, or the other way round, fails the second
check.
