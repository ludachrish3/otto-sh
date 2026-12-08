# HTTPS from a backend

*How-to guide.*

Make a backend's HTTPS calls trust the certificate authority (CA) that your
organisation installed on the machine, with one call to {mod}`otto.tls`. To
serve otto's monitor dashboard over HTTPS instead, see
{doc}`../cli/monitor/tls-certificates`.

A reservation, creds or inventory backend usually talks to a scheduler, a
vault or a CMDB over HTTPS. Inside an organisation, that server's certificate
is usually signed by an internal CA, and a plain `requests.post()` to it fails
with an `SSLError`: `requests` trusts only the root certificates it ships with
and never looks at the certificate store the machine already has.

otto has **one way to trust a certificate: install it in the operating
system**. The CA that lets a browser on the machine open a server also lets
otto's NetBox client, `curl` and `git` reach it, with no otto-specific trust
setting anywhere ([the security page](../architecture/subsystems/security.md#client-side-trust)
explains the choice). {mod}`otto.tls` gives your own backend the same trust.

## Use a `requests` session

Build the session once, in the backend's constructor, with
{func}`otto.tls.os_trust_session`, and make every call through it:

```python
from datetime import datetime

from typing_extensions import override

from otto.reservations import Reservation, ReservationBackendBase, ReservationBackendError
from otto.tls import os_trust_session


class MyTeamBackend(ReservationBackendBase):
    def __init__(self, *, url=None, project_root=None, username=None):
        super().__init__(url=url, project_root=project_root, username=username)
        self._http = os_trust_session()

    @override
    def backend_name(self) -> str:
        return "my-team"

    @override
    def fetch_reservations(
        self,
        username: str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Reservation]:
        try:
            response = self._http.get(f"{self.url}/api/bookings", params={"user": username})
            response.raise_for_status()
        except Exception as e:  # SSLError, ConnectionError, Timeout, HTTPError
            raise ReservationBackendError(f"my-team scheduler: {e}") from e
        return [
            Reservation(user=row["user"], resource=row["rack"])
            for row in response.json()["bookings"]
        ]
```

The session that {func}`otto.tls.os_trust_session` returns:

- **verifies every `https://` connection against the operating system's
  certificate store, and nothing else.** There is no `verify=` argument, no
  bundle path and no way to switch verification off.
- **still presents a client certificate** you pass as `cert=`, since only the
  trusted roots are fixed to the operating system's store. The certificate is
  loaded into the session's one shared TLS context, so it is presented on
  every later connection of that session, to any host. Use one session for
  each client identity.
- **keeps the same trust through an `HTTPS_PROXY`**, which a stock `requests`
  session does not. That covers the destination's certificate; an
  `https://` proxy's own certificate is still checked with urllib3's
  defaults.
- **ignores `REQUESTS_CA_BUNDLE` and `CURL_CA_BUNDLE`**, which would otherwise
  add a second list of trusted roots to the connection.
- **gives up on a request after 30 seconds**
  ({data}`otto.tls.DEFAULT_TIMEOUT_SECONDS`) when the call names no `timeout=`
  of its own, on `http://` and `https://` alike. A scheduler that has become
  unreachable then fails the run instead of holding it for the operating
  system's TCP connect timeout.

Change the default bound for the whole session, or for one call:

```python
from otto.tls import os_trust_session

http = os_trust_session(timeout=10.0)  # every call that names no timeout
http.get("https://cmdb.example.com/api/hosts", timeout=60.0)  # this call only
```

The session-wide `timeout` must be a positive number. A TLS failure surfaces
as `requests.exceptions.SSLError`. Wrap it in your backend's own error, as
the example does, like any other failure to reach the server.

## Use another HTTP client

{func}`otto.tls.os_trust_context` returns the bare `ssl.SSLContext`, for a
client that takes one directly, such as `httpx`, `aiohttp` or `urllib`:

::::{md-tab-set}
:::{md-tab-item} `httpx`
```python
import httpx

from otto.tls import DEFAULT_TIMEOUT_SECONDS, os_trust_context

client = httpx.Client(verify=os_trust_context(), timeout=DEFAULT_TIMEOUT_SECONDS)
response = client.get("https://vault.example.com/v1/sys/health")
```
:::
:::{md-tab-item} `aiohttp`
```python
import aiohttp

from otto.tls import DEFAULT_TIMEOUT_SECONDS, os_trust_context


async def vault_health() -> dict:
    timeout = aiohttp.ClientTimeout(total=DEFAULT_TIMEOUT_SECONDS)
    connector = aiohttp.TCPConnector(ssl=os_trust_context())
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        async with session.get("https://vault.example.com/v1/sys/health") as response:
            return await response.json()
```
:::
:::{md-tab-item} `urllib`
```python
import urllib.request

from otto.tls import DEFAULT_TIMEOUT_SECONDS, os_trust_context

with urllib.request.urlopen(
    "https://cmdb.example.com/api/hosts",
    context=os_trust_context(),
    timeout=DEFAULT_TIMEOUT_SECONDS,
) as response:
    body = response.read()
```
:::
::::

Each call returns a new context. Unlike the session, a bare context bounds
nothing, so pass the client its own timeout, as these examples do with
`DEFAULT_TIMEOUT_SECONDS`.

## Install the CA

Install your organisation's CA in the operating system once, the way you would
for a browser: `update-ca-certificates` on Debian and Ubuntu, the Keychain on
macOS, or `certutil -addstore Root` on Windows. Every `otto.tls` client trusts
it from then on.

## When the CA cannot be installed

On Linux, point `SSL_CERT_FILE` or `SSL_CERT_DIR` at the CA instead. That
setting applies to every `otto.tls` client, not only to NetBox, and is
described with
[the NetBox backend](../configuration/inventory.md#the-netbox-backend).
