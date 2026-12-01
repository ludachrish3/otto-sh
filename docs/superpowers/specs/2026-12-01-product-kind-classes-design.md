# One concrete, subclassable class per product kind and dev-tool kind

Issue: #1519. Status: approved by the maintainer, 2026-12-01, for 0.21.0 with all seven classes. Reviewed by Astra and Fable; their findings are folded in. **[ruled]** marks a maintainer decision.

## 1. Intent

A custom product of any kind but `shell` is hard to write. `class = "pkg.mod:Sub"` accepts only a `DeclaredProduct` subclass and always builds it from the shell keys. `kind` and `class` exclude each other, so a settings entry cannot say "a kmod, with my class". The classes behind the other kinds are not public, and each kind's settings parsing is a private factory that names its class. Changing one step of a kernel module's install means registering a custom kind and re-doing the kmod parsing.

The names mislead too. The public `ShellProduct` is an abstract single-artifact base that every kind inherits. The concrete shell class is `DeclaredProduct`, which inherits from both `ShellProduct` and `DevTool`.

The wanted model: each kind is a public, concrete class that behaves exactly as the built-in kind does. A project subclasses the class of the kind it wants and overrides what differs.

## 2. Goals, non-goals, anti-goals

Goals

- One public concrete class per product kind and per dev-tool kind, exported from `otto.host`. **[ruled]**
- `class = "pkg.mod:Sub"` alone picks the kind from the class's base. **[ruled]**
- A subclass's dry-run plan is its kind's plan: a kmod subclass plans `insmod`. **[ruled]**
- No product class inherits from `DevTool`. Products and tools may share a base that is neither. **[ruled]**
- `DeclaredProduct` is removed. **[ruled]**
- Every `kind = "..."` entry behaves exactly as in 0.20.0.

Non-goals

- New kinds, new settings keys, or a change to what any built-in kind does on a host.
- `kind` and `class` together on one entry.
- A change to `register_product_kind`, `register_dev_tool_kind` or the provider seams.
- Merging `Product` and `DevTool` into one base.

Anti-goals

- A subclass built by different parsing from its kind's, so a key means one thing under `kind = "kmod"` and another under `class =`.
- A dry run that shows a step that will not run, or hides that a step is code otto cannot preview.

## 3. Shape

```toml
[[products]]
name = "acme_drv"
class = "acme.products:AcmeDriver"
artifact = "build/acme_drv.ko"
coverage = "module"
extra_dir = "/opt/acme"          # a field the subclass adds
```

```python
from dataclasses import dataclass
from otto.host import KmodProduct


@dataclass(kw_only=True)
class AcmeDriver(KmodProduct):
    extra_dir: str = "/opt/acme"

    async def install(self, host):
        result = await super().install(host)      # the built-in load
        if result.is_ok:
            result = await host.run(f"cp /lib/firmware/acme.bin {self.extra_dir}/")
        return result

    async def is_installed(self, host):
        # Both halves: otto skips install when this is true, so answering from
        # the file alone would leave the module unloaded after a reboot.
        if not await super().is_installed(host):
            return False
        return (await host.run(f"test -f {self.extra_dir}/acme.bin")).is_ok

    async def uninstall(self, host):
        result = await super().uninstall(host)    # the built-in rmmod
        if result.is_ok:
            result = await host.run(f"rm -f {self.extra_dir}/acme.bin")
        return result

    def plan(self, host):                         # so `otto -n` previews the added steps too
        plan = super().plan(host)
        plan.install.append(f"cp /lib/firmware/acme.bin {self.extra_dir}/")
        plan.uninstall.append(f"rm -f {self.extra_dir}/acme.bin")
        return plan
```

Classes:

```
Product (abstract)
└─ ArtifactProduct       abstract: one artifact file, staged with host.put (today's ShellProduct body)
   ├─ ShellProduct       concrete: the `shell` kind
   ├─ KmodProduct        the `kmod` kind
   ├─ DockerImageProduct the `docker_image` kind
   └─ EmbeddedProduct    the `embedded` kind

DevTool (abstract)
├─ ShellTool             concrete: the `shell` dev-tool kind
└─ KmodTool              the `kmod` dev-tool kind
   └─ KmodcovTool        the `kmodcov` dev-tool kind
```

## 4. Rules

**R1. Each kind is its class.** Every concrete class in §3 has a classmethod `from_entry(entry, host)` that builds an instance from a settings entry. It holds what the kind's private factory holds today: the host check, the keys, their validation and defaults, and any check made on the built object (`kmodcov`'s interface check). It builds `cls(...)`, so a subclass is built by the same code. The registered built-in kind calls it on the kind's own class: `kind = "kmod"` is `KmodProduct.from_entry(entry, host)`. `kmodcov` has its own, because its keys differ from `kmod`'s.

**R2. `class =` picks the kind from the class.** A `class =` entry is built by calling `from_entry` on the named class. `class =` accepts:

- in `[[products]]`, a subclass of one of the four product kind classes;
- in `[[dev_tools]]`, a subclass of one of the three dev-tool kind classes.

Anything else is refused at ingest, naming the entry, the class and the classes to subclass; a product class in `[[dev_tools]]` is told to subclass the tool class of that kind, and the reverse. A class that fails to import, including a `TypeError` raised while its dataclass is defined, is the same named refusal. A kind of the project's own stays a registered kind (`register_product_kind`); `class =` is not a second way to define one. `kind` and `class` stay mutually exclusive.

One test per kind drives a `kind =` entry and a `class =` entry of a subclass that overrides nothing, and expects the same field values and the same plan. A refusal's wording is the same on both routes except for how it names the entry (the kind, or the class path), which comes from one function.

**R3. Fields a subclass adds.** A dataclass field the subclass adds is a settings key of that name, with the type checks and the required-when-no-default rule `class =` has today, for every kind, through the one function that does it now (it takes the kind class as a parameter). A key that is neither the kind's nor a subclass field is refused, and the refusal lists both sets. Every kind class is a keyword-only dataclass, so a subclass can add a required field. A subclass that adds a field without `@dataclass` gets a refusal that says so, in place of "unknown key".

**R4. `ShellProduct` is the shell kind.** It gains `install_cmd`, `uninstall_cmd` and `check_cmd` (the `install`, `uninstall` and `check` keys) as optional keywords, and the three hooks that run them, with today's defaults: no install command is a success, no check command means "not installed". It is no longer abstract. Its single-artifact body (the fields and `stage`) moves to `ArtifactProduct`, which the other three kinds inherit, so a kernel module no longer carries shell command fields. `ShellProduct` stays importable from `otto.host` and `otto.host.product`, and keeps every constructor parameter it has.

**R5. Dev tools are their own classes.** `ShellTool` is the `shell` dev-tool kind: one artifact, staged with `host.put`, the same three command strings, no coverage members. It inherits `DevTool` and not `Product`. What a shell product and a shell tool decide alike (running the command strings, staging the artifact, resolving the stage directory, describing these in a plan, refusing product-only keys on a tool) is module functions beside the seam-neutral helpers `otto.host.product` already has, which the dev-tool module already imports; no mix-in carries fields. `KmodTool` and `KmodcovTool` are today's classes made public, with `from_entry`. Their public `plan` takes the host only; the library-embedding variant `KmodProduct` uses becomes an internal function.

**R6. The plan is the kind's.** A subclass inherits its kind's `plan`, so `otto -n` on a `KmodProduct` subclass shows the kind's `insmod` and `rmmod` lines. One function in the host layer produces the plan of a product or tool, and every caller goes through it (there are three today). It adds a note for each of `install` and `uninstall` that the plan does not describe: the hook is defined by a class that comes earlier in the instance's method resolution order than the class defining `plan`, and `plan` is not the abstract base's (a class that never described itself keeps today's single "not previewed" line).

- The kind's lines for that hook stay, and the note says what they are:
  `install: AcmeDriver.install replaces KmodProduct.install (code, not previewed); the install steps shown run only if it calls super().install()`
- When the kind has no lines for the hook, the note is `install: Sub.install (code, not previewed)`.
- A subclass that overrides `plan` is taken at its word and gets no note.
- A replaced `stage` on a shell product or tool behaves as today: its staging lines and its stage-directory lookup are dropped and one note names the method, because replaced staging usually means a different place.

For the shell kind this changes 0.20.0, which blanked a replaced `install`. The reviewers split (Astra would keep blanking, since a displaced line may never run; Fable would keep the lines with the note). The lines stay, on the ruling that a plan matches its kind, and the note is only the fallback for a subclass that has not described itself:

**A subclass provides its own plan steps. [ruled]** A custom class must preview as well as a stock one. The subclass overrides `plan`, starts from its kind's plan and adds or replaces the lines for what it changed:

```python
    def plan(self, host):
        plan = super().plan(host)                 # the kind's insmod and rmmod lines
        plan.install.append(f"cp /lib/firmware/acme.bin {self.extra_dir}/")
        plan.uninstall.append(f"rm -f {self.extra_dir}/acme.bin")
        return plan
```

`otto -n` then shows the kind's steps and the subclass's in order, with no note, exactly as for a built-in kind. A subclass whose hook does not call `super()` assigns the list instead of appending to it. `ProductPlan` is exported from `otto.host` beside the kind classes. Its interface is the four lists (`stage`, `install`, `uninstall`, `unchecked`) and two things a subclass needs to write an honest plan: `install_refused`, true when the kind's plan found the install will not run (no stage directory, no loader, no `kmodcov` tool), so an added step is appended only when it is false; and, on the classes that stage a file, `planned_stage_dir(host)`, the directory the kind's plan names, since a plan may not read the host. A consuming kmod product's plan shows its `kmodcov` tool's steps, including those a `KmodcovTool` subclass adds. Every note names the fix: it ends `...; override plan() to describe it`. The docs teach `plan` with every worked example (§7), so the example a reader copies previews fully.

**R7. A replaced `stage` is not cleaned up by path.** Today a `class =` subclass that replaces `stage` is left out of staged-file cleanup, because its code may place the file anywhere. That holds for a `class =` entry of any kind, and the question is asked against the kind class (does the instance's `stage` come from a class more derived than its kind class), never against `plan`: a subclass that replaces both is still left out. The built-in kinds, which define their own `stage`, stay covered. A class built by a provider is covered as in 0.20.0. R6 and R7 share the one "which class defines this hook" lookup.

**R8. `DeclaredProduct` is removed.** The class goes, with its export. A 0.20.0 project changes `DeclaredProduct` to `ShellProduct` for a `[[products]]` class and to `ShellTool` for a `[[dev_tools]]` class. Importing the name from `otto.host` or from `otto.host.declared_product` raises an `ImportError` whose message says exactly that, so the fix is in the traceback and in the refusal of a `class =` entry that still uses it. This is the breaking change (`!`).

**R9. Listings.** `--list-products` and `--list-tools` print a `class =` entry's class path as its kind, as today.

## 5. Compatibility with 0.20.0

- Every `kind = "..."` entry: unchanged.
- A provider-built `ShellProduct` subclass that defines `install`, `uninstall` and `is_installed`: runs unchanged. Its dry run improves: where 0.20.0 printed "not previewed" for the whole product, it now shows the staging step and one note per code hook. A subclass that left a hook out was a `TypeError` and now gets the shell default.
- A `[[products]]` `class =` entry: breaks until `DeclaredProduct` is renamed to `ShellProduct` (R8). Its dry-run text for a replaced `install` or `uninstall` changes (R6).
- A `[[dev_tools]]` `class =` entry: breaks until renamed to `ShellTool`, which has no coverage or log members (`cov_dir`, `instrumented()`, `get_logs`); a tool had no use for them. One class used in both seams becomes two classes.
- A provider that builds a `DeclaredProduct` directly builds a `ShellProduct` or a `ShellTool`.
- `isinstance(x, ShellProduct)` on a kmod, docker-image or embedded product becomes false. `ArtifactProduct` is the test for "single artifact". Otto has no such check; called out in the release notes.
- The kind classes become keyword-only. They were not public; `ShellProduct` already is.
- The private kind factories and `otto.host.shell_kind:resolve_class` are internal and may move.

## 6. Approaches considered

- **A. `class` alone, the kind comes from the base class** (this document; the maintainer's choice). One parsing path per kind. Existing key meanings hold.
- **B. `kind = "kmod"` with `class = ...`.** Explicit, but two keys that can disagree, a new refusal, and the "exactly one of" rule changes.
- **C. Export the classes and factories only.** A project still registers a custom kind to change one method.

For `DeclaredProduct`: keeping it as a compatibility class was offered and declined; it would remain the one class inheriting from both a product and a tool.

## 7. Documentation

**A worked customization per kind. [ruled]** Every product kind and every dev-tool kind gets a concrete example a reader can copy: the settings entry, the subclass, what it overrides and why, the `plan` override that previews those steps, and what `otto -n` prints for it. A test runs each example's real hooks against the recording host the built-in kinds are checked with and compares them with its plan, so a documented example can never preview one thing and do another. The examples are real code in the docs example projects, run by the docs example tests, never prose-only snippets. Each starts from the small common case (one overridden hook), and the kmod example is the case that prompted this change: an extra copy step after the load and a custom `is_installed`.

**Naive-reader walkthrough. [ruled]** The final docs review is the method used for the options docs in #1331: readers with no knowledge of otto (Haiku) each follow one guide and write a working customization of one kind from the docs alone; an Opus triage sorts what they got wrong into WRONG, DEFECT, CONTRADICTION or LINK-ONLY; the docs are fixed and the same walkthrough is run again until a reader gets each kind right from the page. A reader's mistake is evidence about the page, never about the reader.

Pages:

- `docs/setup/defining-products-and-tools.md`: "When a command string is not enough" teaches subclassing the kind's class, with a shell and a kmod example; the dev-tool section teaches `ShellTool`.
- `docs/configuration/declared-products-tools.md`: the `class` section is rewritten around "the base class picks the kind", with the table of kind to class for both seams; each kind's section names its class; custom kinds are positioned for a factory that must choose what to build from the host.
- `docs/cli/host/capabilities/products.md` and `dev-tools.md`, `docs/extend/product-providers.md`, `docs/setup/options-classes.md`, `docs/setup/customizing-project-instructions.md`, `docs/setup/project-instructions.md`: `DeclaredProduct` replaced; the class tables updated.
- `docs/extend/dry-run-contract.md`: what a noted step is (R6).
- The subclassing ground rules, stated once: decorate with `@dataclass(kw_only=True)` when adding a field; call `super()` to keep the kind's step; keep `is_installed` true only when the kind's own answer is, since otto skips an install it reports done; override `plan` to preview your own steps.
- Release notes and changelog: the breaking rename with the migration for each seam, and the `isinstance` note.
- The example projects that name `DeclaredProduct` (`docs/examples/getting-started`, `docs/examples/options`), `api/public.toml` and the API snapshot.

## 8. Testing

- Per kind (four product, three tool): a `kind =` entry and a `class =` entry of an empty subclass have the same field values and the same plan, and the same bad key is refused on both routes with wording that differs only in how the entry is named.
- A subclass field is read, type-checked and required on every kind.
- R2's refusals: a class that is no kind class's subclass, a product class in `[[dev_tools]]`, a tool class in `[[products]]`, a class whose dataclass definition raises, a field added without `@dataclass`.
- R6 on a kmod subclass and a shell subclass: the kind's lines plus the note for an overridden hook; no note when `plan` is overridden; no note for a class that overrides nothing, for any built-in class, or for a provider class that never defined `plan`. Every caller of a plan goes through the one function (a test that finds any direct call). The existing test that runs each kind's real hooks against a recording host and compares them with its plan still passes unchanged.
- R7 for a `class =` subclass of each staging kind that replaces `stage`, with and without replacing `plan`; the built-in kinds and a provider class stay covered. A kmod subclass still binds to the host's `kmodcov` tool for `coverage = "module"`.
- No class in `otto.host` inherits from both `Product` and `DevTool` (one structural test).
- R8: the import error text from both import paths, and the refusal of a `class =` entry that names a `DeclaredProduct` subclass.
- The docs examples run under the existing docs example tests; the bed lanes that install the kmod, docker-image and embedded kinds are unchanged and still pass.

## 9. Left to the builder

Where the shared shell and staging code lives, module layout (the kind modules may keep their names), whether `ArtifactProduct` is the final name, exact refusal wording, and the commit split within one pull request (spec commit, then one product commit).
