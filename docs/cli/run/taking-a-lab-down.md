(teardown-recipe)=

# Taking a lab down

*How-to guide.*

Take a lab down in order: products, dev tools, compose stacks, then
everything else. For what each command does on its own, see {doc}`defaults`.

## Before you start

- Select the lab with `--lab` on every command below. The examples use
  `my_lab`.
- Preview any step with `--dry-run` (`-n`) first. Nothing is contacted:

  ```bash
  otto --lab my_lab --dry-run run cleanup
  ```

- If the lab has no compose stack you brought up with `otto docker compose up`,
  skip to step 4. `cleanup` alone takes the products and dev tools off too.

## Steps

1. Take every project's products off:

   ```bash
   otto --lab my_lab run uninstall
   ```

   Products come off in the reverse of the order they install in: the
   highest `install_order` first, and on one host the last-declared product
   first ({ref}`install-waves`). Coverage data stays
   ({ref}`the coverage lifecycle <cov-dir-lifecycle>`).

2. Take their dev tools off:

   ```bash
   otto --lab my_lab run uninstall-tools
   ```

3. Take down each compose stack you brought up, one use-case at a time
   ({doc}`../docker/compose/down`):

   ```bash
   otto --lab my_lab docker compose down <use-case>
   ```

   `cleanup` never takes such a stack down, so this step comes before it.
   Steps 1 and 2 come first, while the products and tools on the stack's
   containers can still be reached. A stack declared as a `docker_compose`
   product needs no step here: `uninstall` and `cleanup` take it down
   themselves ({ref}`stacks-that-are-products`).

4. Remove the rest: coverage counters, staged files, toolchain tools, docker
   staging, impairments and tunnels:

   ```bash
   otto --lab my_lab run cleanup
   ```

## On a lab you share

The impairment reset and the tunnel removal reach every impairment and tunnel
in the lab, other people's included. On a shared lab, run step 4 as:

```bash
otto --lab my_lab run cleanup --no-reset-impairments --no-remove-tunnels
```

The toolchain tools come off either way.

## Check the result

After step 3, `cleanup` prints a `skipped: cleanup declined in project …`
line that ends in `container not running` for each container host it passes
over. The container is gone, so there is nothing of it to remove, and
`cleanup` exits `0`.

To confirm the lab is empty and clean, ask `status` for both answers:

```bash
otto --lab my_lab run status --full
```

Look for `lab is clean` and `lab is uninstalled`, and an exit status of `1`
({ref}`run-status`). What stays on the hosts even then is in
{ref}`cleanup-leaves`.

## See also

- {doc}`defaults`: every flag of `uninstall`, `uninstall-tools` and `cleanup`.
- {doc}`../docker/compose/down`: taking a compose use-case down.
- {doc}`../dry-run`: previewing a lab command.
