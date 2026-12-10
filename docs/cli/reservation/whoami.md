# otto reservation whoami

*Reference.*

Print who otto checks reservations as, where that identity came from, and
which backend it checks against. To change that identity, see
{doc}`identity`.

## Synopsis

```text
Usage: otto reservation whoami [OPTIONS]

Show the resolved reservation identity and backend (no lab required).
```

```text
otto [--holder USERNAME] [--lab LAB] reservation whoami
```

`whoami` loads no lab data and contacts no host. Identity and backend come
from the project settings and the top-level options, so it is the quickest way
to confirm which backend a project is really configured against.

## Options

`whoami` takes only `-h` / `--help`. Two top-level options change what it
prints:

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `--holder` | `USERNAME` | your login name | Report this name, with the source `--holder`. |
| `--lab` | lab name | none | Printed on the `lab:` line as given. The lab is not loaded or checked. |

## Examples

With no options:

```console
$ otto reservation whoami
username: chris
source:   $USER
backend:  none
lab:      <none>
```

Acting as someone else, with a lab named:

```console
$ otto --lab example_lab --holder alice reservation whoami
username: alice
source:   --holder
backend:  none
lab:      example_lab
```

## What each line means

| Line | Value |
| ---- | ----- |
| `username` | The name otto asks the backend about. |
| `source` | `--holder` when the option was given, otherwise `$USER`. `$USER` stands for the login name otto read; see {doc}`identity` for where that comes from. |
| `backend` | The registered name of the backend, such as `none` or `json`. A project with no `[reservations]` table reports `none`. |
| `lab` | The `--lab` value, with combined labs joined by `+`, or `<none>`. |

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | The identity was printed. |
| `1` | The backend could not be built. The message starts `Reservation backend unavailable:` and, unlike a gated command's, does not suggest `-R`. |
| `2` | A usage error, such as an unknown option. |

## See also

- {doc}`identity`, for how the name is chosen and `--holder`.
- {doc}`check`, to check a lab's requirements as that identity.
- {doc}`json-backend`, the built-in file backend.
