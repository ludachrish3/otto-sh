# Test recipes

*How-to guide.*

Patterns for common test needs: parametrizing, checking a group of hosts,
non-fatal assertions, a bad network, timeouts and retries, monitoring, artifacts and Docker.
To write your first test, see {doc}`writing-tests`.

{doc}`selecting-hosts` covers choosing the hosts. Recipes that take a `dut` use the session-scoped fixture from
[One connection for the whole run](host-scopes.md#one-connection-for-the-whole-run).

## Parametrized tests

Use `@pytest.mark.parametrize` to run a test once per value. Each
parameter combination gets its own `test_dir`:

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

## Check every host in a group

Walk the group inside the test and check each host with the `expect` fixture
(below), so one failing host doesn't hide the rest:

```python
from otto.lab import all_hosts


async def test_servers_keep_time(expect) -> None:
    servers = list(all_hosts(filter=lambda h: h.id.startswith("server")))
    for host in servers:
        clock = (await host.run("date +%s")).only.output
        expect(clock.strip().isdigit(), msg=f"{host.id} has no clock")
    # Every server is checked; the test fails at the end with each failure listed
```

Call `all_hosts()` inside the test or a fixture, never at module level or in
a `parametrize` list: `otto test --list-tests`, `--list-markers` and TAB
completion collect tests without loading the lab, so a module that reads the
lab at import fails to collect there. A filter or pattern that selects
nothing is an empty list, so a test that needs a server asserts on it or
passes `allow_empty=False` ({ref}`allow-empty`). Narrowing and grouping
recipes are on {doc}`selecting-hosts`.

## Non-fatal assertions with expect

Sometimes you want to check multiple conditions without stopping at the
first failure. Request the `expect` fixture:

```python
async def test_device_config(dut, expect) -> None:
    result = (await dut.run("show running-config")).only

    expect("hostname" in result.output, msg="Config should contain hostname")
    expect("ntp server" in result.output, msg="Config should have NTP configured")
    expect("logging" in result.output, msg="Config should have logging enabled")
    # All three are checked; the test fails at the end with every failure listed
```

Each failure is logged as it happens with its call's source; the full report
in `expect.failures` adds `Values:`, holding only the variables the call reads.
Hosts, labs, the run context and command results show as a one-line summary,
and a class of your own can do the same by defining `__otto_summary__`
({class}`~otto.suite.expect.OttoSummary`). Masking is by name and by mapping
key: a credential-looking variable, or the value under a credential-looking
key in a dict, shows as `'***'`.
{meth}`~otto.suite.expect.ExpectCollector.expect` describes the format. A hard
`assert` in the body still stops the test at once.

You can also use {class}`~otto.suite.expect.ExpectCollector` directly,
outside of a test:

```{doctest}
>>> from otto.suite import ExpectCollector
>>> collector = ExpectCollector()
>>> collector.expect(1 == 1)
>>> collector.expect(2 + 2 == 4)
>>> len(collector.failures)
0
```

## Run a test under a bad network

Impair an interface of the host inside the test. When the block ends, otto puts back what the
interface had before, also when the test fails:

```python
async def test_download_survives_loss(dut) -> None:
    async with dut.impaired(loss="2%", interface="eth1", expire=300):
        result = await dut.run("./download-and-check", timeout=120)
    result.raise_for_status()
```

`expire` is for the case that otto cannot do that: it is killed inside the block, or the test is
cancelled and putting back takes longer than 10 seconds. Then the host clears the impairment
itself, 300 seconds after the block began. The host has to be marked `netem_capable` in `lab.json`. What else can be
impaired, and what happens to an impairment that was there before, is in
[Impair for the length of a block](../cli/host/capabilities/impairments.md#impair-for-the-length-of-a-block).
To impair a link by its name, in both directions unless you choose one, use
[`impaired_link`](../extend/network-api.md#the-link-python-api).

## Timeout and retry markers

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
declared in [Writing tests](writing-tests.md#options). Every marker otto adds,
and where your own are declared, is in
[Markers](../cli/test/index.md#markers).

## Monitoring from a test

Request the `monitor` fixture and start it around a workload to capture
metrics from the hosts it names. It collects and serves no dashboard: archive
with `db_path=` and review the file with `otto monitor <file>.db`, or watch a
lab live with `otto monitor --live`.

`monitor.start` refuses a host it cannot sample (an embedded host, say), so on
a mixed lab narrow the walk first, as in the by-kind recipe on
{doc}`selecting-hosts`.

```python
from otto.lab import all_hosts, get_host


async def test_performance_under_load(monitor) -> None:
    hosts = list(all_hosts(filter=lambda h: h.id.startswith("server")))
    hosts.append(get_host("gateway1"))  # plus one device named outright
    await monitor.start(hosts=hosts)  # collection only: no dashboard, no URL

    await monitor.event("load started", color="#2ca02c")
    # ... run workload ...
    await monitor.event("load complete", color="#d62728")

    await monitor.stop()
    assert monitor.results()  # "host/metric" -> [(timestamp, value), ...]
```

- **Stopping is automatic.** If a test started the monitor, the fixture
  stops it when the test ends, even when the test fails, so
  a `db_path=` archive gets its end time. Call
  `monitor.stop()` yourself only to stop earlier.
- **The data outlives the stop.** `monitor.results()` and `monitor.events()`
  still read what was collected after `stop()`.
- **Events** appear as vertical markers on the dashboard timeline, making it
  easy to correlate metric spikes with specific test actions. `label` can't
  be blank, `color` must be a hex string, `#rrggbb` or the short `#rgb`
  (stored as lowercase `#rrggbb`), and `dash` must be one of the six styles
  the dashboard's event editor offers. A CSS color name such as `"red"`
  raises. `monitor.event` validates all three immediately and raises rather
  than persisting an unrenderable event. Under `otto test --monitor`, an
  event from a test that started no monitor of its own lands on the run's
  timeline instead.

{class}`~otto.suite.monitor_fixture.MonitorHandle` documents every
parameter of `start`.

## Per-test artifact directories

Request `test_dir` for a directory that is this test's own (parametrized
tests get unique names) and `module_dir` for the one every test in the file
shares:

```python
async def test_capture_logs(dut, test_dir) -> None:
    # test_dir is <run dir>/test_device/test_capture_logs/
    result = (await dut.run("show log")).only
    (test_dir / "device.log").write_text(result.output)
```

Both are created when first requested, like `tmp_path`; a test that never
names them leaves nothing behind. What `<run dir>` is, and where they sit in a class, in a nested
test directory, in a repeating run and in a run across several projects, are in
[Where a run's files go](../cli/test/index.md#where-a-runs-files-go).

## Docker from instructions and tests

The CLI is a thin wrapper around `otto.docker`. {term}`Project instructions <project instruction>` and
tests import the same library directly:

```python
from otto.docker import deployed


@instruction()
async def smoke():
    async with deployed("integration", own=True, build=True) as stack:
        api = stack.hosts["api"]
        await api.run(["./run-tests"])
```

`build=True` is there because, like `otto docker compose up`, `deployed` builds
nothing by default; leave it out when the images are already on the host.

{func}`~otto.docker.deployment.deployed` is the recommended scope. It deploys
a **use-case** — the same named, cross-project deployment `otto docker compose up` brings
up, with the same provider competition and parent — and hands back a
{class}`~otto.docker.deployment.UseCaseStack`: `hosts` (service -> container
host, flattened), `by_host`, the final `env` mapping, and the selection
report. On exit it tears the stack down, unless it found the stack already
running, in which case nested users share without yanking it from peers.
Ownership is stack-level and all-or-nothing.

`--parent`, `--provide`, `--env` and service narrowing are all keyword arguments
here (`parent=`, `provide=`, `env=`, `services=`); see
{doc}`../cli/docker/use-cases` for what each one does and
{mod}`otto.docker.deployment` for the signatures.

The per-project primitives stay public and supported —
{func}`~otto.docker.compose.composed`, `compose_up`, `compose_down`,
`build_images`. `composed(project=project, lab=lab, own=True)` scopes **one project's** compose
files with the same sharing contract, and shares `deploy`'s compose primitives;
reach for it when you genuinely want a single project's stack rather than a
use-case.

### Deploy a use-case for a test run

otto never starts a container because you used it
({ref}`docker-start-first`), so start the stack before anything touches its
containers. `integration` below is a use-case declared in `[[docker.use_cases]]`,
as {doc}`../cli/docker/first-deploy` declares `demo`. From the shell, deploy it:

```text
otto docker compose up --build integration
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

`deploy` leaves the stack running when the run ends; use
{func}`~otto.docker.deployment.deployed` instead to tear it down again (see
[above](#docker-from-instructions-and-tests)). A project whose compose files are not part of
a use-case starts its own stack with {func}`~otto.docker.compose.compose_up`.
