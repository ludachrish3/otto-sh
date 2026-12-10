# Web dashboard

*Reference.*

What the web dashboard shows and how to work it: sources and saving, the
topology view, charts, events, undo and live status. To open it from another
machine or over TLS, see {doc}`serving`.

In both modes, `otto monitor` runs a web server on a free port and prints the
dashboard's address, one URL per network interface, each carrying the run's
access key (`Server running at http://<ip>:<port>/?key=…`). Open one of them
in a browser; {doc}`serving` explains which.

## Views at a glance

The dashboard has two main views, switched from the app bar:

| View | Address | What it shows |
| --- | --- | --- |
| Topology map | `/` (and `/topology`, kept for old bookmarks) | The lab laid out by its data-plane links, with live tunnels on top. Opens on this view. See [Topology view](#topology-view). |
| Fleet grid | `/hosts` | One tile per host, grouped by element, each with its health and a headline metric. Open a host or an element to see its charts. |

Opening an element on the topology map goes to `/topology/<element>`, which
shows that element's hosts.

## What the dashboard shows

A capture, whether it streams in live or comes from a file, renders the same
way:

**Fleet grid**
: Host tiles grouped by element, each with a status dot, a health bar that
  rolls up the element, and a labelled headline metric. A host that is down
  shows how long it has been down instead.

  ![The review dashboard's fleet grid: element-grouped host tiles with a
  status dot, a health-rollup bar per element, and a labeled headline
  metric](../../_static/generated/dashboard-review.png)

**Health, scoped to the viewed range**
: Every status, roll-up and headline reflects the time window the review bar
  is showing. Narrow the range and a host that was healthy across the whole
  session can show down, or the other way round, if that is what the narrower
  window holds. A host counts as **down** once the gap since its last sample
  is more than 3 times its collection interval
  ([Live status, pause, and reconnect](#live-status-pause-and-reconnect)).

**Charts for each host or element**
: Opening a host, or an element, stacks its metrics as charts that share one
  time axis. Panning or zooming one moves the rest of the stack, so a spike is
  easy to line up across series. [Chart gestures](#chart-gestures) lists how
  to drive them.

  ![A host's subject page: the series tree and its chip filters beside the
  top of the synced chart stack, every chart sharing one time axis and the
  session's event markers](../../_static/generated/dashboard-review-charts.png)

**Series and source filters**
: A series tree beside the charts turns single metrics on and off. Chip
  filters narrow the charts by metric group, or by data source: a series
  measured on the host itself, or one reported for it by an external
  management host. A series from an external source carries a badge saying
  where it came from.

  ![An element's subject page narrowed to CPU % by its chip filter: one
  line per member host on a single chart, with the element's hosts listed
  in the series tree](../../_static/generated/dashboard-element.png)

**Events**
: The **Events** panel slides over the page and lists every event in the
  capture, newest first. Clicking a row moves the review bar's range to that
  event's time, padded by 15 minutes either side. If that range falls entirely
  outside the session, a notice says so and the panel stays open. On a source
  you can edit, the same panel has the marking controls described in
  [Marking events](#marking-events).

  ![The Events slide-over: each event's color, label, and start time, newest
  first, with a span's duration after its
  start](../../_static/generated/dashboard-events.png)

**Several sessions**
: A capture that holds more than one session, such as an archive that several
  `--live --db` runs added to, has a session picker. Each entry's tooltip is
  that session's `--label` and `--note`. Each session renders with the lab
  configuration it was captured under, so a change between sessions never
  shows up in the wrong one.

**Export**
: The **⋯** menu's **Export** (**⌘S** or **Ctrl S**) downloads the data the
  tab shows as a `.json` document, edits included, under a name you confirm.
  See [Saving a `.json`: export](#saving-a-json-export).

### Loading a file yourself

You can also give the dashboard a capture yourself, where it offers
**Import**: drag a file onto the window, or use **⋯ → Import** (**⌘I** or
**Ctrl I**). On a `.json` review, Import switches the source the server serves
([Switching source](#switching-source)). With no otto server behind the page,
Import loads the file into the tab only.

### How the page loads its data

When the page opens, it connects to the server's live update stream first, so
it misses no change, then asks the server what it is serving and renders it,
exactly as if you had imported it yourself. Live and review servers answer
with the same document, so the topology map fills in at once either way, as do
the fleet grid and the charts. From then on, the stream adds each new
sample and each edit to what the page shows.

- **A live run that has recorded nothing yet** shows a screen saying it is
  waiting for the server's data, with no Import button, and keeps retrying
  until the first data arrives. The **Reconnecting…** banner shows while each
  retry waits.
- **A page served by a plain static file server**, with no otto server behind
  it, still works: it finds no otto server and falls back to an empty Import
  screen, never a broken page.
- **A hidden tab.** A browser holds only about six connections to one server
  across all its tabs, and each dashboard tab's stream uses one. So a tab that
  stays hidden for 30 seconds closes its stream, and opens a new one the moment
  you come back to it. The new stream brings the tab up to date and keeps a
  paused or pinned view as it was. Switching away and back within 30 seconds
  keeps the stream open.

## Sources and saving

Each URL, which is each running `otto monitor`, serves one source at a time,
and every tab open on it shows that source and the same data. Every source
the server serves takes the same event edits (see
[Marking events](#marking-events)). They differ only in where an edit goes
and how you keep it:

| | Live | `.db` review | `.json` review |
|---|---|---|---|
| Started by | `otto monitor --live` | `otto monitor F.db` | `otto monitor F.json`, or an Import on a `.json` URL |
| An edit goes to | the running session, and its `--db` file when given | the `.db` file, at once | the server's copy of the document; the file itself is never written |
| Every tab shows it, and a reload keeps it | yes | yes | yes, until `otto monitor` stops |
| How you keep it | run with `--db` (see [Persisting data](live.md#persisting-data--sessions)) or `--export` (see [From a script](live.md#from-a-script)), or Export before it stops | nothing to do | Export (**⌘S** or **Ctrl S**) |
| Import another file | not offered | not offered | yes, after a prompt; every tab moves to that file |
| Unsaved-changes badge | never | never | from the first edit until an export |
| Edits are lost by | stopping a run started without `--db` or `--export` | — | switching source (asks first); stopping `otto monitor` (warns in its terminal) |

An edit made in one tab shows in every other tab on the same URL at once,
with no reload, for a `.db` review as much as a `.json` one.

An edit is data, nothing more. An event added or changed in review carries no
mark of having been edited, so whoever reads the exported file sees it exactly
like one recorded live.

An event the file holds without an id, or with an id another event in its
session repeats, is **view-only**: it is listed and drawn, but nothing can
edit, end or delete it.

### Saving a `.json`: export

**Export** is in the **⋯** menu and the command palette, and on **⌘S** or
**Ctrl S**, which replaces the browser's own "save page". It opens a small
dialog with the file name filled in and its stem selected, so typing replaces
the name and keeps `.json`. **Enter** exports.

The name offered is:

- the source's name with `.json` as its extension: `metrics.db` becomes
  `metrics.json`;
- with `-edited` before the extension when the source has unsaved changes:
  `metrics.json` becomes `metrics-edited.json`, and `metrics-edited.json`
  stays as it is;
- `otto-monitor-export.json` in live mode.

Confirming downloads the file to wherever your browser saves downloads.
**Cancel** or **Esc** closes the dialog and saves nothing. The export holds
every edit in every field (id, label, times, colour, dash, and origin: manual
or test), so importing it again gives back exactly what you saw. An older
capture's non-hex colour or unknown dash is kept as it was unless you changed
it.

**Confirming counts as saved.** On a `.json` review the review bar shows a
badge such as **3 changes since export** (**1 change since export** for one) in
every tab, from the first edit until an export. It counts writes, not
differences: an edit you then undo still counts, and so does the undo. Once
you confirm an export, the badge clears in every tab; a change that lands from
another tab while the export is on its way stays counted. A `.db` review never
shows the badge, because its edits are already in the file. Neither does a
live run: with `--db` its edits are in the archive, `--export` writes its file
when the run ends, and with neither nothing is kept on disk, so Export before
you stop it.

**Stopping `otto monitor` with unsaved changes** goes ahead, and prints a
warning in its terminal naming the file it served and the count:

```text
Warning: 3 unsaved changes to metrics.json since the last export are lost.
```

For a single change it reads `1 unsaved change … is lost.` Export from any
open tab first to keep them.

Export before you start `otto monitor` again, too. A restarted server serves
the file as it is on disk, without the edits, at a new URL with a new
[access key](serving.md#access-key). A tab still open on the old URL never
reaches it: it keeps what it shows behind the **Reconnecting…** banner, where
Export still works, and the restart's own printed URL is the one to open.

### Switching source

Only a `.json` URL switches source. On one, every Import (the **⋯** menu,
**⌘I** or **Ctrl I**, the palette, or a file dropped on the window) asks
first. The dialog **Open new.json?** says either "Opening new.json closes
metrics.json." or, with unsaved changes, "Opening new.json discards 3 unsaved
changes to metrics.json. Export first to keep them."

- **Cancel** has the focus, so **Enter** never discards anything. **Open**
  asks the server to serve the new file.
- If another tab edits the source while the dialog is open, **Open** is
  refused and the dialog opens again with the current count. If another tab
  switches the source, the dialog closes.
- A file that is not a monitor export, or that repeats a session id, is
  refused ("Import failed: could not open new.json: …"), and the current
  source and its unsaved changes stay as they were.

A switch moves every tab on the URL to the new file. Every other tab shows the
toast "Source changed to new.json", and every tab's
[undo history](#undo-and-redo) starts again empty, since nothing in it applies
to the new file.

A live URL and a `.db` URL never switch: neither offers Import, and a file
dropped on one is ignored. To look at a file while a live run goes on, start a
second `otto monitor F.json`; it prints its own URL.

With no server behind the page (a plain static file server, as above), Import
loads the file into the tab only. It is view-only, with no marking controls
and no stream, and nothing is shared with other tabs. Reload the page to
return to the empty Import screen.

### While the server is gone

If `otto monitor` stops, or the connection to it drops, while a tab is open,
the tab keeps what it shows and the
[**Reconnecting…** banner](#live-status-pause-and-reconnect) appears, in review
as in live mode. Updates from other tabs stop arriving until the connection is
back.

Export still works, because the tab builds the file from the data it holds.
You can still save a `.json` review's edits after the server has stopped, but
the badge stays, since no server hears about the export. An Import on a
`.json` URL needs the server, and fails until it is back.

## Topology view

![The topology map of a dense lab laid out by data-plane structure:
element nodes with their host counts and health bars, the local node on
the left, three tunnels drawn dashed over the links they ride — ok in
gray, degraded in orange, uncertain faded — and the Key panel
bottom-left](../../_static/generated/dashboard-topology.png)

The topology map is the dashboard's landing view (`/`); `/topology` is an
alias, so existing bookmarks and links keep working. It lays the lab out by
its data-plane links rather than by the management path otto uses to reach
each host; {doc}`../../architecture/subsystems/network` describes the model it
draws from.

- The **lab map** draws each element as one node.
- **Opening an element** (`/topology/<element>`) expands it into its hosts,
  alongside the `local` node for otto's own management path.
- The **fleet grid**, the other view, is at `/hosts`, from the same switcher;
  see [Web dashboard](dashboard.md#web-dashboard).

The **Key** panel, bottom left, explains the two things the canvas encodes:
the class of each link and its health. There are three link classes:

- **static**: from the lab configuration: a declared link, a link derived
  from the hops, or the `local` management star.
- **tunnel**: a live `otto tunnel`, drawn dashed with a wide casing around it
  (the only class drawn with one), so it reads as wrapped around a path rather
  than as a peer of the static links.
- **reports for**: metrics measured by a management host on behalf of a
  subject, rather than by the subject itself.

**Tunnels are a live overlay**, not a snapshot. Each tunnel is drawn along the
links its hop path actually crosses: a pair of consecutive hops follows the
exact path of the link that joins them, where one exists, and a plain segment
between the two nodes where none does. Status styles the whole tunnel at
once, never segment by segment:

- **ok**: the usual dashed stroke with its casing;
- **degraded**: the same shape in a warning colour;
- **uncertain**: the same shape, faded.

Clicking any segment of a tunnel selects the whole tunnel, highlights every
other segment of its path, and opens the tunnel's details in the link
inspector: status, carriers (`present/expected`), protocol, service port, age,
and the ordered hop path.

Tunnel discovery runs at the collector's collection interval and scans the
*whole lab*, whichever hosts are monitored. A tunnel between two hosts that
are not otherwise polled still appears, on the same schedule as every other
metric.

## Chart gestures

Every chart on a host's or element's page shares one set of gestures, synced
across the whole stack the same way panning and zooming are:

| Gesture | Effect |
| --- | --- |
| **Drag** across a chart's plot area | Zoom to that range: on release, the whole stack shows exactly what you dragged. |
| **Ctrl-drag** | Pan the current window instead of zooming, keeping its width. This is **Ctrl** on every platform, not the app's usual per-platform modifier (⌘ on a Mac). |
| **`+`** and **`-`** buttons, one pair per chart | Zoom in or out around the centre of the current window. |
| **Mouse wheel** | Scroll the page, never the chart: the wheel is never taken over for zooming. |

"Sweep span on chart" (see [Marking events](#marking-events)) uses the same
drag for another purpose: while it is armed, the next drag opens the event
editor filled in with the dragged range instead of zooming.

## Marking events

An **event** is a mark on the charts' time axis: a **point event** marks a
moment, and a **span** marks a stretch of time. Every source the server serves
(a live run, or a `.db` or `.json` review; see
[Reviewing a capture](review.md#reviewing-a-capture)) is **editable**: you can
mark events from the dashboard, and [Sources and saving](#sources-and-saving)
says where each source keeps them. Only a file loaded into a tab with no
server behind it has no marking controls.

### From the app bar

**Mark now…** (**⌘E** or **Ctrl E**) opens a small popover for a label, and
stamps a point event at the current time. The live window follows the
server's clock, so the mark shows at once, even when no metric has arrived for
longer than the window. An event dated in the future stays off the window
until the server's time reaches it.

The button's dropdown adds:

- **Start span…** and **End span**: the first opens the same label popover to
  open a span; **End span** closes it at the server's current time. Only one
  span can be open at a time. The dashboard tracks the span it opened, and
  **End span** and **Stop** become inactive as soon as that span ends or is
  deleted, from anywhere: **End now** on its row, the editor, or another tab.
- **Sweep span on chart**: arms a one-shot drag on the *next* chart you drag
  across. Instead of zooming, that drag sets the span's start and end and
  opens the full event editor with them filled in. **Esc** cancels the armed
  gesture before you drag.
- **Add event…**: opens the same editor with a blank draft, for typing exact
  times instead of dragging or marking "now".

### From the Events panel

The **Events** panel carries the same actions, so you never have to leave it:

- A live session's compose row has **Mark**, **Start** and **Stop** buttons.
- A review session, which has no "now" to stamp against, has one
  **Add event…** button instead.
- On an editable session the panel opens with the focus on the compose row's
  first control: the label field in live mode, **Add event…** in review.
- Each row has **Edit** and **End now** controls. **End now** stamps an open
  span's end without opening the editor. Both are absent, not just disabled,
  on a file loaded with no server behind it, and on a
  [view-only event](#sources-and-saving).

### The event editor

Every action above can open the event editor. It has:

- a **Label**, where the focus starts, so you can type at once;
- **Start** and **End** date-time fields, to the second. Clearing **End** turns
  a span back into a point event;
- a row of named colour swatches: **Grey** (the default), **Violet**,
  **Green** and **Red**. The automatic marks of a test run use Grey for a
  test's start, Green for a pass and Red for a failure;
- a **Dash** style for the event's line on the charts (a point event's marker
  line, and the border around a span): `solid`, `dot`, `dash`, `longdash`,
  `dashdot` or `longdashdot`.

Each swatch shows its name in a tooltip when you hover over it or reach it
with the keyboard: **Tab** enters the row on the selected swatch, the arrow
keys move along it, and **Space** or **Enter** picks one. The selected colour's
name also stays beside the label, as in **Color · Grey**. An event whose
colour is not one of the four keeps it as an extra swatch named for its value,
such as **Custom — #00abcd**, and you can switch to a preset and back to it.

**Custom…**, after the swatches (the next Tab stop), picks any other colour.
It opens a popover with a hue wheel around a saturation and brightness square,
and a **Hex** field for an exact value: six hexadecimal digits, with or without
the `#`.

- While the field holds anything else, it keeps what you typed, says "Enter
  six hexadecimal digits, for example #00abcd", and **Use colour** stays
  disabled. Moving the wheel or the square replaces the text with that
  colour's hex value.
- Two previews, **Light chart** and **Dark chart**, draw the event's marker,
  dash and span fill in the chosen colour over each theme's chart background.
- **Use colour** puts the colour in the editor, selecting a preset swatch if
  it matches one. **Cancel**, **Esc** or a click outside discards it; **Esc**
  closes only the popover. Nothing is sent until you press **Save**.

**Saving** sends only the fields you changed, so changing just the label never
rewrites the colour, the dates or anything else. A **Save** that changed
nothing just closes the editor. **Save** stays disabled until **Start** is
complete and **End** is either complete or empty, and, when you add an event
or change the label, until the label is filled in; the reason shows under the
field.

An event colour is always a hex value. An event from an older capture whose
colour is not hex (a name such as `red`) is drawn in Grey. Its colour is kept
as it was, in the archive and in an export, until you pick a new one: the
editor says so under the swatches, and its **Use Grey** button picks Grey for
you. A dash that is not one of the listed styles is drawn as the default dash
and kept. The editor shows it as custom (for example **Custom — wavy**), and
choosing any dash, the default included, replaces it.

Editing or deleting an existing event uses the same panel. **Delete** opens a
dialog that names the event ("Delete event?") and removes it only when you
press **Delete** in the dialog. **Cancel**, **Esc** or a click outside the
dialog closes just the dialog and leaves the editor open. Every change made
here can be taken back; see [Undo and redo](#undo-and-redo).

### When someone else changed the event

When you review a `.db` or `.json` source, an edit, **End now** or a delete
applies to the event as the server holds it now (the archive's row, or the
server's copy of the document), not as this tab loaded it. Because the editor
sends only the fields you changed, a field you did not change keeps what
another tab, or another `otto monitor` on the same `.db` archive, saved
meanwhile.

If the event changes between the server reading it and writing your change,
nothing is written and the tab shows the event as it was saved. The editor
says "This event was changed elsewhere. It now shows the saved version." and
stays open on that version, so you can make your change again. If the event
was deleted meanwhile, the editor closes and a toast says so. **End now** in
the Events panel reports the refusal as a warning at the top of the page.

### Crowded labels

Event labels stack in up to three rows at the top of each chart. Where more
events crowd one spot, the earliest keep their labels and the last visible
label ends in a count such as **(+2)**. Click that label, or Tab to it and
press **Enter**, to list the hidden events. On an editable session each one
opens the event editor; events without an id are listed only.

### Events from a test run

Neither the `monitor` fixture (see
[Monitoring from a test](../../setup/test-recipes.md#monitoring-from-a-test))
nor the run-wide `otto test --monitor` serves a dashboard. Events from
`monitor.event(...)`, and the automatic start, pass and fail marks of
`--monitor` for each test, are recorded into the capture. See them on the
timeline by [reviewing the capture](review.md#reviewing-a-capture):

```console
$ otto monitor <xdir>/test/<timestamp>/monitor.json
```

## Undo and redo

The dashboard remembers the event changes you make in this tab, so a mistaken
mark, edit, end or delete can be taken back. It works on every editable
source: a live run, and a `.db` or `.json` review. A file loaded into a tab
with no server behind it takes no changes, so it has nothing to undo, and the
commands are disabled there.

**Shortcuts**
: **Ctrl Z** undoes the latest change and **Ctrl Y** redoes it; on a Mac they
  are **⌘Z** and **⌘Y**. **⌘⇧Z** (**Ctrl Shift Z**) redoes too. The command
  palette offers the same two commands, named for the change ("Undo delete
  “test fail”"), and disabled while there is nothing to undo.

**Depth**
: The last 10 changes can be undone, newest first, and redone in the other
  direction. The eleventh change forgets the oldest. A new change after an
  undo discards whatever was left to redo.

**The toast**
: Every successful undo and redo shows a short toast such as
  **Undid: delete “test fail”**, with a button for the opposite step (**Redo**
  or **Undo**). It stays longer than an ordinary toast, waits while you hover
  over or focus it, and is announced by screen readers, even while the Events
  panel is open. **F6** moves keyboard focus to the toast from anywhere, the
  Events panel included; **Tab** then reaches its button.

**What is recorded**
: Marks and spans started from the app bar or the Events panel, events added
  in the editor or by sweeping a chart, saved edits, **End span** and
  **End now**, and deletes. Undoing a delete brings back the same event, with
  the same id, label, times, colour, dash and source. Two kinds of event,
  possible only in an older capture, are the exception: one whose label is
  blank, and one whose end is not after its start. No change may store them, so
  undoing such an event's delete is refused, a toast says so, and the step is
  dropped. An undo of an edit puts back only the fields that edit sent. View
  actions (zoom, range, pause) are not part of the history, and neither is
  anything done by another tab, another client or a test run.

**A conflict is skipped**
: If the event was changed elsewhere since your change, undo will not
  overwrite it. A toast says "Can't undo: “test fail” changed elsewhere", the
  tab shows the event as it now stands, and that step is dropped, so the next
  press reaches the step before it. If the archive is busy, or the request
  fails, a toast says "Couldn't undo — try again", and the step is kept for you
  to retry.

**One change at a time**
: The tab sends one event change at a time. While one is in flight, the other
  event controls and the Undo and Redo commands are disabled, and their
  shortcuts do nothing. Nothing is queued: press again once the change
  finishes. The toast's own **Undo** or **Redo** button, pressed meanwhile,
  says "Wait for the current change to finish".

**Where the shortcuts keep their usual meaning**
: **Ctrl Z** inside a text field, a date field or a menu, and while the event
  editor, the mark popover, the palette or the delete dialog is open, does what
  it normally does there. The Events panel is not one of those, so undo works
  from it.

**When the history is forgotten**
: The history lives in the tab only: each tab has its own, even on the same
  URL. A reload or a new tab starts empty. A change of source empties it too:
  in every tab on the URL when an Import switches a `.json` review, whichever
  tab made the switch (see [Switching source](#switching-source)), and in the
  tab itself when it loads a file with no server behind it.

## Live status, pause, and reconnect

While a session is live and healthy, the dashboard shows no connection status
at all: the app bar stays quiet as long as the stream is open and receiving
data.

**Reconnecting.** If the stream's connection drops, a slim amber
**Reconnecting…** banner appears under the app bar for as long as the page is
retrying, and disappears the moment the stream reconnects. The page waits
longer between each retry, up to 30 seconds. The same banner shows while you
review a source the server serves (`otto monitor <source>`), whose stream
carries other tabs' changes. A file loaded into a tab with no server behind it
has no stream and never shows the banner.

**Reconnecting fetches everything again; it never replays.** Just before the
page reopens the stream, it fetches the server's whole current state again,
rather than replaying whatever it missed while disconnected.

**Pause is a view control, not a data control.** **Pause** and **Resume** are
one icon button in the app bar's right-hand group. Pausing freezes the visible
time window; it does not stop the data. New samples keep arriving in the
background, so **Resume** catches up at once, with no gap to fill. "Paused"
means live mode with a pinned range, so picking a custom range yourself (a
chart drag-zoom, for example) pauses too, and toggling pause from either state
resumes following the newest data.

**Historical context.** In review, and for a file imported with no server
behind it, the review bar shows a **HISTORICAL** badge; the app bar never
does.

**A silent host dims.** A host's health comes from the gap since its last
sample: a host goes **down** once that gap is more than 3 times its
collection interval. In live mode the check runs against a moving "now", on a
clock that ticks at the collection interval, rather than against the end of a
fixed range.

## See also

- {doc}`index`: every `otto monitor` option.
- {doc}`serving`: the access key and which URL to open.
- {doc}`review`: opening a saved capture.
- {doc}`metrics`: what each chart measures.
