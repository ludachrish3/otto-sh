# SSH algorithm matrix

This page lists every algorithm otto's SSH stack can negotiate with the
asyncssh release the lock file pins: key exchange, host key, cipher, MAC and
compression. {doc}`support-matrix` answers "can otto do X against a device
like mine" from runs against real targets; this page answers the same
question for the SSH handshake alone.

How to read the tables:

- **Stock** `yes` means a host with no `ssh_options` already offers the
  algorithm. Every other row needs the matching list added to the host's
  `ssh_options`, or to a `[host_preferences]` block that covers the host
  ([Legacy SSH servers](../configuration/settings.md#legacy-ssh-servers) shows
  the TOML).
- **Needs** names what the client must have before the algorithm can be
  negotiated: a native library, Kerberos credentials or a FIDO security key.

A list you set replaces asyncssh's default list for that category, so name
the modern algorithms you still want first and the legacy ones after them.
For example, to let the host `legacy-switch` fall back to a CBC cipher and
SHA-1 key exchange:

```toml
[host_preferences."legacy-switch".ssh_options]
encryption_algs = ["aes128-ctr", "aes128-cbc"]
kex_algs = ["diffie-hellman-group14-sha256", "diffie-hellman-group1-sha1"]
```

The unit suite pins every row against the *installed* asyncssh and
cryptography: that the algorithm is registered, and that **Stock** matches
asyncssh's default list. For every row whose **Needs** column is empty, or
names a library the interpreter has, it also negotiates the algorithm in an
in-process handshake. Rows that need Kerberos credentials or a FIDO key are
pinned as registered and stock only. A dependency upgrade that drops an
algorithm therefore fails the suite before any device notices.

## Optional native libraries

Six rows on this page need a native library that asyncssh looks for once,
while it loads: liboqs for the `sntrup761` key exchanges and libnettle for
the `umac` MACs. otto finds a library when the dynamic linker's cache
lists it, which is what `ldconfig -p` prints:

```console
$ ldconfig -p | grep -E 'liboqs|libnettle'
	libnettle.so.8 (libc6,x86-64) => /lib/x86_64-linux-gnu/libnettle.so.8
```

A library a package manager installed is listed. One copied into place by
hand is listed after `sudo ldconfig`. A library reachable only through
`LD_LIBRARY_PATH` or `LIBRARY_PATH` is not listed and is not used, and on a
system whose C library has no `ldconfig -p` (Alpine's musl) the cache finds
neither library.

asyncssh looks for libnettle, and only libnettle, in one more place before
the cache: the `lib` directory of the environment running otto, then of the
Python it was created from. If `libnettle.so.9` or `libnettle.so.8` loads
from there, the cache is not asked for it. A conda environment with the
`nettle` package has it there, and so does a system Python on a
distribution that installs libraries in `/usr/lib`, Alpine and Arch among
them.

A row whose library is found nowhere is not offered, and the handshake
settles on another algorithm from the same table. otto stops the lookup at
the cache because the stdlib's fallback for an unlisted name is to run `gcc`
and `ld`, on every command that opens an SSH connection
({doc}`startup-performance`).

## Key exchange

Set with `kex_algs`.

| Algorithm | Stock | Needs |
|---|---|---|
| `gss-curve25519-sha256` | yes | Kerberos credentials on the client |
| `gss-curve448-sha512` | yes | Kerberos credentials on the client |
| `gss-nistp521-sha512` | yes | Kerberos credentials on the client |
| `gss-nistp384-sha384` | yes | Kerberos credentials on the client |
| `gss-nistp256-sha256` | yes | Kerberos credentials on the client |
| `gss-1.3.132.0.10-sha256` | yes | Kerberos credentials on the client |
| `gss-gex-sha256` | yes | Kerberos credentials on the client |
| `gss-gex-sha1` | no | Kerberos credentials on the client |
| `gss-group14-sha256` | yes | Kerberos credentials on the client |
| `gss-group15-sha512` | yes | Kerberos credentials on the client |
| `gss-group16-sha512` | yes | Kerberos credentials on the client |
| `gss-group17-sha512` | yes | Kerberos credentials on the client |
| `gss-group18-sha512` | yes | Kerberos credentials on the client |
| `gss-group14-sha1` | yes | Kerberos credentials on the client |
| `gss-group1-sha1` | no | Kerberos credentials on the client |
| `mlkem768x25519-sha256` | yes | |
| `mlkem768nistp256-sha256` | yes | |
| `mlkem1024nistp384-sha384` | yes | |
| `sntrup761x25519-sha512` | yes | [liboqs](#optional-native-libraries) |
| `sntrup761x25519-sha512@openssh.com` | yes | [liboqs](#optional-native-libraries) |
| `curve25519-sha256` | yes | |
| `curve25519-sha256@libssh.org` | yes | |
| `curve448-sha512` | yes | |
| `ecdh-sha2-nistp521` | yes | |
| `ecdh-sha2-nistp384` | yes | |
| `ecdh-sha2-nistp256` | yes | |
| `ecdh-sha2-1.3.132.0.10` | yes | |
| `diffie-hellman-group-exchange-sha256` | yes | |
| `diffie-hellman-group-exchange-sha224@ssh.com` | no | |
| `diffie-hellman-group-exchange-sha384@ssh.com` | no | |
| `diffie-hellman-group-exchange-sha512@ssh.com` | no | |
| `diffie-hellman-group-exchange-sha1` | no | |
| `diffie-hellman-group14-sha256` | yes | |
| `diffie-hellman-group15-sha512` | yes | |
| `diffie-hellman-group16-sha512` | yes | |
| `diffie-hellman-group17-sha512` | yes | |
| `diffie-hellman-group18-sha512` | yes | |
| `diffie-hellman-group14-sha256@ssh.com` | yes | |
| `diffie-hellman-group14-sha224@ssh.com` | no | |
| `diffie-hellman-group15-sha256@ssh.com` | no | |
| `diffie-hellman-group15-sha384@ssh.com` | no | |
| `diffie-hellman-group16-sha384@ssh.com` | no | |
| `diffie-hellman-group16-sha512@ssh.com` | no | |
| `diffie-hellman-group18-sha512@ssh.com` | no | |
| `diffie-hellman-group14-sha1` | yes | |
| `diffie-hellman-group1-sha1` | no | |
| `rsa2048-sha256` | no | |
| `rsa1024-sha1` | no | |

## Host key

Set with `server_host_key_algs`.

| Algorithm | Stock | Needs |
|---|---|---|
| `rsa-sha2-256` | yes | |
| `rsa-sha2-512` | yes | |
| `ssh-rsa-sha224@ssh.com` | yes | |
| `ssh-rsa-sha256@ssh.com` | yes | |
| `ssh-rsa-sha384@ssh.com` | yes | |
| `ssh-rsa-sha512@ssh.com` | yes | |
| `ssh-rsa` | yes | |
| `sk-ssh-ed25519@openssh.com` | yes | a FIDO security key |
| `sk-ecdsa-sha2-nistp256@openssh.com` | yes | a FIDO security key |
| `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` | yes | a FIDO security key |
| `ssh-ed25519` | yes | |
| `ssh-ed448` | yes | |
| `ecdsa-sha2-nistp521` | yes | |
| `ecdsa-sha2-nistp384` | yes | |
| `ecdsa-sha2-nistp256` | yes | |
| `ecdsa-sha2-1.3.132.0.10` | yes | |
| `ssh-dss` | no | |

## Cipher

Set with `encryption_algs`.

| Algorithm | Stock | Needs |
|---|---|---|
| `chacha20-poly1305@openssh.com` | yes | |
| `aes256-gcm@openssh.com` | yes | |
| `aes128-gcm@openssh.com` | yes | |
| `aes256-ctr` | yes | |
| `aes192-ctr` | yes | |
| `aes128-ctr` | yes | |
| `aes256-cbc` | no | |
| `aes192-cbc` | no | |
| `aes128-cbc` | no | |
| `3des-cbc` | no | |
| `blowfish-cbc` | no | |
| `cast128-cbc` | no | |
| `seed-cbc@ssh.com` | no | |
| `arcfour256` | no | |
| `arcfour128` | no | |
| `arcfour` | no | |

## MAC

Set with `mac_algs`.

| Algorithm | Stock | Needs |
|---|---|---|
| `umac-64-etm@openssh.com` | yes | [libnettle](#optional-native-libraries) |
| `umac-128-etm@openssh.com` | yes | [libnettle](#optional-native-libraries) |
| `hmac-sha2-256-etm@openssh.com` | yes | |
| `hmac-sha2-512-etm@openssh.com` | yes | |
| `hmac-sha1-etm@openssh.com` | yes | |
| `hmac-md5-etm@openssh.com` | no | |
| `hmac-sha2-256-96-etm@openssh.com` | no | |
| `hmac-sha2-512-96-etm@openssh.com` | no | |
| `hmac-sha1-96-etm@openssh.com` | no | |
| `hmac-md5-96-etm@openssh.com` | no | |
| `umac-64@openssh.com` | yes | [libnettle](#optional-native-libraries) |
| `umac-128@openssh.com` | yes | [libnettle](#optional-native-libraries) |
| `hmac-sha2-256` | yes | |
| `hmac-sha2-512` | yes | |
| `hmac-sha1` | yes | |
| `hmac-sha256-2@ssh.com` | yes | |
| `hmac-sha224@ssh.com` | yes | |
| `hmac-sha256@ssh.com` | yes | |
| `hmac-sha384@ssh.com` | yes | |
| `hmac-sha512@ssh.com` | yes | |
| `hmac-md5` | no | |
| `hmac-sha2-256-96` | no | |
| `hmac-sha2-512-96` | no | |
| `hmac-sha1-96` | no | |
| `hmac-md5-96` | no | |

## Compression

Set with `compression_algs`.

| Algorithm | Stock | Needs |
|---|---|---|
| `none` | yes | |
| `zlib@openssh.com` | yes | |
| `zlib` | no | |
