# Serving the dashboard

*Reference.*

How the dashboard is reached from across the network: its per-run access key,
which URL to open, the connection log and TLS. To create the TLS certificates,
see {doc}`tls-certificates`.

`otto monitor` serves the dashboard on every network interface of the machine
it runs on (it binds `0.0.0.0`), on a free port the operating system picks for
each run. Plain HTTP is the default; TLS is optional and configured in
settings.

## Access key

Every `otto monitor` run generates a fresh access key and adds it to each URL
it prints, as `?key=…`. The URL you copy from the terminal therefore already
carries the key:

```text
Server running at:
  http://10.10.200.5:41827/?key=<access key>
  http://192.168.1.20:41827/?key=<access key>
Press Ctrl+C to stop
```

Opening a keyed URL once sets a browser cookie for the rest of the run. Every
later request from that browser, including the live update stream and every
`/api/*` call, uses the cookie and no longer needs the key in the address.
The cookie is named for the server's port, so two `otto monitor` runs on one
machine do not overwrite each other's cookie.

Opening the bare address, with no key and no cookie, shows a small
**Access key required** page (HTTP 403) that points you back at the full URL
`otto monitor` printed.

There are no options to turn the key off or to choose it: no `--key`, no
`--no-key`. The key is always freshly generated and always required. It is
printed to the terminal only, never written to otto's log files; the logs
record the address without the key.

A restarted `otto monitor` has a new port and a new key, so a tab open on the
old URL cannot reach it. Open the URL the new run prints.

## Which URL to open

`otto monitor` prints one URL per non-loopback IPv4 address of the machine it
runs on, in the order `ip -4 addr` lists them. That order says nothing about
which address your browser can reach. On a virtual machine, the first is often
a NAT address that only the virtual machine itself uses.

- Open the URL whose address is on the same network as your browser.
- In a browser on the same machine, any of them works.
- When `ip` is not available, or lists no such address, otto prints a single
  URL with `0.0.0.0` as the address. Put the machine's own address in its
  place.

When only one address is found, the line reads
`Server running at http://<address>:<port>/?key=<access key>`.

## Connection log

otto logs the dashboard's requests itself. The web server's own access log is
off, because it would record the key. Each line carries the request path only,
never its query string:

| Level | Message | When |
| --- | --- | --- |
| INFO | `Dashboard client connected from <ip>` | Once per browser address for the run, the first time that address makes a request with a valid key or cookie. |
| WARNING | `Dashboard request without a valid access key from <ip>` | Once per address for the run. A repeat request from the same address is not logged again at this level. |
| DEBUG | `<method> <path> <status> from <ip>` | Every request. |

A WARNING from an address you do not recognise means something on the network
tried the dashboard without the key printed in your terminal; it was refused.

## Enabling TLS

TLS is configured in settings, never with a command-line option. It applies to
`otto monitor` only: a test's `monitor` fixture and `otto test --monitor` start
no dashboard, so they have nothing to serve over TLS.

Add a `[monitor]` table to `.otto/settings.toml`:

```toml
[monitor]
tls_cert = "~/.otto/tls/monitor-cert.pem"
tls_key  = "~/.otto/tls/monitor-key.pem"   # omit when the cert PEM bundles the key
```

| Key | Value | Description |
| --- | --- | --- |
| `tls_cert` | path | The server certificate, in PEM format. Setting it turns TLS on. |
| `tls_key` | path | The certificate's private key, in PEM format. Leave it out when `tls_cert` holds the key too. Setting `tls_key` without `tls_cert` is a settings error. |

`~` is expanded, and a path that is still relative is taken from the project
root. With TLS on, `otto monitor` prints `https://` URLs, and the browser
cookie is marked secure.

`settings.toml` is committed and shared by the whole team, so `tls_cert` and
`tls_key` point at a conventional per-user path, `~/.otto/tls/`, rather than a
path that only exists on one machine. The certificate itself lives on each
machine, never in the project; see
[Who creates which certificate](#who-creates-which-certificate) below.

### When TLS is misconfigured

otto never falls back to plain HTTP when TLS is configured but broken. It
refuses to start, prints one line naming the setting and the path, and exits 1:

- A `tls_cert` or `tls_key` file that is missing, or is not a file:
  `[monitor] tls_cert <path> does not exist or is not a file — …`
- A pair that cannot be loaded as a certificate and its key (a truncated
  file, the wrong format, a key that does not match):
  `[monitor] tls_cert <path> / tls_key <path> could not be loaded as a TLS certificate/key pair: …`

With more than one project in `OTTOPATH`, every project that declares a
`[monitor]` table must declare the same values. Tables that disagree are an
error naming the projects: `[monitor] TLS settings disagree across projects
(…); make them identical or declare TLS in only one settings.toml.`
Identical tables, or a table in only one project, apply as written.

## Who creates which certificate

TLS needs three things, and each has a different owner and scope:

| Item | Scope | Where it lives | Committed? |
| --- | --- | --- | --- |
| **CA certificate and CA key** | Team-wide: your organisation's certificate authority (CA), or one a team owner creates once | CA key: restricted (the owner's machine or a secrets store). CA certificate: distributed freely | The CA certificate may be committed (it is public); the CA key **never** |
| **Server (leaf) certificate and key** | Per machine: one for each machine that runs `otto monitor`, because its subject alternative names (SANs) bind it to that machine's addresses | `~/.otto/tls/` on the server machine, key at mode `600` | **Never** |
| **`[monitor]` settings table** | Per project, committed and shared by the team | `.otto/settings.toml` | Yes: it points at the conventional `~/.otto/tls/` path, the same text for every user |

Design notes are in {doc}`../../architecture/subsystems/security`.

## Creating the certificates

Creating the CA, trusting it, and making each machine's server certificate,
step by step, is {doc}`tls-certificates`.

## See also

- {doc}`index`: every `otto monitor` option.
- {doc}`dashboard`: what the dashboard shows once you open it.
- {doc}`../../configuration/settings`: the rest of `.otto/settings.toml`.
