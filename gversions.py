"""Version history, the part gsheets and gdocs share.

Two editor features that the official APIs do not reach (REFERENCE.md, "Version
history"):

  • Listing the version history, names included, reads the editor's own
    `revisions/tiles` endpoint with the CLI's OAuth token. No browser, so it
    runs wherever the token does.
  • Naming a version has no API at all. The editor names one from the browser's
    signed-in session, so this borrows that session's cookies (gchrome.py,
    macOS + Chrome only) to reach `createnamedrevision` and its siblings.

Both endpoints are undocumented: there is no contract, and a changed response
ends in a plain refusal here rather than a traceback. Reads stay on OAuth
because the cookie session cannot read the tiles without a page token anyway
(measured). Each CLI passes its own file kind; everything else is the same.
"""

import json
import re
import sys
from datetime import datetime, timezone
from urllib.parse import urlsplit

import gauth
from gauth import DryRun, ToolError, credentials

# The editor answers on docs.google.com, Sheets and Docs under different paths.
SHEETS = "spreadsheets"
DOCS = "document"

# What the tiles read asks for, measured off the scratch surfaces (REFERENCE.md).
# A large batch size returns the whole history in one call; the rest are the
# editor's own defaults.
TILES_PARAMS = {"start": 1, "revisionBatchSize": 1500,
                "showDetailedRevisions": "false", "loadType": 0}

# Every real editor reply opens with this anti-JSON-hijacking prefix.
GUARD = ")]}'"

# The session token the write endpoints require, carried inline in the edit page.
TOKEN_RE = re.compile(r'"info_params":\{"token":"([^"]+)"')

# Google's help caps the named versions a file keeps. At the cap a Sheet answers another create
# with a bare 403 and an HTML error page that names no cause (measured). A Document's refusal at
# 40 is unmeasured, since the scratch document's history is too short to reach it.
CAPS = {SHEETS: 15, DOCS: 40}
# Why a name is worth keeping, from Google's help too – said wherever clearing one comes up.
KEPT = "only a named version is safe from being merged away"


def base(kind, file_id):
    """The editor URL a file's version endpoints hang off."""
    return f"https://docs.google.com/{kind}/d/{file_id}"


def oauth_session():
    """A requests session carrying the CLI's OAuth token – for the read."""
    from google.auth.transport.requests import AuthorizedSession
    return AuthorizedSession(credentials())


def _editor_json(resp, what):
    """The parsed body of an editor reply, or a refusal naming what broke.

    The endpoints are undocumented, so a login wall or a changed shape arrives
    as HTML or a bare status – surfaced here as a message, not a stack trace.
    """
    body = resp.text
    if resp.status_code in (401, 403):
        # Not the endpoint changing – the token was refused. A Docs tiles read needs
        # both documents and spreadsheets scopes (measured), and the account has to
        # be able to open the file.
        raise ToolError(
            f"{what}: the editor refused the token (HTTP {resp.status_code}). Check that this "
            f"account can open the file, and that the token carries the scope the read needs.")
    if resp.status_code != 200 or not body.startswith(GUARD):
        raise ToolError(
            f"{what}: the editor's version endpoint answered HTTP {resp.status_code}, not the "
            f"JSON it used to. This endpoint is undocumented and can change without notice.")
    try:
        return json.loads(body[len(GUARD):].lstrip())
    except ValueError as err:
        # The guard prefix with a body that no longer parses – the same "it changed"
        # case, caught so it reads as a refusal rather than a traceback.
        raise _changed(what) from err


def _changed(what):
    """The refusal for a reply that parses but no longer has the shape it was measured with."""
    return ToolError(
        f"{what}: the editor's version endpoint returned something other than the JSON it used "
        f"to. This endpoint is undocumented and can change without notice.")


class History(list):
    """The version rows, oldest first, and the revision the editor's reply began at.

    The reply carries `firstRev`. On a long history it was measured to start well
    after revision 1, and at a different revision from one read to the next, so
    `first_rev` above 1 means older versions were left out of this read.
    """
    first_rev = 1


def when(millis):
    """An endMillis epoch timestamp as a UTC `YYYY-MM-DD HH:MM`, or '' if absent."""
    if not millis:
        return ""
    return datetime.fromtimestamp(int(millis) / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")


def listing(session, kind, file_id):
    """Every version the editor keeps, oldest first.

    Each entry is {rev, millis, when, name, current}: the Drive revision id, its
    time, and the name when one is set. The last entry is the current version.
    Returned as a History, whose `first_rev` says where the reply began.
    """
    resp = session.get(f"{base(kind, file_id)}/revisions/tiles",
                       params={"id": file_id, **TILES_PARAMS}, timeout=60)
    data = _editor_json(resp, "versions")
    tiles = (data.get("tileInfo") or []) if isinstance(data, dict) else None
    # Revision ids and times were whole numbers in every reply measured. Anything else
    # is a changed reply – refused, since a string id would sort "9" after "10" and a
    # bare name-version would then name an old revision as the current one.
    if not isinstance(tiles, list) or not all(
            isinstance(t, dict) and _whole(t.get("end"), absent=True)
            and _whole(t.get("endMillis"), absent=True) for t in tiles):
        raise _changed("versions")
    rows = History({"rev": t["end"], "millis": t.get("endMillis"), "when": when(t.get("endMillis")),
                    "name": t.get("name") or "", "current": False}
                   for t in tiles if t.get("end") is not None)
    # The current version is the highest revision id, not a position in the reply –
    # the editor's order is not a contract, the revision ids are. Sorting by it is
    # what lets rows[-1] and a bare name-version mean "the current version" safely.
    rows.sort(key=lambda r: r["rev"])
    if rows:
        rows[-1]["current"] = True
    if _whole(data.get("firstRev")):
        rows.first_rev = data["firstRev"]
    return rows


def _whole(value, absent=False):
    """Whether `value` is a whole number – or missing, where `absent` allows that."""
    if value is None:
        return absent
    return isinstance(value, int) and not isinstance(value, bool)


def _target(rows, rev):
    """The revision a name command acts on: the current one, or the named rev.

    A `rev` the history does not list is refused, since naming it would answer
    200 against nothing.
    """
    if rev is not None and not str(rev).strip():
        # An unset shell variable arrives as `--rev=` – a guess at the current version
        # would act on a revision nobody named.
        raise ToolError("--rev= is empty – drop it for the current version, or pass an id "
                        "from `versions`")
    if not rows:
        raise ToolError("this file has no version history yet")
    if rev is None:
        return rows[-1]
    found = next((r for r in rows if str(r["rev"]) == str(rev)), None)
    if found is None:
        raise ToolError(f"no version {rev} in this file's history – `versions` lists the ids")
    return found


def _who():
    """The editor's account to act as: the token's, among the accounts signed in to the profile.

    Without it the editor took the profile's first account, and a token of another account
    signed in beside it got HTTP 400 from the naming write, measured – the edit page itself
    had answered as the account that could open the file.
    """
    email = str(gauth.token_data().get("email") or "").strip()
    return {"authuser": email} if email else {}


def _page_token(session, kind, file_id):
    """The edit page's session token the write endpoints require.

    A refusal says which way the page failed, since the two call for different
    fixes: a session Google did not accept lands on its sign-in page, while an
    editor page without the token is the page itself having changed, or no access.
    """
    from gchrome import profile
    resp = session.get(f"{base(kind, file_id)}/edit", params=_who(), timeout=60)
    found = TOKEN_RE.search(resp.text or "")
    if resp.status_code == 200 and found:
        return found.group(1)
    if urlsplit(resp.url).netloc == "accounts.google.com":
        raise ToolError(
            f"Google answered with its sign-in page rather than the editor, so the session "
            f"borrowed from Chrome's '{profile()}' profile did not authenticate. Check that the "
            f"profile is signed in to an account that can edit the file, then retry.")
    raise ToolError(
        f"the edit page answered HTTP {resp.status_code} without the session token naming needs. "
        f"Check that Chrome's '{profile()}' profile can edit the file – if it can, the editor's "
        f"page has changed, which it can without notice.")


def _write(session, kind, file_id, op, token, **fields):
    """One naming request, as a multipart form exactly as the editor sends it."""
    resp = session.post(f"{base(kind, file_id)}/{op}",
                        params={"token": token, "includes_info_params": "true", **_who()},
                        files={k: (None, v) for k, v in fields.items()}, timeout=60)
    if resp.status_code == 403:
        # The cap's own refusal is a bare 403 (measured), and a second run naming at the same
        # time, or a name in history the read left out, can reach it past set_name()'s check.
        from gchrome import profile
        raise ToolError(
            f"{op} answered HTTP 403 – the version name was not changed. Google answers so at "
            f"its cap on named versions, which another run naming at the same time can reach, "
            f"or the account in Chrome's '{profile()}' profile may not be allowed to edit "
            f"this file.")
    if resp.status_code != 200 or not (resp.text or "").startswith(GUARD):
        raise ToolError(f"{op} answered HTTP {resp.status_code} – the version name was not changed")


def set_name(kind, file_id, label, rev=None, dry=False):
    """Name the current version (or `rev`), or clear the name of the version `rev` names.

    Reads the history over OAuth to choose create, rename or delete, then writes
    over Chrome's session – the only route the editor's naming has. Returns
    (verb, row, used): verb is named, renamed, removed, unchanged or nothing, row
    carries the label it replaced as `previous`, and used counts the named versions
    the file holds afterwards, against CAPS[kind]. In a dry run it resolves the same
    way, prints what it would send and sends nothing. A new name past Google's cap
    is refused before anything is sent, dry run included.
    """
    if not label and rev is None:
        # An unset shell variable arrives as "" too, and right after a checkpoint the
        # current version is the one carrying it – so clearing has to say which version.
        raise ToolError("an empty label clears a name only with --rev=<id> naming the version – "
                        "`versions` lists them – so a missing label never clears the current one")
    import gchrome
    gchrome.require_supported()
    rows = listing(oauth_session(), kind, file_id)
    row = _target(rows, rev)
    had_name = bool(row["name"])
    if not label:
        op, verb = ("deletenamedrevision", "removed") if had_name else (None, "nothing")
    elif label == row["name"]:
        op, verb = None, "unchanged"   # a rerun script's checkpoint – no write to make
    else:
        op, verb = ("renamenamedrevision", "renamed") if had_name else ("createnamedrevision", "named")

    named = sum(1 for r in rows if r["name"])
    if op == "createnamedrevision" and named >= CAPS[kind]:
        # The editor's own refusal is a bare 403 that names no cause, so the cap is named
        # here instead. Renaming and clearing add no name and stay open.
        raise ToolError(
            f"this {_noun(kind)} already has {named} named versions, the most Google allows, so "
            f"the editor would refuse another. Clearing one makes room, but {KEPT}, so ask "
            f"whoever set a name before clearing it – `versions` lists them, and "
            f"`name-version --rev=<id> \"\"` clears one.")

    if dry:
        preview = None if op is None else {"op": op, "rev": row["rev"],
                                           **({"name": label} if label else {})}
        print(json.dumps({"dry-run": True, "would": preview}, ensure_ascii=False, indent=1))
        raise DryRun()
    if op is None:
        return verb, dict(row, previous=""), named

    cookies = gchrome.session()
    token = _page_token(cookies, kind, file_id)
    fields = {"id": file_id, "rev": str(row["rev"])}
    _write(cookies, kind, file_id, op, token, **(fields if not label else {**fields, "name": label}))
    row = dict(row, name=label, previous=row["name"])
    used = named + {"named": 1, "removed": -1}.get(verb, 0)
    return verb, row, used


def outcome(kind, verb, row, used):
    """What a name command reports: a line for stdout, and a warning for stderr or None.

    Every line carries the names in use against the cap, so an agent spending
    one per edit sees the end coming, and a label cleared or renamed away is
    quoted, so `--rev=<id> "<label>"` can put it back. The warning comes once,
    with the name that reaches the cap – the next would be refused.
    """
    cap = CAPS[kind]
    previous = row.get("previous", "")
    if verb == "nothing":
        head = f"version {row['rev']} has no name – nothing to remove"
    elif verb == "unchanged":
        head = f"version {row['rev']} is already named {row['name']!r} – nothing to change"
    elif verb == "removed":
        head = f"removed the name {previous!r} from version {row['rev']}"
    elif verb == "renamed":
        head = f"renamed version {row['rev']} from {previous!r} to {row['name']!r}"
    else:
        head = f"{verb} version {row['rev']} {row['name']!r}"
    warning = None
    if verb == "named" and used >= cap:
        warning = (f"WARNING: that was the last of the {cap} names Google allows on a "
                   f"{_noun(kind)}, so the next is refused until one is cleared – and {KEPT}, "
                   f"so ask whoever set a name before clearing it.")
    return f"{head} ({used} of {cap} names used)", warning


def _noun(kind):
    """What a file of this kind is called in a message."""
    return "spreadsheet" if kind == SHEETS else "document"


def listing_lines(rows):
    """The version history as the CLI prints it, newest first, the current one marked."""
    if not rows:
        return ["no version history"]
    lines = []
    for row in reversed(rows):
        marks = "  ".join(filter(None, [
            f"rev={row['rev']}",
            row["when"] + " UTC" if row["when"] else "",
            "current" if row["current"] else ""]))
        name = f"  {row['name']!r}" if row["name"] else "  (unnamed)"
        lines.append(f"{marks}{name}")
    note = partial_note(rows)
    return lines + [note] if note else lines


def partial_note(rows):
    """The line saying a read returned only part of the history, or None when it was whole."""
    first = getattr(rows, "first_rev", 1)
    if first <= 1:
        return None
    return (f"(the editor sent the history from rev {first} on – it loads a long history in "
            f"part, so older versions and their names are left out)")


def print_versions(rows, as_json):
    """Print the history as `versions` does: lines for a reader, or JSON for a script.

    JSON keeps stdout to the rows alone, so the note on a partial history goes to
    stderr there – a script still learns its listing stops short.
    """
    if not as_json:
        print("\n".join(listing_lines(rows)))
        return
    print(json.dumps(rows, ensure_ascii=False))
    note = partial_note(rows)
    if note:
        print(note, file=sys.stderr)
