(lab-templating)=

# Templated labs

*How-to guide.*

Write a lab's shape once in Jsonnet and let otto render the lab documents for
every lab that shares it. For the rules a template follows, see
{doc}`templating-reference`.

A lab file states each element by hand. When several labs share one shape,
and only their names, addresses and ports change from lab to lab, a
**templated lab** writes the shape once, in [Jsonnet](https://jsonnet.org),
and otto renders the lab documents from it each time it needs them. The
labs may also be a rule over machines that already live in an inventory,
such as NetBox: "one router lab per site, with that site's router and its
traffic generator".

The Jsonnet language is taught by its
[tutorial](https://jsonnet.org/learning/tutorial.html), and its functions are
listed in the [standard library](https://jsonnet.org/ref/stdlib.html). This
page starts with a {ref}`simple example <lab-templating-simple>`, then an
{ref}`advanced one <lab-templating-advanced>` that reads inventories, and then
{ref}`replaces a hand-written element on purpose <lab-templating-replace-on-purpose>`;
the rules are on {doc}`templating-reference`.

A `backend = "jsonnet"` lab source renders Jsonnet **entry files** into lab
documents, in memory, and reads each one exactly as it reads a `lab.json`
({doc}`files-and-membership`). Nothing rendered is written to disk. The
inventories keep the machine facts; the template decides which labs exist and
which records join each one. How a lab source differs from an inventory is
stated once, on {doc}`../host-sources`.

Rendering needs a Jsonnet binding. otto installs one on most platforms; the
platforms without one are listed in {ref}`jsonnet-known-gaps`. Everything that
renders no template works without one.

(lab-templating-simple)=

## A simple example: one bench lab per number

Each bench is a lab of two hosts, a DUT and a traffic generator. Its number
`n` decides everything else: the lab is `bench<n>`, its hosts sit on
`10.20.<n>.0/24`, and host `k` of the bench has ssh port `2200 + 100 * n + k`.
The example needs no inventory.

Make an empty directory named `benches` and create these two files in it.
The paths below are relative to `benches/`.

```{literalinclude} ../../examples/templating/simple/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
```

The settings declare one `jsonnet` lab source
({ref}`The source's settings <the-sources-settings>`). It reads the
`lab.jsonnet` of each directory its `paths` list.  The example declares it in the
project because it ships its template; a template in a lab repository every
project shares is a user lab source instead
({ref}`choosing-where-a-lab-source-lives`).

```{literalinclude} ../../examples/templating/simple/lab_data/lab.jsonnet
:language: jsonnet
:caption: lab_data/lab.jsonnet
```

The file is plain Jsonnet:

- `benches` lists the bench numbers.
- `subnet(n)` and `sshPortBase(n)` hold the address and port scheme.
- `bench(n)` takes one bench number and returns that bench's two elements,
  `bench<n>-dut` and `bench<n>-tgen`. Each joins the lab `bench<n>` and holds
  one host. Host `k` (1 for the DUT, 2 for the traffic generator) gets the
  `ip` `10.20.<n>.<k>` and the `ssh_options.port` `2200 + 100 * n + k`
  ({doc}`../host-options`).
- The object at the end is the lab document ({doc}`files-and-membership`): a
  `labs` table with one lab per number, and the elements of every bench.

To add a bench, add its number to `benches`: `[1, 2, 3, 4]` adds `bench4`,
on `10.20.4.0/24` with ports 2601 and 2602. To change the address or port
scheme, edit `subnet` or `sshPortBase`.

A real lab's hosts need credentials, either inline `creds` in the lab file or
an inventory's creds store ({ref}`credentials-layered`), which the advanced
example uses. `otto lab render` prints an inline password redacted
({ref}`Passwords print redacted <lab-render-secrets>`).

Point otto at the project, from inside `benches/`. otto finds projects
through `OTTOPATH`, never through the current directory
([Environment variables](../../cli/index.md#environment-variables)):

```bash
export OTTOPATH=$PWD
otto --list-labs
```

```{literalinclude} ../../examples/templating/output/simple/list-labs.txt
:language: text
```

`otto lab render` prints the document the file renders to, so each host's
name, address and port is in view ({doc}`../../cli/lab/index`):

```bash
otto lab render lab_data/lab.jsonnet
```

```{literalinclude} ../../examples/templating/output/simple/render.json
:language: json
```

One lab, as otto loads it:

```bash
otto -l bench2 --show-lab
```

```{literalinclude} ../../examples/templating/output/simple/show-lab.txt
:language: text
```

(lab-templating-advanced)=

## Advanced: labs generated from inventory records

Reach for this when the machines already live in an inventory, such as
NetBox or an inventory file, and a lab is a rule over their records. The
template then holds no addresses at all: it selects records from the
inventories, pairs them into labs by role, and marks a lab whose roles are
incomplete as unavailable, while the other labs still load. The credentials
stay in the inventory's creds store. That is what `otto.libsonnet`'s
`layout()` and the `function(otto)` entry below buy
({ref}`otto.libsonnet <otto-libsonnet>`).

This example builds a project from an empty directory. Its two inventories
are `.jsonnet` files standing in for NetBox, so it runs without one:
`physical` holds one router per site, and `virtual` holds the traffic
generator VMs. The template selects records by their `groups`, which a NetBox
record does not carry yet, so pointing `physical` at NetBox would need another
selector ([A Jsonnet inventory file](../inventory.md#a-jsonnet-inventory-file)
says what switching it to NetBox needs). The template makes one lab per site, `router-lab.<site>`,
holding that site's router (the DUT) and its traffic generator.

Make an empty directory named `routers` and create these six files in it.
The paths below are relative to `routers/`.

```{literalinclude} ../../examples/templating/routers/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
```

The settings declare the two inventories ({ref}`named-inventories`), each a
`backend = "json"` inventory whose `path` names a `.jsonnet` file that renders
its records
([A Jsonnet inventory file](../inventory.md#a-jsonnet-inventory-file)), the
`jsonnet` lab source ({ref}`The source's settings <the-sources-settings>`), and two
layers the {ref}`explanation below <lab-templating-explain>` shows: an `os_type`
profile for the routers ({doc}`../os-profiles`) and a `[host_preferences]`
value for every DUT ({doc}`host-preferences`).

```{literalinclude} ../../examples/templating/routers/inventories/physical.jsonnet
:language: jsonnet
:caption: inventories/physical.jsonnet
```

```{literalinclude} ../../examples/templating/routers/inventories/creds.json
:language: json
:caption: inventories/creds.json
```

```{literalinclude} ../../examples/templating/routers/inventories/virtual.jsonnet
:language: jsonnet
:caption: inventories/virtual.jsonnet
```

Each inventory file renders to an inventory document, the same flat
key-to-record map a `.json` inventory holds
([A Jsonnet inventory file](../inventory.md#a-jsonnet-inventory-file)).

```{literalinclude} ../../examples/templating/routers/lab_data/lib/hosts.libsonnet
:language: jsonnet
:caption: lab_data/lib/hosts.libsonnet
```

```{literalinclude} ../../examples/templating/routers/lab_data/layouts/router-lab.jsonnet
:language: jsonnet
:caption: lab_data/layouts/router-lab.jsonnet
```

The entry file is a function of one argument, `otto`, which holds the
records of the inventories the source declares
({ref}`What a template reads <what-a-template-reads>`). It imports two files.
`otto.libsonnet` is the scaffolding otto ships ({ref}`otto.libsonnet <otto-libsonnet>`).
`hosts.libsonnet` resolves under `lab_data/lib`, the source's default import
root ({ref}`Imports <lab-templating-imports>`). `o.groupBy` makes one instance per
`site`, and `o.layout` turns each instance into one lab, with one element per
role.

Point otto at the project, from inside `routers/`. otto finds projects through
`OTTOPATH`, never through the current directory
([Environment variables](../../cli/index.md#environment-variables)):

```bash
export OTTOPATH=$PWD
```

The outputs below show the project at `/home/me/routers`; yours show your own
directory, and a long line may wrap at your terminal's width.

### List the labs

```bash
otto --list-labs
```

```{literalinclude} ../../examples/templating/output/list-labs.txt
:language: text
```

East has a DUT and a traffic generator. West has a router but no traffic
generator yet, so its lab is listed **unavailable**, with the reason the
layout gave, and the other lab still loads
({ref}`Instances, roles and counts <instances-roles-and-counts>`). The listing is
described in {ref}`listing-labs`.

```bash
otto -l router-lab.east --list-hosts
```

```{literalinclude} ../../examples/templating/output/list-hosts.txt
:language: text
```

Asking for west's hosts gives that reason as the error:

```bash
otto -l router-lab.west --list-hosts
```

```{literalinclude} ../../examples/templating/output/west.txt
:language: text
```

### See the rendered document

`otto lab render` prints the document an entry file renders to, before otto
validates it ({doc}`../../cli/lab/index`):

```bash
otto lab render lab_data/layouts/router-lab.jsonnet
```

```{literalinclude} ../../examples/templating/output/render.json
:language: json
```

It is an ordinary lab document: a `labs` table, `elements` whose hosts
reference their inventory records by name and key, and membership patterns
that match exactly one lab (`router\-lab\.east` is `router-lab.east`,
escaped). The `_otto` key is comment space to the loader, as every
`_`-prefixed key is; `otto lab explain` reads the provenance in it.

(lab-templating-explain)=

### Explain a host

`otto lab explain` shows which layer each of a host's values came from
({doc}`../../cli/lab/index`):

```bash
otto -l router-lab.east lab explain east-dut0
```

```{literalinclude} ../../examples/templating/output/explain.txt
:language: text
```

The `ip` and `site` come from the `physical` record, the password from
`physical`'s creds store, `os_type` from the template, `valid_terms` from the
`router` profile, and the connect timeout from `[host_preferences]`. Which layer wins when two of them state a
value is on {doc}`../precedence`.

Explain names the layer, never the value. To see values, show the lab:
`otto -l router-lab.east --show-lab` prints each host's address, transports
and products.

(lab-templating-replace-on-purpose)=

## Replace a hand-written element on purpose

A generated element that replaces another source's element of the same name
must hold the same machines, unless the template's source lists it in
`overrides` ({ref}`the rule <lab-templating-overrides>`).

Give the {ref}`router example <lab-templating-advanced>` a hand-written source, read before the
template's, that holds an element named `east-dut0` at another address. Its
lab file is `bench/lab.json`:

```{literalinclude} ../../examples/templating/override/bench/lab.json
:language: json
:caption: bench/lab.json
```

and the two sources replace the example's one `[[lab.sources]]` table in
`.otto/settings.toml`:

```{literalinclude} ../../examples/templating/override/sources.toml
:language: toml
```

The template's source is now the second, `routers/jsonnet#2`, and its
`east-dut0` would replace `bench`'s, so loading the lab fails:

```bash
otto -l router-lab.east --list-hosts
```

```{literalinclude} ../../examples/templating/output/override.txt
:language: text
```

List the element in the template's source's `overrides` to mean it:

```toml
[[lab.sources]]
backend = "jsonnet"
paths = ["lab_data/layouts/router-lab.jsonnet"]
inventories = ["physical", "virtual"]
scope = { prefixes = ["router-lab."] }
overrides = ["east-dut0"]
```

The template's `east-dut0` then replaces `bench`'s, with the override warning.
