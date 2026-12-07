# The JSON backend

*Reference.*

Keep reservations in a JSON file with the built-in backend: its settings, its
file format and where to put it. To connect your team's own scheduler instead,
see {doc}`../../extend/reservation-backends`.

The built-in JSON backend is the fastest way to experiment and, for small
teams, a perfectly adequate production setup.

## Settings

Add a `[reservations]` table to your project's `.otto/settings.toml`:

```toml
[reservations]
backend = "json"

[reservations.json]
path = ".otto/reservations.json"
```

| Key | Type | Default | Description |
| --- | ---- | ------- | ----------- |
| `[reservations] backend` | string | required | `"json"` selects this backend. |
| `[reservations.json] path` | path | required | The reservation file. A relative path anchors to the project root, and `~` is expanded. An empty string is refused. |

## Example

Create the file the `path` setting points at:

```json
{
  "version": 1,
  "reservations": [
    {"user": "alice", "resources": ["rack3-psu", "smartbits-07"]},
    {"user": "bob",   "resources": ["rack4-psu"], "expires": "2035-01-01T00:00:00Z"}
  ]
}
```

That is the whole setup. Every gated command ({doc}`index`) now refuses to
start on a lab whose required resources the current user does not hold, and
the error names each missing resource and who holds it:

```console
$ otto --lab example_lab reservation check
 reservations required by lab example_lab for
           chris (1 host(s) in play)
╭────────────────┬───────┬─────────────┬──────╮
│ resource       │ level │ owner       │ held │
├────────────────┼───────┼─────────────┼──────┤
│ example-device │ lab   │ example_lab │ no   │
╰────────────────┴───────┴─────────────┴──────╯
User 'chris' does not hold all resources required by lab 'example_lab'. Missing:
  example-device  lab example_lab  (held by: alice until 16:00)
```

The backend reads the whole file, so it can name other users' bookings in
`held by:`. A resource that no entry covers reads `(held by: nobody)`.

## File format

The top-level object has two keys, and any other key is refused:

`version`
: Required. The schema version, which must be `1`.

`reservations`
: Optional; an absent list holds no reservations. Each record has:

  * `user` *(string, required)*: the reservation-system user name.
  * `resources` *(list of strings, required)*: the resource identifiers the
    user holds. Each must match byte for byte an identifier the lab declares,
    at any of the three levels: the `labs` table entry, an element, or a host
    entry ({doc}`index`). otto normalizes nothing.
  * `expires` *(string, optional)*: an ISO-8601 timestamp. A trailing `Z` is
    accepted, and a time with no offset is read as UTC. An entry whose expiry
    has passed is ignored. Leave it out for no expiry.

  Any other key in a record is refused.

A user may appear in several records: the effective set is the union, so a
booking source with several entries for one person needs no merging first.

The file is read each time a check runs, not when otto starts, so an edit
takes effect on the next command.

## Errors

A problem with the file surfaces when the backend answers, so the message
carries no `-R` hint (see {doc}`skipping`). Each run exits 1:

| Message starts with | Cause |
| ------------------- | ----- |
| `Failed to read reservation file <path>:` | The file is missing or unreadable. The OS error follows. |
| `Malformed JSON in reservation file <path>:` | The file is not valid JSON. |
| `Invalid reservation file <path>:` | The JSON does not match the format above. Each problem is listed. |

For example, a record that spells `resources` as `resource`:

```text
Error: Invalid reservation file /…/.otto/reservations.json: reservations.0.resources: Field required [type=missing]; reservations.0.resource: Extra inputs are not permitted [type=extra_forbidden]
```

A wrong `version` reads `version: Input should be 1 [type=literal_error]`.

## Choosing a location

Two common layouts work well:

- **Checked in.** Put `reservations.json` under `.otto/` in the project and
  commit it. Reservation changes land as normal pull requests, and the git
  history shows who had what and when. Good when changes are rare and a
  review is welcome.
- **Shared volume.** Point `path` at a file on a networked volume, such as
  `/mnt/team/reservations.json`, or at a path some other tool keeps in sync.
  Good when reservations change through the day and a pull request for each
  would be absurd.

Relative paths resolve against the project root; see
{doc}`../../configuration/settings`.

## See also

- {doc}`index`, for what the gate requires.
- {doc}`check`, to try the file against a lab.
- {doc}`windows`, for how `expires` drives the expiry warning.
- {doc}`../../extend/reservation-backends`, to connect a real scheduler.
