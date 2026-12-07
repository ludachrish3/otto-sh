# Test recipes

*How-to guide.*

Complete examples for common test needs: running one test over several
values, checking a group of hosts, soft assertions, timeouts and retries, lab
state, flags, artifacts, monitoring and Docker. To write your first test, see
{doc}`writing-tests`.

Each recipe states the goal, explains the approach in a few lines, and gives
a complete example you can adapt. Recipes that take a `dut` use the
session-scoped fixture from
[One connection for the whole run](host-scopes.md#one-connection-for-the-whole-run):

```python
# tests/conftest.py
import pytest

from otto.lab import get_host


@pytest.fixture(scope="session")
def dut():
    return get_host("dut1")
```

{doc}`selecting-hosts` covers choosing hosts, and {doc}`test-reference` lists
every fixture and marker these recipes use.

## Run one test for several values

`@pytest.mark.parametrize` runs a test once per value. Each value is a test of
its own: it passes or fails alone, can be selected alone, and gets its own
`test_dir`.

```python
import pytest

from otto.lab import get_host


class TestInterfaces:
    @pytest.mark.parametrize("interface", ["eth0", "eth1", "mgmt0"])
    async def test_interface_up(self, interface: str) -> None:
        """Runs 3 times, once per interface."""
        result = (await get_host("dut1").run(f"ip link show {interface}")).only
        assert "UP" in result.output
```

Give several names to pass several values at once. This test from the shell
quickstart's project runs a tool on the device with three inputs and checks
each answer:

```{literalinclude} ../examples/quickstart-shell/tests/test_tools.py
:language: python
:caption: tests/test_tools.py
```

Stack two `parametrize` markers to run every combination, and use `ids=` to
give each case a readable name in reports and on the command line:

```python
import pytest


@pytest.mark.parametrize("mtu", [1500, 9000], ids=["standard", "jumbo"])
@pytest.mark.parametrize("interface", ["eth0", "eth1"])
async def test_ping_with_mtu(dut, interface: str, mtu: int) -> None:
    """Four cases: eth0 and eth1, each at both MTUs."""
    size = mtu - 28  # IP and ICMP headers
    result = (await dut.run(f"ping -c 1 -M do -s {size} -I {interface} 10.0.0.1")).only
    assert result.is_ok, result.output
```

pytest names these `test_ping_with_mtu[eth0-standard]` and so on, and their
artifact directories `test_ping_with_mtu_eth0-standard_`.

Keep a `parametrize` list static. Don't build it from `all_hosts()`: `otto
test --list-tests`, `--list-markers` and TAB completion collect tests without
loading the lab, so a list read from the lab fails to collect there. Walk the
hosts inside the test instead, as the next recipe does.

## Check every host in a group

Walk the group inside the test and check each host with the `expect` fixture
(see the next recipe), so that one failing host doesn't hide the rest:

```python
from otto.lab import all_hosts


async def test_servers_keep_time(expect) -> None:
    servers = list(all_hosts(filter=lambda h: h.id.startswith("server")))
    for host in servers:
        clock = (await host.run("date +%s")).only.output
        expect(clock.strip().isdigit(), msg=f"{host.id} has no clock")
    # Every server is checked; the test fails at the end with each failure listed
```

Call `all_hosts()` inside the test or a fixture, never at module level or in a
`parametrize` list, for the reason the previous recipe gives. A filter or
pattern that selects nothing is an empty list, so the loop above would pass
without checking anything. A test that needs a server asserts on the list, or
passes `allow_empty=False` ({ref}`allow-empty`):

```python
from otto.lab import all_hosts


async def test_servers_keep_time(expect) -> None:
    for host in all_hosts(filter=lambda h: h.id.startswith("server"), allow_empty=False):
        clock = (await host.run("date +%s")).only.output
        expect(clock.strip().isdigit(), msg=f"{host.id} has no clock")
```

To check every host at the same time instead of one after another, run the
command on all of them at once with `run_on_all_hosts`, then judge each
answer:

```python
from otto.lab import run_on_all_hosts


async def test_disks_have_room(expect) -> None:
    results = await run_on_all_hosts(
        "df --output=pcent / | tail -1", filter=lambda h: h.id.startswith("server")
    )
    for host_id, value in results.items():
        if isinstance(value, BaseException):
            expect(False, msg=f"{host_id} did not answer: {value}")
            continue
        used = int(value.only.output.strip().rstrip("%"))
        expect(used < 90, msg=f"{host_id} root filesystem is {used}% full")
```

More narrowing and grouping recipes are on {doc}`selecting-hosts`.

## Non-fatal assertions with expect

To check several conditions and see every one that fails, not only the
first, request the `expect` fixture. A false check is recorded and the test
keeps going; the test fails at the end with every failure listed.

```python
async def test_device_config(dut, expect) -> None:
    result = (await dut.run("show running-config")).only

    expect("hostname" in result.output, msg="Config should contain hostname")
    expect("ntp server" in result.output, msg="Config should have NTP configured")
    expect("logging" in result.output, msg="Config should have logging enabled")
    # All three are checked; the test fails at the end with every failure listed
```

Each failure is logged as it happens, with its call's source. The full report
in `expect.failures` adds `Values:`, holding only the variables the call reads.
Hosts, labs, the run context and command results show as a one-line summary,
and a class of your own can do the same by defining `__otto_summary__`
({class}`~otto.suite.expect.OttoSummary`). Masking is by name and by mapping
key: a credential-looking variable, or the value under a credential-looking
key in a dict, shows as `'***'`. {meth}`~otto.suite.expect.ExpectCollector.expect`
describes the format. A hard `assert` in the body still stops the test at
once, so mix the two: `assert` what the rest of the test depends on, and
`expect` the independent checks.

```python
async def test_service_health(dut, expect) -> None:
    status = (await dut.run("systemctl is-active agent")).only
    assert status.output == "active", "agent is not running; nothing else to check"

    port = (await dut.run("ss -ltn 'sport = :8443'")).only
    expect("LISTEN" in port.output, msg="agent is not listening on 8443")
    version = (await dut.run("agent --version")).only
    expect(version.output.startswith("agent 4."), msg="unexpected agent version")
```

You can also use {class}`~otto.suite.expect.ExpectCollector` directly, outside
of a test:

```{doctest}
>>> from otto.suite import ExpectCollector
>>> collector = ExpectCollector()
>>> collector.expect(1 == 1)
>>> collector.expect(2 + 2 == 4)
>>> len(collector.failures)
0
```

Outside pytest, `collector.raise_if_failures()` raises one `AssertionError`
listing every recorded failure, and does nothing when there is none.

## Fail a test that hangs, or retry a flaky one

`@pytest.mark.timeout(seconds)` fails a test that runs longer than its limit.
`@pytest.mark.retry(n)` gives a test `n` attempts in total, running only its
body again after a failure.

```python
import pytest

from otto import OttoContext, Status

from acme_instructions import DeviceTestOptions


@pytest.mark.timeout(30)
async def test_firmware_version(dut, ctx: OttoContext) -> None:
    """Fail if the test takes longer than 30 seconds."""
    result = (await dut.run("show version")).only
    assert ctx.options(DeviceTestOptions).firmware in result.output


@pytest.mark.retry(3)
async def test_flaky_connection(dut) -> None:
    """Three attempts before reporting failure."""
    result = (await dut.run("ping -c 1 gateway")).only
    assert result.status == Status.Success
```

`DeviceTestOptions` is the example project's options class for `otto test`,
declared in [Writing tests](writing-tests.md#options).

A few things to know:

- **Retry runs the body only.** Fixtures are not set up again, so a retried
  body must be safe to run twice.
- **Each attempt gets its own timeout.** A test marked with both
  `timeout(30)` and `retry(3)` can take up to 90 seconds, and a timed-out
  attempt counts as a failed one.
- **Retries are never hidden.** Each failed attempt is logged as a warning,
  the end of the run lists the tests that needed a retry, and the JUnit
  report records the number of extra attempts.
- **A marker on a class or module applies to every test in it.** Use
  `pytestmark = pytest.mark.timeout(120)` for a whole file.

A single command can carry its own limit too, with `timeout=` on `run`. The
command fails, and the test can decide what that means:

```python
async def test_long_build(dut) -> None:
    result = (await dut.run("make -C /opt/src all", timeout=600)).only
    assert not result.timed_out, "the build ran past 10 minutes"
    assert result.is_ok, result.output
```

Every marker otto adds, and where your own are declared, is in
[Markers](../cli/test/index.md#markers).

## Skip a test the lab can't run

When a test needs something only some labs have, check for it and call
`pytest.skip()`. A skip is reported as a skip, not a pass or a failure.

```python
import pytest

from otto.lab import all_hosts


async def test_gpu_driver_loaded() -> None:
    gpu_hosts = list(all_hosts(filter=lambda h: "gpu" in h.resources))
    if not gpu_hosts:
        pytest.skip("this lab has no host with the gpu resource")
    for host in gpu_hosts:
        result = (await host.run("lsmod")).only
        assert "nvidia" in result.output, f"{host.id} has no nvidia module"
```

Put the check in a fixture to share it among several tests. The fixture
skips every test that names it:

```python
import pytest

from otto.lab import all_hosts


@pytest.fixture
def gpu_hosts():
    hosts = list(all_hosts(filter=lambda h: "gpu" in h.resources))
    if not hosts:
        pytest.skip("this lab has no host with the gpu resource")
    return hosts


async def test_gpu_visible(gpu_hosts) -> None:
    for host in gpu_hosts:
        assert (await host.run("nvidia-smi -L")).only.is_ok
```

Use a skip for a lab that can't run the test, and a failure for a lab that
should be able to but doesn't. When a test must not quietly skip, pass
`allow_empty=False` to the walk instead ({ref}`allow-empty`).

## Start every test from an installed lab

The {term}`ensure marker` brings the lab to a state before each test, through
the same project instructions `otto run install`, `uninstall` and `cleanup`
use. Put it on a class to cover every test in it. A step with nothing to do,
such as "already installed", costs one status check.

This class from the kernel module quickstart's project needs the module
loaded for every test, and unloads it once after the class so that the
module's exit routine is counted too:

```{literalinclude} ../examples/quickstart-kmod/tests/test_wordcount.py
:language: python
:caption: tests/test_wordcount.py
```

Paths run in order. Use `("clean", "installed")` for a fresh install before
every test, and `("none")` to exempt one test from its class's marker:

```python
import pytest


@pytest.mark.ensure("clean", "installed")
class TestUpgrade:
    async def test_fresh_install_starts(self, dut) -> None:
        assert (await dut.run("systemctl is-active agent")).only.output == "active"

    @pytest.mark.ensure("none")
    async def test_reads_build_info(self, dut) -> None:
        assert (await dut.run("cat /opt/agent/BUILD")).only.is_ok
```

Under `otto test --cov`, `clean` removes the coverage counters collected so
far, so a coverage suite uses `ensure("uninstalled", "installed")` for a fresh
install instead. The steps, their costs and their errors are in
[Declaring lab state](test-reference.md#declaring-lab-state-the-ensure-marker).

## Read your own flags in a test

An {term}`options class` registered for `otto test` turns its fields into
flags, and a test reads this run's values with `ctx.options(...)`. The class
lives in the project's {term}`init module`; the test imports it from there.

This test from the shell quickstart's project reads `--shell-rounds` and runs
each tool that many times:

```{literalinclude} ../examples/quickstart-shell/tests/test_option_kinds.py
:language: python
:caption: tests/test_option_kinds.py
```

```console
$ otto --lab example_lab test TestOptionKinds --shell-rounds 2
```

Code with no `ctx` at hand, such as a helper the test calls, reads the same
values with `otto.get_options(...)`. The quickstart's `run_tool` reads its
`--shell-timeout` that way. Declaring the class is covered in
[Writing tests](writing-tests.md#options) and {doc}`options-classes`.

## Run part of a test with other option values

`otto.use_options(...)` sets option values for the code inside a `with`
block, without a flag. Everything that reads the class inside the block,
`ctx.options`, `otto.get_options` and any helper, sees the new values, and
leaving the block restores the old ones:

```python
import otto
from quickstart_shell.options import ShellOptions
from quickstart_shell.tools import run_tool


async def test_wordcount_on_a_large_input() -> None:
    words = " ".join(["word"] * 5_000)
    with otto.use_options(ShellOptions(shell_timeout=120)):  # this call alone gets 2 minutes
        assert await run_tool("wordcount", words) == "5000"
```

The same rule, in Python you can run:

```{doctest}
>>> import otto
>>> @otto.options
... class ProbeOptions:
...     retries: int = 3
>>> with otto.use_options(ProbeOptions(retries=0)):
...     otto.get_options(ProbeOptions).retries
0
>>> otto.get_options(ProbeOptions).retries
3
```

Blocks nest; an inner block overrides only the fields it sets.

## Save files from a test

Request `test_dir` for a directory that is this test's own, and `module_dir`
for the one every test in the file shares. Anything you write there stays
with the run's logs.

```python
async def test_capture_logs(dut, test_dir) -> None:
    # test_dir is <run dir>/test_device/test_capture_logs/
    result = (await dut.run("show log")).only
    (test_dir / "device.log").write_text(result.output)
```

To copy a file off the host as it is, use the host's `get`. It downloads into
a local directory and returns a result you can check:

```python
from pathlib import Path


async def test_core_dump_absent(dut, test_dir) -> None:
    found = (await dut.run("ls /var/crash")).only.output.split()
    if found:
        await dut.get([Path("/var/crash") / name for name in found], test_dir)
    assert not found, f"crash files copied to {test_dir}"
```

Both directories are created when first requested, like pytest's `tmp_path`;
a test that never names them leaves nothing behind. What `<run dir>` is, and
where the directories sit in a class, a nested test directory, a repeating
run and a run across several projects, is in
[Where a run's files go](../cli/test/index.md#where-a-runs-files-go).

## Monitoring from a test

Request the `monitor` fixture and start it around a workload to capture
metrics from the hosts it names. It collects samples and serves no dashboard:
archive with `db_path=` and review the file with `otto monitor <file>.db`, or
watch a lab live with `otto monitor --live`.

`monitor.start` refuses a host it cannot sample, such as an embedded host, so
on a mixed lab narrow the walk first, as in the by-kind recipe on
{doc}`selecting-hosts`.

```python
from otto.lab import all_hosts, get_host


async def test_performance_under_load(monitor) -> None:
    hosts = list(all_hosts(filter=lambda h: h.id.startswith("server")))
    hosts.append(get_host("gateway1"))  # plus one device named outright
    await monitor.start(hosts=hosts, db_path="load.db")  # collection only: no dashboard

    await monitor.event("load started", color="#2ca02c")
    # ... run workload ...
    await monitor.event("load complete", color="#d62728")

    await monitor.stop()
    assert monitor.results()  # "host/metric" -> [(timestamp, value), ...]
```

The shell quickstart's project samples every Unix host once a second while
its tools run, and checks that its own metric was collected:

```{literalinclude} ../examples/quickstart-shell/tests/test_monitoring.py
:language: python
:caption: tests/test_monitoring.py
```

- **Stopping is automatic.** If a test started the monitor, the fixture stops
  it when the test ends, even when the test fails, so a `db_path=` archive
  gets its end time. Call `monitor.stop()` yourself only to stop earlier.
- **The data outlives the stop.** `monitor.results()` and `monitor.events()`
  still read what was collected after `stop()`.
- **Events** appear as vertical markers on the dashboard timeline, which makes
  it easy to match a spike in a metric with what the test did. `label` can't
  be blank, `color` must be a hex string, `#rrggbb` or the short `#rgb`
  (stored as lowercase `#rrggbb`), and `dash` must be one of the six styles
  the dashboard's event editor offers. A CSS color name such as `"red"`
  raises. `monitor.event` checks all three at once and raises rather than
  saving an event the dashboard can't draw. Under `otto test --monitor`, an
  event from a test that started no monitor of its own lands on the run's
  timeline instead.

{class}`~otto.suite.monitor_fixture.MonitorHandle` documents every parameter
of `start`.

## Wait for a host to come back after a reboot

`host.reboot(wait=True)` reboots the host and waits for it: first for the
host to go down, then for it to come back up and answer. Each bound you leave
out comes from the host's `reboot_options` in the lab. The call returns a
result to check:

```python
import pytest


@pytest.mark.timeout(900)
async def test_survives_reboot(dut) -> None:
    result = await dut.reboot(wait=True, timeout=600)
    assert result.is_ok, result.msg
    uptime = (await dut.run("cut -d. -f1 /proc/uptime")).only
    assert int(uptime.output) < 600
```

To reboot some other way, such as from the device's own CLI, poll with
`wait_until_down` and `wait_until_up`. Each returns whether the host reached
that state before the timeout:

```python
async def test_factory_reset(dut) -> None:
    await dut.run("nohup sh -c 'sleep 2; factory-reset --yes' >/dev/null 2>&1 &")
    assert await dut.wait_until_down(120), "dut never went down"
    assert await dut.wait_until_up(600, interval=10), "dut never came back"
```

## Keep coverage counters when a test cleans up

A teardown that wipes more than a product's own `uninstall` does (an
`rm -rf` of the tree that holds `cov_dir`, a reboot that empties `/tmp`)
also wipes the coverage counters before otto fetches them. Read `ctx.cov` and
skip the destructive part when the run collects coverage:

```python
import pytest_asyncio

from otto import OttoContext


@pytest_asyncio.fixture
async def scratch_install(dut, ctx: OttoContext):
    await dut.run("tar -C /opt -xf /tmp/agent.tar")
    yield dut
    await dut.run("/opt/agent/agent --shutdown")  # exits cleanly: counters are written
    if not ctx.cov:
        await dut.run("rm -rf /opt/agent")
```

{ref}`coverage-awareness` explains when `ctx.cov` is true.

## Docker from instructions and tests

The `otto docker` commands are a thin layer over `otto.docker`.
{term}`Project instructions <project instruction>` and tests import the same
library directly:

```python
from otto.docker import deployed
from otto.instructions import instruction


@instruction()
async def smoke():
    async with deployed("integration", build=True) as stack:
        api = stack.hosts["api"]
        await api.run(["./run-tests"])
```

`build=True` is there because, like `otto docker compose up`, `deployed` builds
nothing by default; leave it out when the images are already on the host.

{func}`~otto.docker.deployment.deployed` is the recommended scope. It deploys
a **use-case**: the same named, cross-project deployment `otto docker compose
up` brings up, with the same provider competition and parent. It hands back a
{class}`~otto.docker.deployment.UseCaseStack`:

- `hosts`: service name to container host, flattened;
- `by_host`: the same, grouped by the host each container runs on;
- the final `env` mapping, and the selection report.

On exit it tears the stack down, unless it found the stack already running
when it started. A stack that was already up belongs to someone else, such as
a session fixture or another instruction, and is left standing. Pass
`own=True` to skip that check and always tear the stack down on exit.
Ownership is all or nothing for the whole stack.

`--parent`, `--provide`, `--env` and service narrowing are keyword arguments
here (`parent=`, `provide=`, `env=`, `services=`); see
{doc}`../cli/docker/use-cases` for what each one does and
{mod}`otto.docker.deployment` for the signatures:

```python
from otto.docker import deployed


async def test_api_against_staging_db() -> None:
    async with deployed(
        "integration", services=["api"], env={"DB_HOST": "staging-db"}, parent="docker1"
    ) as stack:
        result = (await stack.hosts["api"].run("./healthcheck")).only
        assert result.is_ok, result.output
```

The per-project functions stay public and supported:
{func}`~otto.docker.compose.composed`, `compose_up`, `compose_down` and
`build_images`. `composed(project=project, lab=lab, own=True)` scopes **one
project's** compose files with the same sharing rule, and shares `deploy`'s
compose functions. Use it when you want a single project's stack rather than
a use-case.

### Deploy a use-case for a test run

otto never starts a container because you used it
({ref}`docker-start-first`), so start the stack before anything touches its
containers. `integration` below is a use-case declared in
`[[docker.use_cases]]`, as {doc}`../cli/docker/first-deploy` declares `demo`.
From the shell, deploy it:

```console
$ otto docker compose up --build integration
```

From a test run, deploy it once for the whole run in a session-scoped
fixture, in the `conftest.py` at the root of your tests directory. The fixture
runs under `otto test`, whose event loop is session-scoped (see
{doc}`host-scopes`):

```python
import pytest_asyncio

from otto.docker import deploy


@pytest_asyncio.fixture(scope="session")
async def integration():
    return await deploy("integration", build=True)
```

A test that names the fixture gets the
{class}`~otto.docker.deployment.UseCaseStack`, and its containers are hosts
like any other:

```python
async def test_api_answers(integration):
    await integration.hosts["api"].run("./run-tests")
```

`deploy` leaves the stack running when the run ends. To tear it down again
after the run, yield from `deployed` instead:

```python
import pytest_asyncio

from otto.docker import deployed


@pytest_asyncio.fixture(scope="session")
async def integration():
    async with deployed("integration", build=True) as stack:
        yield stack
```

A project whose compose files are not part of a use-case starts its own stack
with {func}`~otto.docker.compose.compose_up`.

### Find a compose container among the hosts

Container hosts are not part of the {term}`fleet` by default. A walk that
wants them passes `include_containers=True`, as this test from the Docker
quickstart's project does:

```{literalinclude} ../examples/quickstart-docker/tests/test_tools.py
:language: python
:caption: tests/test_tools.py
```
