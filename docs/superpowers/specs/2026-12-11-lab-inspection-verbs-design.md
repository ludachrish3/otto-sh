# Lab inspection moves under `otto lab` (#1982)

**Status:** r4, awaiting approval, 2026-12-11. Issue #1982, milestone 0.24.0. A breaking change, accepted as one. r2 folded in the round-1 reviews by Astra and Fable; r3 folds in their cross-review, in which they had no disagreements with each other.

## Intent

Today you inspect a lab through root flags:
- `otto -l L --show-lab` and `--lab-depth`;
- `--list-hosts`, which `otto -l L host --list-hosts` copies;
- `--list-labs`.

Each of these is a command spelled as a flag, not a global setting. They belong with the other lab-inspection verbs in `otto lab`, which already holds `render` and `explain`, reads only, and touches no host.

Chris also wants to see how otto gets to each host: from this machine, through every connection it opens, to the host.

## Goals

- `otto lab list` lists the labs, grouped by project. It replaces `--list-labs`.
- `otto lab show [LAB] [--depth N]` draws the lab tree, and replaces `--show-lab` and `--lab-depth`.
  - `--list-hosts`, in both places, folds into `show --depth 1`, which shows host ids and kinds.
  - Chris: `--list-hosts` is for reading, not for scripts.
- `otto lab show [LAB] --graph` draws the reach graph. This is the stretch goal.
- `otto host <id> describe [--depth N]` shows one host's details: the same block `show` draws for that host, on its own. It is a host method, `BaseHost.describe()`, exposed as a verb.
- The root `--list-labs`, `--show-lab`, `--lab-depth` and `--list-hosts` options, and `otto host --list-hosts`, are removed. They are not aliased.
- The user docs for `otto lab list` and `otto lab show` show real output:
  - `list`;
  - `show` at depth 1 and depth 2, side by side, so a reader sees what depth opens and closes;
  - `show --graph` on a lab with a multi-hop host and a container.

  The examples are captured from a real run at docs build time by `scripts/capture_docs_termynal.py`, the mechanism that already captures `--help` and TAB output. They are never typed by hand. Each is captured against a committed example lab with:
  - a multi-hop host;
  - a console host;
  - a container.

  `show` contacts no host, so the capture is hostless and does not need the bed. That example lab is added for this purpose, unless a shipped example already has that shape.

## Non-goals

- `--list-products` and `--list-tools` stay root options.
- The graph does not draw declared `links` (the impairment links). They stay in `show`'s flat `a <-> b` list.
- `render` and `explain` keep their behaviour and their unscoped verdict.

## Anti-goals

- **A second decision about how otto reaches a host.** `RemoteHost.session_dials()` (`src/otto/host/remote_host.py`) already decides it:
  - the chain from otto outward;
  - console hosts, reached through their console server and that server's hops, not through their own `hop`;
  - hop cycles.

  The graph uses that decision. It never nests hosts under `hop` on its own.
- **A second lab loader, or a second lab-selection writer.**
- **A graph that hides a host.** There is no depth limit and no truncation, and a host whose path fails still appears.

## Approaches

- **Chosen: two `otto lab` verbs, `list` and `show`, with `--depth` and `--graph` as views of `show`.** This gives the fewest verbs, and every view reads one library answer.
- **Rejected: a separate `otto lab hosts` verb** that prints one id per line. It is only worth having for scripts.
- **Rejected: a separate `otto lab graph` verb.** It would show the same lab, from the same data, drawn another way.

## Design

### Chris's decisions

1. **`LAB` is optional.** Without it, `show` uses the lab that root `-l` / `OTTO_LAB` names. A composite `a+b` works as it does for `-l`. TAB completes `LAB` with root `-l`'s completer.
2. **`show --depth N`** keeps `--lab-depth`'s meaning: 1 = host ids and kinds; 2 = also address, transports, products and the links; 0 or no value = everything.
3. **`show --graph`** is a Rich tree, drawn in the same rounded panel as `show`:
   - labels are host ids, each with a `▶`;
   - every host is always shown, exactly once as the end of its own reach path; an intermediate hop on a second route may repeat, because the graph is a trie of the reach paths and never draws a route otto would not dial;
   - declared links are not drawn.
4. **`--graph` with `--depth`** is a usage error. `--depth` therefore defaults to `None`, so an explicit value can be detected.

### Settled after review (Astra and Fable agreed)

5. **What the graph draws.**
   - **One library reach function** computes each host's place. It is surfaced through `otto.labs.overview` as a field on `HostOverview`. The result is the host ids from otto outward, or a structured failure. The function is defined per kind of host:
     - **A `RemoteHost`:** the host ids of its `session_dials()`, then the host itself, appended only when the last dial is not already that host. An ssh or telnet host's dials already end with it. A `dial: ssh` console host's dials end at its console server, so it sits under that server.
     - **A container:** its parent's reach, then the container. `session_dials()` exists only on `RemoteHost`.
     - **The built-in local host:** empty. It is the root.
   - **A host with no hop** sits directly under the root.
6. **The root node is the built-in local host,** matched by identity, not by the spelling `local`. Its own containers sit beneath it, and the tree never shows `local` under `local`.
   - The loader skips the built-in host when an ordinary lab host already owns the id `local` (`src/otto/labs/loader.py`).
   - In that case the root is a synthetic origin, labelled `this machine`. The ordinary `local` host is a separate node beneath it.
7. **A host whose path cannot be resolved** still appears, directly under the root, with the reason in dim text.
   - The failure is structured: a kind (hop cycle, unknown hop, unknown parent, invalid console route) and the host ids involved.
   - The dial walk's own exceptions are built from that same record:
     - `ValueError` for a cycle;
     - `KeyError` for an unknown hop;
     - `ConsoleError` for a console route that names the host itself.
   - So the graph and a real dial say the same thing, and the graph never parses exception text.
   - Every failure kind has a test, including `ConsoleError`.
7a. **Only the lab's own hosts are drawn (Chris, 2026-12-11).** The graph never shows a host or hop outside the active lab and scope. A lab can sit in a much larger set of hosts, and drawing them would bury the lab.
    - A host's lab back-reference is the whole lab, so a hop outside the scope resolves without error.
    - The graph drops such hops from the path. The host sits under its nearest ancestor that is in the lab, which is often the root. A dim `(via hosts outside this lab)` notes the gap, with no ids.
    - Failure reasons are scope-aware too. A cycle or unknown-hop reason never names an id outside the lab. The library's own `KeyError` lists every available host, so it is not printed verbatim.
    - The rule is for the graph's nodes and reasons only. A host's own `address` detail in `show` and `describe` keeps `(via <hop>)` even when the hop is outside the lab (Chris, 2026-12-11). It states that host's setting, and hiding it would make the address misleading.
    - Tests use a scoped lab with an out-of-scope hop, an out-of-scope host in a cycle, and an unknown hop. Each asserts that no excluded id appears anywhere in the output.
8. **Scope:** `show` is scoped, as root `--show-lab` is today, and keeps `warn_empty_scope`. `render` and `explain` stay unscoped. The verdict is set where the scope is resolved (the registration or the shared scope resolver), so a leaf can differ from its group. It is never done by filtering in the renderer.
9. **Loading:** `show` loads the lab as `explain` does, with `ensure_lab_session`. The leaf preamble has already run the project and owner gates, so `ensure_inline_lab`'s copies of them are not repeated. There is no reservation check and no output directory. The lab backend is still built, as for `explain`.
10. **The positional `LAB` seam:**
    - The positional is reconciled during leaf parsing, before the preamble reads the selection. This is required because `RootOptions` is frozen in the root callback, and `scope_selection` and the preamble gates read the selection first.
    - One shared selection installer does this. It updates both `RootOptions.labs` and the root params that `scope_selection` reads, and invalidates the cached lab offer.
    - A test drives `otto -l L lab show` and `otto lab show L` through it, and asserts the same lab and the same scope.
11. **When the positional and `-l` disagree:**
    - The two are compared after both go through the existing selection parser, so whitespace, `+` and repeated `-l` are normalized. `-l a -l b` therefore equals the positional `a+b`.
    - It is a usage error, naming both, only when `-l` came from the command line (click's parameter source).
    - A positional overrides an `OTTO_LAB` default without complaint.
12. **`explain` keeps taking the lab from root `-l`.** Its positional is the host. The group's two conventions are stated in its help: verbs about a lab take the lab as a positional; verbs about a host take it from `-l`.

### `describe` (Chris, 2026-12-11)

13. **`describe()` returns a self-drawing record.**
    - **Where the code lives:** `otto.labs` depends on `otto.host`, never the other way round (`tach.toml`), and library code never imports `otto.cli`. So the per-host record, its sync builder and the block drawer move into `otto.host`, which already depends on `otto.console`.
      - The record is `HostOverview` and keeps its name.
      - The builder is `host_overview(host)`.
      - The drawer is `draw_host_block(record, depth)`.
      - `otto.labs.overview` and `otto.cli.show_lab` import these three. `overview.py`'s "the CLI owns presentation" contract is updated to say so.
    - **One builder:** `lab_overview` calls `host_overview` for each host, and `describe()` calls the same function. A host class that wants different details changes the builder's inputs (the fields it already reads), not `describe()`. The method's docstring says it is not an override point, so a custom class cannot change one view and leave the other stale.
    - **The method:** `async def describe(self, *, depth: int = 0) -> HostOverview`, on `BaseHost`, so every host kind has it. It is `@cli_exposed(output_dir=False, gate=False, dry_run_preview=True)`; see items 15 and 16.
    - **Reach is lab-view data.** A host alone knows only the whole lab, not the active scope, so `describe`'s record carries no reach. `lab_overview` fills reach in with the scope applied (item 7a).
    - **Drawing:** the record implements Rich's `__rich__`, which calls `draw_host_block` inside a rounded panel. `render_leaf_value` already passes a non-string value to Rich's `print`, and the host verbs' literal policy applies only to strings, so the CLI's rendering code does not change. A script gets typed fields, and `rich.print(d)` shows the CLI's panel.
    - **A new convention, documented:** `__rich__` is new in `src/otto`. The taught return contract is `CliReport`, which is plain text. The "Return values" section of `docs/extend/extending-cli` adds `__rich__` as the third case: a value that draws itself. It says why `describe` uses it: structured details read better as a panel than as text, and the value stays typed for scripts.
14. **`--depth` matches `show`:** the same default (0 = everything) and the same levels. 1 is the id and kind; 2 and above add address, transports and products.
    - Depth is a drawing setting. On the record it is `field(default=0, compare=False, repr=False)`, read only by `__rich__`. The data fields are always complete, so a library caller never gets a partial host, and two records for one host compare equal.
    - `show` never sets the record's depth; it passes its own depth to `draw_host_block`.
    - Both `--depth` options come from one shared `Opt` definition, with the same help and the `min=0` bound. `describe`'s signature uses it through the existing `Annotated[..., Opt]` metadata, so the synthesized option is not a bare int.
15. **`describe` contacts no host, so it takes no reservation check.** This reuses the existing per-leaf gate attribute (`GATE_ATTR`, read by `leaf_is_gated`); it is not a new rule.
    - `cli_exposed(gate=False)` sets the attribute, and `_synthesize_command` passes it along the way it passes `__cli_output_dir__`.
    - `otto host`'s own reservation checks (`_check_named_host_reservations`, and `gate.check_hosts` in `src/otto/cli/host.py`) consult the same `leaf_is_gated` decision.
    - A subclass override keeps the marker through `cli_exposed`'s normal inheritance.
16. **Dry run and `--probe`:**
    - `otto -n host X describe` prints the description. It contacts nothing, so a preview of it is the thing itself (`dry_run_preview=True`).
    - `--probe` with a verb marked `gate=False` is a usage error: "describe contacts no host; --probe has nothing to check". `--probe` would otherwise open connections that the verb promises not to make, and skip the reservation check while doing it.
17. **The docs** show captured `describe` output at depth 1 and at full depth, from the same example lab as `show`.
18. **The Python API:**
    - `Host.describe` joins the host protocol contract (`tests/unit/host/test_host_protocol_widening.py`).
    - The API golden is regenerated for the new method and the new `cli_exposed(gate=...)` parameter.
    - The `cli_exposed(gate=...)` parameter is additive. `Host.describe` is additive only for classes that subclass `BaseHost`. A structural implementer of the `Host` protocol that does not subclass `BaseHost` must add `describe`, or subclass `BaseHost`; the protocol is widened through `WIDENED`, as before, and the BREAKING CHANGE footer carries that migration line.

### Calls left to me, marked for Chris's review

- The `otto lab` group help changes to cover listing and showing labs.
- The missing-lab message changes, from "Error: Missing option '--lab' / '-l' … See otto --list-labs." (`invoke.py`) to wording that fits both `-l` and a positional, and points at `otto lab list`.

## Surfaces that change, beyond the CLI module

- **`scripts/check_docs_examples.py`** runs `otto --list-labs` and parses its output. It moves to `otto lab list` and is kept working.
- **First-run text:** `src/otto/init/next_steps.py` and `src/otto/init/doctor.py` print the old flags to new users.
- **Agent skill facts:** `scripts/agent_skills/facts.toml` (its `must_contain = "--list-hosts"` entries) and `src/otto/.agents/skills/*/SKILL.md`.
- **`README.md`, `web/`,** and every docs page that teaches the old flags.
- **Completion:**
  - the cached command tree (`src/otto/config/completion_tree.py`) gains a positional argument with a `+`-separated completer;
  - cold and warm TAB give the same answer, for a composite and under `-I`;
  - the old flags are gone from completion;
  - a cache written before the change refreshes.
- **Breaking-change record:** the CLI golden does not record flags, so `check-breaking` will not name them.
  - Explicit tests assert that each removed flag is an unknown option.
  - The commit carries a `BREAKING CHANGE:` footer with the old → new table.
- **Lost behaviours, named in the release notes:**
  - `--list-labs` was eager and answered even on an otherwise invalid line;
  - `--list-hosts` answered before any command;
  - `--show-lab` combined with `--list-products`;
  - `--depth 1` is a panel with a `links (N)` line, not a bare bullet list.
- **Docs findability:** a findability review is part of the docs work (docs/contributing.md).

## Constraints

- `otto --help` must not import the lab stack. `otto.cli.lab` keeps its function-local import discipline.
- No docs URL moves.

## Left to the builder

- Test layout, and the exact help strings.
- The name and module of the reach-path function, within the anti-goal: it is built on `session_dials()`, in the host or labs library, not in the CLI.
