# CLI Reference

*Reference.*

`otto` is one command with seventeen subcommand groups. Each group has its own
page, and every subcommand of that group has a page under it. What holds for
all of them, such as the global options, environment variables, output
directories and exit codes, is under {doc}`topics`, with the rules and
walkthroughs behind each command. To start from the task you have in mind, see
{doc}`../tasks`.

```text
otto [GLOBAL OPTIONS] COMMAND [SUBCOMMAND] [ARGS...]
```

Global options go before the command ({doc}`global-options`).

```{raw} html
:file: ../_static/generated/termynal/help-otto.html
```

| Command | What it does |
| --- | --- |
| [`otto init`](init.md) | Scaffold a new otto project, or validate an existing one |
| [`otto env`](env/index.md) | Build and maintain this workspace's orchestration environment |
| [`otto host`](host/index.md) | Run commands and transfer files on the lab hosts in this run's scope |
| [`otto cache`](cache/index.md) | Inspect, clear, and prune otto's per-workspace caches |
| [`otto run`](run/index.md) | Run a registered instruction on the lab |
| [`otto test`](test/index.md) | Run your projects' pytest tests by name or marker |
| [`otto docker`](docker/index.md) | Build images and deploy use-case stacks on docker-capable lab hosts |
| [`otto link`](link/index.md) | Inspect and impair the lab's **static** links — the edges that already exist |
| [`otto tunnel`](tunnel/index.md) | Create, list and remove host-resident tunnels — paths that do not exist until you build them |
| [`otto monitor`](monitor/index.md) | Launch an interactive performance dashboard |
| [`otto cov`](cov/index.md) | Collect coverage from the lab and render reports |
| [`otto reservation`](reservation/index.md) | Inspect and verify lab reservations |
| [`otto inventory`](inventory/index.md) | Inspect, export and diff the configured host inventory |
| [`otto lab`](lab/index.md) | Inspect what the lab sources make of their files: print a Jsonnet entry's rendered document |
| [`otto schema`](schema/index.md) | Export JSON Schema for `lab.json`, `settings.toml`, reservations and the inventory file |
| [`otto skill`](skill.md) | Install otto's agent skills into a project, so an AI coding agent writes otto code the way otto expects |
| [`otto log`](log/index.md) | Rebuild a finished run's `synchronous.log`: its log grouped by host instead of by time |

Reach for `otto link` to shape a path that already exists, and `otto tunnel`
when you need one that does not.

```{toctree}
:hidden:

init
env/index
host/index
cache/index
run/index
test/index
docker/index
link/index
tunnel/index
monitor/index
cov/index
reservation/index
inventory/index
lab/index
schema/index
skill
log/index
```
