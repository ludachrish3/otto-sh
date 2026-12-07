# otto schema

Export otto's JSON Schema for the files you edit by hand, so your editor
completes and checks them as you type. For what the fields in those files mean,
see {doc}`../../configuration/index`. More on `otto schema`: {doc}`editors`.

The schemas cover `lab.json`, a project's `.otto/settings.toml`, your user
settings file, the reservations file and a `json` inventory or creds file. With
them, your editor offers completion, shows each field's documentation on hover
and flags mistakes before otto ever reads the file.

```console
$ otto schema export
$ otto schema export --out ~/.otto/schemas
```

`otto init` writes the same schemas into a new project and wires them into
VS Code for you, so you only need `otto schema export` for an existing project,
another editor, or your user settings file.

```{raw} html
:file: ../../_static/generated/termynal/help-schema.html
```

| Subcommand | What it does |
| --- | --- |
| {doc}`otto schema export <export>` | Write every schema file into a directory, `.otto/schemas` by default |

```{toctree}
:caption: Subcommands
:hidden:

export
```
