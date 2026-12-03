# Removing docker staging that holds files the login user cannot delete (#1540)

## Why

A user deployed a use-case, ran products as root in its container, and could
then neither clean up nor deploy again. Reproduced on the bed
(`tests/integration/test_docker_root_owned_files.py`, commit `ec4aa67ff` on a
local branch; the implementation branch starts by cherry-picking it):

- A relative bind source in the compose file (`./data:/data`) resolves beside
  the staged compose file, inside otto's staging tree on the parent:
  `<private root>/<compose project>/compose/<n>/data`. The docker daemon
  creates that directory itself, owned by root.
- Whatever a root process in the container writes there is root-owned on the
  parent. otto removes its staging with `rm -rf` as the login user, which
  fails. Three symptoms, one cause:
  - **cleanup** returns `Status.Failed` ("could not remove the docker staging
    of … Permission denied") and leaves the tree;
  - **the next deploy** raises `HostCommandError` from `stage_use_case`'s
    `rm -rf <compose dir> && mkdir -p …`;
  - **a project's `compose up` or `compose down`** re-stages through
    `stage_compose_files` and fails the same way.
- As the same login user, `docker run … <image> rm -rf …` with the directory
  mounted removes it. A user who can run docker can delete what a container
  wrote.

## Goal

Once a stack has no running container, otto can remove staging that holds
files the login cannot delete, with no setting and no action from the user,
whenever it can name an image it trusts to do the removal. That makes these
work: cleanup (which, as today, also requires that the stack has no stopped
container left), a deploy or `compose up` after a teardown, and `compose
down` of a stack that is already stopped. The parent's docker must be 25 or
later (see Supported daemons).

While the stack is running, otto does not delete its bind data through
docker; the failure names one command that takes the stack down, after which
the above applies.

## Non-goals

- **Anything destructive under a running stack.** Deleting a bind source
  under a running container leaves it attached to a deleted directory, and
  neither `up` (which does not recreate an unchanged container) nor a
  file-scoped `down` (which can fail, or leave other containers of the
  project) is certain to end that. A refused removal there stays a failure,
  with a way out.
- Whether a relative bind's data belongs in the tree otto deletes (#1551).
  This design deletes what otto deletes today; it only makes the deletion
  work.
- Files outside the staging tree (an absolute bind's host directory).
- A stack with no trusted image (below) on the host: otto fails with
  instructions. A setting that names a helper image is a possible follow-up.
- The build-input staging sites: they stay plain removals. (Cleanup of a
  whole stack tree does remove a `build/` that survived in it.)
- `sudo` or a "tear down as user X" setting. A docker parent's login need not
  have sudo or a second credential in the lab; being able to run docker is
  the one capability every docker parent login has.

## Anti-goals

- The normal case must not change: when `rm -rf` succeeds, no extra command
  runs, and the command sent is the one sent today.
- otto pulls and removes no image for its own housekeeping, and runs no image
  it cannot tie to the stack or the project.
- Nothing outside the one stack's staging tree is mounted into the helper,
  and nothing is deleted through a daemon that has not been shown to see that
  same directory.

## Approaches

1. **Remove through docker when the plain removal is refused (chosen).**
2. **Keep user data out of the tree** (resolve relative binds elsewhere, or
   refuse them): split out as #1551.
3. **A user to tear down as, or sudo:** see non-goals.

Decided by the maintainer on 2026-12-02: approach 1; **trusted images
only**, never any image that happens to be on the host; and the compose
files being staged count as a source of trusted images at `up`.

## Threat model

The compose author is a login that can already run docker on the parent, so
it can already do anything root can there. The design does not defend against
that login, nor against root, racing otto between a check and its use; that
is what `ensure_private_root` already excludes. What the design must not do
is turn an ordinary mistake (a bind such as `../../..`, a symlink a container
left behind, a docker endpoint that points at another machine) into otto
itself deleting or exposing something outside the stack's tree as root.

Running a trusted image as the helper is a policy, not an equivalence: otto
grants an image the user has declared, or has just asked otto to bring up on
this host, one root-run of `rm` over the stack's own staging.

## Design

### Scope

The fallback applies where a stack's bind data can land:

| Site | Path |
|---|---|
| cleanup (`cleanup_project`, a stack's key) | `<root>/<key>` |
| `stage_compose_files` (`compose up`, `compose down`) | `<root>/<key>/compose` |
| `stage_use_case` (deploy) | `<root>/<key>/compose` |

Left as plain removals, and said so in the code: the build-input sites
(`stage_image_context`, `build_input_cleanup_command`; a failed build's
best-effort cleanup must not start containers), a build-only key at cleanup,
`DockerContainerHost._unstage_command` (`docker cp` writes as the client
user) and `docker_image_kind._cleanup_command` (a file the login uploaded
into a product's stage directory, with its own lifecycle).

The three "re-create this directory" sites restate
`rm -rf X && mkdir -p X` inline today; they move onto one builder whether or
not they get the fallback.

### One function

In `src/otto/docker/staging.py` (`remove_staged` is taken by
`otto.host.staged_files`):

```python
async def remove_staging_path(
    parent: Host,
    path: Path,                  # <root>/<key> or <root>/<key>/compose
    *,
    key: str,                    # the stack's compose project
    then: str = "",              # shell after a successful removal (mkdir -p …)
    guarded: bool = False,       # cleanup: today's stack-has-containers guard
    trusted_refs: Callable[[], Sequence[str]] = tuple,
) -> StagingRemoval
```

`StagingRemoval` carries the `CommandResult` the caller acts on, the guard
outcome if any, and a `note` for the caller's message, so the sentence about
the fallback is written once. `trusted_refs` is called only if step 3 reaches
the image step, so the normal case computes nothing. `key` must be one path
component, not empty, `.` or `..`, and `path` one of the two shapes above
built from the verified private root; a violation is a `StagingRefusedError`,
which every caller already handles.

**Step 1, as today.** One shell command: the guard when `guarded`,
`rm -rf <path>`, then `then`. Returned as it is when it succeeded or the
guard reported the stack kept or unreadable.

**Step 2, when step 1 ran and failed: the plain removal alone**,
`rm -rf <path>` (under the guard if any), without `then`. This tells a
refused removal from a failed `mkdir`, a full disk or a concurrent change,
without changing step 1:

- it succeeds: run `then`; its result is the result. No docker.
- the guard reports kept or unreadable: that is the result.
- it ran, failed, and the path is still there: a removal is being refused
  now. Go on to step 3. The first line of this command's error is the
  diagnostic the note and the log quote.

- it ran, failed, and the path is gone: run the plain removal and `then`
  once more, with no docker; that result is the result.

Where `then` is empty (cleanup), step 2 would repeat step 1 byte for byte, so
step 1's failure stands in for it.

**Step 3, through docker**, in order. The first thing that stops it ends the
fallback, and the step 2 failure is reported with a note:

1. *Shape.* Every component from the private root down to `path` is a real
   directory owned by the session's uid, read without following links
   (`probe_ownership`; `OwnershipProbe` gains a kind-and-owner judgement
   beside its mode-judging ones, since these directories come from a bare
   `mkdir -p` and the 0700 root above already excludes other accounts). An
   error from the probe is this check failing.
2. *No running container.* `_stack_already_up(parent, key)` itself, by a
   function-scope import (as staging already imports `label_down_command`), not a second
   reading of the container list; an answer otto cannot read counts as
   running. If the stack is running, stop: the note gives
   `label_down_command(key)` to run on the parent, the same command otto
   already hands out for a staging it cannot read back, and says it removes
   every container under the project's label. It needs nothing from the
   staging, so it works whatever the first `rm` deleted.
3. *What is left.* The names directly inside `path`, listed without
   recursion, dotfiles included. An unreadable directory, a name holding a
   newline, or a path holding `,` or `"` (the `--mount` syntax) stops here.
4. *Trusted images* (next section). None stops here.
5. *Proof, then removal* (below).
6. *Finish.* The step 2 command again and then `then`. From here the final
   command's result is the result, whatever it is.

**One precedence rule for every command above:** only a command that ran to
an exit status counts as evidence. A timeout, a lost connection or a command
that never ran is never a "refusal", never moves on to another image and
never leads to the finish: the fallback stops and that result is reported.
Cancellation is re-raised after the helper clean-up below.

### Trusted images

Resolved to distinct full image ids (`image_id_of`), in this order, keeping
the reference for the log:

1. the images of the stack's own (stopped) containers
   (`stack_containers_command(all=True)`, then the container's image id);
2. the caller's `trusted_refs`, which the callers compute (the build module
   imports staging, not the reverse):
   - the declared `[[docker.images]]` references, as `image_references`
     derives them (`<name>:latest`; an image built only under tags typed on
     the command line is not found): at cleanup and `compose up`/`down`, the
     project's own; at a use-case deploy, those of every participating
     project;
   - at `compose up` and a use-case deploy only, the literal `image:`
     references of the compose files being staged. A reference containing
     `$` is skipped (otto does not interpolate), `build:`-only services,
     `include:` and `extends:` contribute nothing, and a file that does not
     parse contributes nothing and is never an error. The walk over
     `services` is one core shared with the two that exist
     (`_collect_env_file_refs`, `_relative_bind_sources`); those keep their
     own refusals of a bad file, this caller ignores one.

The rule in one sentence: otto runs only the image of one of the stack's own
containers, an image the project declares, or an image named outright in the
compose files it was just asked to bring up.

### Proof, then removal

Both through the same command, differing only in the operands:

```
docker run --rm --pull never --no-healthcheck --network none --user 0:0 \
  --security-opt label=disable --name otto-unstage-<key>-<nonce> \
  --mount type=bind,src=<path>,dst=/otto-staging,bind-recursive=disabled \
  --entrypoint rm <image id> -rf /otto-staging/<name> [/otto-staging/<name> …]
```

1. **Proof.** otto creates an empty file with a random name in `<path>` as
   the login (failing to create it stops the fallback) and runs the helper
   with that one name. Then it looks, as the login:
   - helper exited 0 and the file is gone: this daemon mounts this
     directory, and this image has a working `rm`. Go on.
   - helper exited 0 and the file is still there: "the docker daemon does
     not see this directory". Stop.
   - exit 125, 126 or 127: the daemon could not start this image or it has
     no usable `rm`. Try the next image; when none is left, stop, quoting
     docker's first error line for each (no cause is asserted).
   - anything else: stop, quoting the helper's first error line.

   otto removes its file on every way out of the proof.
2. **Removal.** The same helper, same image, with the names from the
   listing. When it has exited, whatever its status, step 3.6 runs: the
   helper may have emptied a directory it could not itself unlink, and the
   login's own `rm` is the verdict.

Details:

- `<path>` itself is mounted and names inside it are removed, so the mount
  never reaches above the stack's tree: other stacks' env launchers (which
  can hold secrets) and `.transfer/` are never visible to the helper.
- `bind-recursive=disabled`: a mount the daemon has *below* the directory is
  not carried into the helper, so the removal acts on the directory's own
  tree, the one the proof was about. A docker too old for the option exits
  125 in the proof and the fallback stops with docker's message.
- `--mount`, not `-v`: a missing source is an error, never a directory the
  daemon creates as root. `--entrypoint rm`: no shell, and inside the
  container `rm -rf` does not follow a symlink out of the mount. `--pull
  never` with an id: a vanished image is an error, not a pull.
  `--no-healthcheck`: an inherited health check must not run.
  `--security-opt label=disable`: lifts SELinux label confinement for the
  helper without relabelling the directory.
- **Guard.** Steps 1, 2 and the finish carry today's guard when `guarded`,
  unchanged. The helper runs are not wrapped: check 2 has just shown no
  running container, and the existing contract (no cleanup while the same
  stack is being deployed) covers the rest.
- **Time.** Each helper run has its own deadline, and the whole fallback
  must fit the caller's (a `compose down` can already be running inside a
  teardown deadline). On a timeout, a lost connection or cancellation, otto
  makes one bounded attempt to remove the helper by name, through
  `otto.lifecycle.compensate` with `rm_container_command(name, force=True)`
  as `otto.coverage.objects` does for its one-off containers, and stops. If
  that is not confirmed, the note names the helper and says its state is
  unknown.

### Outcomes

| What happened | Result the caller sees | Note / log |
|---|---|---|
| Step 1 succeeded | step 1's | none |
| Guard kept or unreadable, at any step | that guard outcome | as today; never a "deleted" line |
| Step 2 succeeded | `then`'s | none |
| Step 3 stopped before the finish | step 2's failure (or the uncertain result, per the precedence rule) | what stopped it |
| Step 3 reached the finish | the finish's result | on success, one WARNING |

Callers keep their own framing and error type (`HostCommandError` through
`_staging_failure`, `Status.Failed` from cleanup) and append the note.
Cleanup's failure text becomes the first line of the refusal plus the note,
not `rm`'s line per file.

The WARNING, only after the finish succeeded: host, path, image reference,
the first line of the refusal, and that otto deleted it through docker.

The note states what otto observed, never a cause it has not shown:

- the first line of the step 2 error;
- what stopped the fallback: the failed check by name; the stack is running,
  with the take-down command; "no trusted image", in the words of the
  one-sentence rule (and saying so when a compose image name was skipped for
  holding `$`); each image tried and how it ended; the daemon not seeing the
  directory; or the helper's unknown state;
- **only when the fallback stopped at the image step or later** (so the
  shape check passed and the stack is not running): that someone with root
  on the parent can delete `<path>` there, after checking that nothing is
  mounted beneath it, for example with `sudo rm -rf <path>`; then the
  operation can be repeated. When it stopped earlier, no deletion command is
  given at all: for a running stack the note carries the take-down command
  only. No `docker run` line is ever handed out: without the proof, otto
  cannot say what a daemon would delete.

### Supported daemons

Docker 25 or later: `bind-recursive` does not exist before it. otto's
documented floor is 20.10; on 20.10 to 24 the proof exits 125 and the
fallback ends with docker's message and the note. There is no second mount
spelling for older dockers.

Rootful: measured on the bed. Rootless and user-namespace-remapped daemons:
not measured; the proof and the finish step make an unsupported one fail
with its own error, not misbehave. The docs say "docker 25 or later,
measured on a rootful daemon".

### Dry run

The plan keeps printing the plain `rm -rf` (`otto.project.plan` reads
`cleanup_command`, which stays as the previewed text) and gains one static
line under "not checked": a removal the host refuses is retried through
docker when the stack has no running container and a trusted image is on the
host. No daemon is contacted for a preview.

## Testing

**Bed** (`tests/integration/test_docker_root_owned_files.py`), with two
fixtures: a stack whose image the project declares (built in the fixture),
and the reproduction's pulled-image stack. Root-owned files sit in the
relative bind in every case.

- Declared image: after a teardown, cleanup leaves nothing and a deploy
  succeeds; `compose down` of a stopped stack succeeds; no helper container
  is left.
- Pulled image only: after a teardown a deploy succeeds (the compose files
  name the image), and cleanup fails with the note: the path, "no trusted
  image" and the `sudo` command.
- Running stack, use-case deploy and project `compose up`/`down`: each fails
  with the take-down command and no deletion command; the container still
  sees and can write its data; running exactly that command (which must also
  end a `compose run` one-off) and then repeating the operation succeeds.
  The one exception is asserted too: on the pulled-image fixture a repeated
  `compose down` ends with the no-trusted-image note, since nothing names
  the image at a `down`.
- A symlink a root container left inside the tree, pointing at a sentinel
  file outside it: the sentinel survives.
- Measured once for the unit tests' assumptions: `--entrypoint rm` on an
  image without `rm` exits 127, and the bed's docker accepts
  `bind-recursive=disabled`.
- The absolute-bind cases stay as they are.

**Unit:**

- golden step 1 strings at every site, equal to today's; exactly one command
  sent when it succeeds, and `trusted_refs` not called;
- step 2: success runs `then` and no docker; a `mkdir` failure in step 1
  never reaches docker; kept and unreadable are returned;
- each stop in step 3 with its note: a symlinked or foreign component (and a
  0775 directory passing), a running stack, an unreadable answer about
  containers, an unreadable directory, a bad name, no trusted image, a
  failed nonce creation;
- the proof's four branches, the nonce removed in each, and the removal run
  followed by the finish whatever its exit;
- the precedence rule: after a timeout or a never-ran result at step 2, the
  proof or the removal, no further image, no finish and no `then`; the
  helper is removed by name; cancellation is re-raised;
- images: container images before `trusted_refs`, one image under several
  tags counted once; compose `image:` extraction (literal kept, `$` skipped,
  `build:`-only and unparseable files yield nothing);
- the outcome table row by row, with no WARNING on a guard outcome; a stack
  key and a build-only key at cleanup; and all three sites driven through
  `remove_staging_path` with the same fake, so they cannot diverge.

**Docs:** the use-case compose page, beside the existing advice on relative
binds: what otto does when a container left files there the login cannot
delete, the one-sentence image rule, that a running stack must be taken down
first, and what the failure asks the user to do.

## Left to the builder

- The result type's exact shape and the names of the builder and the
  ownership judgement.
- How the checks are batched into remote commands (a few commands on this
  path are fine).
- The per-run deadline's value (no deadline parameter: the caller's is
  enforced by cancellation), and how a very large number of top-level names
  is batched or refused.
- Wording of the WARNING and the note, within the content above.

## Recorded for #1551, not addressed here

- A bind such as `../../../x` resolves directly inside the private root,
  outside every stack's tree, and nothing removes it.
- A deploy over a running stack deletes the bind sources of containers that
  are not recreated, when the login can delete them: today's behaviour,
  which this design declines to extend to the root-owned case.
- The first, refused `rm -rf` has already deleted the staged compose files
  and env launcher, so a use-case teardown can no longer read its staging
  back: also today's behaviour, and the reason the take-down command here is
  the by-label one.
