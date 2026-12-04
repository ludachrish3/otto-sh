# Coverage from a long-running process

*How-to guide.*

Zero and flush the coverage counters of a process that keeps running across a
clean or a whole test run, on a host or in a container. To reset the counters
on every host at once, see {doc}`clean`.

A process writes its coverage counters only when it exits
({ref}`how it must exit <coverage-process-exit>`), so one that runs across a
clean or a whole test run needs stopping at the right moments. Container
instrumentation is in {doc}`instrumenting/containers`.

(coverage-clean-running-process)=

## Zero a running process

Deleting `.gcda` files does not zero a process that is still running: a
daemon or a container's `CMD` that ran before the clean still reports that
work when it exits. Zero a
long-running Unix or container product in this order:

1. Stop its process, so it writes what it holds.
2. Clean: `otto cov clean`, or the clean `otto test` runs before its first
   test ({doc}`during-tests`).
3. Start the process again.

Restarting it after the clean instead (`docker restart`, say) does not work:
the stop writes the old counts into the directory the clean just emptied. A
process that exits while the clean runs can also lose its counts outright: if
the clean removes a directory between gcov recreating it and opening the
counter inside it, that counter is never written.

Around `otto test`, stop the process before the run and start it in a
fixture's setup, which runs after the run's clean; to collect its counts, stop
it again in a fixture's teardown ({ref}`how it must exit <coverage-process-exit>`). On a compose container
host the clean runs inside the container, so stop the product's process
there, not the container: a stopped container fails the clean. A kernel
module's or a board's reset zeroes the counters in memory and needs no
restart.

(coverage-container-stop-to-flush)=

## Flush a container's long-running process

A process the image's `CMD` starts runs for as long as the container does,
and writes its counters only when it exits. An exec-form `CMD`
(`CMD ["prog", ...]`) runs as the container's PID 1, which ignores a SIGTERM
it does not handle, so `docker stop` kills it with SIGKILL after its timeout
and nothing is written. `uninstall` is no way out: its `docker rm -f -v` writes
nothing either. One coverage run of such a product goes in this order:

1. Make the `CMD` handle SIGTERM by calling `exit()`.
2. Stop the container in a fixture's teardown. Its process exits and writes
   its counters under `cov_dir`, which the bind mount puts on the parent:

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

3. Let the run end. Its tail fetches the counters from the parent, then
   clears them.
4. Report, and leave the container stopped:
   `otto --lab <lab> cov report <run dir>`. For an image named by reference,
   the unit tier reads the product's objects from its container whether it
   is running or stopped ({ref}`the unit filter <coverage-unit-filter>`), so
   `otto test --cov --cov-report`, which reports inline, works too.
5. When you next need the product running, install it again: install
   replaces the stopped container ({ref}`docker-image-kind`). The process it
   starts holds its own counts from then on, and a clean cannot zero them
   while it runs: before the next coverage run, stop it as
   {ref}`Zero a running process <coverage-clean-running-process>` says.
