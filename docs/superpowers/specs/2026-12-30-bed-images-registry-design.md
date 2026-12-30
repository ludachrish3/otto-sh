# Ready-made images for the bed on GitHub

Issue #2457. It replaces the first paragraph of "4. Images" in `2026-12-22-bed-on-github-runners-design.md`, which left
publishing out and named when it would come back: when downloads prove unreliable. They did (#2456).

## The problem

Every bed lane on GitHub builds its container images itself, and `coverage-bed-guests` and `docs-captures-check` also
make two Zephyr workspaces with their virtual environments and SDKs. Each run fetches the same things again from the
Ubuntu archive, GitHub, PyPI and the Zephyr releases. That costs time, and each download can turn a required check red
for a reason outside the change.

Measured on GitHub's runners on 2026-12-30:

| | Made in the lane | Compressed | Fetched instead |
|---|---|---|---|
| `host` image | 72 s | 0.37 GB | not measured |
| `busybox` image | 156 s | 0.62 GB | not measured |
| `modules` image | 130 s | 0.62 GB | not measured |
| `zephyr` image | 70 s | 0.46 GB | not measured |
| workspaces, virtual environments, SDKs | 316 s | 3.24 GB | 35 to 45 s to pull 3.2 GB, 83 s to unpack |

## Decided by the maintainer

- The images are kept in GitHub's container registry (GHCR), and they are private: public ones would make this project a
  distributor of the GPL software in them.
- Only `main` publishes, and a lane takes an image by its digest.
- `main` signs what it publishes, and a lane takes nothing that `main` did not sign (section 6).
- When an image cannot be fetched, the run makes it itself, and the log says so.
- This project has the role Write on the package, not Admin, so that no workflow can remove anything. The maintainer
  removes old images by hand, now and then.
- The guest files and the copies of the Docker Hub images follow later. The local bed uses none of this.

## Goals and limits

- A lane whose inputs `main` already published makes no image and no workspace, and so needs no apt for the images, no
  PyPI and no Zephyr or SDK download for them. Some downloads stay and can still fail: the packages that a lane installs
  on the runner itself, and those that the reboot guest installs at its first boot.
- A lane never runs on an image that does not match its checkout.
- No new way for a required check to go red: whatever fails about the registry ends in today's path, with the time and
  the disk that path needs.
- Not a goal: a faster firmware build (it is cached already), images for ARM machines, a smaller workspace.

## Approaches

1. **GHCR, by a hash of the inputs, today's build as the fallback (chosen).** No size limit that matters, no expiry, and
   the path that remains when it fails is the one that runs today.
2. **The Actions cache.** It holds 10 GB in all. One set of these images is about 5.3 GB, and a second set, while an
   input changes, would push out the others.
3. **An artifact of each run.** It shares one build between the lanes of a run, but every run still downloads everything
   once, and the lanes wait for the slowest build.

## The design

### 1. One package, one name for each content

There is one package, `ghcr.io/ludachrish3/otto-sh-bed`, so there is one set-up by hand (section 3). Its tags are
`<part>-<key>`. A part is an image target of `scripts/bed/image/Dockerfile` (`host`, `busybox`, `modules`, `chaos`,
`zephyr`) or `workspaces-<group>`, for the groups that a lane of `scripts/bed/hosted.py` builds products for.

A key is a hash over what decides the content, and every key holds the part's name, the machine type and the part's
revision, a number in `ready_images.py`:

- **An image:** the Dockerfile, an ignore file if there is one, and every file that a `COPY` of the target or of a stage
  below it takes: its path, its mode, a link's target and its bytes. The names come from the Dockerfile. A form that the
  reader does not know (`ADD`, a new kind of mount) is an error, never left out in silence. The one file that is
  mounted, the SDK's host tools, is pinned in `zephyr_guests.json`, which the `chaos` stage copies, so its pin is in the
  key already.
- **Workspaces:** from the machinery behind `zephyr_build.sh inputs`, without the guests' rows, overlays and modules:
  the recipe files and the group's versions, SDKs and patches. Besides those the install root, because virtual
  environments and CMake registrations hold absolute paths, the version of the runner's Python, and a number for the
  layout of the archive.

A key names a recipe, not every byte: packages from the Ubuntu archive and PyPI, and what the SDK's own installer
fetches, are as they are on the day. So **a part is made once for each key and never replaced**. A lane sees new
packages when an input changes and not from one day to the next, which is steadier than now. The other side: the pull
request that changes an input meets all the package changes since the last one at once. Each part holds a list of what
was installed (packages, the workspaces' commits), so that such a red is explained by comparing two lists.

A key that cannot be computed means "make it here" in a lane. A unit test holds the reader to the Dockerfile as it is,
so that a form it does not know is red before the merge.

`scripts/bed/ready_images.py` owns the names, the keys, the fetch and the publishing. How a part is made stays where it
is: `runner_bed.build_command` and `zephyr_build.sh workspaces`.

### 2. Publishing

A new workflow, `bed-images.yml`, runs on a push to `main`, every night, and by hand. It has a job for each part, which
runs only for this project and `refs/heads/main`, whatever started it. Only these jobs have `packages: write`, and
`id-token: write` and `attestations: write` for the signature. For each part whose key has no tag, or a tag whose
content `main` did not sign, it makes the part from the checkout with today's commands, never from a run's artifact or
cache. The `zephyr` image needs the SDK's host tools, which a lane has from the firmware job: `zephyr_build.sh` gets a
verb that only downloads that file and holds it to its pin, with the function that `build` uses. The content is uploaded
first and the tag last, so that a tag always names something whole. The job then signs the digest that the registry gave
for its own upload, never one it looked up by the tag. GitHub keeps the signature; it is not put into the package. A
lane that comes between the upload and the signature makes the part itself, and what a cut-off run left unsigned is made
again by the next run. When the job cannot tell whether a part is signed, because a service does not answer, it changes
nothing and is red.

A part can be whole and still wrong: a fault in that day's packages. No lane has run on those bytes before, and the part
is not replaced by itself, so every lane that takes it is red. The way out is a pull request that raises the part's
revision. That is another key, so its own lanes make the part themselves, and `main` publishes a new one after the
merge. The bad part stays signed, but no lane asks for its key again, as long as the number is never lowered: a revert
of such a pull request raises it once more instead.

It fails, and pushes nothing, unless it can read that the package exists and is private. A push by a workflow to a name
that does not exist creates a public package (measured), and GitHub says that a public one cannot be made private again.
A failed publishing run is red on `main`, where it is seen, and holds up no pull request.

Nothing is removed by a workflow. The maintainer removes old versions on the package's page: everything but the newest
version of each part can go. A lane whose version is removed between two steps makes the part itself, as after any other
failed fetch. Images are pushed without the attestations that Docker's builder adds, which the registry shows as
versions with no tag, so that the page holds one version for each part and key. Runs of this workflow never overlap (one
concurrency group).

### 3. The set-up by hand, once

The maintainer's token with `write:packages` pushes a first version of random bytes, which should create the package
private; a check without a login shows whether it did. In the package's settings on GitHub, this project gets the role
Write. Then the proof, still with random bytes: a workflow pushes a second version, the package is still private, a read
without a login is refused, a lane's token can read, the workflow's token can tell that the package is private, it
cannot remove a version, and it can sign one so that a lane's token can check the signature. If its token cannot read
the visibility, the check is a request without a login that must be refused and the same one with the token that must
succeed. Only after that is a real part pushed. The token's extra right is taken away again.

### 4. Fetching in a lane

`packages: read` goes to the two jobs that run lanes and to both workflows that call `bed.yml` (`ci.yml` and
`nightly.yml`), because a called workflow cannot have more than its caller gives.

The decision "fetch or make" is made in one place for each kind: in `runner_bed.up`, where an image is built today, and
in the step that makes the workspaces. Each asks `ready_images.py`:

1. Compute the key from the checkout and ask the registry once for the digest of its tag.
2. Check the signature of that digest and that the content was made for this key (section 6).
3. Fetch by that digest. An image runs by the ID that was pulled, and Docker is told never to pull by itself. A local
   image of the same name counts for nothing.
4. In every other case (no such tag, no valid signature, a signature that cannot be checked, another part or key, a
   refused login, too many requests, an error of the server, a broken stream, a wrong hash, a limit that ran out) make
   the part with today's commands.

The step's summary has a line for each part: fetched, or made here and why. All fetches of a lane together, with every
question to the registry and the check of the signature, have a limit of 8 minutes that ends the fetching process from
outside, and the limits of the step and the job grow by that much, so that a slow registry never takes the time that
making the parts needs.

A pull request that changes an input makes the part in each of its lanes, which is as slow as every run is today.
Building it once and sharing it would need an artifact of several GB and a job that all lanes wait for. It can be added
if such pull requests turn out to be common.

### 5. Workspaces are files, not an image to run

The tests build on the runner, under `/home/vagrant`, so the workspaces must be there as files. Pulling them as a Docker
image and copying them out would hold about 14 GB twice. They are one compressed archive in the package. `fetch` streams
it from the registry into `tar`, without root's rights, and hashes it on the way.

It runs before the job makes the install root, which does not exist on a fresh runner, and unpacks into a new directory
beside it. Only when the hash is right is that directory renamed to the install root, in one step. Making the directory
and the rename need root's rights, the unpacking does not. If the install root exists already, nothing is fetched. When
the hash is wrong or the stream breaks, the new directory is removed first and the lane makes the workspaces after that,
so a part of a tree is never taken for a whole one and the disk holds one tree at a time. The archive has a fixed list
of directories (the workspaces, their virtual environments, the SDKs, the CMake registrations), and nothing else of the
home it was made in: no git credentials and no configuration of pip.

One stream is the start. Several side by side are worth their extra failure cases only if a measurement says so.

### 6. Who can read and write

- **Pull requests** run with a token that reads the package. A branch of this project can ask for more in its own
  workflow file, and everybody with write access to the project can push such a branch without a merge. So the right to
  write to the package does not show that `main` made what is in it.
- **The signature** shows it. `bed-images.yml` signs with GitHub's artifact attestations (`actions/attest`), whose
  certificate names the workflow file and the branch it ran from; no key is kept anywhere. A lane takes the manifest,
  whose hash is the digest, and asks `gh attestation verify` for this project, this workflow file, the source
  `refs/heads/main` and a runner of GitHub's own. A branch can sign too, but its certificate names that branch, so it is
  refused: only a run of the workflow on `main` gets a certificate that names `main`.
- **The whole tag, part and key, is in the signed content:** a label of an image, an annotation of the workspaces'
  manifest. A lane compares it with the tag it computed. Without that, a person who can write could give an old image
  that `main` did sign the tag of a new key, or give one part the name of another.
- **What the signature does not stop:** a person with write access can put something unsigned in the place of a part.
  The lanes then make the part themselves. The next run on `main` puts it right when the content has no signature or is
  a signed part of another tag. When it carries the signature of a branch, the run cannot tell that from a fault of the
  service: it is red and names the part, and the way out is a higher revision. Nobody's workflow can remove a version or
  the package, because the role is Write. What is merged to `main` is trusted, as today.
- **What becomes public:** the project is public, so the signatures are in a public log that keeps them for ever: the
  parts' names and digests, the commit and the workflow. The content is not.
- **Forks:** GitHub's documentation says that forks of a public project may be able to read a private package the
  project was given access to. It does not say when, and it cannot be tried without a second account. The checks are
  safe both ways: a run that may not read makes the parts itself. If forks can read, a person who opens a pull request
  can copy the images. Nothing in them is secret, but "private" is then not a promise that nobody else ever gets them.
- **Dependabot** is treated like a fork: no secret, and the fallback when it cannot read.

## Proof before it counts

- Unit tests: a key changes with each kind of input and with nothing else; every case of section 4, point 4, ends in the
  local build; a broken archive leaves nothing behind; content without a signature, signed from another branch or by
  another workflow, or made for another key, is refused and made in the lane; publishing refuses a missing and a public
  package and any other branch than `main`.
- On GitHub: every lane once with fetched parts and once without, with the same results; one run with a changed input;
  one part signed from a branch, which every lane refuses; one run whose registry address does not answer; the free disk
  at the worst moment, a fetch that fails late and the build after it.
- The time of each lane before and after, on the issue. If fetching a part is not faster than making it, that part is
  not published.

## Steps

1. The set-up by hand and its proof with random bytes.
2. The first pull request: `ready_images.py` and `bed-images.yml`. After its merge `main` publishes and signs all parts.
   No lane changes.
3. The second pull request: the lanes fetch, the workspaces and the images. It is tried against what `main` published.
4. The documentation in `docs/contributing.md` ("The bed on GitHub") with each step.
