# Editor setup

*How-to guide.*

Set up VS Code, Neovim or snippets so your editor completes and checks otto's
hand-edited files. To generate the schema files themselves, see {doc}`export`.

otto can generate [JSON Schema](https://json-schema.org/) for the files you edit
by hand — `lab.json`, a project's `settings.toml`, your user settings file,
the reservations JSON, and a `json` inventory file — so your editor offers field autocomplete and flags typos.
`otto schema export` produces them from the otto you have installed, so they
match your version; there is nothing to download.

New projects get all of this automatically: `otto init` exports the schemas to
`.otto/schemas/`, stamps the scaffolded `settings.toml` (`#:schema` directive)
and `lab.json` (`$schema` key) so single files self-wire, writes
`.vscode/otto.code-snippets` ([Snippets](#snippets) below), and writes
`.vscode/settings.json` + `.vscode/extensions.json` when they don't already
exist (an existing file is never modified — add the associations below by
hand). The `otto init` doctor also flags stale schemas after an upgrade
([Upgrades and drift](export.md#upgrades-and-drift)). The
manual steps below are for existing projects or other editors, and use the
files {doc}`export` writes.

For an existing project, export the schemas from its root first:

```console
$ cd /work/acme
$ otto schema export
```

## VS Code

`lab.json`, the reservations JSON, a `json` inventory file and a `json` creds
file are covered by the built-in JSON language server. Add this to your
workspace's `.vscode/settings.json` (it is exactly what `otto init` writes):

```json
{
  "json.schemas": [
    { "fileMatch": ["**/lab.json"], "url": "./.otto/schemas/lab.schema.json" },
    { "fileMatch": ["**/reservations.json"], "url": "./.otto/schemas/reservations.schema.json" },
    { "fileMatch": ["**/inventory*.json"], "url": "./.otto/schemas/inventory.schema.json" },
    { "fileMatch": ["**/creds*.json"], "url": "./.otto/schemas/creds.schema.json" }
  ]
}
```

The inventory association covers a file kept inside the workspace. An
inventory shared across projects usually lives outside every project root (see
{doc}`../../configuration/inventory`), so add the same entry to whatever
workspace you edit it in.

For `settings.toml`, install the
[Even Better TOML](https://marketplace.visualstudio.com/items?itemName=tamasfe.even-better-toml)
extension and add:

```json
{
  "evenBetterToml.schema.associations": {
    ".*/settings\\.toml$": "./.otto/schemas/settings.schema.json"
  }
}
```

## Snippets

In VS Code, type a snippet's prefix in `lab.json`, such as `otto-lab`,
`otto-element` or `otto-unix-host`, and pick it from the completion list.
`otto init --schemas` writes (or refreshes) them beside the schemas, and VS
Code loads them on its own. Nest them the way the file does: `otto-element` inside `elements`,
then a host snippet at the cursor it leaves in `hosts`. Every prefix, and what
each inserts, is in {ref}`init-editor-snippets`.

## Neovim

With the JSON language server (`jsonls`, from `vscode-json-languageserver`) via
`nvim-lspconfig`:

```lua
require('lspconfig').jsonls.setup({
  settings = {
    json = {
      schemas = {
        { fileMatch = { 'lab.json' }, url = './.otto/schemas/lab.schema.json' },
        { fileMatch = { 'reservations.json' }, url = './.otto/schemas/reservations.schema.json' },
      },
    },
  },
})
```

For `settings.toml`, the [taplo](https://taplo.tamasfe.dev/) language server
honours schema directives. Either add a directive at the top of the file:

```toml
#:schema ./schemas/settings.schema.json
```

This path is relative to `.otto/settings.toml` itself, not the project root — so
`./schemas/` here means `.otto/schemas/`. (`otto init` stamps this line for
you.)

Or associate it in the taplo config (`.taplo.toml`):

```toml
[[rule]]
include = ["settings.toml"]
[rule.schema]
path = ".otto/schemas/settings.schema.json"
```

(editor-user-settings)=
## The user settings file

`~/.otto/settings.toml` has a schema of its own, `user-settings.schema.json`.
The VS Code `settings.toml` association above matches this file too, so give
it a directive, which takes precedence over any association. Export the schemas
beside it once:

```bash
otto schema export --out ~/.otto/schemas
```

Then put this line at the top of `~/.otto/settings.toml`:

```toml
#:schema ./schemas/user-settings.schema.json
```

As in a project, the path is relative to the settings file, so it names
`~/.otto/schemas/`. Your editor then completes `[inventory]`, `[creds]`,
`[[inventories]]`, `[cache]` and `[[lab.sources]]`, and flags a lab source
with no `name`, a `name` that is not lowercase letters, digits, `-` and `_`
(starting with a letter), or a table that belongs in a project's file. It does
not check that two sources' names differ; otto does that when a project
references one. Re-run the export after upgrading otto.

If you set `OTTO_HOME`, the user settings file lives there instead of in
`~/.otto`, so export beside it with
`otto schema export --out "$OTTO_HOME/schemas"`. The same directive then
finds the schemas.

## Check that it works

Open `lab_data/lab.json` and misspell a host field, for example `"os_typ"`
instead of `"os_type"`. The editor underlines it and the hover names the
fields the entry allows. In `.otto/settings.toml`, start a new line inside a
table and ask for completion: the editor lists that table's keys.

If nothing is flagged, check that the schema path in your settings resolves
from the file you are editing, and that the schemas came from the otto you
have installed: after an upgrade, `otto init` reports schemas that need
refreshing ([Upgrades and drift](export.md#upgrades-and-drift)).

## See also

- {doc}`export`: every schema file and the options that write them.
- {ref}`init-editor-snippets`: every snippet prefix and what it inserts.
- {doc}`../../configuration/lab-config`: the `lab.json` fields the schema
  checks.
