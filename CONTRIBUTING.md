# Contributing to otto-sh

Thanks for your interest in contributing! The full contributor guide —
development environment setup, test layout, documentation conventions, type
checking, and AI-assisted contribution policy — lives at
[docs/contributing.md](docs/contributing.md).

## TL;DR

The `Makefile` is the contract. Before opening a pull request, run:

```bash
make all
```

This runs the same pipeline CI runs: `clean-dist → typecheck → coverage →
docs → build`. If `make all` is green locally, CI should be green too.

A landing is gated before it merges: `make land` runs the local gate, pushes,
opens a draft pull request and posts the gate's status. To let a **draft** pull
request's hostless CI run while the gate does, use `make land-draft`, or push
with `GATE_DRAFT_PUSH=1 git push` and run `make gate-tip` and `make gate-status`
afterwards. Merging still needs the gate. See "Gating a branch before it lands"
and "CI beside the gate" in [docs/contributing.md](docs/contributing.md).

For a one-time setup on a fresh checkout:

```bash
make dev      # `uv sync` + install git hooks
```

See [docs/contributing.md](docs/contributing.md) for everything else.
