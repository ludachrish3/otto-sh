# Docker-capable hosts

*Reference.*

The host fields that mark a lab host as able to run containers and rank it
among the docker hosts, and what its entry needs before you deploy. To
describe the containers themselves, see {doc}`../../cli/docker/use-cases`.

A **docker-capable** host is a Unix host whose Docker daemon otto may use: it
builds images there and runs your containers on it. otto calls that host the
container's **parent**.

## Mark a host as docker-capable

Set `docker_capable` on the host entry, inside its element, and give the host
`creds` for the account that runs `docker`:

```json
{
    "labs": {"unix": {}},
    "elements": [
        {
            "name": "test3",
            "labs": ["unix"],
            "hosts": [
                {
                    "ip": "10.10.200.13",
                    "creds": [{"login": "admin", "password": "secret"}],
                    "docker_capable": true
                }
            ]
        }
    ]
}
```

That is all the lab file needs before you deploy:

- **`docker_capable`** marks the host.
- **`creds`** must name the account that runs `docker`. otto names its
  private staging directory on the host after that login, and refuses a
  parent whose creds name no account:

  ```text
  test3: no cred names the account its commands run as, so its private docker staging root has no name; declare one in its creds
  ```

  Commands and uploads must run as that same account, so a parent reached
  through a login proxy, or with a separate cred for its uploads, is refused
  too ({ref}`docker-staging`).
- **A userland pin is optional.** Probing the host and pasting the pin
  ({doc}`probing-hosts`) saves otto a probe on each command, but deploying
  does not need it, and containers need no pin of their own.

otto runs the host's own `docker` command, so Docker must already be installed
and running there.

## Fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `docker_capable` | boolean | `false` | Unix only. `true` when the host can run Docker containers. A host class may default it on; the entry's value wins. |
| `docker_priority` | integer | `0` | Unix only. Ranks the host as the docker commands' default parent when the run may target several; the highest wins. Strictly an integer: `true` is refused. Allowed only on a docker-capable host, even as `0`. |

A host is docker-capable when its entry sets `docker_capable`, or when its
host class's own default says so. `docker_priority` on any other host is a
load error:

```text
docker_priority on '10.0.0.7', which is not docker_capable — only a docker-capable host can be ranked as a parent
```

## Choose among several docker hosts

`docker_priority` is lab **intent**: which machine this lab prefers to run
containers on. It is not a fact about the machine, so it lives only in the
lab file and an inventory never supplies it. Two docker hosts, one preferred:

```json
{
    "labs": {"unix": {}},
    "elements": [
        {
            "name": "test1",
            "labs": ["unix"],
            "hosts": [
                {
                    "ip": "10.10.200.11",
                    "creds": [{"login": "vagrant", "password": "vagrant"}],
                    "docker_capable": true
                }
            ]
        },
        {
            "name": "test3",
            "labs": ["unix"],
            "hosts": [
                {
                    "ip": "10.10.200.13",
                    "creds": [{"login": "admin", "password": "secret"}],
                    "docker_capable": true,
                    "docker_priority": 10
                }
            ]
        }
    ]
}
```

Without `--parent`, the docker commands use `test3`. Name a parent to use
another:

```console
$ otto --lab unix docker ps
$ otto --lab unix docker ps --parent test1
```

When two hosts tie at the top, every host at the default `0` included, otto
refuses and names them rather than picking by file order.
{ref}`Which host <docker-which-host>` gives the whole rule.
