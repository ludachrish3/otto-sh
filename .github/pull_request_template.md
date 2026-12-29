## Summary
<!-- One or two sentences describing what this PR does. -->

## Linked issue
Closes #

## Changes
<!-- Bullet list of what changed and why. -->

## Testing
<!-- Describe how this was tested. -->

## Checklist
- [ ] `make gate-tip` and `make gate-status` ran for this head, or the change reaches no bed lane that needs the lab VMs and GitHub posts `local-gate` once CI is green (docs/contributing.md, "Gating a branch before it lands")
- [ ] Branch is rebased on the latest `main`
- [ ] Commits follow the conventional commit format
- [ ] Commit subject reads as its changelog entry — `CHANGELOG.md` is generated from it, never hand-edited
- [ ] Version string not modified manually (maintainer bumps via `make release`)
