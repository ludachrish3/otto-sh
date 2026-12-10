# Creating TLS certificates for the dashboard

*How-to guide.*

Create the certificate authority, key and certificate that a dashboard served
over TLS needs. For the `[monitor]` settings that point at them, see
[Enabling TLS](serving.md#enabling-tls).

These steps make the three items listed in
[Who creates which certificate](serving.md#who-creates-which-certificate): a
certificate authority (CA) that the team trusts, a server certificate for each
machine that runs `otto monitor`, and the settings that point at it.

You need `openssl` on the machine where you create the certificates.

## Step 1: get a certificate authority

**If your organisation already runs a CA**, and every machine in the lab
already trusts it, there is nothing to create here. Make the key and the
signing request in step 3, have your CA sign the request in place of the
`openssl x509` command there, and skip step 2: viewers' browsers, otto's own
NetBox client and everything else on those machines already trust the CA. A CA
trusted once on a machine covers both the dashboard it views and the inventory
it fetches; see
[The NetBox backend](../../configuration/inventory.md#the-netbox-backend).

**If your team has no CA**, one person creates it once:

```console
$ openssl req -x509 -newkey rsa:4096 -sha256 -days 1825 -nodes \
    -keyout otto-lab-ca.key -out otto-lab-ca.crt \
    -subj "/CN=Otto Lab CA"
```

This writes two files:

- `otto-lab-ca.crt`, the CA certificate. Distribute it to everyone; it is
  public.
- `otto-lab-ca.key`, the CA's private key. Keep it restricted: anyone who has
  it can make certificates every viewer trusts.

## Step 2: trust the CA on each viewing machine

Do this once on every machine whose browser opens the dashboard.

::::{md-tab-set}
:::{md-tab-item} Linux

```console
$ sudo cp otto-lab-ca.crt /usr/local/share/ca-certificates/
$ sudo update-ca-certificates
```

:::
:::{md-tab-item} macOS

Import the certificate into Keychain Access, under **System**, and set it to
**Always Trust**. Or, from a terminal:

```console
$ sudo security add-trusted-cert -d -k /Library/Keychains/System.keychain otto-lab-ca.crt
```

:::
:::{md-tab-item} Windows

From an administrator prompt:

```console
$ certutil -addstore Root otto-lab-ca.crt
```

:::
:::{md-tab-item} Firefox

Firefox keeps its own certificate store. Import the certificate under
**Settings → Certificates → Import**, or set
`security.enterprise_roots.enabled` so Firefox trusts the operating system's
store.

:::
::::

## Step 3: make a server certificate for each monitor machine

The user who runs `otto monitor` on a machine makes that machine's server
certificate (the leaf certificate). Its subject alternative names (SANs) must
cover every address `otto monitor` prints, which is every non-loopback
interface address of the machine (`otto monitor` prints one URL for each), plus
any DNS name teammates use.

List the machine's addresses first:

```console
$ ip -4 -o addr show | awk '{print $4}'
```

Leave out `127.0.0.1`: `otto monitor` prints no URL for a loopback address.

Then create a key and a signing request, and sign the request with the CA.
Replace the example addresses with the machine's own. The `<(…)` syntax needs
bash:

```bash
openssl req -newkey rsa:2048 -sha256 -nodes \
  -keyout monitor-key.pem -out monitor.csr -subj "/CN=$(hostname)"

openssl x509 -req -in monitor.csr -sha256 -days 825 \
  -CA otto-lab-ca.crt -CAkey otto-lab-ca.key -CAcreateserial \
  -out monitor-cert.pem \
  -extfile <(printf 'subjectAltName=IP:10.10.200.5,IP:192.168.1.20,DNS:%s' "$(hostname)")
```

825 days is the longest validity Apple platforms accept: Safari rejects a
certificate valid for longer.

To check the SANs before you install the certificate:

```console
$ openssl x509 -in monitor-cert.pem -noout -ext subjectAltName
```

## Step 4: install the certificate where the settings point

```console
$ mkdir -p ~/.otto/tls
$ mv monitor-cert.pem monitor-key.pem ~/.otto/tls/
$ chmod 600 ~/.otto/tls/monitor-key.pem
```

```{warning}
`~/.otto/tls/` is not derived state: otto cannot rebuild it. Neither can it
rebuild `~/.otto/otto-xdir/`, your runs' output; only the workspace
directories beside them are safe to delete (see
[The workspace home](../workspace-home.md)). Deleting your server key means
making a new certificate.
```

## Step 5: point the project's settings at it

If the project does not have one yet, add the `[monitor]` table to its
`.otto/settings.toml` and commit it. The paths are the same for every user:

```toml
[monitor]
tls_cert = "~/.otto/tls/monitor-cert.pem"
tls_key  = "~/.otto/tls/monitor-key.pem"
```

## Step 6: restart `otto monitor`

With the settings in place, `otto monitor` prints `https://` URLs. Viewers
open those:

```text
Server running at:
  https://10.10.200.5:41827/?key=<access key>
  https://192.168.1.20:41827/?key=<access key>
Press Ctrl+C to stop
```

If a file is missing or the pair cannot be loaded, `otto monitor` refuses to
start and names the setting at fault; see
[When TLS is misconfigured](serving.md#when-tls-is-misconfigured).

## When the machine's addresses change

A machine whose interface addresses change (DHCP without a reservation, for
example) needs a new server certificate with the new SANs. Until then, the
browser shows a trust warning naming the SAN mismatch. Static lab addressing
avoids this.
