# Product install order: waves by `install_order` (#1612)

Status: approved by Chris, 2026-12-04. **Chris** marks the maintainer's rulings
(conversation of 2026-12-04); **call** marks the author's. Astra (Codex) and
Fable reviewed the draft in two rounds; their agreed findings are folded in.

## Intent

A project shapes how its products install from settings alone, with no custom
install code. Each product carries an integer `install_order`. Products with
the same order form a *wave*; waves run from the lowest order to the highest,
and a wave finishes on every host before the next one starts anywhere.

- Nothing set: every product is order 0, one wave.
- One product at 0, two at 1: the first installs alone, then the other two.

## How it works today

- `Host.install` (src/otto/host/host.py ~4050): probes every owned product
  (`_not_installed`, "THE ONE install-skip decision"), stages the pending ones
  (`_stage_each`), installs them one by one in declaration order, stopping at
  the first failure. `Host.uninstall` (~4080): product logs, then every
  product in declaration order (best-effort for returned failures; a raised
  exception escapes the loop), then debug logs.
- `ProjectActions.install` (src/otto/project/actions.py ~606): every fleet
  host runs its whole `Host.install` concurrently (`do_for_all_hosts`,
  dispatching to the host's own method, ~391-441). Hosts are independent: one
  host's failure does not stop another. `host_phases` splits the fleet BY
  HOST: hosts carrying a `creates_hosts` product (a compose stack) install
  first; the fleet is listed again; the rest install. Uninstall/cleanup walk
  the phases in reverse; cleanup over an overridden project `uninstall` is
  unphased (~124-130, ~743-754).
- `--ensure` / `ensure("installed")` (src/otto/project/orchestrator.py
  ~1804, src/otto/suite/markers.py) read lab-wide status first, and may
  uninstall a partial lab before installing.
- Projects run one after another in dependency order (`walk="forward"`).
- The guide promises: "On one host, products install and uninstall in
  declaration order, so put first a product that another's install needs."
- Command sessions: `Host.run` uses the host's shared default session and is
  documented as not concurrency-safe (host.py ~1196); the line turn lock is a
  no-op except on single-line (console/embedded) hosts (~3778-3805).

## Goals

1. **The key.** `install_order`: an integer, default 0, any value (negative
   allowed, **call**). Strict: a bool or non-integer is refused at lab load.
   An instance value with a class-level default: a Python product class may
   set a default; an explicit settings value overrides it; omission keeps it.
   Read at the common declared-entry construction boundary (declared.py
   ~511), not parsed per kind, so stock kinds, custom classes, `register_*`
   and provider-created products all get it; product-only (dev tools do not
   take it). In `otto schema export` and the product reference page.
2. **Waves span the project (Chris).** Every order-N product on every host of
   a phase has finished before any order-(N+1) product starts on any host of
   that phase.
3. **One host: one at a time (Chris, 2026-12-04, option 1).** Within a wave,
   a host installs its products of that wave one after another, in
   declaration order; all hosts run the wave concurrently. Products on one
   host never run concurrently: `Host.run`'s shared session is not safe for
   it. Concurrency on one host is not planned (#1614, closed).
4. **Breaking (Chris, option A, narrowed by 3).** Commit is `!`. What changes
   for a project that sets nothing: with several orders, cross-host
   barriers appear. A host's install failure does not stop the other hosts
   by default (goal 6, `halt_install_on_failure`), so a project that sets
   nothing installs as today, failures included.
   The guide's "put first" sentence becomes: declaration order orders
   products of the same wave on one host; `install_order` orders waves.
   Upgrade note says both, and the uninstall change (goal 7).
5. **Three or more layers, each concurrent across hosts (Chris,
   2026-12-04).** Each phase runs as layers, one after another:
   1. **Probe layer:** every host of the phase checks, concurrently with the
      other hosts, which of its products are installed (the one skip
      helper), regardless of their orders.
   2. **Staging layer:** every pending product of every order is staged,
      every host concurrently.
   3. **Install waves:** one wave at a time, lowest order first, every host
      concurrently.
   So a phase is at least three concurrent layers. Each layer finishes on
   every host before the next starts. A host whose probe or staging fails
   drops out of the layers; the other hosts carry on (goal 6). Inside one
   host, a layer's
   products run one at a time in declaration order (the session rule of
   goal 3: checks and staging run commands through the same shared session
   as installs). Consequence, documented: a product's probe and staging must
   not depend on what a lower-order product installs; only `install` hooks
   are ordered by `install_order`. Per phase, because the stack phase creates
   the hosts the next phase probes and stages. A compose stack stages inside
   its `install`, and a commandless shell product's staging is its install;
   the docs say ordering covers `install` hooks.
6. **Failure: a failed host drops out of the layers (Chris, 2026-12-04;
   replaces "a probe or staging failure anywhere stops the phase").**
   - *Check layer:* a host whose check raises (a stopped container, an
     unreachable host) drops out with that Error, and holds back no later
     wave, even when it carried a lower order.
     The other hosts carry on to the stage layer.
   - *Stage layer:* a host whose staging fails drops out with that Error.
     The other hosts carry on to the install waves.
   - *Install waves:* on a host, install stops at that host's first failure,
     since a later product (of this wave or a later one) may need it: the
     host drops out. The rest of a running wave always finishes on the
     other hosts (drained, not cancelled). What happens next is the
     project's `halt_install_on_failure` setting (Chris, 2026-12-04):
     - `false`, the default: the other hosts carry on through every later
       wave. One host's failure stops only that host, as in 0.20.0.
     - `true`: if any host failed during an install wave, no later wave
       starts, and the hosts left are reported Skipped.
     Check and stage failures never stop later waves for the other hosts,
     whatever the setting. A failed stack phase (goal 8) still stops the
     rest phase whatever the setting: the stack creates hosts the rest
     may need (Chris, 2026-12-04).
   - `halt_install_on_failure` is a top-level boolean key in the project's
     `.otto/settings.toml` (strict bool, default `false`). It is read by
     the project walk (`otto run install`, `--ensure`, the `ensure`
     markers); `otto host <id> install` runs one host, where the setting
     changes nothing. Uninstall and cleanup are best-effort and ignore it.
   - `stage_only` stops after the stage layer.
   - An exception in one product is captured as that product's failure and
     does not cancel others.
   - The first failure is chosen deterministically, as `_reduce_results`
     does today: fleet order across hosts, declaration order within a host;
     command results are kept whole.
   Why: a project that sets no `install_order` behaves as in 0.20.0, where
   hosts were independent; one stopped container or unreachable host does
   not block the rest of the lab. Uninstall is best-effort already (goal 7).
7. **Uninstall (call).** Waves in reverse, highest first; within a wave and a
   host, products in reverse declaration order (the exact mirror of install).
   Best-effort: every wave runs after a failure, and a raised product
   exception is captured and noted, not escaping. Product logs: each phase
   collects every host's product logs once, before its first teardown wave;
   debug logs stay where they are (host verb end; orchestrator's sweep for
   the project walk). Cleanup's product step follows the same order; its
   unphased branch for an overridden project `uninstall` is kept.
8. **The stack rule stays first (Chris).** Phases partition hosts as today.
   Each phase runs its own waves; the fleet is listed again between phases.
   Orders compare only within a phase: `install_order` cannot put a product
   ahead of a stack's phase, and an ordinary product on a stack host installs
   in the stack's phase by its own order. Teardown: the rest's waves in
   reverse, then the stack phase's. Rename `HostPhases.install_order()` (it
   clashes with the key).
9. **One runner, one decision.** One wave runner over owner-scoped
   `(host, products)` work: probe layer, staging layer, install waves, finalise once; it
   owns grouping, barriers, failure selection and the preview's grouping.
   `Host.install` / `Host.uninstall` call it with one host; `ProjectActions`
   calls it with each phase's hosts; the previews read the same grouping.
   Per-host steps stay host methods (the skip probe, staging, one product's
   install / uninstall), so a host class can still specialise a step. The
   per-product steps are public, `BaseHost.install_product` and
   `BaseHost.uninstall_product` (Chris, 2026-12-04): they are the seam a
   custom host class specialises.
10. **Whole-verb overrides (call, both reviewers).** A host whose class
    replaces `install` or `uninstall` (detected with `runs_stock`, host.py
    ~5295, which covers instance replacements) cannot be split into waves.
    When its phase has more than one distinct `install_order`, the project
    walk refuses before any side effect, naming the host and pointing at the
    narrow hooks. With one order it runs whole, as today. A project
    `install` override calling `super()` gets the whole default phased walk
    once. Direct calls of an override stay its author's code. This reverses
    the dispatch comment (actions.py ~391-413) and the docs say so.
11. **Entries.** Covered by the runner: `otto run install` / `uninstall` /
    `cleanup`, `otto host <id> install` / `uninstall` / `cleanup`, library
    `await host.install()` / `uninstall()`, `stage_only=True` (stages pending
    products of every wave, installs nothing), `Host.stage()` (all products,
    unchanged), `--ensure` and `ensure("installed"/"uninstalled")` with both
    recovery settings (lab-wide status first, then the walk). Probes that
    `--ensure` runs before anything installs must tolerate an absent
    lower-order prerequisite (documented).
12. **Preview (call).** `--dry-run` shows phases, and waves inside them, with
    each host's products per wave. A single-wave project shows its one wave
    too (the concurrency contract changed, so the preview says so). The
    unknown-state and "override not previewed" gaps are kept.

## The concurrency rule (Chris, 2026-12-04)

Concurrency is across hosts only. On one host, every layer (check, stage,
each install wave, uninstall) runs that host's products one after another;
no two operations ever share a session concurrently. Serialising on a host is
how safety is bought; the host accesses themselves always run concurrently.

## Non-goals

- Concurrent products on one host (Chris: not planned, #1614 closed).
- Dependencies between named products (`after = ["db"]`).
- Ordering dev tools or toolchain tools.
- Folding the stack phase into the waves.
- Changing project-to-project order.

## Anti-goals

- Two places that decide order or failure selection.
- An override silently run in a way that breaks the barrier.
- A flag to get the old behaviour back.

## Approaches considered

- **A. Full concurrency inside a wave (Chris), narrowed** to one-at-a-time on
  one host after the reviews showed `Host.run` is not concurrency-safe.
- **B. Declaration order kept, no `!`.** Rejected: order decided in two
  places; cross-host failure stop is new either way.
- **Stack as a wave member.** Rejected by Chris; stack-first stays.
- **Opaque override run in wave 0.** Rejected: it could install order 10
  before another host's order 1.
- **New order keyword on `Host.install`.** Rejected: breaks override
  signatures and runs an override once per wave.

## Tests the plan must have

- Chris's example across two hosts: the order-0 product finished before
  either order-1 product started, and the two order-1 products (on two
  hosts) overlap. On one host: same-wave products run one at a time in
  declaration order.
- A failure in wave 0 on host A: host B's wave-0 sibling still finishes;
  by default host B's wave-1 product installs and host A's does not; with
  `halt_install_on_failure = true` no wave-1 product starts anywhere and
  the hosts left are Skipped; either way the selected failure is
  deterministic. The key: default false, strict bool, read per project.
- A raised exception in one product is that product's failure; siblings run.
- Uninstall reverses (waves and in-wave order); logs once per phase before
  the first teardown wave; best-effort after failures.
- Layers: every host's probes finish before any staging starts, every staging before the first install wave; probes and staging overlap across hosts; a host whose probe or staging fails drops out, and the other hosts install every wave (Chris, 2026-12-04).
- Stack phase first, its own waves, fleet listed again.
- Whole-verb override: refused with several orders, before side effects; run
  whole with one order.
- `--ensure` both recovery settings; `stage_only`; previews show waves.
- Key: default, class default, settings override, negative, bool refused,
  provider-created product, schema export, API snapshot.

## Docs

- configuration/declared-products-tools.md: the key.
- setup/defining-products-and-tools.md: waves, Chris's 0/1/1 example, the
  replaced "put first" sentence, stack-first, the whole-override rule.
- The teardown recipe, `--ensure` / `--recover-partial` text, customizing
  project instructions (super()), release notes / upgrade note for `!`.
- A findability task: "install one product before another".
