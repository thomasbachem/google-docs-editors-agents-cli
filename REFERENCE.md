# Reference

The behaviour behind the shorter claims in the usage text, and the two ways to configure it: the
in-process API and the environment variables. Everything here was measured against the live API –
`AGENTS.md` says why that is the rule rather than a boast.

## Quota, measured

The per-minute limit counts **calls**, not requests, over a sliding 60-second
window. That one sentence decides how a generator is written: without it people
send 54 individual updates where one would do.

Two measurements from a real build on 2026-09-04, not from these scratch
surfaces:

- A full build makes 30 reads and 25 writes in 39 s. Since the window is 60 s,
  no more than about one and a half builds ever overlap in it, so the worst
  window sits at **46 of 60** – whether two runs follow each other or three.
- 1543 formatting requests weighed **414 KB in a single `batchUpdate`**: far
  under any payload limit, and one call against the quota. Splitting them into
  bundles buys nothing.

`GAPI_STATS=1` makes a run say what it spent, on stderr as it exits:

```
gapi: 55 API call(s) – sheets read 30 (peak 24/60s), sheets write 25 (peak 21/60s); 512 KB sent, largest 414 KB
```

The **peak** is the one to read. It counts the busiest 60 seconds, which is what
the limit compares against – a run making 90 calls over five minutes is nowhere
near it, whatever the total says. Reads and writes are
metered separately by Google and counted separately here, told apart by HTTP
method. The **largest single payload** is likewise the figure that decides
whether a bundle needs splitting, against a cap around 2 MB; the total sent does
not.

One count is one call issued. A request the client library retried inside its
own backoff spends the quota again without passing through the counter, so
after a run that hit 429s the real usage is a little above what it reports.

### Across processes

`Calls` lives in one process, so a build that fans out defeats a per-process
peak: eleven generators finishing inside 45 seconds each see a fraction of one
window, and it is their sum Google meters. Set `GAPI_STATS` to a **path**
rather than `1`, and every process appends there while all of them read the
whole file:

```sh
GAPI_STATS=/tmp/build-calls.jsonl ./bauen.py
```

```
gapi: 55 API call(s) in 11 processes – sheets read 30 (peak 24/60s), …
```

That also survives a runner which swallows stderr, since the file outlives the
processes that wrote it. Three properties worth knowing:

- **Append-only, one short line per call.** Concurrent writers therefore keep
  every entry – a read-modify-write (even a `.tmp` + `os.replace`) would keep
  whichever process finished last and silently drop its siblings.
- **Wall clock, not monotonic.** Python only defines a monotonic reading against
  others from the same process; it happens to be boot-relative on macOS and
  Linux, but a shared file should not rest on that.
- **The caller owns the file.** It is never truncated here, because a process
  that truncated it would take its siblings' entries with it – so remove it
  between runs, or the totals keep counting the run before.

**Warnings do not travel this way, deliberately.** The write warnings and the quota notices go to stderr,
which presupposes a reader — and a pipeline has none. Collecting them belongs to whoever *starts*
the processes and already holds the streams, not to the tool that only emits them: a runner that
captures stderr per generator can name the lines it saw beside the usage line, rather than piping
eleven generators' output into its report. Putting the collection point in the tool would mean
broadcasting warnings whose false-positive profile is still being found — a wrong warning in a build
report is worse than an unseen one on a stream.

An unusable path warns once and falls back to counting that process alone. In
process, the same numbers sit on `gauth.calls` without the env var:

```python
gauth.calls.counts()               # {("sheets", "read"): 30, …}
gauth.calls.peak("sheets", "write")
gauth.calls.records()              # every call of the run, the file's when shared
```

A runner that swallows stderr can print the collected summary itself once the build is done —
`Calls` reads any such file, not only one it wrote:

```python
print(gauth.Calls("/tmp/build-calls.jsonl").report())
```

Printing it yourself in a process that also has `GAPI_STATS` set gets you the line twice — the
import registered an exit hook. Drop that one:

```python
atexit.unregister(gauth.print_stats)
```

## Unstacking a sheet

`gsheets objects <sheet>` counts duplicates; `--duplicates` prints the
`batchUpdate` requests that remove them, and sends nothing:

```sh
gsheets batch <sheet> "$(gsheets objects <sheet> --duplicates)"
```

It earns its keep only where a generator does **not** delete its own objects before re-adding them —
one that cleans up after itself never stacks in the first place. On the one workbook this has been
pointed at, across roughly ten builds, it has reported `no duplicates` every time.

Two things make this worth a flag rather than a hand-written batch.

**Conditional formats are deleted by index**, and each delete shifts every later
rule down one. On rules `[A, A, B, B, C]` the duplicates sit at 1 and 3; removing
them front to back deletes a `B` and then `C`, leaving a duplicate standing and
losing the unique rule. The requests therefore come highest index first, which
is correct because one `batchUpdate` applies its requests in order. Verified
live: five stacked rules with thresholds `1,1,2,2,3` came back as `1,2,3`.

**It compares whole objects**, on a wider field mask than the summary uses. Under
the summary's `charts(chartId,spec.title)` two charts both titled "Umsatz" are
identical, and they are not the same chart – the mask trap again, this time able
to destroy work. It costs no extra call: the wider mask carries no row or column
sizes, so it drops `includeGridData`.

Which kinds can stack at all was settled against the live API rather than reasoned about, by trying
to create each duplicate:

| Stacks silently | Cannot be duplicated |
|---|---|
| conditional formats, protected ranges, charts, developer metadata | merges, banded ranges, filter views |

Google refuses the second one in the right-hand column outright — a banding with *"Einem benannten
Bereich … können keine weiteren abwechselnden Hintergrundfarben hinzugefügt werden"*, a filter view
with *"Dieser Ansichtsname ist bereits vorhanden"*, and since a filter view compares equal only when
its title matches, an identical pair is unreachable. Those kinds are therefore never emitted, and
neither are dimension groups — for a different reason: deleting one by its range lowers the depth
rather than removing a copy. Every delete shape that *is* emitted was applied to a real duplicate
and checked.

## Comments: which cell

Comment threads – the side panel, not cell notes – come from the Sheets API itself since
2026-09-30, when Google made them generally available. `spreadsheets.get` with
`commentsViewMode=COMMENTS_VIEW_MODE_INCLUDED` returns `comments`, each thread with its
`anchorId`, `status`, `plainTextQuote`, head post and replies, and every sheet's
`commentAnchors`, each an anchor id with a `GridRange`. The ids are Drive's: a thread's
`commentId` is its Drive id, and its anchor the `{"type":"workbook-range","uid":0,"range":"…"}`
Drive reports, which until then no Sheets read resolved. Client libraries before 2.201.0 refuse
the parameter as unexpected, and 2.201.0 needs Python 3.10 – on Apple's 3.9 pip stops at 2.198.0 –
so the tools add it to the request's URI themselves.

What held, measured on 2026-10-11 on the scratch sheet, the Comments pane checked in the editor:

| Change | The anchor | Comments pane |
|---|---|---|
| rows inserted above | follows (B3 -> B5) | – |
| cell moved with `cutPaste` | follows (E7 -> G7, then F7 when column D went) | – |
| thread resolved | keeps its range | – |
| a second thread on the same cell | an anchor of its own, the same range | – |
| **the comment's row deleted** | stays on its tab, the range empty (`startRowIndex` = `endRowIndex`) | `Tabellenblatt1 · Zeile weg`, no cell |
| **the comment's column deleted** | likewise, the columns empty | `Tabellenblatt1 · Spalte weg` |
| **the comment's tab deleted** | on no tab at all | "Originalinhalt gelöscht" |
| comment made in the editor on C2:D3 | one cell, C2 | `Tabellenblatt1 · C2` |
| comment made through Drive, no anchor | no `anchorId` | "Originalinhalt gelöscht" |

So `comments` is one read, and a deleted row, column or tab is a fact of the read rather than a
guess – until then the tools placed threads through an XLSX and an ODS export, where an orphan
showed as A1. `plainTextQuote` arrives HTML-escaped (`Zusammen &amp; &lt;&#252;&gt;`), the posts
do not. The read is not paged: 250 threads made on the scratch sheet in one `batchUpdate` all came
back in one read, with no page token beside them (measured 2026-12-09), and so did 250 threads on
one passage of the scratch document.

**Creating** a thread is `insertComment` in a `batchUpdate`: a `GridCoordinate` and the text. The
marker shows on that cell and the pane heads the thread with tab, cell and quote, as for one typed
there – checked on two cells. A coordinate on the covered half of a merge (F2 of E2:F2) is accepted
too, listed in the pane as F2 and shown on no cell, which is why `comment` refuses one. Past the
grid it is refused: `GridCoordinate.rowIndex[5000] is after last row in grid[996]`.

**Answering** is `addCommentReply`, with `content`, or with `commentAction` `RESOLVE` or `REOPEN`
and the text optional. Google takes a resolve on a thread already resolved, adding another status
line each time – as it did through Drive – so `resolve` and `reopen` read the state first and send
nothing when it is already there. `deleteComment` removes a thread its requester started, one made
in the editor included.

None of it needs Drive: reading, creating and answering all worked with a token narrowed to
`spreadsheets`, and as a commenter on another account's spreadsheet – Drive's `canEdit` false.

What does show on a cell besides is a **note**, written through the Sheets API with `repeatCell` and
`fields: "note"` – `gsheets note` for one range, `note-many` for several in one call, `""` to
clear. Measured on the scratch sheet, the single-cell, multi-line and merge notes also checked by
hovering: a single cell, a range and a multi-line note all land, and a note on the covered half
of a merge (F2 of E2:F2) is dropped while the call still counts the cell – the same silent
discard a value gets. Named on the merge's top-left, or across the whole merge, it lands on the
top-left. Both commands read the tab's merges with the tab ids and warn on the first case. A note
is not a thread: nothing replies to it or resolves it.

## Comments in a document: which text

`documents.get` with the same parameter returns `comments`, and each tab's
`documentTab.commentAnchors`, a map from anchor id to its `ranges` – indices counted in UTF-16, as
every other index. It refuses unless inline suggestions are asked for too: `Comments may only be
explicitly included if inline suggestions are also explicitly requested`, so the read sets
`suggestionsViewMode=SUGGESTIONS_INLINE`, whose indices are the ones an edit addresses. The first
tab's ranges carry no `tabId`; the second's do.

Measured on 2026-10-11 on the scratch document:

| Case | The anchor |
|---|---|
| after an emoji | the range in UTF-16, exactly |
| across two paragraphs | one range over both, the quote holding the `\n` |
| in a table cell | the cell's text |
| in the second tab | in that tab's `commentAnchors` |
| in a footnote | in its tab's, with the footnote's `segmentId`, counted within the footnote |
| paragraph inserted above | follows |
| text inserted right before the word (`Neuer ` before `Anker`) | on `Anker` alone |
| the word replaced (`Wort` -> `Neuwort`) | widens to `Neuwort`; the quote keeps `Wort` |
| thread resolved | keeps its range |
| **the sentence deleted** | gone from every tab, the thread still open |
| comment made in the editor on `Absatz` | its range, [41, 47) |
| comment made through Drive, no anchor | no `anchorId` |

The Docs pane heads a thread whose text was deleted "Originalinhalt gelöscht", measured before.
`comments` prints the text a range holds now and the quote where the two differ – but Google trims
the quote, not the range: a thread on `weite ` is quoted `weite`.

**Creating** a thread is `insertComment` with a `range`, highlighted in the Docs interface as one
made by hand (checked on two words). An empty range is not refused but widened to the word around
it – [3, 3) became `Erste`, [1, 6) – which is why `comment` refuses one. Past the end:
`Index 899 must be less than the end index of the referenced segment, 48.` Answering, resolving
and deleting work as in a spreadsheet, and so does the scope: `documents` alone, and as a
commenter, who may comment but not edit – `Write access is required, comment-only access is not
sufficient`.

Not measured: a comment on a chip, an image or a footnote mark, or in a header, a footer or a child
tab – the code reads a child tab's anchors as it reads any tab's.

## Suggestions in a document's text

A pending suggestion – text proposed in suggesting mode, not yet accepted – sits in the text itself,
the suggested words and the ones they would replace both there. Measured on 2026-12-05 on the
scratch document, three suggestions written with `writeControl.writeMode: SUGGEST` and read with
the default view mode, which came back as `SUGGESTIONS_INLINE` for the owner:

| Suggested | The runs |
|---|---|
| `darin` -> `drin` | `drin` with `suggestedInsertionIds`, then `darin` with `suggestedDeletionIds` – one id on both |
| a new paragraph | one run, its `\n` included, with `suggestedInsertionIds` |
| `bleibt` deleted | the run with `suggestedDeletionIds` |

Both halves count in every index: on 2026-10-11, an insert placed by counting a pending
`Dritter` -> `Letzter` in full landed exactly where intended. So plain text reads them run together,
`drindarin`, which `get` used to print. Now `index` keeps that text – it is what the indices count –
and adds a row per suggestion with its range and id, while `get` marks them in CriticMarkup:
`{++drin++}{--darin--}`, a suggested paragraph break as `¶` inside the marker. The document's own
list, `Document.suggestions`, comes with the read that carries the comments – masked to
`suggestions(suggestionId,status,summaryText)` it is a few hundred bytes – and gives each suggestion
as `OPEN`, `ACCEPTED` or `REJECTED` with a summary in the account's language
(`Löschen: "bleibt"`). A `deleteSuggestion` with the id withdraws one without a trace, gone from
that list too; a rejected or accepted one stays in it.
Google's reference has the default view mode drop suggestions for a reader with view access only –
not measured, and such a reader cannot edit, so no index of theirs is ever used.

`replace` – `replaceAllText` in edit mode – treats the two halves differently, measured the same day
on those three suggestions:

| `replace` | Count | Afterwards |
|---|---|---|
| `bleibt`, proposed for removal | 0 | untouched, still proposed for removal |
| `drin`, proposed for insertion, with `innen` | 1 | `innen` is ordinary text; the paired `darin` stays proposed for removal, alone |
| `Neuer`, the start of a proposed paragraph, with `Anderer` | 1 | `Anderer` is ordinary text; the rest of the paragraph stays proposed |
| `innendarin`, across the pair | 0 | – |
| `mit dr`, settled `mit ` and proposed `dr`, with `mit DR` | 1 | `DR` is ordinary text; `in` stays proposed |
| `Zweiter Teil .`, as if the proposed `bleibt` between were gone | 0 | – |

So text proposed for removal is never matched, nor matched across: it splits the text it sits in.
And replacing anywhere in a proposed insertion, even part of it, turns what is replaced into an edit
of your own, the rest of the suggestion left pending – without an error, on someone else's
suggestion as on yours.

Writing one is `writeControl.writeMode: SUGGEST` on the batchUpdate – documented in the live API
description (revision 20261202, beside `EDIT`), though not in the copy the client library bundles,
which also lacks the three requests that settle one. Measured on 2026-12-09 on the scratch
document, each request sent in that mode:

| Request in suggest mode | What it left |
|---|---|
| `replaceAllText` `darin` -> `drin` | `occurrencesChanged: 1`, and `drin` proposed for insertion beside `darin` proposed for removal |
| `insertText`, `deleteContentRange` | a proposed insertion, a proposed removal |
| `updateTextStyle` bold | a suggested style change – `suggestedTextStyleChanges` on the runs, which `get` and `index` do not show |
| `insertTable` | a table carrying `suggestedInsertionIds` |
| `createNamedRange` | refused, HTTP 400: "Request does not support application as suggestion" – not applied as an edit |
| `acceptSuggestion` | the proposed text became ordinary text; the list marks the suggestion `ACCEPTED` |
| `rejectSuggestion` | the suggestion was gone from the text; the list marks it `REJECTED` |

So `--suggest` is offered where `get` and `index` show the result – the four commands that write
text – and on `batch`, where Google's refusal of what it cannot suggest keeps a suggestion from
quietly becoming an edit. The document's suggestion list keeps every settled one, so it grows with
the history; `index` reads the pending ones off the text instead.

Settling one twice raises nothing, every request answering `{}` – measured the same day:

| Sent to a suggestion already settled | The text | Its status in the list |
|---|---|---|
| accept an accepted one, reject a rejected one | unchanged | unchanged |
| accept a rejected one | unchanged – its text stays gone | **`ACCEPTED`** |
| withdraw an accepted one | unchanged – its text stays | **gone from the list** |
| accept one whose text an edit had deleted | unchanged | was already `REJECTED` – Google sets that itself – then **`ACCEPTED`** |

The text never changes twice; what was decided does, in silence. So `accept`, `reject` and
`withdraw` – and any write carrying `acceptSuggestion`, `rejectSuggestion` or `deleteSuggestion`,
`batch`'s included – first read the list masked to `suggestions(suggestionId,status)` and refuse
every id not `OPEN`, naming what it is – and an id given twice in one write, since the status is
read once before it. That status is what decides, rather than the text: it covers every tab in one
small read – a suggestion in the scratch document's second tab was listed and accepted by its id
(measured) – and it followed the text in each case measured. Between that read and the write,
someone settling the same suggestion in the editor is not caught; the window is one request long.

## Smart chips

Settled on 2026-09-14 on the scratch sheet: `chipRuns` **read** with a token holding no Drive
scope, while **writing** a file chip without one is refused – `HTTP 403: The request scopes are not
sufficient for reading from Drive` – and accepted with it, the placeholder `@` then replaced by the
file's title.

Which Drive scope, measured on 2026-10-11 with tokens narrowed per scope, writing a Sheets chip and
a Docs `insertRichLink` to two documents: the scratch document, which the app is authorized for
(`isAppAuthorized: true`), and one made in the editor on another account and shared with this one.

| Token | Own, app-authorized document | Shared, editor-made document |
|---|---|---|
| no Drive scope | 403, both | 403, both |
| `drive.readonly` | written, both | written, both |
| `drive.file` | written, both | refused: `Error fetching chip data: Permission denied.` |
| `drive` | written, both | written, both |

Every written chip showed the file's title. The 403 names all three scopes as acceptable, and
`drive.file` passing the first column proves nothing about a file the app never touched – hence
`drive.readonly`.

## Copying, renaming and trashing files

Measured on 2026-12-16, in a folder made in the editor on a shared drive, the source a copy that
Claude's Drive connector made, so not this app's:

| Sent | What happened |
|---|---|
| `files.copy` naming no `parents` | the copy lands in the original's folder |
| `drive.readonly` + `drive.file`, copying the connector's file into the folder | copied – the copy then reads `isAppAuthorized: true` |
| the same token trashing its copy, then untrashing it | both done |
| the same token trashing the connector's file | HTTP 403 "The user has not granted the app … write access to the file …" |
| the same token listing the folder | all 7 items, as many as a token with the whole `drive` scope lists |
| Trashing a folder | its contents read as trashed about 5 seconds later, `explicitlyTrashed: false`; untrashing the folder brings them back in about 5 seconds too |
| Trashing a file on its own, then its folder, then untrashing the folder | the file stays in the bin, `explicitlyTrashed: true` |
| Untrashing a file whose folder is in the bin | the file comes back at the drive's top level, out of its folder |
| Trashing a file already in the bin | accepted, nothing changes |
| `files.get` on a shared drive's file without `supportsAllDrives` | HTTP 404 "File not found" |
| A shared drive's top-level folder, read with `files.get` | named "Drive" – the drive's own name takes `drives.get`. My Drive's is named in the account's language |

Renaming, measured the same day:

| Sent | What happened |
|---|---|
| `files.update` with a new `name` | renamed – the Sheets API reports the old title for about 2 seconds more (1.8 and 1.6, measured), so a read straight after a `rename` may still show it |
| `spreadsheets.batchUpdate` with `updateSpreadsheetProperties` and a `title` | the file renamed in Drive too, at once, on the Sheets scope alone – a spreadsheet only, since the Docs API has no such request |

So `trash` reaches no further than the token's scope: `drive.file` keeps it to the files these
tools made, the same limit the connector has. Read through the connector on the same account, a
copy these tools made showed `canEdit` and `canTrash` false, and the shared drive `canAddChildren`
false, although the account manages that drive – the limit is the app's, not the account's.
`untrash` refuses a file whose folder is in the bin, since bringing it back alone moves it.

## Version history

The named versions under File > Version history – the ones you restore to – have no API. Measured
on 2026-12-05 on both scratch surfaces with the full-drive token:

- The Drive v3 `Revision` resource carries no name field (checked against the bundled discovery
  doc). `revisions.update` with `keepForever: true` on a native Sheet answers 200 and is silently
  ignored: a re-read shows no `keepForever`. `revisions.list` works and every revision exports as
  XLSX via `exportLinks`, but Drive's own history is coarser than the editor's and names nothing.
- Apps Script has no method either; its Advanced Drive service is the same API.

So `versions` and `name-version` use the editor's own undocumented endpoints instead – no contract,
and a changed response is surfaced as a refusal, not a traceback. Captured from the editor's network
traffic and exercised from the CLI:

| Endpoint | Shape | Over OAuth | Over Chrome's cookies |
|---|---|---|---|
| `GET …/revisions/tiles?id=<id>&start=1&revisionBatchSize=1500&showDetailedRevisions=false&loadType=0` | `)]}'`-prefixed JSON, `tileInfo[]` of `{end` (= Drive revision id)`, endMillis, name?}` | **works** – Sheets with `spreadsheets`, Docs with `documents`+`spreadsheets` (`documents` alone gave 401) | needs the page token too (400 without) |
| `POST …/createnamedrevision` · `renamenamedrevision` · `deletenamedrevision` (form `id`, `rev`, `name`) | `token=` from the edit page's `"info_params":{"token":…}`; answers `)]}'`-prefixed on success | **403 "Zugriff verweigert"**, with or without the token | **works** – 200, the name lands |

So listing reads over the token and runs anywhere; naming has to borrow the browser's own session.
Measured the same day: the read sees exactly the named versions the editor shows, writing to the
head revision or any older one (`--rev`), and create / rename / delete all behave – on the Sheet and
the Document alike, the endpoints identical bar the `/spreadsheets/` vs `/document/` path. Google's
help gives the caps: 15 named versions a spreadsheet, 40 a document, and naming keeps a version from
being merged away. Measured on the Sheet: with 15 named, a 16th `createnamedrevision` answers 403
with an HTML error page that names no cause – the status the refused OAuth write above gets too.
So `name-version` refuses a new name at the cap itself, before sending, and says why. Clearing a
name at the cap works (measured); a rename adds no name either, so it is let through. The
Document's cap is unmeasured, since its scratch history holds only 8 versions.

A long history comes back in part. On a spreadsheet of 1,547 revisions, the reply's `firstRev`
was 368, 488, 758, 838, 888 and 1,047 across reads on 2026-12-09, with no order to it by batch
size – while the current revision and every name came back each time, and the scratch sheet's
336 revisions always came whole, from revision 1. So `versions` says when `firstRev` is past 1,
and the cap count can miss a name further back – which is why a 403 on the write names the cap.

The cap is closer than it looks: an agent naming a checkpoint before each step filled a working
spreadsheet's 15 in four days. So every naming prints the count in use (`(14 of 15 names used)`),
spending the last one warns on stderr, and both that warning and the refusal say to ask whoever set
a name before clearing it – only a named version is kept from being merged away.

The cookie route (`gchrome.py`, macOS + Chrome only) reads Chrome's `Cookies` store read-only and
immutable, decrypts the `v10`/`v11` values with the key from the login Keychain – PBKDF2-HMAC-SHA1
(password, `saltysalt`, 1003, 16) into AES-128-CBC, IV sixteen spaces, PKCS7 stripped, a 32-byte
domain-hash prefix dropped when the plaintext is not UTF-8 – and sends them with the edit page's
session token. The Default profile's google.com cookies were all `v10` (standard macOS OSCrypt, not
app-bound `v20`, which would not decrypt outside Chrome). Each cookie keeps the host and path Chrome
stores it under, and an expired or partitioned one is left out, as the browser would. Google sets
`OSID` on some twenty of its hosts, each value good only there. A first version flattened the
cookies to one value per name, so Docs got whichever host had refreshed its `OSID` last – on
2026-12-09 admin.google.com's, which sent the edit page through sign-in to
`accounts.google.com/CookieMismatch` (measured). The day before it had worked, because the Docs
cookie was then the newest. With the Docs `OSID` withheld, as if it had lapsed, the edit page goes
through sign-in and back with a fresh one and the token, so a stale one recovers by itself
(measured the same day). Nothing is written to disk; the cookies are read fresh each run and kept in
memory. This is the one place these tools reach past the OAuth token, which is why it is one small,
auditable file and why AGENTS.md carves it out by name.

Which profile is borrowed comes from Chrome's `Local State`, whose `profile.info_cache` records each
profile folder's account as `user_name`: the one matching the token's account, else `Default`. The
field was set on a profile signed in without sync too – `is_consented_primary_account` false on
Chrome Beta's (measured 2026-12-09). Reading a profile other than `Default` is unmeasured, as this
Mac's Chrome has no other; if its cookies did not decrypt, the key refusal above would say so.

A profile can hold several Google accounts signed in side by side, and the editor then acts as the
first unless told otherwise. So the edit page and the naming write both carry `authuser=` with the
token's address. Measured on 2026-12-16 with a token of a second account signed in beside the
profile's own: without it, the edit page answered as the account that could open the file and the
naming write with HTTP 400; with it, the version was named – and the profile's own account still
names its files the same way.

## Exporting a tab

`gsheets export` downloads the PDF link Drive's API itself hands out in a file's `exportLinks`
(`https://docs.google.com/spreadsheets/export?id=…&exportFormat=pdf`), with the print dialog's
options added as parameters. The link is Drive's; the options are documented nowhere, so each was
measured on 2026-12-05 against the scratch sheet:

| Asked for | What came back |
|---|---|
| A token narrowed to `spreadsheets` | the same bytes as the full token's – no Drive scope needed |
| `gid=<sheetId>` | that tab alone; the `/spreadsheets/d/<id>/export?format=pdf` form gives identical bytes |
| `range=A1:B10` | that range alone |
| No options | US Letter portrait, already fitted to the width – `fitw=true` alone changed no byte |
| `size=A4&portrait=false`, margins `0.3`, `printtitle` and `sheetnames` `false`, `pagenum=UNDEFINED` | A4 landscape (842x595 pt), no title, tab name or page numbers |
| `scale=4` | the whole tab shrunk onto one page – 120 rows went from 3 pages to 1 |
| `gridlines=true` or `false` | the light grid shown or left out |
| A hidden tab | HTTP 200 and a blank 993-byte PDF, with `range` too – a visible empty tab gives 1,206 bytes |
| Downloads back to back | HTTP 429 after two to five, an HTML "too many requests" page from the redirect target on `googleusercontent.com`, lifting within about 15 s – one download every 5 s for 50 s, or every 10 s for 75 s, never drew it |
| `revision=<id>`, an id `versions` prints (2026-12-10) | the tab as it was then – a marker cleared since came back – on a token narrowed to `spreadsheets` too |
| `revision` naming no version | HTTP 400 and an HTML page |

So `export` asks for A4 landscape with gridlines as the tab shows them, a PDF fitted to the width.
It refuses a hidden tab up front, from the same read that finds the gid, and waits out a 429 – 5,
10, then 15 s, each wait announced. Seven downloads fired back to back in one process all landed
that way, none waiting longer than 15 s. Drive's own `files.export` is the documented route but takes
no tab: it renders every visible tab of the spreadsheet with default options.

A PNG goes through Quick Look (`qlmanage -t -s 2000`), which renders a PDF's first page from its
vectors, crisp at any size, in about 0.2 s. `sips` is the obvious first try and the wrong one: it
rasterizes at 72 dpi and only enlarges that, so text at 2000 px is a blur. Since only the first page
renders, a PNG asks for `scale=4`. Without Quick Look a PDF serves the same check – Claude's own
file reading renders a PDF's pages as images alongside their text, a 4-page export included
(measured 2026-12-10). Reading chosen pages instead – which a PDF over 10 pages requires – took
poppler's `pdftoppm`, and failed on a Mac without it.

That one page is also the PNG's weakness. Measured on 2026-12-10 with a 120-row, 5-column table
under a dark header with light grey lines between its cells: the whole tab as PNG drew the lines,
but in the image a model reads they were about a pixel wide in a 10-pixel header – the lines a
session in real use missed, and its user then saw. A PNG of 20 rows and the 4-page PDF both showed
them plainly. So lines and small text are checked on a range or a PDF, and the whole-tab PNG is
for the overall shape.

`gdocs export` downloads a document the same way, from
`https://docs.google.com/document/export?id=…&exportFormat=pdf`, in the document's own page setup.
Drive's `exportLinks` name `…/feeds/download/documents/export/Export?…` instead, and
`/document/d/<id>/export?format=pdf` answered with a PDF of the same size. Measured on 2026-12-10
against the scratch document, a marker line in each of its two tabs:

| Asked for | What came back |
|---|---|
| No `tab` | every tab, one after another – two tabs, two pages |
| `tab=<id>` | that tab alone |
| `tab` naming no tab | the first tab, HTTP 200 – so `export` checks the id first |
| A token narrowed to `documents` | HTTP 401 and an HTML page – unlike a spreadsheet's export |
| A token narrowed to `drive.readonly` | the PDF |

The download, its waits, the page count and the PNG are one module both CLIs share, `gexport.py`.

## Apps Script projects

`gsheets script-*` drive the Apps Script API (`script.googleapis.com/v1/projects`). Measured on
2026-12-10, with a token carrying `script.projects` and the API on in its Cloud project:

| Asked for | What came back |
|---|---|
| `projects.create` with `parentId` = a spreadsheet in a **shared drive** | a project bound to it – `projects.get` names the spreadsheet as `parentId` |
| The same while the account's switch at script.google.com/home/usersettings is off | HTTP 403 "User has not enabled the Apps Script API. Enable it by visiting https://script.google.com/home/usersettings then retry." – switched on again, creates went through at once |
| `projects.get` for an id that cannot exist, switch off or on | HTTP 400 "Request contains an invalid argument." either way – the id's form is refused before the switch is looked at |
| `projects.create` bound to a file that cannot exist, switch on | HTTP 400, and no project made |
| A new project's `appsscript.json` | `timeZone` America/New_York, on spreadsheets running on `Etc/GMT` – not the spreadsheet's zone |
| `updateContent` with that manifest's `timeZone` set to the spreadsheet's | accepted, and read back as sent |
| A second `projects.create` on the same spreadsheet | a second bound project beside the first |

Nothing in the API leads from a spreadsheet to its project – `projects` offers create, get,
getContent, getMetrics and updateContent – so `script-push` records the id on the spreadsheet as
developer metadata (`gsheets.appsScriptProject`, spreadsheet-level, visibility `DOCUMENT`), which a
Sheets read returns to anyone who can open the file. Nor does the API delete a project, so the
measurements ran on a throwaway sheet, trashed afterwards – its projects still answered `projects.get`
while it sat in the trash. Because a second project can be bound beside the first, `script-adopt`
refuses to replace a record without `--force`, and leaves the project it drops as it was.

`auth.py --scripts` probes with that create bound to an impossible file after the consent: the 403
names the account's switch, while a get would answer 400 whatever the switch says. Not measured
here: whether a simple trigger fires – Google's documentation says an execution or an API write never
fires one, only an edit in the editor does.

## Three locale conventions in one call

A `de_DE` workbook runs three different conventions at once, and two of them point opposite ways.
All measured on the scratch sheet:

| What | Convention | Example |
|---|---|---|
| Values | German | `"0,125"` — `"1.5"` becomes 1 May, `"0.125"` 125, `"0.5"` stays text |
| Formula separators | German | `=IF(1<=12;0;5)` — with commas: `#ERROR!` |
| **Number format patterns**, `TEXT()`'s too | **US** | pattern `#,##0.0` displays 1234.5 as `1.234,5`; `=TEXT(1234,5;"0,00")` gives `1.235` |

The pattern row is the one that catches people twice. Comma means thousands and dot means decimal
*inside the pattern* whatever the locale, and the sheet then renders them the German way round — so
a pattern is right exactly when it looks wrong.

A comma-separated formula is not rejected outright either: the cell **keeps the formula** and
evaluates to `#ERROR! "Formula parse error"`, so nothing looks broken until something reads the
value.

A dotted value string lands one of three ways, all silent (measured 2026-12-09). A valid day and
month — `"1.5"`, `"12.5"`, `"31.12"` — becomes that date in the current year, takes a date format
and **still shows as typed**, so the cell looks right. Three-digit groups — `"0.125"`, `"1.234"` —
read as thousands. Everything else — `"3.14"`, `"2.75"`, `"1.13"`, `"0.5"`, `"1.50"`, `"-1.5"` —
stays text.

One pattern deserves its own warning: **`0.#` appends a bare separator on `de_DE`**, so 7 displays
as `7,`. `#,##0.#` is no way around it — use an integer pattern.

`update`/`append` warn on the two halves that can be checked — a dotted-decimal string, and a
formula separating arguments with `,`. Both share the one locale read. Patterns are not checked,
because a correct one is indistinguishable from a mistake without knowing what it is meant to
display.

The formula check has to be careful, because a `de_DE` formula legitimately contains commas —
`=0,035*B91` is a decimal, and a decimal comma is the very convention the *value* check demands. A
first version missed that and produced **65 false alarms across 7,923 real formulas** in one
workbook. So a comma counts as an argument separator unless it is a decimal point, which needs
digits on both sides *and* the left-hand ones forming a number rather than the tail of a reference:

| formula | verdict | why |
|---|---|---|
| `=0,035*B91` | silent | `0,035` is a number |
| `=RUNDEN(1,5;0)` | silent | decimal inside a call |
| `=IF(A1<=12,0,B1)` | flagged | `,B1` separates arguments |
| `=MAX(A1,2)` | flagged | `A1` is a reference, and no number starts with a letter |
| `=SUM($A$1,2)` | flagged | same, absolute |
| `=CONCATENATE("a,b";C1)` | silent | inside a string literal |
| `='Test, Komma'!A1` | silent | inside a single-quoted sheet name |

Measured against a real corpus of **7,995 formulas** — including a block written by someone else,
so not merely echoing the conventions of the code that generates them: **0 false alarms**, and all
9 deliberately mis-comma'd formulas caught. Both halves matter; a check that never fires would also
score zero false alarms.

Read that number as a **regression guard, not a completeness proof**. Both quote characters have to
be honoured — a tab may be called `Test, Komma`, and `='Test, Komma'!A1` returns its value quite
happily, while an earlier version knew only double quotes and flagged it as an error. The corpus
could not have caught that: none of its nine tab names contains a comma, so the case simply is not
in there. A corpus shows the absence only of the mistakes that occur in it, never of the ones that
could. What proves the quote fix is the live probe on the scratch sheet, not the 7,995.

One shape stays undecidable — `=MAX(12,5)`, a number on both sides, which Sheets cannot resolve
either. It is read as a decimal and passes. That is the deliberate direction to be wrong in: a
missed one surfaces as `#ERROR!` in the cell, while a false alarm fires on every build of a
*correct* workbook and teaches people to ignore warnings — hitting exactly those who followed the
decimal convention.

## Text that does not stay text

Measured on 2026-12-16 against the scratch sheet, on `de_DE`, the `+` rows on `en_US` as well:

| Written as a string | In a plain cell | In a cell formatted as text |
|---|---|---|
| `"+49221"`, `"+5"`, `"+ 1"` | a formula – `+49221` is stored as typed and shows 49221 | the same |
| `"+49 221"`, `"+"` | `#ERROR!` "Formula parse error" | the same |
| `"=1+1"` | a formula | the same |
| `"-5"` | a number | text |
| `"#N/A"` | a real `#N/A` error | text |
| `"-x"`, `"- Dach erneuert"`, `"@y"`, `"*x"`, `"-"`, `"@"` | text | text |

So a leading `+` is the one that makes a formula where no `=` asked for one – `"-A5"` stays text
too – and `update`, `append` and `update-many` warn on it, with no locale read. An apostrophe keeps
any of these as typed, `=` included – `"'+49 221"`, `"'=1+1"` – and is not part of the value, so
the text reads back without it, from `get --formulas` too. Written back, it parses: `'=1+1` comes
back a formula, `'+49 221` `#ERROR!`, `'-5` the number -5, `'007` 7, `'1,5` 1.5, `'26.05.2023` a
date and `'TRUE` a boolean. `cells --fields=userEnteredValue` tells `stringValue` from
`formulaValue` and `numberValue`, and `what_if` restores through `userEnteredValue`, text as text.

### A write that does not land

A cell covered by a merge discards a value written to it, while `updatedCells` still counts it.
Asked for with `includeValuesInResponse`, the reply carries the cells as they landed, and the
covered ones come back empty, measured: a value written to E1 under the merge D1:F1 echoes nothing,
`["a","b","c"]` written to D2:F2 echoes `[["a"]]`. `values.update` carries the echo in
`updatedData`, `values.append` in `updates.updatedData` and `values.batchUpdate` in each of its
`responses`, in the order of `data` and in the `majorDimension` sent.

So `update`, `append` and `update-many` ask for the echo and warn on each cell sent a value that
came back empty – a lone `"'"` aside, which is stored as nothing. They ask for it as `FORMULA`,
the cells as typed, and that choice was measured too: an evaluated echo, `UNFORMATTED_VALUE`, makes
the reply wait for the formulas written. Four heavy ones took 2.2 to 2.6s that way, against 0.3 to
0.4s as typed or with no echo. As typed, a formula written to a covered cell is caught as well,
where an evaluated `=A5` over an empty A5 echoes as empty as a dropped one. `0`, `false` and `" "`
echo as sent, and a leading `null` – a cell left as it is – keeps the rest in place. The cost is
the values once more in the reply, and no call.

`link` writes through `updateCells`, which sends nothing back, so it reads the tab's merges in the
read it makes for the tab ids and warns before writing. It judges each cell, since every pair is
its own: links written down from D1 across the merge D1:D2 lost only D2's, measured, while the call
reported 3 cells. A check passing any range that holds a merge's top-left, as `note`'s does, would
have missed it – right for a note, which is one text over every cell.

The echo cannot catch a formula that fails to parse. One that only refers to such a cell – `=D1+1`
with D1 broken – echoes the identical `#ERROR! (Formula parse error.)`, so a check would flag
correct formulas; the comma check above is the one for that. A `batch` is not checked at all.

## Reading formatting: which field answers which question

`userEnteredFormat` is what is **stored**; `effectiveFormat` is what the sheet **shows**. They differ
in a way that ambushes any drift check: an explicitly stored value equal to the default is invisible
on screen and still appears in every diff. A cell carrying `wrapStrategy: OVERFLOW_CELL` looks
identical to one carrying nothing, because `OVERFLOW_CELL` *is* the default — but only one of them
shows the field.

- *Does this look different?* → compare `effectiveFormat`
- *Is something different stored?* → compare `userEnteredFormat`

Reading `effectiveFormat` also answers questions `userEnteredFormat` cannot: after a `reset`,
`effectiveFormat.verticalAlignment` reports `BOTTOM` while `userEnteredFormat` is simply absent.

## Several ranges in one read: which block is which

Measured on 2026-12-11 against the scratch sheet, with a second tab added for it:

| Sent | What came back |
|---|---|
| `values.batchGet` with several ranges | `valueRanges` in the order given |
| `spreadsheets.get` with several `ranges` and `includeGridData` | `sheets[]` holding only the tabs a range is on, in the spreadsheet's tab order, and each tab's `data[]` its ranges in the order given. So `Zweiter!A1`, `Tabellenblatt1!B2` came back with `Tabellenblatt1`'s block first. A range given twice comes back twice |
| A range naming no tab – `B2`, `C:C`, `R2C2` | cells on the first tab **shown**: with the first tab hidden, `values.get`, `values.update` and `spreadsheets.get` all took the second |
| `B2` beside a tab named `B2` | still the cell – `'B2'` is the tab |
| A named range's name, beside a tab of the same name | the named range |
| `zweiter!A1`, `probe` – a tab's and a named range's name in another case | `Zweiter`'s A1 and the named range `Probe`: names match whatever their case. A tab cannot be added as `tabellenblatt1` beside `Tabellenblatt1`, nor `TÄB` beside `Täb` |

`cells` puts its blocks back in the order given, and `link`, `note`, `comment` and `what_if` place
a range naming no tab where the API does. A raw `api().get(ranges=…)` has to match its blocks up
itself – by tab, then by order within the tab.

## Formatting traps, measured

Each found by a session restyling a real model, then measured again on 2026-12-10 against the
scratch sheet, the editor looked at in Chrome where the API cannot say – the dropdown under
`PASTE_FORMAT` and the groups side by side on 2026-12-16:

| Sent | What happened |
|---|---|
| A border with a `style` and no colour – `{"style": "SOLID"}` | stored as `"colorStyle": {"rgbColor": {}}`, which is black, and drawn black in the editor and the export |
| A border with an EMPTY colour – `"colorStyle": {}` | stored as sent and drawn nowhere: the editor and the export both show nothing, not even the gridline the border took the place of. So a border is written with its colour every time |
| A border with no `style` | HTTP 400 "No border style specified" |
| A conditional format rule carrying a border | HTTP 400 – the rule's format "only supports bold, italic, strikethrough, foreground color and background color" |
| `appendDimension` of a column beside a last column holding a dropdown | the new column carries the dropdown too, in every row the old one had it |
| `copyPaste` `PASTE_FORMAT` from a plain column over that | the dropdown stays – `PASTE_DATA_VALIDATION` from a plain column is what removes it |
| `copyPaste` `PASTE_FORMAT` from a cell with a dropdown | no dropdown comes along – for one cell, several rows and a repeating paste – while bold and a background do. `PASTE_NORMAL` brings it |
| `insertDimension` of a column inside a collapsed column group | the new column comes in visible while the group's others stay hidden, and the group grows to take it in |
| `addDimensionGroup` of rows 24–27 beside a group of rows 20–23 | one group, 20–27, at depth 1 – ungrouping 24–27 splits it back, and a row's gap keeps two groups apart |
| A long wrapped text written into a row never resized, and into one set to 20 px | both rows kept their height, 21 and 20 px, in the API's `pixelSize` and in the editor alike, the text cut to one line. Whether an edit typed in the editor grows a row was not measured |

## Resetting a tab

Rewriting a cell's value leaves most of the rest of it standing: borders, backgrounds, number
formats, wrap strategy, notes and data validations, plus merges and row heights. A generator's
second run therefore inherits the first one's decoration, and stale formatting is invisible in a
way stale values are not.

**Rich text is the exception, and it cuts the other way.** `textFormatRuns` belong to the *text*, so
rewriting a value already takes them — and so does the link a whole-cell run normalizes into.
Measured: after a plain `update`, `userEnteredFormat.textFormat.link` and `hyperlink` were both
gone, while the background on that same cell survived. So clearing rich text only reaches a sheet
whose values stay put; where a generator rewrites every value, it is never the reason to reset.

```sh
gsheets reset <sheet> <tab ...>          # formatting, notes, validations, rich text, merges
gsheets reset <sheet> <tab ...> --sizes  # row/column sizes and hidden flags too
```

Any number of tabs, always **one metadata read and one write**. Resetting one tab at a time costs
2 calls each, so a nine-tab workbook is 18 against a budget of 60 — where naming all nine at once
is 2. `clear` batches the same way (`values.batchClear`), so nine tabs blanked in one call
rather than nine.

### Cheaper still: no call at all

A perfectly bundled command costs one call; a *request* costs none. Anything already sending a
`batchUpdate` — a generator writing its own formatting — should carry the work along in that batch
instead of calling `reset` beside it:

```python
requests = gsheets.reset_requests(*sheet.tab_ids("Plan", "Ist"))
sheet.batch(requests + my_own_formatting)     # one call for all of it
```

Clearing **values** that way needs a different request, and this is the part worth knowing:
`values.batchClear` is a separate endpoint from `spreadsheets.batchUpdate`, so `clear` can never be
folded into a batch. Use the request form instead:

```json
{"updateCells": {"range": {"sheetId": 0}, "fields": "userEnteredValue"}}
```

Values are kept — `clear` is for those. Merges are the ones worth removing even when a sheet looks
fine: **a write to a cell a stale merge covers is discarded silently**, still reporting
`updatedCells: 1`.

The requests name only the sheet, never computed bounds, and a `GridRange` with no bounds means the
whole sheet *at its current size*. That is deliberate: bounds worked out from a size read before the
generators ran leave every row below them untouched, which is the way this goes wrong. Running it
twice is harmless — `unmergeCells` over a merge-free sheet is not an error.

`--sizes` is separate because a deliberate layout also lives in row heights, and it restores Sheets'
own defaults (21 px rows, 100 px columns) rather than whatever the sheet has drifted to.

**Data validations are the one thing a reset may destroy irrecoverably.** Sheets renders some
dropdowns as chips, and that rendering is not exposed through the API at all — so nothing here can
detect it, and a rule put back through v4 can return as the plain arrow. Look at
`gsheets cells <sheet> <range> --fields='sheets.data.rowData.values(dataValidation)'` before
resetting a sheet whose dropdowns matter, and build a narrower `updateCells` mask by hand if you
need to keep them.

One default surprises people, so check before resetting a formatted sheet: **vertical alignment
goes back to `BOTTOM`, not `TOP`**. Measured on `effectiveFormat` — a wrapped cell in an 80 px row
read `TOP`/`WRAP` before the reset and `BOTTOM`/`OVERFLOW_CELL` after. Any row taller than its text
then has that text at the foot of it, which reads as broken rather than as reset. Where a sheet
wraps or has tall rows, follow the reset with a `repeatCell` setting `verticalAlignment` — that is a
house style to re-apply, not something a reset can guess.

## Using it in-process

Both tools are importable, and that is the cheaper path for anything that makes
more than a handful of calls: a process start costs roughly 0.3s, which
dominates a script issuing dozens.

```python
import os, shutil, sys
# Derive the checkout from the installed command rather than writing its path down:
# `install` symlinks into the checkout, so this keeps resolving when it moves.
CHECKOUT = os.path.dirname(os.path.realpath(shutil.which("gsheets")))
sys.path.insert(0, CHECKOUT)
from gsheets import Client
from gdocs import Document

sheet = Client(url_or_id)
sheet.update_many({"Tab!A1": [[1]]})       # several ranges, one request
sheet.objects()                            # what lives beside the cells
sheet.duplicates()                         # the deletes that would unstack them
sheet.reset("Tab", "Andere")               # formatting a value overwrite leaves behind
sheet.clear("Tab!A1:Z100", "Andere!A1:D9") # values only, one call for both
sheet.cells("Tab!A1:C9", fields="sheets.data.rowData.values(effectiveValue)")
sheet.cells("Tab!A1:C9", fields="note", a1=True)   # {"Tab!B7": {"note": …}}, empty cells left out
sheet.cells("Tab!B7", "Andere!C2", fields="note")  # a block per range, in the order given
sheet.rows("Tab!A1:C9", render="FORMULA")  # formulas as typed – "UNFORMATTED_VALUE" for raw numbers
with sheet.what_if({"Tab!D75": 0}):        # a trial input, put back exactly afterwards
    sheet.rows("Tab!D121:D123")            # reads the sheet recalculated, no pause needed
sheet.notes({"Tab!B7": "Prüfen", "Tab!C9": ""})  # several notes in one call, "" clears
sheet.comments()                           # every thread, with its tab and cell
sheet.comment("Tab!B7", "Bitte prüfen")    # a thread of its own on one cell
sheet.versions()                           # the version history, names included (OAuth, anywhere)
sheet.name_version("Vor dem Umbau")        # name the current version (macOS + Chrome; "", rev= clears)
sheet.export("Tab!A1:H40")                 # the PDF the editor would print, as bytes
sheet.export("Tab", rev="368")             # as it was in a version `versions` lists

doc = Document(url_or_id, tab="t.0")
doc.append("Text")
doc.comments()                             # every thread, with its tab, index range and text
doc.comment(19, 27, "Quelle?")             # a thread on [19, 27) of the tab
Document(url_or_id, suggest=True).replace("alt", "neu")  # proposed, not made, as --suggest does
doc.accept("suggest.abc")                  # settle an open suggestion – reject() and withdraw() too
doc.versions()                             # the version history, names included (OAuth, anywhere)
doc.export()                               # the selected tab's PDF – export_tab() adds its title

import gdrive                              # Drive's part, on a token with auth.py --files
gdrive.copy(url_or_id, "Kopie", into=folder)  # rename(), trash() and untrash() alike
sheet.script_pull("script/")               # the bound Apps Script project (auth.py --scripts)
os.environ["GAPI_ACCOUNT"] = "you@example.org"  # a Client made after this acts as that account
```

Importing is not enough on its own: the interpreter running your script has to be
one the dependencies are installed for. `os.path.join(CHECKOUT, ".venv", "bin",
"python")` is that interpreter, which is what a runner spawning child steps should
hand them. A plain `python3` resolves the modules and then dies on
`ModuleNotFoundError: No module named 'googleapiclient'`.

The commands **are** these methods with argument parsing and printing wrapped
around them, so nothing is reimplemented on either side and the guards apply
equally: the locale check, the retries, the merge and grid-limit behaviour, the
index arithmetic. Methods return data and raise `gauth.ToolError` on a refusal
rather than exiting – a library that calls `sys.exit()` takes its caller's run
down with it.

`what_if` has no command, since a trial is a loop around a read – try 37.5 %,
38 %, 38.5 % and stop where a result turns. It restores each
cell's `userEnteredValue` through one `updateCells`, never through `values`: on a
de_DE sheet a text cell reading "1.5", written back as a value, becomes 1 May. Measured
on 2026-12-10 against the scratch sheet: inside the block, a formula over the
trial cell read its new result straight after the write, with no pause; afterwards
the number, the formula, the text "1.5" and the empty cell all read back as before,
and an exception raised inside the block passed through once they had. The restore
is resent until it lands – a second copy changes nothing – and a range still off
afterwards is a `ToolError` naming it. Two trials on the same cells can overlap, from
two sessions say: the second takes the first's trial values for what was there, and
would put them back for good. So each trial reads its cells right after writing them,
and on the way out puts back only ranges still holding that – one changed since is
left as it is and named, with what it held before.

Each `Client` and `Document` builds its own service, costing a `build()` call
and a token read apiece. Driving several sheets or documents at once, hand them
one service to share:

```python
svc = gsheets.api()
Client(first, service=svc)
Client(second, service=svc)
```

`api()` returns the API's collection for anything the classes do not cover –
`spreadsheets()` in gsheets, `documents()` in gdocs, so `api().get(…)`, never
`api().spreadsheets().get(…)`. Each instance hands its own back the same way –
`sheet.api()`, `doc.api()`. It carries the retry too, which the client library
does not do by default.
`gauth.http_error_message(err)` formats an `HttpError` the way the CLIs print
it, for callers that want the same one-liner.

## Running it from another machine

The directory is often reached over a mount – another host, a VM, a cloud agent with the folder
shared in. The code runs fine there; the install does not travel with it.

`.venv` holds binaries for the OS it was built on, so `./.venv/bin/python` is simply missing on
anything else – and a second one inside the mount would collide with the first. Build it outside the
mount and name it:

```sh
python3 -m venv ~/.venvs/gsheets
~/.venvs/gsheets/bin/python -m pip install google-api-python-client google-auth-oauthlib
export GAPI_PYTHON=~/.venvs/gsheets/bin/python
```

`GAPI_PYTHON` is used exactly as given, so a wrong one fails loudly rather than falling back
behind your back. Without it the wrappers try `python3` on `PATH`, which needs those same two
packages and nothing more – but that install fails wherever PEP 668 marks the system Python
externally managed: Debian 12 and up, Ubuntu 23.04 and up, Fedora, Homebrew. Older images still
accept `--user`, so let the refusal tell you which you are on rather than assuming.

The wrappers are `/bin/sh` and resolve their own symlink chain, so a mount, a rename and a symlink
on `PATH` all work. Why that takes more than swapping the shebang is commented in the wrappers
themselves.

On Apple's Python 3.9.6 – a stock Mac's `python3` – `google-api-core`, `google-auth` (twice) and
urllib3 each warn at import: end of life, and LibreSSL rather than OpenSSL. Measured 2026-09-24:
eight lines of stderr per call, with everything working. `gauth` hides exactly those four before
the first Google import – for the whole process, in-process too – and every other warning still
shows. What they say holds: pip gives 3.9 older releases (`google-api-python-client` 2.198.0 that
day), and `google-api-core` no further ones.

## An IPv6 route that never answers

A mobile connection on 2026-09-24 routed IPv6 and dropped every packet: `curl -6` to
`sheets.googleapis.com` timed out, `curl -4` answered in 0.3s.

| On that connection | Left to the libraries | With the race |
|---|---|---|
| A Sheets read | `TimeoutError` after 246s, IPv4 never tried | 1.0s, the whole `gsheets info` |
| A token refresh | IPv4 reached after 76s | 0.6s |

The resolver listed six IPv6 addresses before the first IPv4 one. httplib2 gives the first the
client library's 60s timeout, then re-raises instead of trying the next, and every retry starts
over at IPv6; requests does move on, but only after the system's own connect timeout.

So `gauth` reorders the resolver's answer for hosts under `googleapis.com` and `google.com` by a
race, as browsers do (RFC 8305): a handshake in the family listed first, one in the other 250ms
later or as soon as the first fails, and the winner listed first – nothing dropped. It is
installed on import, so a script driving `Client` or `Document` gets it too; other hosts,
single-family and non-TCP lookups pass untouched. Following the resolver's order keeps a
system's own preference: later that day macOS listed IPv4 first unprompted, and a race took 35ms
instead of 293ms.

Only a fallback is remembered, for 60s per host. A win by the first family is raced again at the
next connection, since a network can turn on it – Wi-Fi to a hotspot – and a remembered win
would walk straight into the hang. Nothing is shared between processes: the one thing safe to
share, a fallback, would save a call 0.3s, and only while IPv6 is broken.

The price is one extra handshake per host where the first family works – a median 54ms on that
connection; on a hotel Wi-Fi 26ms over IPv4 and, IPv6 listed first, 17ms, IPv4 never dialled in
seven races – and the head start plus one where it does not: 293ms. With no handshake in 10s the
call ends in one line, `gauth.Unreachable` in-process – an `OSError` with `EHOSTUNREACH`, which
neither httplib2 nor the client library retries:

```
no connection to sheets.googleapis.com over IPv6 or IPv4 within 10s – is the network down?
```

### No network at all

Offline the name does not resolve, and every path ended in a traceback, wrapped its own way – the
Sheets call's after 7.3s of retries. A Google host that does not resolve now raises
`gauth.Unresolvable`, still a `socket.gaierror`, so the libraries behave as before, and
`gauth.network_failure(err)` finds it or an `Unreachable` under any wrapping. `credentials()`
raises either unwrapped; the CLIs and `auth.py` exit on its line:

```
cannot resolve sheets.googleapis.com – is the network down?
```

## Environment

`GAPI_PYTHON` picks the interpreter the `gsheets`/`gdocs` wrappers exec, overriding both the
bundled `.venv` and the `python3` fallback – the section above is what it is for.

`GAPI_ACCOUNT` names the Google account to act as, by its address: its own `token.<address>.json`,
or `token.json` where that records it, and its own `client_secret.<address>.json` where there is
one. Unset, `token.json` is the one. It is read on every call, so a script can switch accounts
between `Client`s – a service already built keeps the account it was built with. A name that is
no address is refused, since it becomes part of a file name. README's "A second account" covers
the consent.

`GAPI_RETRIES` sets how many times a transient failure (429, 5xx) is retried: default 3, `0`
disables, capped at 10. `GAPI_QUOTA_WAIT` sets the fixed pauses used to sit out a per-minute
quota: default `20,40`, `0` disables. An unusable value warns and falls back rather than failing
the command. `GAPI_STATS` prints the call summary described under **Quota, measured**: off unless
set, `1`/`on`/`true`/`yes` counts within the one process, and any other value is taken as a path
every process appends to.

`GAPI_PYTHON`, `GAPI_RETRIES`, `GAPI_QUOTA_WAIT` and `GAPI_STATS` were spelled `GTOOLS_…` until
the project outgrew the directory it was named after. That spelling is still read, so nothing set
before the rename stops working; where both are set the `GAPI_` one wins, and a complaint names
whichever one carries the bad value. `GAPI_ACCOUNT` came later and has no other spelling.

The backoff sleeps `rand() * 2**n` per attempt, so a run lands anywhere below its ceiling – and
the ceiling badly overstates it. Simulated over 200,000 runs: at 3 the total averages ~7s against
a 14s ceiling; at 5 it **never** reaches 60s despite a 62s ceiling; at 6 it clears 60s barely half
the time (55%); only at 7 is it dependable (94%), and by then every transient blip can cost up to
254s.

So these retries are for a transient 429 or 5xx, and no setting also makes them cover the quota's
sliding 60-second window. The jitter is there to spread contending clients apart, and a limit of
60 calls per minute per *user* has no contention to spread: it is a clock, not a crowd.

The client library also resends after a timeout, an SSL error or a dropped connection – whatever
the request does. For a write that is a second write: against a local server that read each
request and answered after the client's timeout, one POST arrived 4 times under the default 3
retries (measured 2026-12-09). Every batchUpdate, append, create and comment is a POST, and a
repeated `deleteDimension` removes the rows that moved up into place. So a POST that may have gone
out – a timeout, an SSL error or a dropped connection, but not a refused connection or a name that
did not resolve – is not resent: the command ends saying the write may have landed. A 5xx or 429
is an answer, not a silence, and is still retried, as is every GET and PUT (`update` is a PUT).
Requests that time out are no rarer for being writes: each attempt waits 60 seconds for an answer,
so a large batch Google takes longer over times out too.

`GAPI_QUOTA_WAIT` is the second policy, for that clock. A 429 whose body names a per-minute
quota is sat out with **fixed** pauses that sum past the window – default `20,40`, so two waits
rather than the seven retries it would otherwise take. Each one is announced on stderr, because a
silent minute reads as a hang:

```
Read requests per minute per user reached – waiting 20s, then retrying
```

Set it to `0` to turn the waiting off, which is usually what a person at a terminal wants and
rarely what a build script does. A 429 that names no per-minute quota is left to the short
jittered backoff above, so a passing blip never costs a minute. That distinction rests on 19 real
quota errors: every one was HTTP 429 with reason `RATE_LIMIT_EXCEEDED` and a body naming
`Read`/`Write requests per minute per user`.
