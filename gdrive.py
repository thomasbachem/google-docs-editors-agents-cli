"""Copying and renaming a file, and moving one into the bin and back – Drive's part of both CLIs.

The Sheets and Docs APIs make a file but never copy, rename, trash or restore one, so these go
through the Drive API, on an opt-in scope (`auth.py --files`): `drive.file`, which writes only
to files these tools made, while the token's `drive.readonly` reads the rest. Measured with
exactly that token: a file made elsewhere copies into a folder made elsewhere, the copy counts
as the tools' own, and trashing the original is refused. A token holding the whole `drive`
scope reaches every file its account could change by hand.

Nothing here deletes for good, moves or shares, and every change is one command from undone.
`trash` moves a file into the bin, which keeps it for 30 days, and `untrash` brings it back
where it was. A folder takes everything in it along, which `trash` names before it sends.
`rename` returns the old name, so renaming back undoes it.
"""

import re
import shlex
import sys

# Imported before anything of Google's, since `gauth` hides the warnings those print on import.
from gauth import (RetryingRequest, ToolError, account, credentials, require_scope, send,
                   token_data)
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
WHOLE_SCOPE = "https://www.googleapis.com/auth/drive"
FOLDER = "application/vnd.google-apps.folder"
# Every call names it – without it a file on a shared drive is "File not found", measured.
SHARED = {"supportsAllDrives": True}
FIELDS = "id,name,mimeType,trashed,parents,driveId"
# How many of a folder's items `trash` names before it sends – the count covers the rest.
NAMED = 5

COMMANDS = ("copy", "rename", "trash", "untrash")
NEEDED = {"copy": 1, "rename": 1}


def api():
    """The Drive API, already retrying – refused with the fix while the token cannot write."""
    if WHOLE_SCOPE not in (token_data().get("scopes") or []):
        require_scope(FILE_SCOPE, "Drive file", how="--files")
    return build("drive", "v3", credentials=credentials(), requestBuilder=RetryingRequest)


def file_id(ref):
    """The id in a file's or folder's URL – a Sheets, Docs or Drive one – or `ref` as it is."""
    found = (re.search(r"/(?:d|folders)/([A-Za-z0-9_-]+)", ref)
             or re.search(r"[?&]id=([A-Za-z0-9_-]+)", ref))
    return found.group(1) if found else ref


def folder_name(svc, f):
    """The name of the folder `f` sits in, or None where that cannot be read.

    At a shared drive's top level that is the drive's own name: the folder there calls
    itself "Drive", measured, which says nothing about which drive it is.
    """
    parent = (f.get("parents") or [None])[0]
    try:
        if not parent:
            return None
        if parent == f.get("driveId"):
            return svc.drives().get(driveId=parent, fields="name").execute().get("name")
        return svc.files().get(fileId=parent, fields="name", **SHARED).execute().get("name")
    except Exception:
        return None     # a name is a courtesy, never worth failing a write that landed


def look(svc, ref):
    """The file `ref` names, with what trash() and untrash() decide on."""
    return svc.files().get(fileId=file_id(ref), fields=FIELDS, **SHARED).execute()


def sent(request, dry, f, verb):
    """send(), with the refusal a `drive.file` token meets turned into its reason."""
    try:
        return send(request, dry)
    except HttpError as err:
        if "has not granted the app" not in str(err):
            raise
        raise ToolError(f"{verb}: {f.get('name')!r} was not made by these tools, and this "
                        f"token's Drive access reaches only files they made – {verb} it in "
                        f"Drive itself") from None


def copy(ref, title, into=None, svc=None, dry=False):
    """Copy a file under `title`, returning the copy: id, name, webViewLink, folder.

    Into the folder `into` names, by id or URL, or else beside the original, which is
    where Drive puts a copy given no folder – measured. `folder` is that folder's name.
    """
    svc = svc or api()
    body = {"name": title, **({"parents": [file_id(into)]} if into else {})}
    made = send(svc.files().copy(fileId=file_id(ref), body=body,
                                 fields="id,name,webViewLink,parents,driveId", **SHARED), dry)
    return dict(made, folder=folder_name(svc, made))


def rename(ref, title, svc=None, dry=False):
    """Give a file or folder a new name: {file, old, already}.

    `old` is the name it had, for renaming back. A file already under `title` is left as
    it is, and nothing is sent.
    """
    if not title.strip():
        raise ToolError("rename: the new name is empty – a file needs one")
    svc = svc or api()
    f = look(svc, ref)
    done = {"file": f, "old": f.get("name"), "already": f.get("name") == title}
    if not done["already"]:
        sent(svc.files().update(fileId=f["id"], body={"name": title}, fields="id", **SHARED),
             dry, f, "rename")
    return done


def contents(svc, folder):
    """What a folder holds directly: (count, how many are folders, the first names, more?)."""
    found = svc.files().list(q=f"'{folder}' in parents and trashed=false", pageSize=1000,
                             fields="nextPageToken,files(name,mimeType)",
                             includeItemsFromAllDrives=True, **SHARED).execute()
    items = found.get("files", [])
    return (len(items), sum(i.get("mimeType") == FOLDER for i in items),
            [i.get("name", "") for i in items[:NAMED]], bool(found.get("nextPageToken")))


def described(inside):
    """A folder's contents() as words."""
    count, folders, names, more = inside
    if not count:
        return "nothing"
    shown = ", ".join(repr(n) for n in names) + (" and more" if count > len(names) else "")
    nested = f", {folders} of them folders with contents of their own" if folders else ""
    return f"{count}{' or more' if more else ''} item(s){nested}: {shown}"


def trash(ref, svc=None, dry=False):
    """Move a file or folder into the bin: {file, folder, contents, already}.

    A folder takes what it holds along – within about 5 seconds rather than at once,
    measured – so its contents are named on stderr before anything is sent, in a dry run
    too. `contents` is None for a file. One already in the bin is left as it is.
    """
    svc = svc or api()
    f = look(svc, ref)
    done = {"file": f, "folder": folder_name(svc, f), "contents": None,
            "already": bool(f.get("trashed"))}
    if done["already"]:
        return done
    if f.get("mimeType") == FOLDER:
        done["contents"] = contents(svc, f["id"])
        print(f"{f.get('name')!r} holds {described(done['contents'])} – "
              f"{'it would all go' if dry else 'all of it goes'} into the bin with it",
              file=sys.stderr)
    sent(svc.files().update(fileId=f["id"], body={"trashed": True}, fields="id", **SHARED),
         dry, f, "trash")
    return done


def untrash(ref, svc=None, dry=False):
    """Bring a file or folder back out of the bin: {file, folder, moved, already}.

    Refused while the folder it sits in is in the bin too: Drive would put it back at the
    drive's top level instead, measured – a move. Bringing that folder back brings back
    what went into the bin with it, and leaves what was trashed on its own before. A
    folder that cannot be read is no reason to refuse, so the file is then read again
    afterwards, and `moved` says whether Drive put it somewhere else.
    """
    svc = svc or api()
    f = look(svc, ref)
    done = {"file": f, "folder": None, "moved": False, "already": not f.get("trashed")}
    if done["already"]:
        return done
    parent = (f.get("parents") or [None])[0]
    if parent and parent != f.get("driveId"):
        try:
            above = svc.files().get(fileId=parent, fields="name,trashed", **SHARED).execute()
        except HttpError:
            above = {}
        if above.get("trashed"):
            raise ToolError(f"untrash: {f.get('name')!r} sits in {above.get('name')!r}, which "
                            f"is in the bin too – alone it would come back at the top of the "
                            f"drive instead, measured. Untrash {above.get('name')!r}, which "
                            f"brings back what went into the bin with it")
    sent(svc.files().update(fileId=f["id"], body={"trashed": False}, fields="id", **SHARED),
         dry, f, "untrash")
    try:
        now = look(svc, f["id"])
    except Exception:
        now = f         # the restore landed – an unreadable answer is no reason to fail it
    done["moved"] = (now.get("parents") or []) != (f.get("parents") or [])
    done["folder"] = folder_name(svc, now)
    return done


def run_command(cmd, ref, args, into, dry, tool):
    """The three commands' printing, for either CLI's dispatch."""
    if cmd == "copy":
        made = copy(ref, args[0], into=into, dry=dry)
        # The URL alone on stdout, so `url=$(gsheets copy …)` gets nothing else.
        print(made.get("webViewLink") or made.get("id"))
        where = f" into {made['folder']!r}" if made.get("folder") else ""
        print(f"copied{where} as {account() or 'unknown account'}", file=sys.stderr)
    elif cmd == "rename":
        done = rename(ref, args[0], dry=dry)
        if done["already"]:
            print(f"{done['old']!r} has that name already – nothing was sent")
            return
        print(f"renamed {done['old']!r} to {args[0]!r} – `{tool} rename {done['file'].get('id')} "
              f"{shlex.quote(done['old'] or '')}` puts the old name back")
    elif cmd == "trash":
        done = trash(ref, dry=dry)
        name, fid = repr(done["file"].get("name")), done["file"].get("id")
        if done["already"]:
            print(f"{name} is in the bin already – nothing was sent")
            return
        kind = "folder " if done["contents"] is not None else ""
        where = f" from {done['folder']!r}" if done["folder"] else ""
        print(f"trashed {kind}{name}{where} – the bin keeps it for 30 days, and "
              f"`{tool} untrash {fid}` brings it back")
    elif cmd == "untrash":
        done = untrash(ref, dry=dry)
        name = repr(done["file"].get("name"))
        if done["already"]:
            print(f"{name} is not in the bin – nothing was sent")
            return
        if done["moved"]:
            place = f"in {done['folder']!r}" if done["folder"] else "elsewhere"
            print(f"brought {name} back, but Drive put it {place}, not where it was – as it "
                  f"does when the file's folder is in the bin")
        else:
            print(f"brought {name} back" + (f" into {done['folder']!r}" if done["folder"] else ""))
