# Editor setup

otto can generate [JSON Schema](https://json-schema.org/) for the files you edit
by hand — `lab.json`, `settings.toml`, the reservations JSON, and a `json`
inventory file — so your editor offers field autocomplete and flags typos.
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
manual steps below are for existing projects or other editors — generate the
files first with {doc}`export`.

## VS Code

`lab.json`, the reservations JSON, a `json` inventory file and a `json` creds
file are covered by the built-in JSON language server. Add to your workspace
`.vscode/settings.json`:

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

The schemas say what is *wrong* once you have typed it; the snippets say what
to type. `otto init` writes `.otto/schemas/` and, beside it,
`.vscode/otto.code-snippets`, built from the same models. VS Code auto-loads
any `.vscode/*.code-snippets` file, so there is nothing to wire up.

| Prefix | Inserts |
|--------|---------|
| `otto-lab` | A `labs` table entry: declared `resources` and `metadata` |
| `otto-element` | An `elements` entry: `name`, `labs` patterns, `metadata`, an empty `hosts` array with the cursor inside it |
| `otto-unix-host` | A Unix host entry with every required field, `os_type` and the `valid_*` menus pre-filled |
| `otto-embedded-host` | The same for an embedded host |
| `otto-cred` | One `creds` entry |

A project that registers its own host classes gets a snippet per registered type,
named the same way — the set follows the live registry, exactly as the schema
export does.

Hoisted keys never appear in a host-entry snippet: `element`, `element_id`,
`labs` belong to the element. So the three snippets nest the way the file
does — `otto-lab` in the `labs` table, `otto-element` in `elements`,
`otto-unix-host` at the cursor the element snippet leaves inside its `hosts`
array.

The snippets file is otto-owned and rewritten whenever the schemas area is —
by `otto init --schemas`. It is *not* checked by the staleness doctor.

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
