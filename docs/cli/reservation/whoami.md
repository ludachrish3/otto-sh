# otto reservation whoami

*Reference.*

Print who otto checks reservations as, where that identity came from, and
which backend it checks against. To change that identity, see
{doc}`identity`.

```bash
otto reservation whoami
```

The source is `--holder` or `$USER`; the lab named on the command line, if
any, is printed too. Needs no lab at all — identity and backend come from project settings —
and never contacts a host.

`whoami` is **lab-free**: it takes no `--lab`, loads no lab data, and is the
fastest way to confirm which backend a project is actually configured against.
