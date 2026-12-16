# Working on this repo

Two CLIs over the Google Sheets and Docs APIs, comment threads included, with Drive's copy, rename
and bin beside them, and a token per Google account. `README.md` covers setup and credentials,
`REFERENCE.md` the measured behaviour of the APIs. Adding Slides or Forms is a scope in `auth.py`, a
module beside these two, and one browser consent for everybody already installed – `require_scope`
prints that instead of Google's 403.
Run `gsheets` or `gdocs` bare for the usage text – the reference for what these APIs get wrong,
and worth reading before you add a flag.

**Comments:** Written as prose, like the docstrings – full sentences with their full stops.

## The layout

| Path | Role |
|---|---|
| `gsheets`, `gdocs` | `/bin/sh` wrappers – self-locating through symlinks, so the directory can be renamed and they can go on `PATH` |
| `gsheets.py`, `gdocs.py` | the two CLIs |
| `gauth.py` | shared token handling, flag parsing, retries, error formatting, the IPv6/IPv4 race |
| `gcomments.py` | the comment threads both share – each CLI places them by their anchors, on a cell or an index range |
| `gversions.py` | the version history both share – the tiles read over OAuth, the naming over Chrome's session |
| `gexport.py` | exporting as the editor prints, which both share – the download and its waits, the page count, the PNG through Quick Look |
| `gscripts.py` | Apps Script projects bound to a spreadsheet – an opt-in scope, the project's id recorded on the sheet as developer metadata |
| `gdrive.py` | copying and renaming a file and moving one into the bin and back, which both share – an opt-in scope, and every change one command from undone |
| `gchrome.py` | macOS Chrome cookie access, for `name-version` only – the one place the tools reach past the token |
| `auth.py` | one-time browser consent |
| `token.json`, `client_secret.json` | credentials, mode 600 – never tracked, never shared; a further account's carry its address, `token.<address>.json`, picked by `GAPI_ACCOUNT` |
| `scratch.local` | your own scratch surface ids, untracked – see **Leave the scratch surfaces empty** |
| `install` | symlink `gsheets` and `gdocs` onto `PATH` |
| `REFERENCE.md` | measured API behaviour, the in-process API, the environment variables |
| `AGENTS.md`, `CLAUDE.md` | what an agent working ON this repo needs; the second is a symlink to the first |
| `skill/` | the Cowork skill, built into an upload by `install --skill` – see `README.md` |
| `dev/` | the offline test suite |
| `LICENSE` | MIT |

## Measure, do not reason

Every claim here was checked against the live API. The ones that were reasoned about instead were
wrong often enough to make that the rule: a dimension group's range is not a `GridRange`,
ungrouping does not clear the collapse flag, `${0:A:h}` is zsh and expands to nothing under `sh`.
All three shipped as confident prose first.

The trap underneath is that a field mask omitting a field **does not error** – it returns the
default, so a check written from the docs can pass against data that was never fetched. If you
cannot verify a claim on a real sheet, do not write it down as a fact.

## Leave the scratch surfaces empty

Every throwaway spreadsheet or document these tools create is litter until someone trashes it, so
two surfaces exist for live checks – leave them empty when done.

| Surface | Why it looks like this |
|---|---|
| `gsheet Scratch` | Locale `de_DE`, tab `Tabellenblatt1`, 997x26 |
| `gdocs Scratch` | Two tabs: `t.0` and `Zweiter` |

Neither shape is accidental. The sheet's `de_DE` locale is what makes the dotted-decimal warning
testable at all – an `en_US` sheet exercises nothing. The document keeps a second tab so `--tab` and
the all-tabs reach of `replace` can be checked without adding one. Their ids are personal, so they
live in `scratch.local` – one `name = id` per line, untracked.

Putting them back:

- Values: `gsheets clear <sheet> 'Tab!A1:Z100'` – several ranges at once, in one call
- Formatting, notes, validations, rich text and merges: `gsheets reset <sheet> <tab>`
- Sheet objects: `gsheets objects <sheet>` first to see what is there, then delete by id via
  `gsheets batch` – conditional formats, banded and protected ranges survive both a `clear` and a
  `reset`
- Hidden rows outlive the collapsed group that hid them, so `reset --sizes` after ungrouping
- A document tab: `gdocs delete <doc> 1 <end index - 1>`, per tab, reading the end index from
  `gdocs index` each time
- Comments: `gsheets comments --all <sheet>` or `gdocs comments --all <doc>`, then one
  `batch` of `{"deleteComment": {"commentId": "…"}}` per id – a thread made in the editor too
- Pending suggestions: the ids on `gdocs index`'s `suggested` rows, then `gdocs withdraw <doc>
  <id> …`, which withdraws them without a trace – suggested text only, since a suggested style
  change or table row has no row there

Apps Script is the one thing these surfaces cannot take: no API deletes a project, so one bound to
`gsheet Scratch` would stay for good. Measure `script-*` on a throwaway spreadsheet instead, and
`gsheets trash` it afterwards.

`gsheets delete-rows` is structural: it shrinks the grid rather than blanking cells, so restore the
count with `appendDimension` through `gsheets batch`, or with `insert-rows` at a given position.

## The Drive scope is read-only, writing opt-in

Comments needed the full `drive` scope from 2026-09-14 until the Sheets and Docs APIs began serving
them, generally available since 2026-09-30. What still needs Drive is writing a file chip – a Sheets
`chipRuns` or a Docs `insertRichLink` – which Google refuses without a Drive scope. Measured on
2026-10-11 with narrowed tokens: `drive.readonly` writes both, to a file of your own and to one
shared with you; `drive.file` only to a file the app is authorized for (`isAppAuthorized`), so not
to one made in the editor. So the token asks for `drive.readonly` (decided 2026-10-11).

`copy`, `rename`, `trash` and `untrash` write to Drive, so they need `drive.file`, asked for only
by `auth.py --files`. Measured on 2026-12-16 with a token holding it beside `drive.readonly`: a file
made elsewhere copies into a folder made elsewhere, on a shared drive too, the copy then counts as
the app's own, and trashing a file made elsewhere is refused. A token holding the whole `drive`
scope changes whatever its account could by hand.

No command deletes a file for good, moves or shares one, and every change it makes is one command
from undone: `trash` moves a file into the bin, which keeps it for 30 days, and `untrash` brings it
back where it was; `rename` prints the old name and the command that puts it back (both decided
2026-12-16). Keep that a promise of the code, whatever the token allows – a command that does more
is a decision for the maintainer, not a feature to slip in.

## Every user brings their own OAuth client

One client shared by every user, its JSON shipped in the repo, was weighed and declined
(2026-12-16). Past 100 users Google needs it verified – the Sheets and Docs scopes count as
sensitive, and `drive.readonly`, which file chips and `export` need, as restricted, which adds a
paid security assessment every year. All users would also draw on one project's per-minute quota,
and one user's misuse could suspend the project for all. So each user's Cloud project and client
stay their own – README, "Setup".

## Version naming reaches past the token

Every command rides on the OAuth token except one. Naming a version in the editor's history has no
API at all (REFERENCE.md, "Version history"): the editor does it from the browser's own signed-in
session, and the API's `keepForever` is silently ignored on a native Sheet. So `name-version`
borrows Chrome's session – it reads the cookie store and reaches an undocumented editor endpoint –
which is the one place these tools step outside the token. That code lives wholly in `gchrome.py`,
kept to one small, auditable file for exactly that reason, and it runs on macOS with Chrome only;
everywhere else `name-version` refuses with the reason. Listing (`versions`) stays on the token and
runs anywhere.

This does not loosen the promise above. Naming a version neither deletes, moves, renames nor shares
a file – a version label is not the file, and clearing a name leaves every byte of content and
every version in place. The feature is additive; only its mechanism is off the token, which is why
it is documented in the open rather than hidden. Extending it to another destructive or sharing
power would still be the maintainer's decision, not a feature to slip in.

## Run the suite

`./dev/run-tests.sh` is hermetic: no network, no Google account, a throwaway token, so it runs
anywhere and `create` cannot leave a file behind. It ends on `all tests passed` or `TESTS FAILED`.
New behaviour needs a check; the existing ones read as sentences about what must stay true, so write
yours the same way.

Live behaviour the fakes cannot prove – whether Google accepts a request shape – is checked by hand
against the scratch surfaces above.
