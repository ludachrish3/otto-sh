# Creating TLS certificates for the dashboard

*How-to guide.*

Create the certificate authority, key and certificate a dashboard served over
TLS needs. For the `[monitor]` settings that point at them, see
[Enabling TLS](serving.md#enabling-tls).

These steps make the three artifacts in
[Who creates which certificate](serving.md#who-creates-which-certificate).

**Step 1 — obtain a CA.** The common case: your organisation already runs a
CA, and every machine in the lab already trusts it. Then there is nothing to
create here — make the key and request in step 3, have that CA sign the request in place of
the `openssl x509` command, and skip step 2,
because viewers' browsers, `otto`'s own NetBox client and everything else on
the machine trust it already. See [The NetBox
backend](../../configuration/inventory.md#the-netbox-backend): a CA trusted
once on a machine covers both the dashboard it views and the inventory it
fetches.

A team with no PKI creates its own CA once. Keep `otto-lab-ca.key`
restricted; distribute `otto-lab-ca.crt` to everyone.

```sh
openssl req -x509 -newkey rsa:4096 -sha256 -days 1825 -nodes \
  -keyout otto-lab-ca.key -out otto-lab-ca.crt \
  -subj "/CN=Otto Lab CA"
```

**Step 2 — each viewer trusts the CA (once per viewing machine).**

- Linux: `sudo cp otto-lab-ca.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates`
- macOS: import into Keychain Access → System, set "Always Trust" (or
  `security add-trusted-cert -d -k /Library/Keychains/System.keychain otto-lab-ca.crt`)
- Windows: `certutil -addstore Root otto-lab-ca.crt`
- Firefox keeps its own store: Settings → Certificates → Import, or set
  `security.enterprise_roots.enabled`.

**Step 3 — each monitor machine gets a leaf (server) cert, made by the user
who runs `otto monitor` there.** The SAN list must cover every address the server prints — i.e.
every non-loopback interface IP (`otto monitor` prints one URL per
interface) plus any DNS name teammates use. Replace the example addresses below with
that machine's own. The `<(…)` needs bash:

```bash
openssl req -newkey rsa:2048 -sha256 -nodes \
  -keyout monitor-key.pem -out monitor.csr -subj "/CN=$(hostname)"

openssl x509 -req -in monitor.csr -sha256 -days 825 \
  -CA otto-lab-ca.crt -CAkey otto-lab-ca.key -CAcreateserial \
  -out monitor-cert.pem \
  -extfile <(printf 'subjectAltName=IP:10.10.200.5,IP:192.168.1.20,DNS:%s' "$(hostname)")
```

(825 days is the maximum validity Apple platforms accept; longer and Safari
rejects the cert outright.)

**Step 4 — install where `.otto/settings.toml` points.**

```sh
mkdir -p ~/.otto/tls
mv monitor-cert.pem monitor-key.pem ~/.otto/tls/
chmod 600 ~/.otto/tls/monitor-key.pem
```

```{warning}
`~/.otto/tls/` is not derived state: otto cannot rebuild it.  Neither can it
rebuild `~/.otto/otto-xdir/`, your runs' output; only the workspace directories
beside them are safe to delete (see
[The workspace home](../index.md#the-workspace-home)).  Deleting your leaf key
means regenerating the cert.
```

Restart `otto monitor` with the `[monitor]` settings in place: it prints
`https://` URLs, and viewers open those.

A machine whose interface IPs change (DHCP without reservation) needs its
leaf cert regenerated with the new SANs — the error surfaces as a browser
trust warning naming the SAN mismatch. Static lab addressing avoids this.
