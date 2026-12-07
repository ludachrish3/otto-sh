# Parse a command's output

*How-to guide.*

Turn what a command prints into typed Python objects with `parse=`, on `run`,
`exec`, a named session's `run` and an application shell's `cmd`. To read the
other fields a result carries, see {ref}`command-result-fields`.

The result keeps the text in `output` and puts the objects in `parsed`. You
describe the objects once, as a **`Parsed` model**: a class with a compiled
regular expression whose named groups fill the fields of the same names,
converted to the field types.

## Parse one object

Write a {class}`~otto.host.app_shell.Parsed` subclass with a `pattern` and one
typed field for each named group, pass the class as `parse=`, and read the
object from the result's `parsed`. `run` returns one result for each command it
ran, and `.only` is the result of the one command here:

```{doctest}
>>> import re
>>> from asyncio import run
>>> from otto import Parsed
>>> from otto.host import LocalHost
>>> class Row(Parsed):
...     pattern = re.compile(r"(?m)^(?P<id>\d+) (?P<name>\w+)$")
...     id: int
...     name: str
>>> async def one_row():
...     host = LocalHost()
...     try:
...         result = (await host.run("echo '1 ann'", parse=Row)).only
...         return result.parsed, result.output
...     finally:
...         await host.close()
>>> run(one_row())
(Row(id=1, name='ann'), '1 ann')
```

A model takes the first match in the output. The group `id` became the integer
`1` because the field is typed `int`.

## Parse every row of a table

Pass `list[Row]` to get one object for each match. Text the pattern does not
match, such as a header line or a row in another form, is left out of the list
without an error, so write the pattern to fit every row you want. Output with
no match at all gives an empty list, which is a valid answer and not a
failure:

```{doctest}
>>> async def all_rows():
...     host = LocalHost()
...     try:
...         rows = (await host.run("printf '1 ann\\n2 bob\\n'", parse=list[Row])).only
...         empty = (await host.run("true", parse=list[Row])).only
...         return rows.parsed, empty.parsed, empty.is_ok
...     finally:
...         await host.close()
>>> run(all_rows())
([Row(id=1, name='ann'), Row(id=2, name='bob')], [], True)
```

## Parse a table and its summary together

A field typed as another `Parsed` model, or a list of one, is parsed from the
text its group captured. That lets a table and the summary line after it come
back as one object:

```{doctest}
>>> class Iface(Parsed):
...     pattern = re.compile(r"(?m)^(?P<name>\w+)\s+(?P<mtu>\d+)$")
...     name: str
...     mtu: int
>>> class IfaceTable(Parsed):
...     pattern = re.compile(r"(?ms)(?P<rows>.*?)^total (?P<count>\d+)$")
...     rows: list[Iface]
...     count: int
>>> async def table():
...     host = LocalHost()
...     try:
...         result = await host.exec(
...             "printf 'eth0 1500\\nlo 65536\\ntotal 2\\n'", parse=IfaceTable
...         )
...         return result.parsed
...     finally:
...         await host.close()
>>> run(table())
IfaceTable(rows=[Iface(name='eth0', mtu=1500), Iface(name='lo', mtu=65536)], count=2)
```

## Parse with a plain function

Any other callable is called with the output text, and what it returns becomes
`parsed`. An exception it raises counts as a mismatch
([below](#when-the-output-does-not-match)):

```{doctest}
>>> async def a_number():
...     host = LocalHost()
...     try:
...         return (await host.exec("echo 42", parse=int)).parsed
...     finally:
...         await host.close()
>>> run(a_number())
42
```

`exec` returns one result, so there is no `.only` to read. A function suits
output that is not line-shaped, such as JSON: `parse=json.loads`.

## Give each command its own parser

When one call runs several commands, give each command its own spec with
{class}`~otto.host.ShellCommand`. A command's `parse` wins over the call's
`parse=`, and a command with neither has `parsed` set to `None`. The
`Results` lists each field in the order of the commands:

```{doctest}
>>> from otto.host import ShellCommand
>>> async def per_command():
...     host = LocalHost()
...     try:
...         results = await host.run(
...             [ShellCommand(cmd="echo '1 ann'", parse=Row), "echo done"]
...         )
...         return results.parsed, results.output
...     finally:
...         await host.close()
>>> run(per_command())
([Row(id=1, name='ann'), None], ['1 ann', 'done'])
```

## When the output does not match

Output that a model does not match, or that a function raises on, makes the
result `Failed`. Its `parsed` is `None`, its `output` keeps the text, and its
`msg` says what did not match, unless the command had already failed with a
message of its own. `raise_for_status()` turns that into an exception, and
returns the result when it is ok:

```{doctest}
>>> async def no_match():
...     host = LocalHost()
...     try:
...         result = (await host.run("echo nope", parse=Row)).only
...         result.raise_for_status()
...     finally:
...         await host.close()
>>> run(no_match())
Traceback (most recent call last):
...
otto.result.HostCommandError: 'echo nope' failed: Row: no match for pattern ...
```

A command that fails is parsed all the same, since many commands print their
answer and then exit with a non-zero status. Its result stays `Failed` either
way:

```{doctest}
>>> async def failed_command():
...     host = LocalHost()
...     try:
...         result = (await host.run("echo '3 cy'; false", parse=Row)).only
...         return result.status, result.retcode, result.parsed
...     finally:
...         await host.close()
>>> run(failed_command())
(<Status.Failed: 1>, 1, Row(id=3, name='cy'))
```

A command that timed out, or that never ran, is not parsed: its output is not
the command's answer, so its `parsed` is `None` and its status stays what it
was. Under a dry run no command runs at all, and reading a result's `output`
or `parsed` raises ({doc}`dry-run-contract`).

## Parse an application's answers

An application shell's `cmd()` takes the same `parse=` and returns a
{class}`~otto.result.ShellResult` with the same `output` and `parsed`:

```python
version = await py.cmd("import sys; print(sys.version_info[0])", parse=int)
assert version.parsed == 3
```

{doc}`drive-an-application` shows the whole example.

## On your own host class

A host class that replaces `run` or `exec` gets parsing only when its override
accepts `parse` and passes it on to `super()`. Until it does, a call that
passes `parse=` raises `TypeError`, and every other call works as before.

A session class that builds its own {class}`~otto.result.CommandResult` is
judged by the return code: a result with return code `-1` is taken as a
command that never ran, so it is not parsed. The full rule is in
{ref}`the results reference <command-ran-to-its-end>`.

## Related

- {doc}`sessions` and {doc}`drive-an-application`: named sessions and
  application shells, whose `run` and `cmd` take the same `parse=`.
- {ref}`command-result-fields`: `output`, `parsed` and `raise_for_status()` on
  every result.
