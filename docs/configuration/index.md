# Configuration

How a project is configured: its settings file, its lab files and where its
hosts come from. To set up a new project step by step, see
{doc}`../setup/index`.

A project is configured in two files, and `otto init` scaffolds both:

`.otto/settings.toml`
: At the repository root, it says what the project is: its code and tests,
  its products, its coverage, and where its labs come from ({doc}`settings`).

`lab.json`
: It says what the lab is: its hosts, links and monitoring
  ({doc}`lab-config`, one page per area).

Everything else here refines one of those two. Hosts can take their machine
facts from an inventory instead of the lab file ({doc}`inventory`), or be
rendered by a template ({doc}`lab/templating`), and when several layers state
the same value, {doc}`precedence` says which one wins.

## Find the page you need

| You want to | Read |
| --- | --- |
| Set otto up for a team, once | {doc}`team-setup` |
| Read hosts' addresses and credentials from NetBox or a JSON inventory | {doc}`adopting-an-inventory`, then {doc}`inventory` |
| Stop CI jobs failing on a changed SSH host key | {doc}`host-keys-in-ci` |
| Look up a key in `settings.toml` or `~/.otto/settings.toml` | {doc}`settings` |
| Look up a field of a host entry in `lab.json` | {doc}`lab-config` |
| Tune SSH, Telnet, console or transfer options for a host | {doc}`host-options` |
| Give a family of hosts shared defaults with `os_type` | {doc}`os-profiles` |
| Declare the products and tools otto installs on hosts | {doc}`declared-products-tools` |
| Read hosts from several lab repositories, or your own backend | {doc}`host-sources` |
| Know whether a flag, an environment variable or a settings file wins | {doc}`precedence` |

```{toctree}
:caption: How-to guides

team-setup
adopting-an-inventory
host-keys-in-ci
```

```{toctree}
:caption: Reference

settings
lab-config
host-options
os-profiles
declared-products-tools
host-sources
inventory
precedence
```
