#!/usr/bin/env python3
"""Minimal Google Sheets CLI, authorized via auth.py (token.json beside this script).

Usage:
  gsheets whoami                              # the token's Google account, and any others here
  gsheets create <title>                      # create new spreadsheet, prints its URL
  gsheets copy   <file> <title>               # copy any file, prints the copy's URL –
                                              #   --into=<folder> places it, else beside it
  gsheets rename <file> <title>               # a new name, printing the old one
  gsheets trash  <file>                       # into the bin, a folder with what it holds
  gsheets untrash <file>                      # back out of the bin, where it was – below
  gsheets info   <sheet>                      # spreadsheet title, tabs, sheet ids, grid sizes
  gsheets get    <sheet> [A1range ...]        # print values as TSV (default: first tab)
                                              #   --row-numbers prefixes the sheet row,
                                              #   --formulas / --unformatted – below
  gsheets json   <sheet> [A1range ...]        # print values as JSON (the same flags)
  gsheets update <sheet> <A1range> <json>     # write cells, e.g. '[["a","b"],["c","d"]]'
  gsheets update-many <sheet> <json>          # write SEVERAL ranges in ONE call – below
  gsheets append <sheet> <A1range> <json>     # append rows after a table
  gsheets clear  <sheet> <A1range ...>        # clear values (keeps formatting)
  gsheets cells  <sheet> <A1range ...>        # read ANY CellData as JSON: links,
                                              #   formats, notes, errors, rich text;
                                              #   --fields=<mask> picks the fields,
                                              #   e.g. --fields=hyperlink; --a1 keys
                                              #   each cell by its address, empty
                                              #   ones left out
  gsheets objects <sheet> [tab ...]           # sheet-level state: merges, protected
                                              #   and banded ranges, conditional
                                              #   formats, charts, filters, groups,
                                              #   odd row/col sizes (--json for all,
                                              #   --duplicates to unstack them)
  gsheets link   <sheet> <A1range> <json>     # text + hyperlink per cell, downward:
                                              #   '[["Label","https://…"], …]'
  gsheets note   <sheet> <A1range> <text>     # a note on every cell of the range ("" clears)
  gsheets note-many <sheet> <json>            # several in ONE call:
                                              #   '{"Tab!B7": "text", "Tab!C9:D10": ""}'
  gsheets reset  <sheet> <tab ...>            # clear formatting, notes, validations,
                                              #   rich text and merges over the WHOLE
                                              #   current grid, keeping values
                                              #   (--sizes: row/col sizes + hidden too)
  gsheets delete-rows <sheet> <tab> <from> <to>   # remove rows structurally (1-based, inclusive)
  gsheets insert-rows <sheet> <tab> <after-row ...>  # insert below each row, ONE call
                                              #   (--count=N rows per position)
  gsheets group-rows <sheet> <tab> <from> <to>     # outline rows into a group
  gsheets ungroup-rows <sheet> <tab> <from> <to>   # remove one outline level
  gsheets batch  <sheet> <json>               # raw batchUpdate requests (escape hatch)
  gsheets comments <sheet>                    # open comment threads, each with its cell
                                              #   (--all adds resolved ones, --json)
  gsheets comment <sheet> <cell> <text>       # start a thread on a cell
  gsheets reply   <sheet> <comment-id> <text> # answer a thread
  gsheets resolve <sheet> <comment-id> [text] # mark it resolved, optionally saying why
  gsheets reopen  <sheet> <comment-id> [text] # and back
  gsheets versions <sheet>                    # list version history, names included (--json too)
  gsheets name-version <sheet> <label>        # name the current version (--rev=<id> an
                                              #   older one, and with "" clears it) – macOS only
  gsheets export <sheet> <tab|range> <file>   # what it looks like, as the editor prints
                                              #   it: .pdf, or .png on macOS (--rev=<id>
                                              #   as it was in that version) – below
  gsheets script <sheet>                      # its bound Apps Script project and files
  gsheets script-pull <sheet> <dir>           # the project's files into a directory
                                              #   (--force over local files that differ)
  gsheets script-push <sheet> <dir>           # a directory's files into it, creating the
                                              #   project on first push (--force past an
                                              #   edit made in the editor) – below
  gsheets script-adopt <sheet> <script-id>    # record a project made in the editor

<sheet> may be a full docs.google.com URL or a bare spreadsheet id.
--dry-run prints the request a writing command would send, and sends nothing.
Reads still happen, so what it prints is what would really go over the wire.
Its sibling `gdocs` does the same for Google Docs, off the same token.
GAPI_ACCOUNT=<address> before a command runs it as another Google account
authorized here – `whoami` lists them, and an error for a file this account
cannot see or open names the others.

Without a subprocess – every command is a `Client` method, and a process start
costs ~0.3s, which dominates once a script makes dozens of calls:

    from gsheets import Client
    sheet = Client(url_or_id)
    sheet.update_many({"Tab!A1": [[1]]})
    sheet.objects()

`Client` carries what the commands carry – the locale check below, retries, the
write behaviour described further down – and returns data rather than printing.
It raises ToolError on a refusal instead of exiting, so a guard cannot take its
caller down. `create()` is a module function, since it has no sheet yet.
`api()` hands out the API's `spreadsheets()` collection, already retrying – so
`api().get(spreadsheetId=…)` and `api().values()`, never `api().spreadsheets()`.
Its `get` with several `ranges` answers tab by tab, not in the order given –
`sheet.cells(…)` puts the blocks back in that order.

Trying an input and reading what it changes – a what-if on a model – is a `with`
block, which puts back EXACTLY what each cell held on the way out, an exception
included, and checks that it did:

    with sheet.what_if({"Eckdaten!D75": 0}):
        print(sheet.rows("Eckdaten!D121:D123"))

A read inside it already sees the sheet recalculated – measured, with no pause.

Values are written with USER_ENTERED semantics, i.e. parsed the way typed input
would be IN THE SHEET'S OWN LOCALE. On a de_DE sheet that means:
  • Pass decimals as JSON numbers (0.125), not strings. A dotted string lands
    one of three ways, all silent: a valid day and month becomes this year's
    date and still shows as typed ("1.5" is 1 May), three-digit groups read
    as thousands ("0.125" is 125), and the rest stays text ("0.5", "3.14").
    As a string it must be written German-style: "0,125".
  • Formulas separate arguments with ';' – "=SUM(B1;C1)". A comma is refused:
    the cell keeps the formula and evaluates to #ERROR! "Formula parse error",
    so nothing looks wrong until something reads the value. Function names
    stay English.
  • NUMBER FORMAT PATTERNS go the other way – they stay US convention whatever
    the locale. On a de_DE sheet the pattern "#,##0.0" displays 1234.5 as
    "1.234,5": comma means thousands and dot means decimal IN THE PATTERN, and
    the sheet renders them the German way round. So values are German, formula
    separators are German, patterns are English – three conventions in one
    call. Watch "0.#" especially: on de_DE it appends a bare separator, so 7
    shows as "7," – and "#,##0.#" is no way around it. TEXT()'s pattern is one
    too: on de_DE, =TEXT(1234,5;"#,##0.00") gives "1.234,50", while "0,00"
    gives "1.235".
`update`/`append` warn on both checkable halves – a dotted-decimal string, and
a formula separating arguments with ',' – whenever the sheet's locale is not
English. The formula check skips a DECIMAL comma ("=0,035*B91"), since that is
the same German convention the value check demands; a comma after a reference
("=MAX(A1,2)") cannot be a decimal and is still flagged. Both are safety nets,
not guarantees. Dates ("26.05.2023") are exempt: on a de_DE sheet they are
correct, and warning per row would drown the one case that matters. Patterns are
not checked at all, since a pattern is right exactly when it looks wrong.

A leading '+' is no matter of locale: Sheets reads it as a formula in any locale,
in a cell formatted as text too. "+49221" becomes one showing 49221, and
"+49 221" a parse error, so `update`, `append` and `update-many` warn on a
string starting with '+'. An apostrophe keeps any value as typed – "'+49 221",
"'=1+1", "'007" – and is not stored, so such text reads back without it.

Links, and how to verify them: `link` writes display text plus a hyperlink.
Reading one back is a trap, because a run covering the whole cell is normalized
on save – `textFormatRuns` comes back EMPTY and the link moves to
`userEnteredFormat.textFormat.link` plus the read-only `hyperlink` field. A run
covering only part of the text stays in `textFormatRuns`, where `hyperlink` is
then null. `cells` reads all three, so it shows the link either way.

Drive smart chips (`chipRuns`/`richLinkProperties`, the hover-preview file chips)
READ with any token, as `cells --fields=chipRuns`. WRITING one needs a Drive scope
– measured, a token without one gets HTTP 403 "The request scopes are not
sufficient for reading from Drive", and the token's `drive.readonly` is enough –
and goes through `batch`: an `updateCells` whose value is the placeholder "@"
with a chip run at startIndex 0 carrying
{"richLinkProperties": {"uri": <file URL>}}. Sheets replaces the "@" with the
file's title. `link` stays the way to a plain hyperlink.

Comments – the threads in the side panel, not cell notes, which `cells` reads.
`comments` lists every thread with its cell in one read, on the Sheets scope
alone: the API names each thread's anchor and where on which tab it sits.
Measured: the cell follows inserted rows, a cell moved with `cutPaste` through
`batch` takes its comment along – the one way to move a comment, content and
all – and a resolved thread keeps its cell. DELETE the row or column a comment
sits on and the thread stays open on no cell, which `comments` reports as its
cell deleted; a deleted tab likewise, its thread then headed "original content
deleted" in the Comments pane.

`comment` starts a thread on ONE cell, with its marker there as if typed in the
Sheets interface. A range is refused – the editor itself keeps only a range's
top-left – and so is a cell covered by a merge, where a thread is listed in the
Comments pane yet shown on no cell, measured. A NOTE (`note`, `note-many`) also
shows on its cell but is no thread: no replies, no resolving. Like a value, a
note on a merged cell other than its top-left is discarded silently, measured,
so both warn when a range reaches into a merge without its top-left. Reply,
resolve and reopen show straight away. Google also takes a second resolve on a
resolved thread, stacking another status line in it, so `resolve` and `reopen`
read the state first and send nothing when it is already so.

Version history – the named versions under File > Version history, the ones you
restore to. `versions` lists them with their revision ids and times, reading the
editor's own endpoint over the token: no browser, any platform. `name-version`
names the current version (or an older one with `--rev`, from the ids `versions`
prints), and an empty label clears the name of the version `--rev` names – never
the current one by default. Naming has no API – the editor does it from the
browser's session – so `name-version` borrows the signed-in session of the Chrome
profile signed in as the token's account, `Default` when none is (never Chrome
Beta's), acting as the token's account among those signed in there, and runs on
macOS only; elsewhere it says so. See REFERENCE.md ("Version history") for what
was measured, and AGENTS.md for why this one command reaches past the token.
Caps: 15 named versions a spreadsheet, 40 a document –
each naming prints the count in use, and spending the last one warns. A long
history comes back in part, measured, and `versions` says from which revision.

Exporting – what a tab LOOKS like, for checking formatting by eye. `export`
writes a tab, or a range on one ("Tab!A1:H40"), as the editor prints it: A4
landscape, narrow margins, gridlines as the tab shows them. A .pdf fits the
width and runs onto as many pages as it needs; Claude reads a PDF directly,
page images included. A .png shrinks the whole of it onto one page and renders
that through macOS's Quick Look, so it is macOS only, and a long tab comes out
small: measured on a 120-row table, the light lines between dark header cells
were drawn, yet a pixel wide in the image a model reads – the very lines a
session missed and a person then saw. So check LINES and small text on a range
of 20 to 40 rows, or in a .pdf, which keeps the width; leave the whole-tab .png
for the overall shape. A HIDDEN tab is refused: Google exports one as a
blank page with HTTP 200, measured, so a preview copy has to stay visible while
it is exported. The export endpoint throttles on its own – two to five exports
back to back draw a 429 – so `export` waits up to 30s, saying so on stderr.
`--rev=<id>` exports the tab as it was in a version `versions` lists – what a
sheet looked like before a change, measured on any token; the tab is found as
it is now, so one deleted since cannot be named.

Apps Script – a project bound to the spreadsheet, for an onEdit trigger, say. It
needs the token's opt-in scope (`auth.py --scripts`), the Apps Script API in the
token's Cloud project, and the account's own switch for it at
script.google.com/home/usersettings – while that is off, Google refuses to create a
project (measured). `auth.py --scripts` warns about either. Nothing in Google's API
finds the project bound to a spreadsheet, so `script-push` records the id it creates
on the spreadsheet itself, as developer metadata, and every other command reads it
there. A project made by hand in the editor is unknown until `script-adopt` records
it – Project Settings in the editor shows its id. The API cannot delete a project,
so try this on a spreadsheet you can trash.
  • `script-pull` writes the project's files: Code.gs, page.html, appsscript.json.
    A local file that differs from the project's is left alone unless --force – it
    may be work not pushed yet – and other files in the directory are no concern.
  • Every command checks that the recorded project is bound to THIS spreadsheet. A
    copy of the spreadsheet may carry the original's record, and a push from it
    would otherwise rewrite the original's code; the copy's own project, copied
    along, shows its id under Project Settings for `script-adopt --force`.
  • `script-push` makes the project hold EXACTLY the directory's files – one left
    out is deleted from the project. Anything else in the directory is refused, and
    an appsscript.json left out is kept as the project has it – a NEW project's set
    to the spreadsheet's time zone, where Google's own default is New York's
    (measured), so a date a trigger writes lands right. A push refuses when
    the project changed since it was last pulled or pushed – an edit in the editor –
    unless --force; pull into another directory and merge instead.

Copying, renaming and trashing – Drive's part, opt-in like Apps Script: `auth.py
--files` adds `drive.file`, which writes only to files these tools made, while
the token's read-only Drive access reads the rest. So `copy` takes any file you
can open, into any folder you can add to, while `rename` and `trash` reach the
tools' own files – measured for `trash`; a token with the whole `drive` scope
changes anything its account could by hand. Nothing deletes for good, moves or
shares:
  • `copy` prints the copy's URL. Without --into=<folder>, an id or a folder's
    URL, it lands beside the original, measured.
  • `rename` prints the old name and the command that puts it back. `info`
    shows the old title for about 2 seconds after, measured. The Sheets API
    renames a spreadsheet too – `updateSpreadsheetProperties` with a title,
    measured – which reaches no document or folder.
  • `trash` moves a file into the bin, which keeps it for 30 days. A folder
    takes everything in it along – named on stderr before anything is sent, in
    a --dry-run too – and its contents follow within about 5 seconds, measured.
  • `untrash` brings a file back where it was, a folder with what went into the
    bin with it; anything trashed on its own before stays there. It refuses
    while the file's folder is in the bin too, since Drive would put it back at
    the drive's top level instead, measured.
All four take any file – a document or a folder as much as a spreadsheet – and
so does `gdocs`. In process they are `gdrive.copy()`, `rename()`, `trash()` and
`untrash()`.

What `get` and `json` print, measured on a de_DE sheet – 0.125 formatted as a
percentage, "=A1*2" below it, a date, the boolean TRUE:
  • by default, what the sheet shows: 12,5%  25,0%  26.05.2023  TRUE
  • --formulas, each formula as typed and every other cell raw: 0.125  =A1*2
    45072  true. A formula reads back in the sheet's own syntax –
    "=ROUND(A1*1,5;2)" – so it goes straight back into `update`. Text the sheet
    would parse does not: kept as text by an apostrophe, it reads back without
    one, and written back "=1+1" becomes a formula, "007" the number 7, "1,5"
    1.5, "26.05.2023" a date and "TRUE" a boolean, measured. `cells
    --fields=userEnteredValue` tells the kinds apart, and `what_if` puts back
    text as text.
  • --unformatted, each cell's raw value, formulas evaluated: 0.125  0.25  45072
    true. A date is its serial number – days since 1899-12-30.

Several ranges in one call – the difference between one request and N against
a quota that counts calls, not requests:
  • `get`, `json` and `cells` take any number of ranges. With a single range
    they print exactly what they always did. With several, `json` prints the
    API's valueRanges array and `cells` prints one block per range, each tagged
    with its tab and start row/column – both in the order the ranges were given.
  • `update-many` writes every range in ONE request, taking either
    '[{"range":"Tab!A1","values":[[1]]}, …]' or '{"Tab!A1": [[1]], …}'.
    The checks `update` makes cover all of it.
  • `clear` and `reset` take any number of ranges and tabs, likewise one call
    each however many. `reset` resolves every sheetId from one metadata read,
    so a nine-tab workbook costs 2 calls rather than 18.

But the cheapest bundled command is still beaten by no command at all. If you
are already sending a `batchUpdate` – a generator writing its own formatting –
carry the work along as REQUESTS in that batch and spend nothing:
  • Resetting: `reset_requests(*sheet.tab_ids("A", "B"))` returns exactly what
    `reset` would have sent.
  • Clearing values: `{"updateCells": {"range": {"sheetId": id},
    "fields": "userEnteredValue"}}`. Note that `clear` CANNOT be folded in –
    `values.batchClear` is a separate endpoint from `spreadsheets.batchUpdate`,
    which is why the request form is the one to reach for here.
Ready-made commands invite one call each, and against a quota counting calls
that is the expensive habit. The batching above is for callers who have no
batch of their own; a caller who has one should be adding to it.

`objects` covers what lives BESIDE the cells, which `get`/`cells` cannot see at
all. Those objects accumulate: a build that adds a conditional format each run
stacks identical rules invisibly until the sheet crawls, so the summary counts
duplicates – entries identical once their ids are ignored. Row and column sizes
are reported as the modal size plus the exceptions, since a 997-row dump answers
no question anyone has.

It takes no field mask of yours, and that is the safer half: a mask which omits
a field does not error, it silently yields the default. Asking for
`rowGroups(range,depth)` reports every group as un-collapsed whatever the sheet
says – measured, 2 of 40 groups were actually closed. That is precisely why the
mask here asks for whole objects: a dimension group's span AND its `collapsed`
both survive, so the summary answers "what does this outline look like right
now" and `--json` makes saving and restoring collapse state scriptable. Its own
mask does trim some collections to a summary, which is why `--duplicates`
re-reads them whole.

`--duplicates` turns that count into the batchUpdate requests that remove the
stack – printed for `gsheets batch`, never sent, since nothing here can undo a
delete. The first copy of each is kept, so a conditional format's precedence is
unchanged. Their deletes are also why this is not a one-liner: a rule is removed
BY INDEX and every later rule then shifts down, so the requests come highest
index first. Front to back, [A, A, B, B, C] would delete a B and then C, leaving
a duplicate standing and losing the unique rule.

It compares WHOLE objects, on a wider mask than the summary above, because the
summary's mask would invent duplicates: two charts both titled "Umsatz" are
identical under `charts(chartId,spec.title)` and are not the same chart.

Which kinds can stack at all was settled against the live API, not reasoned
about. Conditional formats, protected ranges, charts and developer metadata do,
silently. Merges, banded ranges and filter views cannot – Google refuses the
second one outright, the last with "Dieser Ansichtsname ist bereits vorhanden",
and a filter view only compares equal when its title does. Dimension groups are
excluded for a different reason: deleting one by its range lowers the depth
rather than removing a copy.

`cells` is the general read escape hatch, not a cosmetic one: [fields] takes any
field mask over the CellData resource, so it reaches what `get`/`json` cannot –
including `effectiveValue.errorValue`, the only way to tell a real #N/A from a
cell whose text merely reads "#N/A". The mask travels to `spreadsheets.get`,
which is rooted at the Spreadsheet, so `--fields=hyperlink` is rooted here into
`sheets.data.rowData.values(hyperlink)` rather than refused – a mask that
already starts at a spreadsheet field is passed through untouched.

`insert-rows` takes SEVERAL positions and sorts them descending itself, which is
the one thing worth knowing about it: an insert shifts every row below it, so
positions applied front to back are all wrong after the first. State them against
the grid as it stands now and let the call sort itself out – `insert-rows S Tab 5
12 20` is one request per position in one call, not three calls with arithmetic
between them. Rows are 1-based and inclusive here, matching `delete-rows` rather
than the API's own 0-based `insertDimension`; new rows inherit from the row BELOW.

`group-rows`/`ungroup-rows` are the same 1-based span. Grouping inside a group
nests one level deeper, and ungrouping LOWERS the depth rather than deleting, so
the two are inverses only at the top level. Two groups at one depth with no row
between them MERGE: rows 20–23 grouped, then 24–27, make one group 20–27,
measured, and `ungroup-rows 24 27` splits it back. A row's gap keeps them apart.

Neither touches the collapse state, and one measured surprise follows from that:
UNGROUPING DOES NOT CLEAR THE COLLAPSE FLAG. The sheet keeps it against the
range, so re-grouping the same span brings the group back collapsed – with a
control, a never-grouped range comes back expanded, and expanding BEFORE
ungrouping makes the later re-group expanded too. So expand first if the group
may come back, or the flag outlives the group that carried it.

With the two apart, the outline cross-checks itself: where nothing else hides
rows, the collapsed spans should account for exactly the rows on the `hidden`
line – 23 spans summing to 36 rows, on the sheet that prompted the split. Not an
invariant, since a row can be hidden by hand, but a cheap check on your own work
that a single conflated line could not support at all.

Read the collapse trap narrowly: it is the only known way to be surprised here. Opening or
shutting a group – through the outline toggles or `updateDimensionGroup` –
persists exactly as it should, observed holding for half a day on a live sheet
until a person deliberately changed it. Outline state is not generally unreliable,
and treating it as such buys a save/restore dance in code that never needed one.

Setting it is a `batch` job rather than a flag here, because `updateDimensionGroup`
identifies a group by range AND depth, and depth is only knowable from a read –
a guessed depth is refused outright ("There is no group at dimensionGroup.depth 1
that spans exactly …"), which is at least loud. `objects --json` already prints
each group as the exact `dimensionGroup` payload that request wants, so saving
and restoring the whole outline is one read and one write, however many groups:

    saved = sheet.objects("Tab")["Tab"]["rowGroups"]      # 1 call
    sheet.batch([{"updateDimensionGroup": {"dimensionGroup": g,
                                           "fields": "collapsed"}} for g in saved])
Per-group commands would cost a call each against a quota that counts calls,
which is why this stays a batch.

`get`/`json` take `--row-numbers`, because every structural edit
(`insertDimension`, `delete-rows`, the A1 range of the write itself) is stated in
row numbers that a bare TSV dump does not carry. The numbers come from the range
the API echoes back, not from counting output lines, so an offset range numbers
correctly and a bare tab name resolves first. Measured: a blank row inside the
range comes back as an empty row and holds its position, while blank rows at the
END are dropped, so the numbering never silently slides – it just stops.

Three writes that fail without looking like failures:
  • A write to a cell COVERED BY A MERGE is discarded silently. The call still
    prints "1 cells" and the API still returns updatedCells: 1, yet nothing
    lands – only a merge's top-left cell is writable. Measured, not assumed.
    `update`, `append` and `update-many` have the cells sent back as typed
    with the reply, and warn on each one written that came back empty. The
    reply grows by what was written; no call is added. `link` reads the merges
    with the tab ids and warns on each cell it would write that one covers.
  • A write past the grid is refused ("Range … exceeds grid limits. Max rows:
    N"), never auto-expanded. Add rows with `batch` first.
  • The per-minute quota counts CALLS, not requests, over a sliding 60-second
    window: one `batchUpdate` carrying 1543 requests is a single write. A rate
    estimated from request counts is wrong by orders of magnitude.

A 429 or a transient 5xx needs no retry code of your own: every call here,
`gsheets.api()`'s included, asks the client library to back off and retry.
A write that went out and then timed out or lost its connection is the one
exception: it may have landed, so it is not sent again – an append would add
its rows twice, a delete-rows remove the next rows – and the command says so
instead. GAPI_RETRIES sets the number of attempts (default 3, 0 disables,
capped at 10). The backoff is random and doubles each time, so 3 costs at
most ~14s.
A 429 that names a PER-MINUTE quota is a different failure and gets a different
answer: fixed, announced pauses that outlast the sliding 60-second window
(GAPI_QUOTA_WAIT, default "20,40"; 0 turns the waiting off). No jittered
backoff setting covers both – see REFERENCE.md.

GAPI_STATS=1 prints what a run spent, per quota, on stderr as it exits:

    gapi: 55 API call(s) – sheets read 30 (peak 24/60s), sheets write 25
    (peak 21/60s); 512 KB sent, largest 414 KB

The peak is the count in the busiest 60 seconds, which is the only figure the
limit compares against – a run making 90 calls over five minutes is nowhere
near it. The largest single payload is the one that decides whether a bundle
needs splitting, against a cap around 2 MB.

Set GAPI_STATS to a PATH instead and every process appends there, with all of
them reading the whole file. That is the only form that means anything for a
build which fans out: eleven generators finishing inside 45 seconds each see a
fraction of one window, and it is their sum that trips the limit. The file is
appended to, never truncated – remove it between runs, or the totals keep
counting the run before. In-process the same numbers are on `gauth.calls`
(`counts()`, `peak()`, `records()`) without the env var.
"""

import contextlib
import json
import os
import re
import sys
import time

# gauth before anything of Google's – it hides the warnings they print on import
import gcomments
import gdrive
import gexport
import gscripts
import gversions
from gauth import (DryRun, RetryingRequest, ToolError, account, as_int, credentials,
                   http_error_message, load_json, network_failure, other_accounts, project,
                   send, split_flags)
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# "0.125", "1.234.567", "1.5" – strings a non-English locale mis-parses (a
# grouped integer, or a date where they read as day and month) or refuses to
# parse at all (left as text). Never the intended number.
DOTTED_DECIMAL = re.compile(r"^-?\d+(\.\d+)+$")

# "26.05.2023" – a correct de_DE date, not a broken decimal. Warning about these
# would drown the real hazard: a column of dates fires one alarm per row, which
# teaches the reader to ignore all of them. Two small dot-separated groups are
# always a date to Sheets ("1.2.3" -> 01.02.2003), never a number; the mangled
# cases have a single dot or three-digit groups, so they still reach the warning.
DATE_LIKE = re.compile(r"^\d{1,2}\.\d{1,2}\.\d{1,4}$")

# What `cells` reads by default. A link may live in any of three places, so all
# three are included – see the note in the module docstring.
CELL_FIELDS = (
    "sheets.data.rowData.values(formattedValue,userEnteredValue,effectiveValue,"
    "note,hyperlink,textFormatRuns,userEnteredFormat(numberFormat,textFormat,"
    "horizontalAlignment,backgroundColorStyle))"
)

# Where a block of cells sits, which turns a cell's place in the reply into its
# address. With several ranges each block must carry it, or two blocks on one tab
# are indistinguishable once flattened into rows.
ADDRESS_FIELDS = "sheets.properties.title,sheets.data(startRow,startColumn)"
MULTI_CELL_FIELDS = f"{CELL_FIELDS.rstrip()},{ADDRESS_FIELDS}"

# What tells which tab each of several ranges is on, so their blocks can be put
# back in the order given. See in_given_order().
LINEUP_FIELDS = "sheets.properties(sheetId,hidden),namedRanges(name,range.sheetId)"

# A --fields mask reaches spreadsheets.get, which is rooted at the Spreadsheet,
# while the command is called `cells` – so `--fields=hyperlink` is the obvious
# reading and used to fail with a bare "HTTP 400: invalid argument". Anything not
# already rooted is taken as the CellData path it looks like. The block tags come
# along, or a custom mask would silently cost multi-range output its identity.
SPREADSHEET_FIELDS = ("sheets", "properties", "spreadsheetId", "spreadsheetUrl",
                      "namedRanges", "developerMetadata", "dataSources")


def root_cell_mask(fields):
    """A caller's --fields, rooted at the spreadsheet unless it already is."""
    mask = fields.strip()
    if mask.startswith(SPREADSHEET_FIELDS):
        return mask
    return f"sheets.data.rowData.values({mask}),{ADDRESS_FIELDS}"

# Everything that is not a cell. rowMetadata/columnMetadata live inside GridData,
# so this needs includeGridData – the mask is what keeps rowData out of it.
OBJECT_FIELDS = (
    "sheets.properties(sheetId,title),"
    "sheets.merges,"
    "sheets.protectedRanges(protectedRangeId,description,range,warningOnly),"
    "sheets.conditionalFormats,"
    "sheets.bandedRanges(bandedRangeId,range),"
    "sheets.charts(chartId,spec.title),"
    "sheets.filterViews(filterViewId,title,range),"
    "sheets.basicFilter,"
    "sheets.rowGroups,sheets.columnGroups,"
    "sheets.developerMetadata,"
    "sheets.data(rowMetadata(pixelSize,hiddenByUser),"
    "columnMetadata(pixelSize,hiddenByUser))"
)

# Collections listed by `objects`, with the id fields that make two otherwise
# identical entries look different.
OBJECT_KINDS = (
    ("merges", ()),
    ("protectedRanges", ("protectedRangeId",)),
    ("conditionalFormats", ()),
    ("bandedRanges", ("bandedRangeId",)),
    ("charts", ("chartId",)),
    ("filterViews", ("filterViewId",)),
    ("rowGroups", ()),
    ("columnGroups", ()),
    ("developerMetadata", ("metadataId",)),
)

# What `reset` clears: everything on a cell except its value. textFormatRuns is
# not part of userEnteredFormat, so it needs naming separately – though it is
# the one entry here that a value overwrite would have taken anyway.
RESET_FIELDS = "userEnteredFormat,dataValidation,note,textFormatRuns"

# Sheets' own defaults, which is what a reset restores – deliberately not the
# sheet's current modal size, which a generator that set every row to 30px
# would already have moved.
ROW_HEIGHT, COLUMN_WIDTH = 21, 100

# What `--duplicates` compares against. The summary mask above cannot be used
# for it: two charts both titled "Umsatz" are identical under
# charts(chartId,spec.title) and are not the same chart, and deleting one on
# that evidence destroys work. Whole objects only, and no dimension fields,
# which is also what lets this drop includeGridData.
FULL_OBJECT_FIELDS = (
    "sheets.properties(sheetId,title),"
    "sheets.merges,"
    "sheets.protectedRanges,"
    "sheets.conditionalFormats,"
    "sheets.bandedRanges,"
    "sheets.charts,"
    "sheets.filterViews,"
    "sheets.rowGroups,sheets.columnGroups,"
    "sheets.developerMetadata"
)

# How `--duplicates` removes a redundant copy. Every one of these names an id,
# so the request stands alone whatever else rides in the batch – unlike a
# conditional format, which is deleted by index and handled separately. All
# three request shapes were confirmed against the live API, on duplicates made
# for the purpose.
#
# What is absent is absent because Google will not let the duplicate exist:
# a second identical merge cannot coexist, a second banding over a range is
# refused ("no further alternating colors"), and a second filter view of the
# same name is refused too ("Dieser Ansichtsname ist bereits vorhanden") – and
# since a filter view compares equal only when its title matches, an identical
# pair is unreachable. Dimension groups are out for a different reason:
# deleting one by its range lowers the depth rather than removing a copy.
DELETE_REQUEST = {
    "protectedRanges": ("protectedRangeId",
                        lambda v: {"deleteProtectedRange": {"protectedRangeId": v}}),
    "charts": ("chartId",
               lambda v: {"deleteEmbeddedObject": {"objectId": v}}),
    "developerMetadata": ("metadataId",
                          lambda v: {"deleteDeveloperMetadata": {
                              "dataFilter": {"developerMetadataLookup": {"metadataId": v}}}}),
}

# How `get` and `json` render a cell: as shown, its formula as typed, its raw number.
RENDERS = (None, "FORMULA", "UNFORMATTED_VALUE")
RENDER_FLAGS = {"--formulas": "FORMULA", "--unformatted": "UNFORMATTED_VALUE"}

# What `update` and `append` take, said wherever they are given something else.
VALUES_SHAPE = """values are a JSON 2-D array, one list per row – '[["a", "b"], ["c", "d"]]'"""

# What `export` downloads: the PDF link Drive's API itself hands out in a file's exportLinks,
# with the print dialog's options added. Those options are undocumented, so each was measured:
# A4 landscape, narrow margins, no title, tab name or page numbers. A PDF fits the width and
# runs onto further pages; a PNG fits the whole page, since Quick Look renders only the first.
EXPORT_URL = "https://docs.google.com/spreadsheets/export"
EXPORT_PRINT = {"size": "A4", "portrait": "false", "printtitle": "false", "sheetnames": "false",
                "pagenum": "UNDEFINED", "top_margin": "0.3", "bottom_margin": "0.3",
                "left_margin": "0.3", "right_margin": "0.3"}
EXPORT_FIT = {"width": {"fitw": "true"}, "page": {"scale": "4"}}


def sheet_id(ref):
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)", ref)
    return m.group(1) if m else ref


def api():
    return build("sheets", "v4", credentials=credentials(),
                 requestBuilder=RetryingRequest).spreadsheets()


def first_cell(a1):
    """The first cell of an A1 range, read without a call – "Tab!B2:B" gives "Tab!B2".

    updateCells takes a start coordinate rather than a range, so only the first
    cell has to be parsed. A range that cannot be read is refused here, before
    any call is spent on it.
    """
    tab, sep, cells = a1.rpartition("!")
    first = f"{tab}{sep}{cells.split(':')[0]}"
    a1_cells(first, shown=a1)
    return first


def a1_cells(a1_range, shown=None):
    """An A1 cell range read without a call: (tab name or None, (row0, col0, row1, col1)).

    Cells only – "Tab!B7" or "'Tab name'!B7:C9", the ends exclusive. A whole column
    or row ("A:A") is refused rather than guessed at, since its end is whatever the
    grid holds. `shown` is what the refusal quotes, when the caller cut the range.
    """
    tab, sep, cells = a1_range.rpartition("!")
    tab = unquoted(tab)
    found = re.fullmatch(r"\$?([A-Za-z]+)\$?(\d+)(?::\$?([A-Za-z]+)\$?(\d+))?", cells.strip())
    if not found or int(found.group(2)) < 1 or (found.group(4) and int(found.group(4)) < 1):
        raise ToolError(f"cannot read a cell range from {shown or a1_range!r} – expected e.g. "
                        f"\"'Tab'!B7\" or \"Tab!B7:C9\"")

    def column(letters):
        n = 0
        for ch in letters.upper():
            n = n * 26 + ord(ch) - 64
        return n - 1

    c0, r0 = column(found.group(1)), int(found.group(2)) - 1
    c1, r1 = ((column(found.group(3)), int(found.group(4)) - 1) if found.group(3) else (c0, r0))
    return (tab if sep else None), (min(r0, r1), min(c0, c1), max(r0, r1) + 1, max(c0, c1) + 1)


def cells(g):
    """Every cell of a GridRange as (sheetId, row, column) – the keys what_if reads into."""
    return [(g["sheetId"], r, c) for r in range(g["startRowIndex"], g["endRowIndex"])
            for c in range(g["startColumnIndex"], g["endColumnIndex"])]


def unquoted(tab):
    """A tab name as an A1 reference quotes it, unquoted – "'Kai''s Plan'" -> "Kai's Plan"."""
    tab = tab.strip()
    if tab.startswith("'") and tab.endswith("'") and len(tab) > 1:
        return tab[1:-1].replace("''", "'")
    return tab


def first_shown(tabs):
    """The tab a range naming none lands on: the first one not hidden, measured.

    The API reads and writes it there alike, so "B2" on a spreadsheet whose
    first tab is hidden is the second tab's B2. `tabs` are tab properties in
    the spreadsheet's order, `hidden` among them.
    """
    return next((t for t in tabs if not t.get("hidden")), tabs[0])


def names_cells(text):
    """Whether a range naming no tab reads as cells rather than as a name.

    "B2", "C:C", "2:3", "A2:B" and "R2C2" do. The API takes such a range as
    cells even where a tab carries that very name, measured: with a tab named
    B2, "B2" is a cell on the first tab shown and "'B2'" the tab.
    """
    side = r"\$?[A-Za-z]*\$?\d*"
    return bool(re.fullmatch(r"\$?[A-Za-z]+\$?\d+|[Rr]\d+[Cc]\d+", text)
                or (re.fullmatch(f"{side}:{side}", text) and all(text.split(":"))))


def range_tab(rng, tabs, named):
    """The name of the tab a range lands on, read as the API reads it.

    `tabs` are the tab properties of a reply, in the spreadsheet's order, and
    `named` maps each named range, casefolded, to its tab's title. A range
    naming no tab is a named range first, which beats a tab of the same name,
    then the whole of a tab, unless it reads as cells, and else lands on the
    first tab shown – all measured. Names match whatever their case, as in the
    API, so the name returned may differ from the title in case alone.
    """
    text = rng.strip()
    if re.fullmatch(r"'(?:[^']|'')*'", text):    # a whole tab, whose name may hold a "!"
        return unquoted(text)
    tab, sep, _ = text.rpartition("!")
    if sep:
        return unquoted(tab)
    if text.casefold() in named:
        return named[text.casefold()]
    if not names_cells(text) and any(t.get("title", "").casefold() == text.casefold()
                                     for t in tabs):
        return text
    return first_shown(tabs).get("title", "")


def in_given_order(ranges, meta):
    """A spreadsheets.get reply's blocks as (tab title, GridData), one per range, in order.

    The API groups several ranges' blocks by tab, in the spreadsheet's tab
    order, and keeps the order given only within a tab – measured. So a caller
    unpacking them by position would take one tab's cells for another's, while
    `values.batchGet` answers in the order given. Each range has a block of its
    own, one given twice included, which is what lets them be matched back.
    Tab names are unique whatever their case, measured, so matching them
    casefolded cannot take one tab for another.
    """
    tabs = [sheet.get("properties", {}) for sheet in meta.get("sheets", [])]
    titles = {t.get("sheetId", 0): t.get("title", "") for t in tabs}
    named = {n.get("name", "").casefold(): titles.get(n.get("range", {}).get("sheetId", 0))
             for n in meta.get("namedRanges", [])}
    waiting = {t.get("title", "").casefold(): (t.get("title", ""), list(sheet.get("data", [])))
               for t, sheet in zip(tabs, meta.get("sheets", []))}
    out = []
    for rng in ranges:
        tab = range_tab(rng, tabs, named) if tabs else None
        title, blocks = waiting.get((tab or "").casefold(), ("", []))
        if not blocks:
            break
        out.append((title, blocks.pop(0)))
    if len(out) < len(ranges) or any(blocks for _, blocks in waiting.values()):
        raise ToolError(f"cells: cannot tell which block of the reply answers which of "
                        f"{', '.join(map(repr, ranges))} – name each range's tab, as "
                        f"\"'Tab'!B7\", or key the cells by their address with --a1")
    return out


def grid_range(tabs, a1_range):
    """An A1 cell range as a GridRange, the tab resolved from `tabs` [{title, sheetId, hidden}].

    No tab means the first one shown, as the API reads it; see a1_cells() for
    what is read.
    """
    tab, (r0, c0, r1, c1) = a1_cells(a1_range)
    if tab is None:
        match = first_shown(tabs)
    else:
        match = next((t for t in tabs if t["title"] == tab), None)
        if match is None:
            raise ToolError(f"no tab named {tab!r} – {', '.join(repr(t['title']) for t in tabs)}")
    return {"sheetId": match["sheetId"], "startRowIndex": r0, "endRowIndex": r1,
            "startColumnIndex": c0, "endColumnIndex": c1}


def missed_merges(rng, merges):
    """The merges a GridRange reaches into without covering their top-left cell.

    Only a merge's top-left cell keeps what is written to it; a note on the rest
    is discarded as silently as a value – measured, the call still counts the cell.
    A range spanning the whole merge is fine, since its top-left is in it.
    """
    missed = []
    for m in merges:
        rows = max(rng["startRowIndex"], m.get("startRowIndex", 0)) < min(rng["endRowIndex"],
                                                                         m.get("endRowIndex", 0))
        cols = max(rng["startColumnIndex"], m.get("startColumnIndex", 0)) < min(
            rng["endColumnIndex"], m.get("endColumnIndex", 0))
        top_left = (rng["startRowIndex"] <= m.get("startRowIndex", 0) < rng["endRowIndex"] and
                    rng["startColumnIndex"] <= m.get("startColumnIndex", 0) < rng["endColumnIndex"])
        if rows and cols and not top_left:
            missed.append(a1(m))
    return missed


def covered_cells(cells, merges):
    """The (row, column) cells that a merge covers without being its top-left cell.

    What is written to one is discarded silently, cell by cell – measured, links
    running down across the merge D1:D2 lost D2's while D1's and D3's landed. So
    this judges each cell, where missed_merges() passes a range holding a merge's
    top-left, which suits one note spread over every cell.
    """
    return [(r, c) for r, c in cells for m in merges
            if m.get("startRowIndex", 0) <= r < m.get("endRowIndex", 0)
            and m.get("startColumnIndex", 0) <= c < m.get("endColumnIndex", 0)
            and (r, c) != (m.get("startRowIndex", 0), m.get("startColumnIndex", 0))]


def col_name(n):
    """0-based column index to letters: 0 -> A, 26 -> AA."""
    name = ""
    while True:
        name = chr(ord("A") + n % 26) + name
        n = n // 26 - 1
        if n < 0:
            return name


def a1(rng):
    """Compact A1 for a GridRange. An absent bound means the whole row or column."""
    if not isinstance(rng, dict):
        return "?"
    r0, r1 = rng.get("startRowIndex"), rng.get("endRowIndex")
    c0, c1 = rng.get("startColumnIndex"), rng.get("endColumnIndex")
    start = (col_name(c0) if c0 is not None else "") + (str(r0 + 1) if r0 is not None else "")
    end = (col_name(c1 - 1) if c1 is not None else "") + (str(r1) if r1 is not None else "")
    if not start and not end:
        return "whole sheet"
    return start if end == start else f"{start}:{end}"


def start_row(a1_range):
    """1-based first row of an A1 range – what row numbering anchors on.

    Read off what the API returned rather than what was asked for, so a bare tab
    name (resolved to "Tab!A1:Z997") and an offset range both number correctly.
    """
    tail = (a1_range or "").rsplit("!", 1)[-1]
    found = re.match(r"\$?[A-Za-z]*\$?(\d+)", tail.split(":")[0])
    return int(found.group(1)) if found else 1


def row_span(start, end, what):
    """A 1-based inclusive row span as the API's 0-based, end-exclusive pair."""
    if start < 1:
        raise ToolError(f"{what}: rows are 1-based, got {start}")
    if end < start:
        raise ToolError(f"{what}: end row {end} is before start row {start}")
    return start - 1, end


def dim_a1(rng):
    """Compact A1 for a DimensionRange – rows as "5:8", columns as "E:H".

    A dimension group carries one of these, NOT a GridRange: its bounds are
    startIndex/endIndex, so a1() finds no bounds at all and reports every group
    in the sheet as "whole sheet". Measured on a real outline of 23 groups.
    """
    lo, hi = rng.get("startIndex"), rng.get("endIndex")
    if lo is None and hi is None:
        return "whole sheet"
    if rng.get("dimension") == "COLUMNS":
        start = col_name(lo) if lo is not None else ""
        end = col_name(hi - 1) if hi is not None else ""
    else:
        start = str(lo + 1) if lo is not None else ""
        end = str(hi) if hi is not None else ""
    return start if end == start else f"{start}:{end}"


def ranges_of(item):
    """The A1 ranges an object covers, however that object spells them."""
    if not isinstance(item, dict):
        return []
    if "ranges" in item:                       # conditionalFormats
        return [a1(r) for r in item["ranges"]]
    if "range" in item:                        # protected, banded, filterView, groups
        rng = item["range"]
        if isinstance(rng, dict) and ("startIndex" in rng or "endIndex" in rng
                                      or "dimension" in rng):
            # On an outlined sheet the collapse state IS the structure, so it
            # belongs in the summary rather than only in --json.
            return [dim_a1(rng) + (" collapsed" if item.get("collapsed") else "")]
        return [a1(rng)]
    if "startRowIndex" in item or "startColumnIndex" in item:   # merges
        return [a1(item)]
    return []


def repeats(items, id_keys):
    """Positions of the entries that repeat an earlier one, ids ignored.

    These are what matters: a generator re-run lays down another identical
    rule, and nothing in the UI makes the stack visible. The FIRST of each body
    is kept, which is what makes removal safe for conditional formats – their
    order is precedence, so the rule that was already winning still wins.
    """
    seen, found = set(), []
    for i, item in enumerate(items):
        body = json.dumps({k: v for k, v in item.items() if k not in id_keys},
                          sort_keys=True, ensure_ascii=False)
        if body in seen:
            found.append(i)
        seen.add(body)
    return found


def reset_requests(*sheet_ids, sizes=False):
    """The requests `reset` sends, for folding into a batch you already have.

    A perfectly bundled command still costs one call; a request costs none.
    Anything already sending a batchUpdate – a generator writing its formatting
    – should carry these along rather than call `reset` beside it.

    Clearing VALUES the same way needs a different request, not this one:
    `values.batchClear` is a separate endpoint and cannot ride in a
    batchUpdate at all. Use {"updateCells": {"range": {"sheetId": id},
    "fields": "userEnteredValue"}} there.
    """
    requests = []
    for gid in sheet_ids:
        requests += [
            {"updateCells": {"range": {"sheetId": gid}, "fields": RESET_FIELDS}},
            {"unmergeCells": {"range": {"sheetId": gid}}},
        ]
        if sizes:
            for dimension, default in (("ROWS", ROW_HEIGHT), ("COLUMNS", COLUMN_WIDTH)):
                requests.append({"updateDimensionProperties": {
                    "range": {"sheetId": gid, "dimension": dimension},
                    "properties": {"pixelSize": default, "hiddenByUser": False},
                    "fields": "pixelSize,hiddenByUser"}})
    return requests


def duplicate_requests(found):
    """batchUpdate requests removing every redundant copy `objects` reported.

    Ordering is the whole difficulty. A conditional format is deleted BY INDEX
    into its sheet's rule list, and each delete shifts every later rule down
    one, so duplicates removed front to back take the wrong rules: on
    [A, A, B, B, C] the ascending pair 1 and 3 deletes a B and then C, leaving
    a duplicate standing and losing the unique rule. Highest index first is
    correct, because one batchUpdate applies its requests in order. Everything
    in DELETE_REQUEST names an id instead and does not care.
    """
    requests = []
    for entry in found.values():
        rules = entry.get("conditionalFormats") or []
        for index in reversed(repeats(rules, ())):
            requests.append({"deleteConditionalFormatRule": {
                "sheetId": entry["sheetId"], "index": index}})
        for kind, (id_key, build_request) in DELETE_REQUEST.items():
            items = entry.get(kind) or []
            for index in repeats(items, (id_key,)):
                # An entry Google returned without its id cannot be addressed by
                # any delete – the CLI's count says how many were left standing
                if items[index].get(id_key) is not None:
                    requests.append(build_request(items[index][id_key]))
    return requests


def dimension_summary(entries):
    """Modal pixel size plus only the rows/columns that deviate or are hidden."""
    sizes = [e.get("pixelSize") for e in entries if e.get("pixelSize") is not None]
    common = max(set(sizes), key=sizes.count) if sizes else None
    odd = []
    for i, e in enumerate(entries):
        note = {}
        if e.get("pixelSize") is not None and e["pixelSize"] != common:
            note["pixelSize"] = e["pixelSize"]
        if e.get("hiddenByUser"):
            note["hiddenByUser"] = True
        if note:
            odd.append({"index": i + 1, **note})
    return common, odd


def decimal_comma(text, i):
    """Whether the comma at text[i] is a decimal point, not an argument separator.

    Needs digits on both sides, and the left-hand ones must be a NUMBER rather
    than the tail of a reference: "0,035" is a decimal, "A1,2" cannot be, since
    no number begins with a letter. That second half is what makes =MAX(A1,2)
    decidable rather than a coin toss.
    """
    if i + 1 >= len(text) or not text[i + 1].isdigit():
        return False
    start = i
    while start > 0 and text[start - 1].isdigit():
        start -= 1
    if start == i:
        return False
    before = text[start - 1] if start else ""
    return not (before.isalpha() or before in "$_")


def comma_separated_formula(text):
    """Whether a formula separates its arguments with ',' rather than ';'.

    Narrower than it first looks, because a de_DE formula legitimately contains
    commas: 0,035 is a decimal, and a decimal comma is the very convention the
    value check above demands of callers. Flagging those had the two halves of
    this warning contradict each other – measured against 7923 real formulas in
    one workbook, 65 false alarms and no true ones.

    So a comma is an argument separator unless it is a decimal point:

        =0,035*B91        0,035 is a number         -> silent
        =IF(A1<=12,0,B1)  ",B1" separates           -> flagged
        =MAX(A1,2)        "A1" is a reference       -> flagged

    One shape stays undecidable, with a number on both sides: =MAX(12,5) could
    be one argument or two, and Sheets cannot tell either. It is read as a
    decimal and passes silently – a missed one shows up as #ERROR! in the cell,
    where a false alarm fires on every build of a CORRECT workbook and teaches
    people to ignore warnings.

    Commas inside quotes are never counted, and BOTH kinds of quote matter: a
    string literal takes "double" ones, a sheet name single ones and a tab may
    legitimately be called 'Test, Komma' – measured, ='Test, Komma'!A1 returns
    its value quite happily. A doubled quote toggles off and straight back on,
    leaving the scan in the right state either way.
    """
    if not isinstance(text, str) or not text.startswith("="):
        return False
    literal = sheet_name = False
    for i, ch in enumerate(text):
        if ch == '"' and not sheet_name:
            literal = not literal
        elif ch == "'" and not literal:
            sheet_name = not sheet_name
        elif ch == "," and not (literal or sheet_name) and not decimal_comma(text, i):
            return True
    return False


def sample_of(hits):
    """Up to three offenders, with a count for the rest."""
    shown = ", ".join(repr(h) for h in hits[:3])
    return shown + (f" and {len(hits) - 3} more" if len(hits) > 3 else "")


def warn_locale(s, ref, values):
    """Flag what a non-English sheet locale will not read the way it was meant.

    Two hazards, one metadata read: values are parsed in the sheet's locale,
    and so are formulas – but in opposite directions, which is what makes this
    worth warning about rather than merely documenting.
    """
    flat = [v for row in values if isinstance(row, list) for v in row if isinstance(v, str)]
    decimals = [v for v in flat if DOTTED_DECIMAL.match(v) and not DATE_LIKE.match(v)]
    formulas = [v for v in flat if comma_separated_formula(v)]
    if not decimals and not formulas:
        return
    locale = (
        s.get(spreadsheetId=ref, fields="properties.locale")
        .execute().get("properties", {}).get("locale", "")
    )
    if locale.startswith("en"):
        return
    if decimals:
        print(
            f"WARNING: sheet locale is {locale}, and {len(decimals)} value(s) are "
            f"dotted-decimal strings ({sample_of(decimals)}). None lands as the number meant "
            f"(measured on de_DE): a valid day and month becomes a date that still shows as "
            f"typed (\"1.5\" -> 1 May), three-digit groups read as thousands (\"0.125\" -> "
            f"125), and the rest stays text (\"0.5\"). Pass JSON numbers, or German strings "
            f"(\"0,125\").",
            file=sys.stderr,
        )
    if formulas:
        print(
            f"WARNING: sheet locale is {locale}, and {len(formulas)} formula(s) separate "
            f"arguments with ',' ({sample_of(formulas)}). Sheets refuses those – measured, "
            f"the cell keeps the formula and evaluates to #ERROR! \"Formula parse error\", "
            f"so nothing looks wrong until something reads the value. Use ';' – "
            f"\"=IF(A1<=12;0;B1)\". Function names stay English.",
            file=sys.stderr,
        )


def warn_plus(values):
    """Flag strings that a leading '+' turns into formulas, whatever the locale.

    Measured on de_DE and en_US alike, and in a cell formatted as text too:
    "+49221" is stored as the formula +49221 and shows 49221, while "+49 221"
    fails to parse. No read is needed, since the locale plays no part.
    """
    hits = [v for row in values if isinstance(row, list) for v in row
            if isinstance(v, str) and v.startswith("+")]
    if hits:
        print(
            f"WARNING: {len(hits)} value(s) start with '+' ({sample_of(hits)}). Sheets reads "
            f"a leading '+' as a formula in any locale, in a cell formatted as text too – "
            f"measured, \"+49221\" becomes one showing 49221, and \"+49 221\" evaluates to "
            f"#ERROR! \"Formula parse error\". An apostrophe keeps a value as typed "
            f"(\"'+49 221\"), and a number goes in as JSON.",
            file=sys.stderr,
        )


# Asks a values write to answer with its cells as they landed, for dropped_cells(). As
# typed, since an evaluated echo makes the reply wait for the formulas written – measured,
# four heavy ones took 2.2 to 2.6s that way, against 0.3 to 0.4s as typed or with no echo.
ECHO = {"includeValuesInResponse": True, "responseValueRenderOption": "FORMULA"}


def as_rows(values, major):
    """A ValueRange's values row by row, whichever way round it holds them."""
    if major != "COLUMNS":
        return values or []
    width = max((len(col) for col in values or []), default=0)
    return [[col[i] if i < len(col) else None for col in values] for i in range(width)]


def dropped_cells(sent, landed):
    """The cells a values write gave a value to that came back empty, in A1.

    `sent` is the ValueRange written and `landed` the `updatedData` of the reply,
    the cells as typed. A cell covered by a merge discards what is written to it
    while the API counts it written – measured, its echo is empty, a formula's
    too. A lone apostrophe is stored as nothing, so it does not count. A reply
    without `updatedData` has nothing to compare.
    """
    if not isinstance(landed, dict):
        return []
    rows = as_rows(sent.get("values"), sent.get("majorDimension"))
    back = as_rows(landed.get("values"), landed.get("majorDimension"))
    where = landed.get("range", "")
    tab, sep, _ = where.rpartition("!")
    try:
        _, (r0, c0, _, _) = a1_cells(where)
    except ToolError:
        r0 = c0 = None
    dropped = []
    for i, row in enumerate(rows):
        for j, v in enumerate(row if isinstance(row, list) else []):
            if v is None or v in ("", "'"):
                continue
            got = back[i][j] if i < len(back) and j < len(back[i]) else None
            if got in ("", None):
                dropped.append(f"{tab}{sep}{col_name(c0 + j)}{r0 + i + 1}"
                               if r0 is not None else where)
    return dropped


def warn_dropped(cells):
    """Flag the cells dropped_cells() found, after the write they went missing from."""
    if cells:
        print(
            f"WARNING: {len(cells)} cell(s) written came back empty ({sample_of(cells)}). A "
            f"cell covered by a merge does that – only a merge's top-left cell keeps a value, "
            f"and the API counts the write all the same. `gsheets objects` lists the merges.",
            file=sys.stderr,
        )


def place_comments(found):
    """Every thread of a spreadsheet read, with the tab and cell its anchor is on.

    `found` is the read: its `comments`, and each sheet's `commentAnchors`.
    `placement` says what the anchor gave:
      cell     on a cell, which `cell` names – or a range, should an anchor span one
      deleted  its row or column was deleted, which keeps the anchor on its tab
               with an empty range, or its tab was, which leaves the anchor on no
               tab at all and `tab` None (both measured)
      none     no anchor – a comment on the file, not on a cell
    """
    anchors = {}
    for s in found.get("sheets") or []:
        for a in s.get("commentAnchors") or []:
            anchors[a.get("anchorId")] = (s.get("properties", {}).get("title", ""),
                                          a.get("range") or {})
    placed = []
    for t in found.get("comments") or []:
        tab = cell = None
        if not t.get("anchorId"):
            placement = "none"
        elif t["anchorId"] not in anchors:
            placement = "deleted"
        else:
            tab, rng = anchors[t["anchorId"]]
            bounds = {k: rng.get(k, 0) for k in ("startRowIndex", "endRowIndex",
                                                  "startColumnIndex", "endColumnIndex")}
            if (bounds["endRowIndex"] <= bounds["startRowIndex"]
                    or bounds["endColumnIndex"] <= bounds["startColumnIndex"]):
                placement = "deleted"
            else:
                placement, cell = "cell", a1(bounds)
        placed.append({"id": t.get("commentId"), "tab": tab, "cell": cell, "placement": placement,
                       **gcomments.record(t)})
    return gcomments.newest_first(placed)


def quoted_tab(title):
    """A tab name as an A1 reference wants it – quoted unless it is a plain word."""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", title or ""):
        return title
    return "'" + (title or "").replace("'", "''") + "'"


def comment_lines(c):
    """One thread as the `comments` command prints it."""
    if c["placement"] == "cell":
        where = f"{quoted_tab(c['tab'])}!{c['cell']}"
    elif c["placement"] == "deleted":
        where = f"{quoted_tab(c['tab'])} (its cell was deleted)" if c["tab"] else \
            "(its tab was deleted)"
    else:
        where = "(no cell – a comment on the file)"
    doubt = c["placement"] == "deleted" and c["quoted"]
    return gcomments.thread_lines(
        where, c, f"(the cell read {c['quoted']!r} when this was written)" if doubt else "")


class Client(gcomments.Threads):
    """The commands as methods, so they can be used without a subprocess.

    Every guard the CLI applies applies here – the locale check, the retry, the
    merge and grid-limit behaviour described above – because the commands are
    these methods with argument parsing and printing wrapped around them.

        from gsheets import Client
        sheet = Client("https://docs.google.com/spreadsheets/d/…/edit")
        sheet.update_many({"Tab!A1": [[1]]})
        sheet.objects()

    Methods return data and raise ToolError on a refusal; nothing here prints
    or exits. Pass dry=True to preview writes instead of sending them, which
    prints the request and raises DryRun, exactly as --dry-run does.
    """

    def __init__(self, sheet, service=None, dry=False):
        self.id = sheet_id(sheet)
        self.service = service or api()
        self.dry = dry

    def api(self):
        """The service this drives, for anything these methods do not cover.

        Same object as the module-level api(), reached from an instance –
        `sheet.api()` is the obvious guess, and guessing wrong costs a call.
        """
        return self.service

    def comments(self):
        """Every comment thread, open and resolved, with the cell it is on – one read.

        See place_comments() for what each placement means.
        """
        return place_comments(self._thread_read(
            f"{gcomments.THREAD_FIELDS},sheets(properties(title),commentAnchors)"))

    def comment(self, cell, text):
        """Start a thread on one cell, returning it as `comments` lists it.

        A range is refused, and so is a cell covered by a merge – each refusal
        says why. One read for the tab and its merges, one write.
        """
        if not (text or "").strip():
            raise ToolError("comment: the text is empty")
        # A cell that cannot be read, or a range, costs no call.
        _, (r0, c0, r1, c1) = a1_cells(cell)
        if (r1 - r0, c1 - c0) != (1, 1):
            raise ToolError(f"comment: {cell} is a range – a thread sits on one cell, and the "
                            f"editor itself keeps only a range's top-left, so name that cell")
        tabs, merges = self._tabs_and_merges()
        rng = grid_range(tabs, cell)
        covered = missed_merges(rng, merges[rng["sheetId"]])
        if covered:
            raise ToolError(f"comment: {cell} is covered by the merge {covered[0]} – a thread "
                            f"there is listed in the Comments pane but shown on no cell, "
                            f"measured, so name the merge's top-left cell")
        thread = gcomments.first_response(self.batch([{"insertComment": {
            "content": text, "coordinate": {"sheetId": rng["sheetId"],
                                            "rowIndex": rng["startRowIndex"],
                                            "columnIndex": rng["startColumnIndex"]}}}]),
            "insertComment", "commentThread")
        return {"id": thread.get("commentId"), "placement": "cell", "cell": a1(rng),
                "tab": next(t["title"] for t in tabs if t["sheetId"] == rng["sheetId"]),
                **gcomments.record(thread)}

    def _thread_read(self, fields):
        """The spreadsheet read with its threads, `fields` deciding what else comes."""
        return gcomments.including_comments(
            self.service.get(spreadsheetId=self.id, fields=fields)).execute()

    def _tabs_and_merges(self):
        """Every tab's properties, and its merges by sheetId – one read, for a merge check."""
        sheets = self.service.get(
            spreadsheetId=self.id, fields="sheets(properties(sheetId,title,hidden),merges)").execute()
        return ([t["properties"] for t in sheets["sheets"]],
                {t["properties"]["sheetId"]: t.get("merges") or [] for t in sheets["sheets"]})

    def info(self):
        """Spreadsheet metadata: title, locale and every tab's properties."""
        return self.service.get(spreadsheetId=self.id).execute()

    def first_tab(self):
        return self.info()["sheets"][0]["properties"]["title"]

    def read(self, *ranges, render=None):
        """Value blocks for any number of ranges, in a single request.

        Always a list of {range, values}, whatever the count – the CLI's
        single-range shortcut is a presentation choice, not this one. `render` is
        the API's valueRenderOption: None for values as the sheet shows them,
        "FORMULA" for formulas as typed, "UNFORMATTED_VALUE" for raw numbers.
        """
        if render not in RENDERS:
            raise ToolError(f"read: render must be one of {', '.join(map(str, RENDERS))}, "
                            f"got {render!r}")
        wanted = list(ranges) or ["'" + self.first_tab().replace("'", "''") + "'"]
        how = {"valueRenderOption": render} if render else {}
        if len(wanted) == 1:
            got = self.service.values().get(spreadsheetId=self.id, range=wanted[0],
                                            **how).execute()
            # The API's own range, not the request's: a bare tab name comes back
            # resolved ("Tab" -> "Tab!A1:Z997"), which is what row numbers anchor on.
            return [{"range": got.get("range", wanted[0]), "values": got.get("values", [])}]
        return (self.service.values().batchGet(spreadsheetId=self.id, ranges=wanted, **how)
                .execute().get("valueRanges", []))

    def rows(self, rng=None, render=None):
        """The value grid of one range – the common read."""
        return self.read(*([rng] if rng else []), render=render)[0].get("values", [])

    def cells(self, *ranges, fields=None, a1=False):
        """CellData for any number of ranges – links, formats, notes, errors.

        One range gives the rows flat; several give a block per range, in the
        order given, as read() does – the API itself answers tab by tab. Each is
        tagged with its tab and start, since two blocks on one tab are otherwise
        indistinguishable. `a1` gives instead one entry per cell holding any of
        the fields asked for, keyed by its address – "Tab!B7" – empty ones left out.
        """
        if not ranges:
            raise ToolError("cells: needs at least one range – without one the whole "
                            "grid comes back")
        several = len(ranges) > 1 and not a1
        mask = (root_cell_mask(fields) if fields else
                (CELL_FIELDS if len(ranges) == 1 and not a1 else MULTI_CELL_FIELDS))
        if (a1 or several) and fields and mask == fields.strip():
            mask += f",{ADDRESS_FIELDS}"     # a mask of the caller's own, rooted already
        if several:
            mask += f",{LINEUP_FIELDS}"
        meta = self.service.get(spreadsheetId=self.id, ranges=list(ranges),
                                includeGridData=True, fields=mask).execute()
        blocks = (in_given_order(ranges, meta) if several else
                  [(sheet.get("properties", {}).get("title", ""), block)
                   for sheet in meta.get("sheets", []) for block in sheet.get("data", [])])
        out, addressed = [], {}
        for title, block in blocks:
            grid = [row.get("values", []) for row in block.get("rowData", [])]
            if a1:
                r0, c0 = block.get("startRow", 0), block.get("startColumn", 0)
                addressed.update(
                    (f"{quoted_tab(title)}!{col_name(c0 + j)}{r0 + i + 1}", cell)
                    for i, row in enumerate(grid) for j, cell in enumerate(row) if cell)
            elif several:
                out.append({"tab": title, "startRow": block.get("startRow", 0),
                            "startColumn": block.get("startColumn", 0), "rows": grid})
            else:
                out.extend(grid)
        return addressed if a1 else out

    def objects(self, *tabs, whole=False):
        """What lives beside the cells, per tab.

        No caller-supplied field mask – an omitted field is returned as its
        default rather than refused. See the module docstring.

        `whole` fetches each object complete instead of the summary's shape,
        which is what duplicates() needs to compare them honestly. It carries
        no row or column sizes, so it costs one call either way.
        """
        meta = self.service.get(spreadsheetId=self.id, includeGridData=not whole,
                                fields=FULL_OBJECT_FIELDS if whole else OBJECT_FIELDS).execute()
        wanted = set(tabs)
        found = {}
        for sheet in meta.get("sheets", []):
            props = sheet.get("properties", {})
            title = props.get("title", "")
            if wanted and title not in wanted:
                continue
            entry = {"sheetId": props.get("sheetId")}
            for kind, _ in OBJECT_KINDS:
                if sheet.get(kind):
                    entry[kind] = sheet[kind]
            if sheet.get("basicFilter"):
                entry["basicFilter"] = sheet["basicFilter"]
            for name, field in (("rows", "rowMetadata"), ("columns", "columnMetadata")):
                entries = []
                for block in sheet.get("data", []):
                    entries.extend(block.get(field, []))
                common, odd = dimension_summary(entries)
                if odd:
                    entry[name] = {"defaultPixelSize": common, "exceptions": odd}
            found[title] = entry
        if wanted - set(found):
            raise ToolError(f"no tab named {', '.join(sorted(wanted - set(found)))} – "
                            f"run `gsheets info` for the tab names")
        return found

    def duplicates(self, *tabs):
        """The batchUpdate requests that would remove every redundant copy.

        Returned, never sent. Deleting a sheet object cannot be undone through
        this tool – nothing here reads or restores version history – so the
        decision to apply them stays with the caller: `batch(…)`.
        """
        return duplicate_requests(self.objects(*tabs, whole=True))

    def reset(self, *tabs, sizes=False):
        """Clear the formatting a content overwrite leaves standing.

        Borders, backgrounds, number formats, wrap strategy, notes and data
        validations all survive having their values rewritten, so a generator's
        second run inherits the first one's decoration. Merges go too, and
        those are the dangerous ones: a write to a cell a stale merge covers is
        discarded silently.

        Rich text is the exception, and it cuts the other way. textFormatRuns
        belong to the TEXT, so rewriting a value already takes them – and so
        does the link a whole-cell run normalizes into, measured: after a plain
        `update`, userEnteredFormat.textFormat.link was gone while the
        background on that same cell survived. Clearing rich text here only
        reaches a sheet whose values stay put; where a generator rewrites every
        value it is never the reason to call this.

        One thing it destroys may not be rebuildable: a data validation. Sheets
        renders some dropdowns as chips, and that rendering is not visible
        through the API at all – so nothing here can check it, and a rule put
        back through v4 can come back as the plain arrow. Look before resetting
        a sheet whose dropdowns matter.

        The ranges name only the sheet, which means the WHOLE sheet at its
        CURRENT size. That is the point – computing bounds from a size read
        before the generators ran leaves everything below them untouched.

        Values are kept; `clear` is for those. `sizes` additionally puts row
        heights, column widths and hidden flags back to Sheets' defaults, which
        is off by default because a deliberate layout lives in those too.

        One default is worth knowing before resetting a formatted sheet:
        vertical alignment goes back to BOTTOM, not TOP – measured on
        effectiveFormat, not assumed. Any row taller than its text then has
        that text sitting at the foot of it, which reads as broken rather than
        as reset. Follow with a repeatCell setting verticalAlignment where a
        sheet wraps or has tall rows.

        Any number of tabs, in one read and one write however many – a nine-tab
        workbook reset one tab at a time costs eighteen calls against a budget
        of sixty.

        Already sending a batchUpdate? Then this is a call too many – put
        reset_requests() into that batch instead and spend none.
        """
        if not tabs:
            raise ToolError("reset: needs at least one tab – run `gsheets info` for the names")
        requests = reset_requests(*self.tab_ids(*tabs), sizes=sizes)
        send(self.service.batchUpdate(spreadsheetId=self.id,
                                      body={"requests": requests}), self.dry)
        return len(requests)

    def tab_ids(self, *tabs):
        """sheetIds behind tab titles, from ONE metadata read.

        Resolving them one at a time costs a call apiece against a quota that
        counts calls, which is the whole reason `reset` takes several tabs.
        Unknown names are reported together rather than one run at a time.
        """
        known = {t["properties"]["title"]: t["properties"]["sheetId"]
                 for t in self.info()["sheets"]}
        missing = [t for t in tabs if t not in known]
        if missing:
            raise ToolError(f"no tab named {', '.join(repr(t) for t in missing)} – "
                            f"run `gsheets info` for the tab names")
        return [known[t] for t in tabs]

    def update(self, rng, values):
        return self._write_values("update", rng, values)

    def append(self, rng, values):
        return self._write_values("append", rng, values)

    def _write_values(self, kind, rng, values):
        if not (isinstance(values, list) and all(isinstance(row, list) for row in values)):
            raise ToolError(f"{kind}: {VALUES_SHAPE}, got {json.dumps(values)[:40]}")
        warn_plus(values)
        warn_locale(self.service, self.id, values)
        call = self.service.values().update if kind == "update" else self.service.values().append
        result = send(call(spreadsheetId=self.id, range=rng, valueInputOption="USER_ENTERED",
                           body={"values": values}, **ECHO), self.dry)
        updates = result.get("updates", {})
        warn_dropped(dropped_cells({"values": values},
                                   result.get("updatedData") or updates.get("updatedData")))
        return result.get("updatedCells") or updates.get("updatedCells", 0)

    @contextlib.contextmanager
    def what_if(self, changes):
        """Set cells for the length of a `with` block, then put back exactly what they held.

        `changes` maps cells to new values – {"Eckdaten!D75": 0, "Tab!B2:C2": [[1, 2]]}, a
        lone value standing for one cell – written as update_many() writes them, its checks
        included. Read the results inside the block – a read right after the write already
        sees the sheet recalculated, measured with no pause. On the way out, an exception included,
        each cell gets back its userEnteredValue as it was – formula, number, text or nothing –
        in one updateCells request: a restore through `values` would parse a text cell that
        looks like a number all over again, and one typed from memory may be stale. The
        restore is resent until it lands, since a second copy does no harm, then read back; a
        cell still off is a ToolError naming it. So is a range another write changed during
        the trial, which is left as that write left it rather than put back over it.
        """
        data = {rng: (v if isinstance(v, list) else [[v]]) for rng, v in changes.items()}
        tabs, before = self._snapshot(list(data))
        spans = {rng: grid_range(tabs, rng) for rng in data}
        try:
            self.update_many(data)
        except DryRun:
            raise
        except BaseException:
            self._restore(tabs, spans, before)      # the write may have landed all the same
            raise
        trial = self._read_or_none(tabs, spans)
        try:
            yield self
        finally:
            self._restore(tabs, spans, before, trial)

    def _read_or_none(self, tabs, spans):
        """_snapshot()'s cells, or None where the read fails – a restore must not hang on it."""
        try:
            return self._snapshot(list(spans), tabs)[1]
        except Exception:
            return None

    def _snapshot(self, ranges, tabs=None):
        """(tabs, every cell of `ranges` as {(sheetId, row, col): userEnteredValue or None}).

        One read. The tabs come with it where none are given – those the ranges are on,
        in the spreadsheet's order, so a range naming no tab still finds the first shown.
        """
        meta = self.service.get(spreadsheetId=self.id, ranges=ranges, includeGridData=True,
                                fields="sheets(properties(sheetId,title,hidden),data(startRow,"
                                       "startColumn,rowData.values.userEnteredValue))").execute()
        tabs = tabs or [sheet["properties"] for sheet in meta.get("sheets", [])]
        ids = {t["title"]: t["sheetId"] for t in tabs}
        got = {}
        for sheet in meta.get("sheets", []):
            sid = ids.get(sheet.get("properties", {}).get("title"))
            for block in sheet.get("data", []):
                r0, c0 = block.get("startRow", 0), block.get("startColumn", 0)
                for i, row in enumerate(block.get("rowData", [])):
                    for j, cell in enumerate(row.get("values", [])):
                        got[(sid, r0 + i, c0 + j)] = cell.get("userEnteredValue")
        return tabs, {key: got.get(key) for rng in ranges
                      for key in cells(grid_range(tabs, rng))}

    def _restore(self, tabs, spans, before, trial=None):
        """Put `before` back over `spans`, resending until it lands, then check it did.

        Given `trial`, what the cells held right after the trial write, a range holding
        anything else by now is left as it is: another write landed there during the
        trial – a second trial on the same cells, say – and putting `before` back over
        it would undo that write, or leave a trial value standing for good once the
        other trial restores what it saw.
        """
        now = self._read_or_none(tabs, spans) if trial is not None else None
        moved = ([rng for rng, g in spans.items() if any(now[k] != trial[k] for k in cells(g))]
                 if now is not None else [])
        given, spans = spans, {rng: g for rng, g in spans.items() if rng not in moved}
        requests = [{"updateCells": {
            "range": g,
            "rows": [{"values": [
                {"userEnteredValue": before[(g["sheetId"], r, c)]}
                if before[(g["sheetId"], r, c)] is not None else {}
                for c in range(g["startColumnIndex"], g["endColumnIndex"])]}
                for r in range(g["startRowIndex"], g["endRowIndex"])],
            "fields": "userEnteredValue"}} for g in spans.values()]
        failure = None
        for wait in ((0, 5, 15, 30) if requests else ()):
            time.sleep(wait)
            try:
                self.service.batchUpdate(spreadsheetId=self.id,
                                         body={"requests": requests}).execute()
                break
            except Exception as err:     # resent on purpose, a lost answer included
                failure = err
        else:
            if requests:
                raise ToolError(f"what_if: could not put back {', '.join(spans)} ({failure}) "
                                f"– they still hold the trial values")
        # A check that cannot read leaves the restore as sent – it was acknowledged.
        after = self._read_or_none(tabs, spans) if spans else None
        off = [rng for rng, g in spans.items()
               if after is not None and any(after[k] != before[k] for k in cells(g))]
        if off:
            raise ToolError(f"what_if: {', '.join(off)} read back otherwise than before the "
                            f"trial – check them by hand")
        if moved:
            held = {rng: [before[k] for k in cells(given[rng])] for rng in moved}
            raise ToolError(f"what_if: {', '.join(moved)} changed during the trial – another "
                            f"write landed there – so {'it was' if len(moved) == 1 else 'they were'} "
                            f"left as found, not put back. Before the trial: "
                            f"{json.dumps(held, ensure_ascii=False)}")

    def update_many(self, data):
        """Write several ranges in ONE request.

        Takes [{"range":…,"values":…}, …] or {"Tab!A1": [[…]], …}; returns the
        cell count. One request whatever the size – the quota counts calls.
        """
        if isinstance(data, dict):
            data = [{"range": k, "values": v} for k, v in data.items()]
        if not isinstance(data, list) or not all(
                isinstance(d, dict) and "range" in d for d in data):
            raise ToolError('update-many: expected \'[{"range":…,"values":…}, …]\' or '
                            '\'{"Tab!A1": [[…]], …}\' – see `gsheets` for both forms')
        rows = [row for d in data for row in d.get("values", [])]
        warn_plus(rows)
        warn_locale(self.service, self.id, rows)
        result = send(self.service.values().batchUpdate(spreadsheetId=self.id, body={
            "valueInputOption": "USER_ENTERED", "data": data, **ECHO,
        }), self.dry)
        # The replies come in the order of `data`, measured.
        warn_dropped([cell for d, reply in zip(data, result.get("responses", []))
                      for cell in dropped_cells(d, reply.get("updatedData"))])
        return result.get("totalUpdatedCells", 0)

    def clear(self, *ranges):
        """Blank the values in any number of ranges, in ONE request.

        Always batchClear, even for one range: the single-range call buys
        nothing and the quota counts calls, so nine tabs cleared one at a time
        would be nine of them. Formatting is untouched – `reset` is for that.
        """
        if not ranges:
            raise ToolError("clear: needs at least one range")
        result = send(self.service.values().batchClear(
            spreadsheetId=self.id, body={"ranges": list(ranges)}), self.dry)
        return result.get("clearedRanges", [])

    def link(self, rng, pairs):
        """Display text plus a hyperlink per cell, downward from rng."""
        if not isinstance(pairs, list) or not all(isinstance(p, list) for p in pairs):
            raise ToolError('link: expected [["text", "url"], …], one pair per cell downward – '
                            '"" as the url for plain text')
        first = first_cell(rng)
        tabs, merges = self._tabs_and_merges()
        start = grid_range(tabs, first)
        gid, row0, col0 = start["sheetId"], start["startRowIndex"], start["startColumnIndex"]
        rows, given = [], []
        for i, pair in enumerate(pairs):
            text = str(pair[0]) if pair else ""
            uri = pair[1] if len(pair) > 1 else ""
            if text or uri:
                given.append((row0 + i, col0))
            rows.append({"values": [{
                "userEnteredValue": {"stringValue": text},
                # A run covering the whole cell is what Sheets normalizes into
                # userEnteredFormat.textFormat.link on save – see `cells`.
                "textFormatRuns": [{"startIndex": 0, "format": {"link": {"uri": uri}}}]
                if uri else [],
            }]})
        lost = covered_cells(given, merges.get(gid, []))
        if lost:
            title = next(t["title"] for t in tabs if t["sheetId"] == gid)
            names = [f"{quoted_tab(title)}!{col_name(c)}{r + 1}" for r, c in lost]
            print(f"WARNING: {len(names)} cell(s) lie under a merge without being its top-left "
                  f"({sample_of(names)}). Only that cell keeps what is written – the text and "
                  f"link given these are discarded silently, measured.", file=sys.stderr)
        send(self.service.batchUpdate(spreadsheetId=self.id, body={"requests": [{"updateCells": {
            "start": {"sheetId": gid, "rowIndex": row0, "columnIndex": col0},
            "rows": rows,
            "fields": "userEnteredValue,textFormatRuns",
        }}]}), self.dry)
        return len(rows)

    def note(self, rng, text):
        """A note on every cell of an A1 range, or "" to clear them – one call."""
        return self.notes({rng: text})

    def note_many(self, mapping):
        """notes() under the command's name – `note-many` – the one a caller guesses."""
        return self.notes(mapping)

    def notes(self, mapping):
        """Several notes in ONE call: {"Tab!B7": "text", "Tab!C9:D10": ""}.

        A note shows on its cell like a comment but is no thread: no replies, no
        resolving – comment() starts one of those. "" clears; `reset` clears
        every note on a tab along with its formatting. Returns the number of
        cells touched.
        """
        if not isinstance(mapping, dict) or not mapping or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in mapping.items()):
            raise ToolError('note-many: expected text per range, as \'{"Tab!B7": "text", …}\' – '
                            '"" clears a note')
        for rng in mapping:
            a1_cells(rng)       # a range that cannot be read costs no call
        tabs, merges = self._tabs_and_merges()
        ranges = [grid_range(tabs, rng) for rng in mapping]
        missed = [f"{given} ({', '.join(found)})" for given, r in zip(mapping, ranges)
                  if (found := missed_merges(r, merges.get(r["sheetId"], [])))]
        if missed:
            print(f"WARNING: {len(missed)} range(s) reach into a merge without its top-left cell "
                  f"({sample_of(missed)}). Only that cell keeps a note – the rest is discarded "
                  f"silently, measured – so name the merge's first cell instead.", file=sys.stderr)
        send(self.service.batchUpdate(spreadsheetId=self.id, body={"requests": [
            {"repeatCell": {"range": r, "cell": {"note": text} if text else {}, "fields": "note"}}
            for r, text in zip(ranges, mapping.values())]}), self.dry)
        return sum((r["endRowIndex"] - r["startRowIndex"])
                   * (r["endColumnIndex"] - r["startColumnIndex"]) for r in ranges)

    def delete_rows(self, tab, start, end):
        """Remove rows structurally, 1-based and inclusive – this shrinks the grid."""
        lo, hi = row_span(start, end, "delete-rows")
        send(self.service.batchUpdate(spreadsheetId=self.id, body={
            "requests": [{"deleteDimension": {"range": {
                "sheetId": self.tab_ids(tab)[0], "dimension": "ROWS",
                "startIndex": lo, "endIndex": hi,
            }}}]}), self.dry)

    def insert_rows(self, tab, *after, count=1):
        """Insert `count` rows below each 1-based row, in ONE call.

        Every position is stated against the grid as it is NOW, and the requests
        go out highest row first. That ordering is the whole point: an insert
        shifts everything below it, so positions applied front to back are all
        wrong after the first – the same shape of trap as deleting conditional
        formats by index. Duplicates collapse, since two inserts after the same
        row are indistinguishable from one insert of twice the height.

        New rows inherit from the row BELOW, which is the API's default and the
        right one here: a detail row added under a category header should look
        like its neighbouring detail rows, not like the header. `batch` with
        `inheritFromBefore` for the other choice.
        """
        if not after:
            raise ToolError("insert-rows: needs at least one row to insert after")
        if count < 1:
            raise ToolError(f"insert-rows: count must be at least 1, got {count}")
        for row in after:
            if row < 1:
                raise ToolError(f"insert-rows: rows are 1-based, got {row}")
        gid = self.tab_ids(tab)[0]
        return self.batch([{"insertDimension": {"range": {
            "sheetId": gid, "dimension": "ROWS",
            "startIndex": row, "endIndex": row + count,  # "after row N" IS index N
        }}} for row in sorted(set(after), reverse=True)])

    def group_rows(self, tab, start, end):
        """Outline these rows into a group, 1-based and inclusive.

        Grouping a span already inside a group nests it one level deeper rather
        than failing, which is how an outline is built up.
        """
        lo, hi = row_span(start, end, "group-rows")
        return self.batch([{"addDimensionGroup": {"range": {
            "sheetId": self.tab_ids(tab)[0], "dimension": "ROWS",
            "startIndex": lo, "endIndex": hi}}}])

    def ungroup_rows(self, tab, start, end):
        """Remove one outline level over these rows, 1-based and inclusive.

        Deleting by range LOWERS the depth rather than removing a copy, so a
        doubly-nested span needs this twice. It is also why `--duplicates`
        leaves dimension groups alone.
        """
        lo, hi = row_span(start, end, "ungroup-rows")
        return self.batch([{"deleteDimensionGroup": {"range": {
            "sheetId": self.tab_ids(tab)[0], "dimension": "ROWS",
            "startIndex": lo, "endIndex": hi}}}])

    def batch(self, requests):
        """Raw spreadsheets.batchUpdate – the escape hatch, retries included."""
        result = send(self.service.batchUpdate(
            spreadsheetId=self.id, body={"requests": requests}), self.dry)
        return result.get("replies", [])

    def versions(self):
        """The version history, names included – one read over OAuth, any platform."""
        return gversions.listing(gversions.oauth_session(), gversions.SHEETS, self.id)

    def name_version(self, label, rev=None):
        """Name the current version (or `rev`), or clear the name `rev` names with "".

        macOS + Chrome only, since the editor's naming has no API – see
        gversions.set_name() and gchrome.py.
        """
        return gversions.set_name(gversions.SHEETS, self.id, label, rev, self.dry)

    def script(self):
        """The bound Apps Script project as (scriptId, files), or None where none is recorded."""
        return gscripts.show(self, gscripts.api())

    def script_pull(self, path, force=False):
        """The project's files into `path` – see gscripts.pull()."""
        return gscripts.pull(self, gscripts.api(), path, force)

    def script_push(self, path, force=False):
        """`path`'s files into the project, creating it on first push – see gscripts.push()."""
        return gscripts.push(self, gscripts.api(), path, force)

    def script_adopt(self, script_id, force=False):
        """Record a project made in the editor; False where it was recorded already."""
        return gscripts.adopt(self, gscripts.api(), script_id, force)

    def export(self, target, fit="width", rev=None):
        """A tab, or a range on one, as the PDF the editor would print – the bytes.

        `target` is a tab name or "Tab!A1:H40". `fit` is "width", where a long tab runs onto
        further pages, or "page", which shrinks it onto one. Gridlines show unless the tab
        hides them, as in the editor. A hidden tab is refused, since Google exports one as
        a blank page without an error (measured). `rev` exports the tab as it was in that
        version, an id `versions` prints – the tab looked up as it is now. One read for the
        tab, one download – which waits out an HTTP 429 and says so on stderr.
        """
        found = self.service.get(spreadsheetId=self.id, fields=(
            "sheets.properties(sheetId,title,hidden,gridProperties.hideGridlines)")).execute()
        tabs = {t["properties"]["title"]: t["properties"] for t in found.get("sheets", [])}
        name, cells = target, None
        quoted = len(target) > 1 and target[0] == target[-1] == "'"
        if target not in tabs and quoted and target[1:-1].replace("''", "'") in tabs:
            name = target[1:-1].replace("''", "'")   # a tab quoted as A1 quotes one, no cells
        elif target not in tabs and "!" in target:
            name, (r0, c0, r1, c1) = a1_cells(target)
            # Sent as parsed – ends in order, letters upper case – the shape that was measured,
            # whatever order or case the range was typed in.
            cells = f"{col_name(c0)}{r0 + 1}:{col_name(c1 - 1)}{r1}"
        tab = tabs.get(name)
        if tab is None:
            raise ToolError(f"export: no tab named {name!r} – "
                            f"{', '.join(repr(t) for t in tabs)}")
        if tab.get("hidden"):
            raise ToolError(f"export: {name!r} is hidden, and Google exports a hidden tab as a "
                            f"blank page without an error (measured). Unhide it for the export "
                            f"– an updateSheetProperties request through `batch` – and hide it "
                            f"again after")
        hide = tab.get("gridProperties", {}).get("hideGridlines")
        params = {"id": self.id, "exportFormat": "pdf", "gid": tab["sheetId"], **EXPORT_PRINT,
                  **EXPORT_FIT[fit], "gridlines": "false" if hide else "true"}
        if cells:
            params["range"] = cells
        if rev is not None:
            params["revision"] = rev
        return gexport.download(EXPORT_URL, params, missing=(
            f"export: no version {rev} in this file's history – `versions` lists the ids"
            if rev is not None else None))


def create(title, service=None, dry=False):
    """Create a spreadsheet in the token account's Drive, returning its URL."""
    result = send((service or api()).create(body={"properties": {"title": title}}), dry)
    return result["spreadsheetUrl"]


def dispatch():
    values, flags, argv = split_flags(sys.argv, ("fields", "count", "rev", "into"),
                                      ("--dry-run", "--json", "--duplicates", "--sizes",
                                       "--row-numbers", "--all", "--force", "--a1",
                                       *RENDER_FLAGS))
    if values["fields"] == "":
        raise ToolError("--fields= is empty – drop the option to use the default mask")
    fields, dry = values["fields"] or "", "--dry-run" in flags
    count = as_int(values["count"], "--count") if values["count"] is not None else 1
    if len(argv) < 2:
        print(__doc__.strip(), file=sys.stderr)
        sys.exit(2)

    cmd = argv[1]
    if "--json" in flags and cmd not in ("objects", "comments", "versions"):
        raise ToolError("--json applies to `objects`, `comments` and `versions` – for values, "
                        "`json` is its own command")
    if "--all" in flags and cmd != "comments":
        raise ToolError("--all applies to `comments`")
    if "--sizes" in flags and cmd != "reset":
        raise ToolError("--sizes applies to `reset`")
    if "--force" in flags and cmd not in ("script-pull", "script-push", "script-adopt"):
        raise ToolError("--force applies to `script-pull`, `script-push` and `script-adopt`")
    if "--row-numbers" in flags and cmd not in ("get", "json"):
        raise ToolError("--row-numbers applies to `get` and `json`")
    rendered = [f for f in RENDER_FLAGS if f in flags]
    if rendered and cmd not in ("get", "json"):
        raise ToolError(f"{rendered[0]} applies to `get` and `json` – `cells` reads "
                        f"userEnteredValue and effectiveValue for the same")
    if len(rendered) > 1:
        raise ToolError("--formulas and --unformatted are two renderings – pick one")
    if values["count"] is not None and cmd != "insert-rows":
        raise ToolError("--count= applies to `insert-rows`")
    if "--a1" in flags and cmd != "cells":
        raise ToolError("--a1 applies to `cells`")
    if values["fields"] is not None and cmd != "cells":
        raise ToolError("--fields= applies to `cells`")
    if values["rev"] is not None and cmd not in ("name-version", "export"):
        raise ToolError("--rev= applies to `name-version` and `export` – `versions` lists the "
                        "revision ids")
    if values["into"] is not None and cmd != "copy":
        raise ToolError("--into= applies to `copy`")
    if values["into"] == "":
        # An unset shell variable expands to nothing, and a copy beside the original
        # is the wrong answer to --into=$FOLDER
        raise ToolError("--into= is empty – drop it to copy beside the original")
    if "--duplicates" in flags:
        if cmd != "objects":
            raise ToolError("--duplicates applies to `objects`, which is what finds them")
        if "--json" in flags:
            raise ToolError("--duplicates prints delete requests and --json the objects "
                            "themselves – pick one")

    if cmd == "whoami":
        print(account() or "unknown – re-run auth.py to record the account")
        proj = project()
        if proj:
            print(f"project: {proj}")
        others = other_accounts()
        if others:
            print(f"also authorized: {', '.join(others)} – GAPI_ACCOUNT=<address> picks one")
        return

    if len(argv) < 3:
        print(__doc__.strip(), file=sys.stderr)
        sys.exit(2)

    args = argv[3:]
    needed = {"cells": 1, "link": 2, "update": 2, "append": 2, "clear": 1,
              "delete-rows": 3, "batch": 1, "update-many": 1, "reset": 1,
              "insert-rows": 2, "group-rows": 3, "ungroup-rows": 3,
              "note": 2, "note-many": 1, "comment": 2, "name-version": 1, "export": 2,
              **gcomments.NEEDED, **gscripts.NEEDED, **gdrive.NEEDED}.get(cmd, 0)
    if len(args) < needed:
        raise ToolError(f"{cmd}: expected {needed} argument(s) after <sheet>, got "
                        f"{len(args)} – run `gsheets` for usage")

    if cmd in gdrive.COMMANDS:
        gdrive.run_command(cmd, argv[2], args, values["into"], dry, "gsheets")
        return

    if cmd == "create":
        print(create(argv[2], dry=dry))
        # stderr, so `gsheets create … | read url` cannot pick up this line
        print(f"created in the Drive of {account() or 'unknown account – see gsheets whoami'}",
              file=sys.stderr)
        return

    sheet = Client(argv[2], dry=dry)

    if cmd == "info":
        meta = sheet.info()
        props = meta["properties"]
        print(props["title"])
        for tab in meta["sheets"]:
            p = tab["properties"]
            g = p["gridProperties"]
            print(f"  {p['title']!r}  sheetId={p['sheetId']}  {g['rowCount']}x{g['columnCount']}")
        print(f"  locale={props.get('locale', '?')}  read as {account() or 'unknown account'}")

    elif cmd in ("get", "json"):
        blocks = sheet.read(*args, render=next(
            (RENDER_FLAGS[f] for f in RENDER_FLAGS if f in flags), None))
        single = (len(args) <= 1)
        numbered = "--row-numbers" in flags
        if cmd == "json":
            if numbered:
                blocks = [dict(b, values=[{"row": start_row(b.get("range", "")) + i,
                                           "values": row}
                                          for i, row in enumerate(b.get("values", []))])
                          for b in blocks]
            print(json.dumps(blocks[0].get("values", []) if single else blocks,
                             ensure_ascii=False))
        else:
            for block in blocks:
                if not single:
                    print(f"=== {block.get('range', '?')} ===")
                first = start_row(block.get("range", ""))
                for i, row in enumerate(block.get("values", [])):
                    # Unformatted, a cell can be a number or a boolean – printed as JSON
                    # spells it, so a checked box reads `true` rather than Python's `True`.
                    line = "\t".join(c if isinstance(c, str) else json.dumps(c) for c in row)
                    print(f"{first + i}\t{line}" if numbered else line)

    elif cmd == "update-many":
        data = load_json(args[0], "update-many")
        cells = sheet.update_many(data)
        # len() is the range count for both accepted forms
        count = len(data) if isinstance(data, (list, dict)) else 0
        print(f"update-many: {cells} cells across {count} range(s), in 1 request")

    elif cmd in ("update", "append"):
        try:
            values = load_json(args[1], cmd)
        except ToolError as err:
            raise ToolError(f"{err} – {VALUES_SHAPE}") from None
        cells = getattr(sheet, cmd)(args[0], values)
        print(f"{cmd}: {cells} cells")

    elif cmd == "cells":
        print(json.dumps(sheet.cells(*args, fields=fields or None, a1="--a1" in flags),
                         ensure_ascii=False))

    elif cmd == "objects":
        found = sheet.objects(*args, whole="--duplicates" in flags)
        if "--duplicates" in flags:
            requests = duplicate_requests(found)
            # stdout stays pure JSON, so the note cannot end up inside `batch`
            print(json.dumps(requests, ensure_ascii=False))
            total = sum(len(repeats(entry.get(kind) or [], id_keys))
                        for entry in found.values() for kind, id_keys in OBJECT_KINDS)
            if not total:
                print("no duplicates", file=sys.stderr)
            else:
                left = (f", of {total} found – the rest are duplicates no delete request "
                        f"can express (merges, bandings, dimension groups)"
                        if total > len(requests) else "")
                print(f"{len(requests)} duplicate(s) removable{left}. Nothing was sent – "
                      f"apply with:\n"
                      f"  gsheets batch {argv[2]} \"$(gsheets objects {argv[2]} --duplicates)\"",
                      file=sys.stderr)
        elif "--json" in flags:
            print(json.dumps(found, ensure_ascii=False))
        elif not found:
            print("no tabs matched")
        else:
            for title, entry in found.items():
                print(f"{title!r}  sheetId={entry['sheetId']}")
                if not {k: v for k, v in entry.items() if k != "sheetId"}:
                    print("  (nothing beside the cells)")
                for kind, id_keys in OBJECT_KINDS:
                    items = entry.get(kind)
                    if not items:
                        continue
                    spots = [r for i in items for r in ranges_of(i)]
                    shown = ", ".join(spots[:3]) + (" …" if len(spots) > 3 else "")
                    dupes = len(repeats(items, id_keys))
                    tail = f"  ({dupes} duplicate(s))" if dupes else ""
                    print(f"  {kind:<19}{len(items):>3}  {shown}{tail}")
                if entry.get("basicFilter"):
                    print(f"  {'basicFilter':<19}{1:>3}  "
                          f"{a1(entry['basicFilter'].get('range', {}))}")
                for name in ("rows", "columns"):
                    dim = entry.get(name)
                    if not dim:
                        continue
                    # A collapsed group HIDES; wrapped text RESIZES. Merged into one
                    # list of indices the line answers neither question, and looks
                    # most like the one it answers least – "what is not visible".
                    # Worse, its label asserted a cause: on a real 65-row sheet all 36
                    # entries were hidden and NOT ONE was resized, yet the line read
                    # "off default 21px: 3, 4, 5 …" and was believed. It misled in both
                    # directions, inventing resizes as readily as it buried hides.
                    # The --json shape already keeps them apart, so only this splits.
                    odd = dim["exceptions"]
                    for label, group in (
                            ("resized", [e for e in odd if "pixelSize" in e]),
                            ("hidden", [e for e in odd if e.get("hiddenByUser")])):
                        if not group:
                            continue
                        idx = ", ".join(str(e["index"]) for e in group[:8])
                        more = " …" if len(group) > 8 else ""
                        size = (f"default {dim['defaultPixelSize']}px: "
                                if label == "resized" else "")
                        print(f"  {name + ' ' + label:<19}{len(group):>3}  {size}{idx}{more}")

    elif cmd == "link":
        written = sheet.link(args[0], load_json(args[1], "link"))
        print(f"link: {written} cell(s) from {args[0]}")

    elif cmd == "note":
        text = " ".join(args[1:])
        cells = sheet.note(args[0], text)
        print(f"note: {'set on' if text else 'cleared from'} {cells} cell(s) in {args[0]}")

    elif cmd == "note-many":
        data = load_json(args[0], "note-many")
        cells = sheet.notes(data)
        print(f"note-many: {cells} cell(s) across {len(data)} range(s), in 1 request")

    elif cmd == "clear":
        cleared = sheet.clear(*args)
        batched = ", in 1 call" if len(args) > 1 else ""
        print(f"cleared {', '.join(cleared or args)}{batched}")

    elif cmd == "reset":
        sizes = "--sizes" in flags
        sheet.reset(*args, sizes=sizes)
        extra = ", sizes and hidden flags" if sizes else ""
        batched = ", in 1 call" if len(args) > 1 else ""
        print(f"reset {', '.join(repr(t) for t in args)}: formatting, notes, validations, "
              f"rich text, merges{extra} – values kept{batched}")

    elif cmd == "delete-rows":
        start, end = as_int(args[1], "delete-rows"), as_int(args[2], "delete-rows")
        sheet.delete_rows(args[0], start, end)
        print(f"deleted rows {start}-{end} of {args[0]!r}")

    elif cmd == "insert-rows":
        after = [as_int(a, "insert-rows") for a in args[1:]]
        sheet.insert_rows(args[0], *after, count=count)
        where = ", ".join(str(r) for r in sorted(set(after)))
        print(f"inserted {count} row(s) after row {where} of {args[0]!r}, in 1 request")

    elif cmd in ("group-rows", "ungroup-rows"):
        start, end = as_int(args[1], cmd), as_int(args[2], cmd)
        getattr(sheet, cmd.replace("-", "_"))(args[0], start, end)
        print(f"{'grouped' if cmd == 'group-rows' else 'ungrouped'} rows "
              f"{start}-{end} of {args[0]!r}")

    elif cmd == "batch":
        print(json.dumps(sheet.batch(load_json(args[0], "batch")), ensure_ascii=False))

    elif cmd == "comment":
        made = sheet.comment(args[0], " ".join(args[1:]))
        print(f"commented on {quoted_tab(made['tab'])}!{made['cell']}  id={made['id']}"
              + (f"  (the cell reads {made['quoted']!r})" if made["quoted"] else ""))

    elif cmd == "versions":
        gversions.print_versions(sheet.versions(), "--json" in flags)

    elif cmd == "name-version":
        line, warning = gversions.outcome(
            gversions.SHEETS, *sheet.name_version(" ".join(args), rev=values["rev"]))
        print(line)
        if warning:
            print(warning, file=sys.stderr)

    elif cmd == "export":
        target, path = args[0], args[1]
        kind = gexport.kind_of(path)
        data = sheet.export(target, fit="page" if kind == ".png" else "width", rev=values["rev"])
        gexport.save(repr(target) + (f" as of version {values['rev']}" if values["rev"] else ""),
                     path, data)

    elif cmd in gcomments.COMMANDS:
        gcomments.run_command(cmd, sheet, args, flags, comment_lines)

    elif cmd in gscripts.COMMANDS:
        gscripts.run_command(cmd, sheet, args, "--force" in flags)

    else:
        print(f"unknown command: {cmd}", file=sys.stderr)
        sys.exit(2)


def main():
    try:
        dispatch()
    except DryRun:
        pass          # send() already printed the request it did not make
    except ToolError as err:
        sys.exit(str(err))
    except HttpError as err:
        sys.exit(http_error_message(err))
    except Exception as err:
        # a network that is gone ends in one line, however the libraries wrapped it
        dead = network_failure(err)
        if dead is None:
            raise
        sys.exit(str(dead))


if __name__ == "__main__":
    main()
