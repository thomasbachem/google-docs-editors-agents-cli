# Google Sheets+Docs from the Command Line, for Agents

An agent told to edit a spreadsheet uses whatever it has, and what it has is usually the browser:
pasting TSV through the clipboard, aiming at cells through the Name Box, expanding a collapsed group
first so the write does not land in the wrong row. Those failures belong to the interface, not the
task, and none of them exists through the API. These are the API.

- `gsheets` – create, read and edit spreadsheets, export a tab as PDF or PNG for a look, and read,
  start and answer their comments
- `gdocs` – create, read and edit documents, or propose the edits as suggestions, export a tab as
  PDF or PNG with its page count, and read, start and answer their comments
- both – copy and rename any file, and move one into the bin and back, on an opt-in scope

Two of the Google Docs editors, over their official APIs, sharing an OAuth client and a token per
Google account – several ranges per call against a quota that counts calls, and every trap in the
docs measured against the live API, not reasoned about, because a wrong claim costs an agent a
silent bad write rather than a raised eyebrow. Slides and Forms are the same family and not built
yet: the name is the family, not a claim about today.

The token reads the whole **Drive**, read-only, for file chips: writing a chip to a Drive file
makes Google read that file, and `drive.file` – the narrower scope – reaches only files the app is
authorized for, which a file made in the editor is not (both measured). By Google's description a
read-only token can delete, move or share nothing – but it can read every file in the account, so
treat `token.json` as that. Copying, renaming and trashing a file are opt-in (**Copying, renaming
and trashing** below), and no command deletes for good, moves or shares. Comments need no Drive
scope at all.

Run either bare for its usage text – the command reference, naming the traps each API hides:
locale parsing, link normalization, index shift. Both are also Python modules, the cheaper path for
a script making dozens of calls: the commands are those methods with argument parsing around them.
`REFERENCE.md` holds that API, the measurements these claims stand on, the environment variables and
running this over a mount; `AGENTS.md` is for working on the tool rather than with it.

## Why not the connector

A Drive connector exposing `spreadsheets.batchUpdate` reaches the same API these commands do and
asks for none of the setup below. ChatGPT's does: measured against a live sheet on 2026-09-08, a
single `batch_update_spreadsheet` call set a header bold on a fill, froze the top row, wrote a
strict validation dropdown and applied a currency format – in place, without touching the values.
Where that is what you have and the file is your own, use it.

Claude's Drive connector is a different shape: it reads file content and creates files, and its
`update_file` changes a title and a parent, but no content. The Sheets and Docs connectors listed
beside it in Claude's directory do write. All three are Google's own MCP servers, and the two that
write take the same `batchUpdate` requests these commands send, through `update_spreadsheet` and
`update_doc` (measured 2026-12-09).

What no connector gives you is any of this, and it is why the commands exist:

- **A shell wherever you are.** A connector runs inside one vendor's product. A command runs in CI,
  in cron, in a Makefile, and under whichever agent you are using this week.
- **Reads sized for a context window.** `read_doc` returns the whole document as JSON, styles and
  all – 12,650 characters for an empty document with two tabs – where `gdocs index` prints the text
  with the indices an edit needs, 68 characters a tab (measured 2026-12-09). Every edit shifts those
  indices, so that read comes again after each one.
- **A script rather than a conversation.** Dozens of coordinated calls belong in a Python loop, not
  in a context window – `REFERENCE.md` has the module API.
- **Something you can read first.** `--dry-run` prints the request and sends nothing, the code is
  here, and a version you pinned stays the version you pinned.

Where both exist they compose: the connector's search finds the file, these edit it.

## Google's AI Tools Addendum

Google's [Workspace AI Tools Addendum](https://workspace.google.com/terms/ai-tools), last modified
on 2026-11-24, says a tool that is or is driven by an AI agent must use a Google MCP server – the
connectors above, or Google's own Workspace CLI. From 2027-02-01, Google's
[usage tiers](https://developers.google.com/workspace/guides/quota-usage-tiers) hold external agents
that call the REST APIs directly to the free Standard tier – for Sheets and Docs, the quota these
commands already run on.

These commands call the REST APIs, so an agent driving them falls under that rule. The Addendum
amends Google's API Terms, which let Google suspend an API client's access when it believes the
terms are breached. Whether and how Google applies that to your own tool on your own files, it does
not say. The commands stay on REST for now, which narrows a document read by field mask, writes
several value ranges in one request and serves comments outside Developer Preview – none of which
the MCP servers do. They take the same requests, though (measured 2026-12-09), so the commands can
move if REST access is ever restricted.

## Version history

Before a structural rebuild, leave a checkpoint you can restore to:

- `gsheets versions <sheet>` / `gdocs versions <doc>` list the version history with its names.
- `gsheets name-version <sheet> <label>` names the current version, and `--rev=<id>` an older
  one, from the ids `versions` prints – `--rev=<id> ""` clears that version's name, and each
  cleared or replaced label is printed, so it can be put back. `gdocs` is the same.

Naming is the one thing here with no official API. The editor does it from the browser's own
session, and Drive's `keepForever` is silently ignored on a native Sheet (both measured – see
`REFERENCE.md`). So `name-version` borrows Chrome's signed-in session: it reads Chrome's cookie
store and calls an undocumented editor endpoint. That means it runs **on macOS, with Chrome signed
in to the token's account** – in a profile of its own, or beside another account in Chrome's first
profile (`Default`), never Chrome Beta's – and names the version as that account. Everywhere else
it says so and does nothing. Listing reads over the token and runs anywhere.

Two things worth knowing. It reaches past the OAuth token every other command stays within, which is
why that code is one small, auditable file (`gchrome.py`) and why `AGENTS.md` carves it out by name;
cookies are read fresh each run, decrypted in memory and never written to disk. And it only ever
adds or removes a version label – no content is touched, and clearing a name leaves every version in
place. The endpoint is undocumented, so a change on Google's side ends in a plain error, not a wrong
write. Caps are Google's: 15 named versions a spreadsheet, 40 a document. Every naming prints how
many are in use, and spending the last one warns. At the cap the editor's refusal is a bare 403, so
`name-version` refuses a new name itself – and says to ask whoever set a name before clearing it,
since only a named version is safe from being merged away.

## Apps Script

A spreadsheet can carry an Apps Script project of its own – an `onEdit` trigger that reformats a
table when one input changes, say:

- `gsheets script-push <sheet> <dir>` creates the project, bound to the spreadsheet, on first push,
  and from then on makes it hold exactly the directory's files.
- `gsheets script-pull <sheet> <dir>` writes its files into a directory, and `gsheets script <sheet>`
  lists them with the editor's link.
- `gsheets script-adopt <sheet> <script-id>` records a project made by hand in the editor.

Setting it up takes three things, once:

- the Apps Script API in the Cloud project of step 1
- Google's own switch for it on the account, "Google Apps Script API" at
  https://script.google.com/home/usersettings – while it is off, Google refuses to create a project
  (measured)
- the scope, `auth.py --scripts` – opt-in, because a token carrying it can rewrite the code that runs
  inside any spreadsheet its account can edit

`auth.py --scripts` checks the first two right after the consent and warns about each.

Google's API finds no project from its spreadsheet, so the first push records the project's id on
the spreadsheet itself, as developer metadata, where every later command – and every other session –
reads it. A push replaces the project's files wholesale, so it refuses when the project changed since
it was last pulled or pushed – an edit in the editor – unless `--force`, and a pull leaves a local
file that differs alone likewise. Every command first checks that the recorded project is bound to
this very spreadsheet: a copy may carry the original's record, and a push from it would otherwise
rewrite the original's code. A new project runs in its spreadsheet's time zone, where Google's
default is New York's (measured). The API deletes no project, so try it on a throwaway spreadsheet,
which `gsheets trash` bins afterwards on a token with `--files`.

## Copying, renaming and trashing

Drive's part, the same four commands in `gsheets` and `gdocs`:

- `gsheets copy <file> <title> [--into=<folder>]` copies any file you can open – a template,
  say – into a folder, or beside the original, and prints the copy's URL.
- `gsheets rename <file> <title>` gives a file a new name, printing the old one and the command
  that puts it back.
- `gsheets trash <file>` moves a file into the bin, which keeps it for 30 days. A folder goes with
  everything in it, which the command names before anything is sent.
- `gsheets untrash <file>` brings it back where it was.

Nothing deletes for good, moves or shares. The scope is opt-in, `auth.py --files`: `drive.file`,
which writes only to files these tools made, so `rename` and `trash` reach those alone – the way
Claude's Drive connector changes only what it made – while the read-only Drive scope reads the
rest, so `copy` takes any file into any folder you can add to (measured). A token holding the
whole `drive` scope changes whatever its account could by hand.

## Setup

Steps 1 and 2 are browser work in your own Google account, once per account – a second machine
reuses the same project and client. Steps 3 and 4 are shell, once per machine. Step 5 is once per
checkout, where `token.json` lands.

**1. A Google Cloud project with the three APIs enabled**

Create a project at https://console.cloud.google.com/projectcreate. On a Workspace account leave
*Location* set to the organization rather than "No organization" – step 2 needs a project the domain
owns. Then enable all three APIs:

- https://console.cloud.google.com/apis/library/sheets.googleapis.com
- https://console.cloud.google.com/apis/library/docs.googleapis.com
- https://console.cloud.google.com/apis/library/drive.googleapis.com – for `copy`, `rename`,
  `trash` and `untrash`, and at most for writing Drive file chips through `batch`, not measured
  with it off; everything else works without it, and `auth.py` warns when it is off
- https://console.cloud.google.com/apis/library/script.googleapis.com – only for `gsheets script-*`,
  which also needs `auth.py --scripts` (**Apps Script** below)

Another API later goes in this same project: `gsheets whoami` prints its id, and the library for it
is at `https://console.cloud.google.com/apis/library?project=<id>`. A missing one surfaces as
`HTTP 403: … has not been used in project … before or it is disabled`, with the activation URL in
the message.

**2. An OAuth client of type Desktop app**

Under *Google Auth Platform*, in that same project:

- *Branding* – an app name and your own address as the support email
- *Audience* – *Internal* on a Workspace account whose organization holds the project: no test
  users, no publishing, no verification, no warning screen. A **personal account** has no
  *Internal* – see below before choosing *External*.
- *Clients* → *Create client* → application type *Desktop app*. Download the JSON – step 5 takes
  it out of `~/Downloads` on its own, or name it: `python3 auth.py <path>`.

*Desktop app* is not cosmetic: `auth.py` completes the flow against a local server on a random port,
which only that type permits. It refuses any other up front, because a Web client reaches the
consent screen and then fails on a redirect mismatch that names nothing.

**External costs a seven-day token expiry** while the app is in *Testing*: the refresh token dies and
the tools stop with `invalid_grant`, naming the `auth.py` command that renews it. A personal account
has no other option, so add your address under *Test users* – the consent then shows "Google hasn't
verified this app", which *Continue* passes (measured). *Publishing the app* ends the expiry at the
cost of that screen, but the Console allows it only once *Branding* names a home page and a privacy
policy link (measured). Google also describes a *Personal* audience – one account, no expiry, no
warning – which the Console did not offer a Gmail account (measured 2026-12-16).

**If Internal is greyed out**, the project sits outside the organization – move or recreate it there
rather than taking *External* as the way around. On a Workspace account you do not administer, both
creating a project in the org and moving one into it are rights an admin can withhold, so that is a
question for them. If consent is refused by policy rather than test-user membership, the setting is
in the Admin console under *Security* → *Access and data control* → *API controls*.

**3. Get the code**

```sh
git clone https://github.com/thomasbachem/google-docs-editors-agents-cli
cd google-docs-editors-agents-cli
```

Somewhere long-lived, not inside whatever project you happen to be in: `install` symlinks
rather than copies, so wherever this lands stays the tool's home.

On a Mac that has never had developer tools, this first shell command opens a dialog offering to
install them – accept it. `/usr/bin/git` and `/usr/bin/python3` are the same stub until it
finishes, so step 4 needs that install as much as this one does.

**4. Python and the two dependencies**

```sh
python3 -m venv .venv
./.venv/bin/python -m pip install google-api-python-client google-auth-oauthlib
```

`python -m pip` rather than `./.venv/bin/pip`: a venv's console scripts carry an absolute shebang
and break the moment the directory moves; the interpreter does not. Python 3.9 and up,
everything else arrives as a dependency of those two.

**5. Authorize, then check**

```sh
./.venv/bin/python auth.py
./gsheets whoami        # the account the token now acts as
./dev/run-tests.sh      # the offline suite: no network, no account
```

`auth.py` opens a browser consent and writes `token.json`. That file and `client_secret.json` are
personal from here on – **Credentials** says what that means.

## A second account

One checkout holds a token per Google account. Authorize another with

```sh
GAPI_ACCOUNT=you@example.org ./.venv/bin/python auth.py
```

which has Google offer that account first and writes `token.you@example.org.json` beside
`token.json`. Pick another account in the consent and that one is kept instead, under its own
address – no consent replaces another account's token. A command then runs as that account under
the same prefix – `GAPI_ACCOUNT=you@example.org gsheets info <sheet>` – and as the first one
without it. `whoami` lists every account authorized here, and an error for a file the account
cannot see or open names the others.

A client whose consent screen is *Internal* admits only its own organization's accounts – Google
turns any other away with "Error 403: org_internal" (measured), on a page that may name the
browser's main account rather than the one asked for. Such an account needs a client of its own:
an *Internal* one from a Cloud project of its organization, or an *External* one, which admits any
account and is the only kind a personal Gmail account can use. Both measured: a Workspace account of
another organization, whose admins let it create a project there, got an *Internal* client with no
test user, warning screen or expiry; a Gmail account got an *External* client in *Testing*, itself
its test user, at a token that lasts seven days until the app is published (step 2). Every command
worked with either. Steps 1 and 2 again make it, signed in as that account, and the same prefix
hands it over:

```sh
GAPI_ACCOUNT=you@example.org ./.venv/bin/python auth.py <the downloaded JSON>
```

keeps it as `client_secret.you@example.org.json`, leaving the first client as it is. One *External*
client serves several accounts, each handed the same JSON.

## Putting it on PATH

```sh
./install                 # symlinks gsheets and gdocs into ~/.local/bin
./install /usr/local/bin  # or wherever you keep commands
```

Symlinks, so the installed commands keep following this checkout: edit it or `git pull` it and there
is nothing to reinstall. It matters most for an agent: anything that has to *find* the tool guesses
a path, and a guessed path rots the first time the directory moves. `command -v gsheets` does not.

`install` refuses a name belonging to somebody else's command and repoints one of ours left dangling
by a move – the second is the one you will actually hit, and the one that leaves "command not
found" behind. `--force` overrides the refusal. It also reports when the target is not on `PATH`,
when a different `gsheets` comes first on it, and when the tools resolve but crash for want of the
dependencies – and it will not say the bare name works when it does not.

That last one matters here more than most places. Adding the directory to your shell profile fixes
your own shell and nothing an agent runs: a plain `bash -c` is neither a login nor an interactive
shell, so it reads neither `.profile` nor `.bashrc` – and that is the shape agents, cron jobs and
CI steps use. For those, install into a directory already on `PATH`, or call the full path.

`--claude-md` adds a short section to `~/.claude/CLAUDE.md` (or `$CLAUDE_CONFIG_DIR`) so sessions in
other projects reach for these commands instead of a browser or connector. A plain run offers the
flag rather than taking it: it appends between markers, never rewrites, and stands down when the
file already covers the subject. Removing it is deleting the marked block.

That file is Claude Code's own; Cowork reads no instruction file from disk and takes a skill
instead – see **Installing the skill**.

## Driving it from Claude

Three things decide whether a surface can run these: **a shell**, **network to `googleapis.com`**,
and **the token**. Anything holding all three can run them; the surfaces below are the ones this has
actually been used on.

- **Claude Code** – and anything else with a shell, a CI job or a cron entry – has all three the
  moment `install` has run. Probe with `command -v gsheets` rather than hunting for a checkout.
- **The Claude app** – Anthropic describes any conversation but an incognito one as able to run code
  since Cowork and chat became one Claude; on an account still split between them, that is a Cowork
  task. Either way the token is the only open question – mount or upload it and it works – and the
  local checkout is reachable only while Claude Desktop is open.
- **An incognito chat, or a chat on a split account,** cannot run a command at all. Its Drive
  connector writes no cell, so an edit there goes through the Sheets and Docs connectors where they
  are connected, else the Sheets interface – **Why not the connector** has the measurements.

## Installing the skill

The skill is at `skill/SKILL.md`, and it is uploaded rather than installed from here.

`./install --skill` builds `google-sheets-docs.zip` with this checkout's path written into it, and
the *Plugins* page takes it – *Add*, then *Upload plugin* – where it shows as "Google sheets docs",
earlier uploads listed as its versions. An uploaded skill belongs to the account rather than to one
app, so it reaches Cowork and Claude Code alike. Zipping the directory by hand works too, minus the
path – and then every task begins by searching for the checkout before it can ask for it. Nothing
tracks the checkout for you, so a change means building and uploading again.

Its name and description then sit in the session's context, and the body loads only when a task
looks like spreadsheet work. The skill probes for the commands and installs them where the sandbox
home starts empty and the checkout is connected – which is every new Cowork task. Where neither
holds it falls back to the Sheets and Docs connectors where they are connected, else the Sheets
interface, Claude's Drive connector writing no cell, and says which route it took, so a detour is
never mistaken for the fast path. Its description tells a session to prefer the commands over those
connectors for any edit.

For a sentence rather than a skill, *Settings → Your Claude → Instructions* (*Settings → Account* in
the older layout) takes standing text that applies to every conversation – where Cowork's *Global
instructions* went when Cowork and chat became one Claude.

## Credentials

`token.json` and `client_secret.json` are personal, and so is every further account's pair. The
**code** is shareable, the credentials are not – a copy for **another person** needs its own Google
Cloud project and its own consent.

Personal means per-person, not per-machine. Copying your own token into a cloud sandbox running your
own agent is not sharing it, and is what lets Cowork run these at all. The scope list says what is
at stake: `spreadsheets`, `documents`, `drive.readonly`, `openid`, `userinfo.email` – a token that
escapes reads every file in the account's Drive and can edit any spreadsheet or document in it.
With `--files` it also makes files and renames or trashes the ones it made, and with `--scripts`
it can rewrite the Apps Script code of any spreadsheet it can edit. Handing the pair to another
person is the line, not moving them off this disk.

Where they move to differs by task. A Cowork task on the local VM mounts the folder from this
disk; one running in the cloud copies what it uses into a container, and its approval dialog
says so. If you would rather the pair never left the machine, that dialog is where to decline.

## Re-authorizing

```sh
./.venv/bin/python auth.py
```

Opens a browser consent, with Google offering the token's account first, and rewrites
`token.json`, keeping a `.bak`. A consent landing on a different Google account than the token
records leaves `token.json` alone and keeps that account beside it, so an accidental sign-in as the
wrong user cannot orphan the existing spreadsheets. Another account re-consents under its
`GAPI_ACCOUNT` prefix. Needed only when scopes change or the refresh token is revoked or, for an
*External* client in *Testing*, expired; a command that meets one names the consent to run. A
consent only ever adds: it asks again for every scope the token already holds, so `--scripts` or
`--files` need not be repeated, and a token holding the full `drive` scope of earlier versions keeps
it – delete `token.json` first to narrow one. A token from before the Drive scope keeps working for
everything but writing file chips. The old token stays behind in `token.json.bak`, and a new consent
need not revoke it, so delete that file once the new token works.
