# Coverage from a long-running process

*How-to guide.*

Zero and flush the coverage counters of a process that keeps running across a
clean or a whole test run, on a host or in a container. To reset the counters
on every host at once, see {doc}`clean`.

## Why a running process is different

A process holds its coverage counts in memory and writes them to its `.gcda`
files only when it exits ({ref}`how it must exit <coverage-process-exit>`).
That has two consequences for a daemon, or for a container's `CMD`, that runs
across a clean or a whole test run:

- **A clean does not zero it.** Deleting `.gcda` files leaves the counts in
  memory, and the process writes them back when it exits.
- **Its coverage is missing from the report** unless it exits, cleanly,
  before collection.

So it needs stopping at the right moments. Container instrumentation itself
is described in {doc}`instrumenting/containers`.

(coverage-clean-running-process)=

## Zero a running process

Zero a long-running Unix or container product in this order:

1. **Stop** its process, so it writes what it holds.
2. **Clean**: `otto cov clean`, or the clean `otto test` runs before its first
   test ({doc}`during-tests`).
3. **Start** the process again.

```console
$ otto --lab my_lab host router1 exec "systemctl stop myapp"
$ otto --lab my_lab cov clean
$ otto --lab my_lab host router1 exec "systemctl start myapp"
```

Restarting the process after the clean instead (`docker restart`, say) does
not work: the stop writes the old counts into the directory the clean just
emptied. A process that exits *while* the clean runs can also lose its counts
outright: if the clean removes a directory between gcov recreating it and
opening the counter inside it, that counter is never written.

### Around `otto test`

Stop the process before the run, and start it in a fixture's setup, which
runs after the run's clean. To collect its counts, stop it again in a
fixture's teardown, which runs before collection:

```python
import pytest_asyncio

from otto.lab import get_host


class TestMyDaemon:
    @pytest_asyncio.fixture(scope="class", autouse=True)
    @classmethod
    async def _daemon(cls):
        host = get_host("router1")
        await host.exec("systemctl start myapp")   # after the pre-run clean
        yield
        await host.exec("systemctl stop myapp")    # writes its .gcda before the fetch
```

On a compose container host the clean runs inside the container, so stop the
product's process there, not the container: a stopped container fails the
clean.

A kernel module's or a board's reset zeroes the counters in memory, so those
products need no restart.

(coverage-container-stop-to-flush)=

## Flush a container's long-running process

A process the image's `CMD` starts runs for as long as the container does, and
writes its counters only when it exits. An exec-form `CMD`
(`CMD ["prog", ...]`) runs as the container's PID 1, which ignores a SIGTERM
it does not handle. `docker stop` then kills it with SIGKILL after its
timeout, and nothing is written. `uninstall` is no way out either: its
`docker rm -f -v` writes nothing.

One coverage run of such a product goes in this order:

1. **Make the `CMD` handle SIGTERM by calling `exit()`.**
2. **Stop the container in a fixture's teardown.** Its process exits and
   writes its counters under `cov_dir`, which the bind mount puts on the
   parent host:

   ```python
   from collections.abc import AsyncIterator

   import pytest_asyncio

   from otto.lab import get_host


   class TestMyImage:
       @pytest_asyncio.fixture(scope="class", autouse=True)
       @classmethod
       async def _stop_after(cls) -> AsyncIterator[None]:
           """Stop the container after the class: its process writes its counters."""
           yield
           result = await get_host("<parent>").exec("docker stop <container_name>")
           if not result.is_ok:
               raise RuntimeError(f"docker stop failed: {result.output}")
   ```

3. **Let the run end.** Its collection fetches the counters from the parent,
   then clears them.
4. **Report, and leave the container stopped:**

   ```console
   $ otto --lab <lab> cov report <run dir>
   ```

   For an image named by reference, the unit tier reads the product's objects
   from its container whether it is running or stopped
   ({ref}`coverage-unit-filter`), so `otto test --cov --cov-report`, which
   reports inline, works too.
5. **Install again when you next need the product running.** Install
   replaces the stopped container ({ref}`docker-image-kind`). The process it
   starts holds its own counts from then on, and a clean cannot zero them
   while it runs: before the next coverage run, stop it as
   {ref}`Zero a running process <coverage-clean-running-process>` says.

## See also

- {doc}`during-tests`: how a process must exit, and when `otto test` cleans.
- {doc}`clean`: what a clean removes.
- {doc}`instrumenting/containers`: build a container product for coverage.
