(teardown-recipe)=

# Taking a lab down

*How-to guide.*

Take a lab down in order: products, dev tools, compose stacks, then everything
else. For what each of those commands does on its own, see {doc}`defaults`.

What `cleanup` leaves behind is in {ref}`cleanup-leaves`.

In step 1, products come off in the reverse of the order they install
in: the highest `install_order` first, and on one host the last-declared
product first ({ref}`install-waves`).

1. `otto --lab my_lab run uninstall` takes every project's products off and
   leaves their coverage data ({ref}`the coverage lifecycle <cov-dir-lifecycle>`).
2. `otto --lab my_lab run uninstall-tools` takes their dev tools off.
3. `otto --lab my_lab docker compose down <use-case>`, for each use-case you
   brought up with `otto docker compose up` ({doc}`../docker/compose/down`).
   `cleanup` never takes such a stack down, so this comes before it. A stack
   declared as a `docker_compose` product needs no step here: `uninstall`
   and `cleanup` take it down themselves ({ref}`stacks-that-are-products`). Steps 1 and 2 come before this one, while
   the products and tools on the stack's containers can still be reached.
4. `otto --lab my_lab run cleanup` removes the rest: the coverage counters, the
   staged files, the toolchain tools, the docker staging, impairments and tunnels.

Without a compose stack, step 4 alone does all of this, since `cleanup` also
takes the products and dev tools off. Steps 1 and 2 matter only because step 3
makes a container's products unreachable.

On a lab you share, run step 4 as:

```bash
otto --lab my_lab run cleanup --no-reset-impairments --no-remove-tunnels
```

The impairment reset and the tunnel removal reach every impairment and tunnel
in the lab, other people's
included. The toolchain tools come off either way.

After step 3, `cleanup` prints `skipped: cleanup declined in project '…':
host '…': container not running` for each container host it passes over. The
container is gone, so there is nothing of it to remove, and `cleanup` exits 0.
What is still on the hosts after step 4 is in {ref}`cleanup-leaves`.
