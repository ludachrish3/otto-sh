# otto docker compose up

*Reference.*

Deploy a use-case: one merged compose stack on the parent, with every
resulting container registered as a lab host. To deploy a first image step by
step, see {doc}`../first-deploy`.

```text
otto docker compose up [USE_CASE [SERVICE]...] [--parent HOST] [--build] [--force-recreate]
                       [--pull POLICY] [--provide CAP=PROJECT]... [--env K=V]...
                       [--env-file PATH]...
```

| Option | Description |
| ------ | ----------- |
| `USE_CASE` (argument) | Use-case to deploy (default: the only one declared; several is an error) |
| `SERVICE...` (argument) | Deploy only these services; requires an explicit `USE_CASE` |
| `--parent HOST` | The docker-capable lab host to deploy on (default: {ref}`Which host <docker-which-host>`) |
| `--build` | Build the participating projects' declared `[[docker.images]]` first (otto's build; docker's own `--build` is not passed) |
| `--force-recreate` | Recreate containers even if their configuration is unchanged |
| `--pull POLICY` | docker's `--pull` policy, passed through unchanged |
| `--provide CAP=PROJECT` | Break a provider tie for capability `CAP`. Repeatable |
| `--env K=V` | Extra env var; wins over every channel. Repeatable |
| `--env-file PATH` | Local `KEY=VALUE` file, read client-side, merged under `--env`. Repeatable |

The parent needs `creds`, for the account that runs docker
({ref}`docker-staging`).

There is no `--project`: a merged deployment is not per-project, so narrowing is by
use-case name (`--project` belongs to the image-level {doc}`../build`).

`up` is `docker compose up -d`: otto builds nothing on its own, so the `up` is
docker's, with docker's own build and pull policy, and a service whose image is
missing fails with docker's own error. `--build` builds every participating
project's declared `[[docker.images]]` first (the build itself is {doc}`build`'s;
it is otto's build, and docker's own `--build` is not passed). `--force-recreate`
and `--pull` are handed to docker unchanged, and the value of `--pull` is
docker's to judge: a policy docker rejects is docker's error. `up` is
convergent — re-running a broader deployment adds to a live stack, and
`--remove-orphans` reaps what a provider swap left behind.

One failure is re-run rather than reported: docker's transient "failed to set
up container networking: network … not found", which clears once the
just-created network settles. otto runs the same `up` once more after a short
pause; any other failure, or that race twice in a row, is reported with
docker's own text. Why it is safe to re-run is under "One compose
implementation" in {doc}`../../../architecture/subsystems/docker-hosts`.

{doc}`../use-cases` is the reference for which fragments take part, how the
env mapping is assembled, and what a `--dry-run` preview shows. Once the
stack is running, its services are addressable as
`<parent>.<usecase>.<service>` — see
[Container hosts](../index.md#container-hosts).
