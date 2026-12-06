# An empty host walk yields nothing (#1617)

Approved by Chris 2026-12-06. Short design (small change).

## Intent

A host walk (`all_hosts`, `do_for_all_hosts`, `run_on_all_hosts` and every
other spelling) gives back whatever matches what was asked, and nothing more.
"No host meets this condition right now" is a normal outcome in code that
loops over hosts, so the loop simply does not run:

```python
for host in ctx.all_hosts(filter=lambda h: h.os_type == "busybox"):
    await host.run("...")
```

Whether an empty selection is wrong depends on the caller's context, so
refusing it is the caller's decision, not a global exception in the walk.
This reverses D6's "a silently empty sweep is the one failure worse than a
crash" for the library walk; it still holds where a person typed the
selection.

## Goals

- A walk whose pattern, membership flags (`include_containers`,
  `include_local`) or `filter` select nothing yields nothing;
  `do_for_all_hosts` / `run_on_all_hosts` return an empty mapping.
- A caller can still ask the walk to refuse an empty selection, without
  turning the walk into a list to measure it.
- The places where a person typed the selection keep today's refusal and
  wording.

## Non-goals

- `ProjectScopeError` (a `[project]` scope that admits nothing) is a
  lab-configuration error, not a selection result: unchanged.
- Project instructions (install, status, cleanup, …) already handle an empty
  fleet themselves (`empty_scope_refusal`): untouched.
- `EmptySelectionError` is not deprecated: it stays public, raised on request.

## Approaches

- **A. Opt-in flag on the walk (chosen).** `all_hosts` takes
  `allow_empty: bool = True`. With `allow_empty=False`, the walk raises
  `EmptySelectionError` with today's three messages, before its first yield.
  The explanation of *why* the selection is empty (regex, flags, filter)
  stays in the walk, the one place that knows it, and callers need not list
  the walk to check its length. Each refusing caller catches the error and
  raises its own context's exception.
- B. A separate "select or refuse" helper that lists the walk and diagnoses
  emptiness afterwards: rejected, every caller would materialise the walk,
  and the diagnosis would be a second reading of the selection.
- C. Each caller checks `if not hosts:` and raises its own error: rejected,
  loses the three explanations or restates them at every site.

Name: `allow_empty=True` by default (maintainer's choice, 2026-12-06). It
was first `refuse_empty=False`, chosen over `strict` (which reads as
"strict pattern matching"); a positive boolean reads more intuitively
than a negative one.

## Design

1. **The walk** (`OttoContext.all_hosts`, `src/otto/run_context.py`):
   `allow_empty: bool = True` joins `WALK_SELECTION`, so every walk spelling
   forwards it unchanged. `allow_empty=True` (default): the three
   `EmptySelectionError` raises do not happen; with a `filter`, hosts stream
   one at a time (no up-front judging). `allow_empty=False`: the behaviour
   before this change exactly, including judging every filter candidate
   before the first yield, so a refused sweep never half-runs.
2. **Callers that refuse** pass `allow_empty=False` and keep their wording:
   - coverage `[coverage].hosts`: `clean_coverage`, `get_coverage`,
     `detect_for_lab` (and so `otto test`'s coverage decision), `ctx.cov`;
   - `otto monitor --hosts` and pytest's `--monitor-hosts`
     (`select_monitor_hosts`).
   Each keeps catching `EmptySelectionError` and raising its own error
   (`NoCoverageHostsError`, the monitor CLI failure, `pytest.exit` usage
   error, the `ctx.cov` warning). A test pins each refusal.
3. **Docs**: the walk docstrings (`run_context.py`, `fleet.py`),
   `EmptySelectionError`'s docstring (D6 wording), `otto.lab`'s summary and
   the guide pages that teach `filter=` say an empty selection is an empty
   loop and `allow_empty=False` refuses it.
4. **Breaking (`!`)**: library code that relied on the walk raising now gets
   an empty loop; upgrade note: pass `allow_empty=False`.

## Left to the builder

The exact docs pages touched, and whether `fleet.py`'s module-level
wrappers need a docstring example of the flag.
