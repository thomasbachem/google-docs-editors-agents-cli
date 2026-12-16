---
name: google-sheets-docs
description: "Use whenever a task involves creating, reading or editing a Google Sheet or Google Doc - a new sheet or document, cells, ranges, tabs, formulas, formatting, row groups, comments, version history, Apps Script, copying, renaming or trashing a file. Two commands, gsheets and gdocs, drive the official Sheets and Docs APIs directly: faster than the browser, able to edit contents the Drive connector cannot, and checking for silent bad writes the Sheets and Docs connectors let through. Prefer them over those connectors for any edit, and use them too when an edit by another route has stalled."
---

# Google Sheets and Docs through their APIs

Two commands, `gsheets` and `gdocs`, talk to the official APIs. They read several ranges
in one call and edit cells, tabs, formatting and row groups directly, and both read and
answer comment threads. Their token reads the whole Drive, for file chips. With `auth.py
--files` they also copy and rename a file and move one into the bin and back - no command
deletes for good, moves or shares a file, and none of that should be improvised.

## First, is it here?

```sh
gsheets whoami
```

That prints the Google account and project when it works. Two failures mean different
things:

- **Command not found** does not mean absent. The project installs to `~/.local/bin`,
  and some environments do not carry that directory on `PATH` - a plain `bash -c` reads
  neither `.profile` nor `.bashrc`. Try `~/.local/bin/gsheets whoami`, and if that
  answers, keep calling it from there. Do not retry the bare name and quietly give up.
- **`no token.json`**, or `no token for <address>`, means installed but not authorized
  for that account, and a refused token says so too. Only the person whose Google account
  it is can fix that, by running the command the message names and completing a browser
  consent. Do not go looking for credentials.

## If it really is not installed

Worth doing whenever the project's folder is reachable - connected to this session, or
requestable below. Find the directory holding `gsheets.py` and `install`, then:

```sh
python3 -m pip install --user google-api-python-client google-auth-oauthlib
./install
```

`install` reports where it put the commands and whether a bare `gsheets` will find them.
In a sandbox whose home starts empty this belongs to each session, not once for all.

If the folder is not reachable, ask for it rather than telling the person to reconnect
and start over. Request the directory holding `gsheets.py` through this surface's
folder-access tool - `mcp__cowork__request_cowork_directory` in Cowork,
`mcp__ccd_directory__request_directory` in the Claude Code desktop app - passing the
path, so what they see is that exact folder and one approval. A surface with no
folder-access tool at all, deferred ones included, has nothing to ask with: fall back
at once.

Propose a path you have some reason to believe: one you were told, or one this file
names where it does. Not one read off a folder's name - an ungranted folder lists its
subdirectories and not its files, so an empty one looks exactly like one holding
`gsheets.py`. Ask when you have nothing better. Where a session grants without
prompting, the grant confirms nothing about whether you asked for the right place, so
check `gsheets.py` is there. Grants are per session: this recurs, and is not a sign
something is broken.

Only once they decline, an install fails, or there is nothing to ask with, fall back -
and know what the fallback reaches: Claude's Drive connector reads a file and renames
it, but writes no cell. The Sheets and Docs connectors beside it do write, where
connected - with none of the checks these commands make, so a value string is parsed
in the sheet's locale without warning ("1.5" on a German sheet becomes 1 May). Without
them, an edit needs the Sheets interface. Say which route you took: a detour nobody was
told about is how this stays broken for weeks.

## Using it

Run `gsheets` or `gdocs` bare first. That usage text is the command reference and it
names the traps each API hides; a guessed call costs a silent bad write rather than an
error. `create` makes a new file and prints its URL - everything else wants the URL or
id of one that exists.

Either command:

- **Look before you write.** `gsheets info` gives exact tab names, sheet ids and grid
  sizes; `gdocs info` gives tabs and the heading outline. Where the write depends on what
  is already there, read that first - in Sheets not with plain `get`, which shows what the
  sheet displays: `get --formulas` gives the grid as typed, `--unformatted` the raw
  numbers, and `cells` what else a cell holds - validation, links, real errors - keyed by
  address with `--a1`.
- **Several Google accounts can be authorized.** `gsheets whoami` lists them, and
  `GAPI_ACCOUNT=<address>` before a command acts as another one. A file that answers 404
  or 403 may belong to another account - the error names the ones worth trying.
- **`--dry-run` prints the request and sends nothing.** Reads still happen, so what it
  prints is what would really go over the wire. Worth a call before anything large.
- **Spend calls, not requests.** Both quotas count calls. `get`, `json` and `cells` take
  several ranges each, `update-many` writes several in one, `clear` and `reset` take
  several tabs, and a `batch` you are already sending can carry the rest along.
- **Check your own work** by reading the changed part back, rather than by trusting that
  a call which returned did what you meant.
- **Leave the rest alone.** Preserve values, formulas, validation, styling and structure
  outside what was asked for, and say what you changed.
- **`copy`, `rename`, `trash` and `untrash` handle whole files.** `copy` copies one - a
  template, say - `--into` a folder or beside the original. `rename` prints the old name
  and how to put it back. `trash` moves a file into the bin, which keeps it for 30 days,
  and a folder with all it holds; `untrash` brings it back. Rename or trash what you made
  or were asked to, nothing else. Without `auth.py --files` they say so.
- **Name a version before a change that is hard to undo by hand** - `name-version`, macOS
  with Chrome only, and File > Version history restores it. A spreadsheet keeps 15 names
  and a document 40, so spend one on a restructure rather than on every edit; each naming
  prints the count. At the cap, ask before clearing a name - only a named version is safe
  from being merged away.

In Sheets:

- **Three conventions collide in one call** on a non-English sheet: values are written in
  the sheet's locale, formula arguments separate with `;`, and number-format patterns
  stay US whatever the locale. Pass decimals as JSON numbers, never as strings - on a
  German sheet "0.125" parses as 125 and "1.5" as 1 May, in silence. `update` and
  `append` warn on two of the three, on a string starting with `+` - a formula in any
  locale - and on a value a merge discarded. Heed those warnings.
- **`reset` is the destructive one.** It strips formatting, notes, validations, rich text
  and merges across a tab's whole grid, keeping only the values. `clear` empties cells
  and keeps formatting. Nothing here undoes either.
- **`export` shows what a tab looks like** - a tab or a range as a PDF, or a PNG on
  macOS, to check formatting by eye: read the file it writes. A whole long tab as PNG
  shrinks onto one page until a thin line is a pixel, so check lines on a range of 20 to
  40 rows or in a PDF. `--rev=<id>` shows a version `versions` lists, and `gdocs export`
  a document's tab with its page count. A hidden tab would export blank, so it is
  refused - a preview copy has to stay visible while it is exported.
- **`objects` sees what `get` and `cells` cannot** - conditional formats, row groups,
  charts, merges - and counts duplicates, which is how a job run twice stacks rules
  invisibly until the sheet crawls.
- **`script-push` binds Apps Script code to a sheet** - an `onEdit` trigger, say - from
  a folder; `script-pull` fetches it back. It needs a one-time `auth.py --scripts`, which
  `gsheets` names when missing.
- **`comments` lists the open threads with the cell each is on**; `reply`, `resolve` and
  `reopen` take the id it prints, and `comment` starts a thread on one cell, its marker
  shown there as if typed. A thread whose row, column or tab was deleted says so. A `note`
  also shows on its cell but takes no replies. A comment moves only with its cell - a
  `cutPaste` through `batch` carries both.

In Docs:

- **Every edit shifts every index after it,** and a stale index raises nothing: the text
  just lands in the wrong place. Re-read `index` after each edit, and order the
  index-bearing requests within one `batch` highest first.
- **`replace` needs no indices,** which makes it the safer way to change text already
  there - but it spans every tab unless `--tab` narrows it, so on a multi-tab document it
  rewrites tabs you never opened.
- **A new paragraph inherits the previous one's style.** Text appended under a TITLE is
  TITLE too, silently. Write the text first and style afterwards: styles shift no
  indices, so one `index` read still covers every range.
- **Pending suggestions are marked.** `get` shows text proposed for insertion as
  `{++this++}` and text proposed for removal as `{--this--}`. Both count in every index,
  and `index` gives each one's range and id on a `suggested` row. `replace` never matches
  into or across text proposed for removal, and replacing inside a proposed insertion
  silently turns the new text into ordinary text - leave someone else's suggestion to them.
- **`--suggest` proposes instead of changing.** On `append`, `insert`, `replace`, `delete`
  and `batch` the edit arrives as a suggestion the document's editors accept or reject -
  the way to touch text that is someone else's to change. `accept`, `reject` and `withdraw`
  settle one by the id `index` gives; settle someone else's only when asked to.
- **`comments` lists the open threads with the text each is on,** its tab as `--tab=` takes
  it and its index range, current as of that read; `reply`, `resolve` and `reopen` take the
  id, and `comment` starts a thread on an index range - read `index` first, as for any edit.
  A thread whose text was deleted says so.

## Going further

`REFERENCE.md` in the checkout holds the measurements behind those claims: the quota that
counts calls, the three locale conventions, reading formatting, resetting a tab, and the
environment variables.

Both are also Python modules, which beats paying a process start each time for a script
making dozens of calls. `sheet.api()` and `doc.api()` hand back the API's `spreadsheets()`
and `documents()` collections, already retrying, for anything the methods do not cover;
`REFERENCE.md` has that API. To try an input on a model and read what it changes, `with
sheet.what_if({"Tab!D7": 0}):` puts every cell back exactly afterwards, an error included.
