# Running instructions

*Tutorial.*

Write a **standalone instruction**, a command of your own under `otto run`, in
the project `otto init --all` scaffolded in {doc}`shared-setup`, and run it.
To invoke instructions you already have, see {doc}`../cli/run/index`.

To change what a shared command such as `install` does instead, see
{doc}`customizing-project-instructions`.

`otto init --instructions` (or `--all`) scaffolds `pylib/<name>_instructions/`
with two {term}`instructions <instruction>` named after the project, so in the
`acme` project `otto --lab example_lab run acme-smoke` works as soon as
`OTTOPATH` lists the {term}`project root`. Running an instruction needs a
lab (`--lab` or `OTTO_LAB`); `otto run --list-instructions` does not. This
page hand-writes a more realistic one.

An instruction is an async function that becomes a subcommand of `otto run`:
the function name is the subcommand, with underscores turned into hyphens
(`async def check_disk` becomes `otto run check-disk`). Create
`pylib/my_instructions.py` and add `"my_instructions"` to the `init` list in
`.otto/settings.toml`, so it reads
`init = ["acme_instructions", "my_instructions"]`:

```python
import logging
from typing import Annotated

import typer

from otto.instructions import instruction
from otto.lab import get_host

logger = logging.getLogger(__name__)


@instruction()
async def hello(
    message: Annotated[str, typer.Option(help="Message to echo.")] = "hello from otto",
):
    """Run a simple echo command on the local host."""
    host = get_host("local")
    result = (await host.run(f"echo {message}")).only
    logger.info(f"{host.name}: {result.output}")
```

`get_host("local")` is the built-in `local` host, so the instruction runs
without any lab edit. To run on every host in the lab instead, iterate
{func}`~otto.fleet.all_hosts`: it yields only the lab's configured hosts
(`include_local=True` adds `local`), and the scaffolded `example-device`
cannot be reached until its placeholders are filled in (see
{doc}`shared-setup`).

Run it:

```bash
otto --lab example_lab run hello --help   # the generated flags, no host contacted
otto --lab example_lab run hello
otto --lab example_lab run hello --message "hi there"
otto run --list-instructions              # see all available instructions
```
