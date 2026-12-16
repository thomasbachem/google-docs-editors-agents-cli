#!/usr/bin/env python3
"""Drive gdrive.py's `copy`, `trash` and `untrash` against a fake Drive API, through both CLIs.

No network and no Google account: the token is a throwaway file, and the files live in a dict.
"""

import atexit
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRATCH = tempfile.mkdtemp(prefix="gapi-test-")
atexit.register(shutil.rmtree, SCRATCH, ignore_errors=True)
sys.path.insert(0, os.path.join(HERE, os.pardir))

import gauth  # noqa: E402
import httplib2  # noqa: E402
import gdocs  # noqa: E402
import gdrive  # noqa: E402
import gsheets  # noqa: E402
from googleapiclient.errors import HttpError  # noqa: E402

fails = []
calls = []
FILE = "https://www.googleapis.com/auth/drive.file"


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{('  ' + str(detail)) if detail else ''}")
    if not cond:
        fails.append(name)


def use_token(scopes):
    fd, path = tempfile.mkstemp(suffix=".json", dir=SCRATCH)
    with os.fdopen(fd, "w") as f:
        json.dump({"email": "tester@example.com", "email_source": "id_token", "scopes": scopes}, f)
    gauth.TOKEN = path


class Req:
    """Stands in for an HttpRequest – what --dry-run prints comes off it."""

    def __init__(self, run, body=None):
        self.run, self.uri, self.method = run, "https://fake/drive", "PATCH"
        self.body = json.dumps(body) if body is not None else None

    def execute(self, **kw):
        return self.run()


def refused(fid):
    return HttpError(httplib2.Response({"status": 403}), json.dumps({"error": {
        "message": f"The user has not granted the app 1 write access to the file {fid}."}})
        .encode())


class Files:
    def __init__(self, store):
        self.store = store

    def found(self, fid, shared):
        f = self.store[fid]
        if (f.get("driveId") and not shared) or f.get("hidden"):
            raise HttpError(httplib2.Response({"status": 404}), b'{"error": {"message": "nf"}}')
        return f

    def get(self, fileId, fields, supportsAllDrives=False):
        calls.append(("get", fileId, supportsAllDrives))
        return Req(lambda: dict(self.found(fileId, supportsAllDrives), id=fileId))

    def copy(self, fileId, body, fields, supportsAllDrives=False):
        calls.append(("copy", fileId, supportsAllDrives, body))

        def run():
            source = self.found(fileId, supportsAllDrives)
            made = {"name": body["name"], "parents": body.get("parents") or source["parents"],
                    "mimeType": source["mimeType"], "trashed": False,
                    "driveId": source.get("driveId")}
            self.store["COPY"] = made
            return dict(made, id="COPY", webViewLink="https://docs.google.com/x/d/COPY/edit")
        return Req(run, body)

    def update(self, fileId, body, fields, supportsAllDrives=False):
        calls.append(("update", fileId, supportsAllDrives, body))

        def run():
            f = self.found(fileId, supportsAllDrives)
            if f.get("foreign"):
                raise refused(fileId)
            if f.get("broken"):
                raise HttpError(httplib2.Response({"status": 500}),
                                b'{"error": {"message": "Backend Error"}}')
            # Out of a folder still in the bin, Drive puts a file at the top, measured.
            if body.get("trashed") is False and any(self.store.get(p, {}).get("trashed")
                                                    for p in f.get("parents", [])):
                f["parents"] = [f["driveId"]]
            f.update(body)
            return {"id": fileId}
        return Req(run, body)

    def list(self, q, **kw):
        calls.append(("list", q, kw.get("supportsAllDrives")))
        folder = q.split("'")[1]
        kids = [{"name": f["name"], "mimeType": f["mimeType"]} for f in self.store.values()
                if folder in f.get("parents", []) and not f.get("trashed")]
        return Req(lambda: {"files": kids})


class Drives:
    def get(self, driveId, fields):
        calls.append(("drives.get", driveId))
        return Req(lambda: {"name": "Immobilien"})


class Svc:
    def __init__(self, store):
        self.f = Files(store)

    def files(self):
        return self.f

    def drives(self):
        return Drives()


SHEET, FOLDER = "application/vnd.google-apps.spreadsheet", gdrive.FOLDER


def world():
    return {
        "ROOT": {"name": "Drive", "mimeType": FOLDER, "driveId": "ROOT", "trashed": False},
        "F1": {"name": "Ordner", "mimeType": FOLDER, "parents": ["ROOT"], "driveId": "ROOT",
               "trashed": False},
        "S1": {"name": "Vorlage", "mimeType": SHEET, "parents": ["F1"], "driveId": "ROOT",
               "trashed": False},
        "S2": {"name": "Zweite", "mimeType": SHEET, "parents": ["F1"], "driveId": "ROOT",
               "trashed": False},
        "SUB": {"name": "Unterordner", "mimeType": FOLDER, "parents": ["F1"], "driveId": "ROOT",
                "trashed": False},
        "TOP": {"name": "Oben", "mimeType": SHEET, "parents": ["ROOT"], "driveId": "ROOT",
                "trashed": False},
        "BIN": {"name": "Weg", "mimeType": SHEET, "parents": ["F1"], "driveId": "ROOT",
                "trashed": True},
        "GONE": {"name": "Alter Ordner", "mimeType": FOLDER, "parents": ["ROOT"],
                 "driveId": "ROOT", "trashed": True},
        "INGONE": {"name": "Darin", "mimeType": SHEET, "parents": ["GONE"], "driveId": "ROOT",
                   "trashed": True},
        "OTHER": {"name": "Fremd", "mimeType": SHEET, "parents": ["F1"], "driveId": "ROOT",
                  "trashed": False, "foreign": True},
        "HID": {"name": "Gesperrt", "mimeType": FOLDER, "parents": ["ROOT"], "driveId": "ROOT",
                "trashed": True, "hidden": True},
        "INHID": {"name": "Darunter", "mimeType": SHEET, "parents": ["HID"], "driveId": "ROOT",
                  "trashed": True},
        "BROKEN": {"name": "Kaputt", "mimeType": SHEET, "parents": ["F1"], "driveId": "ROOT",
                   "trashed": False, "broken": True},
    }


LAST_EXIT = None


def run(module, argv, store):
    global LAST_EXIT
    LAST_EXIT = None
    calls.clear()
    gdrive.api = lambda: Svc(store)
    out, err = io.StringIO(), io.StringIO()
    sys.argv = argv
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            module.main()
        except SystemExit as e:
            LAST_EXIT = e.code
    return out.getvalue(), err.getvalue()


def writes():
    return [c for c in calls if c[0] in ("copy", "update")]


print("=== gdrive.py: copy, trash and untrash (fake API) ===")
use_token(["https://www.googleapis.com/auth/drive.readonly", FILE])

ids = {"https://docs.google.com/spreadsheets/d/AbC_1-x/edit#gid=0": "AbC_1-x",
       "https://docs.google.com/document/d/DoC9/edit": "DoC9",
       "https://drive.google.com/file/d/FiLe/view": "FiLe",
       "https://drive.google.com/drive/u/0/folders/FoLd": "FoLd",
       "https://drive.google.com/open?id=OpEn": "OpEn",
       "BareId_42": "BareId_42"}
check("a Sheets, Docs or Drive URL gives its id, a bare id stays as it is",
      all(gdrive.file_id(k) == v for k, v in ids.items()),
      {k: gdrive.file_id(k) for k, v in ids.items() if gdrive.file_id(k) != v})

real_build, real_api, real_credentials = gdrive.build, gdrive.api, gdrive.credentials
gdrive.build, gdrive.credentials = (lambda *a, **kw: "built"), (lambda: None)
use_token(["https://www.googleapis.com/auth/drive.readonly"])
try:
    real_api()
    said = ""
except gauth.ToolError as err:
    said = str(err)
check("a token that cannot write to Drive is refused with the fix, before any call",
      "auth.py" in said and said.split("  once")[0].endswith("--files"), said[:80])
use_token([FILE])
check("drive.file is enough to start", real_api() == "built")
use_token(["https://www.googleapis.com/auth/drive"])
check("and so is the whole drive scope", real_api() == "built")
gdrive.build, gdrive.credentials = real_build, real_credentials
use_token(["https://www.googleapis.com/auth/drive.readonly", FILE])

store = world()
out, err = run(gsheets, ["gsheets", "copy", "S1", "Neu",
                         "--into=https://drive.google.com/drive/folders/SUB"], store)
copied = writes()[0]
check("copy names the folder --into= gives, its URL read down to the id",
      copied[3] == {"name": "Neu", "parents": ["SUB"]}, str(copied[3]))
check("and prints the copy's URL alone on stdout",
      out.strip() == "https://docs.google.com/x/d/COPY/edit", repr(out))
check("naming the folder it went into on stderr", "into 'Unterordner'" in err, repr(err))
check("every call reaches shared drives, or a file there is not found",
      all(c[2] for c in calls if c[0] in ("get", "copy", "update", "list")), str(calls))

store = world()
_, err = run(gsheets, ["gsheets", "copy", "S1", "Neu"], store)
check("without --into= the copy goes beside the original, as Drive places it",
      "parents" not in writes()[0][3] and store["COPY"]["parents"] == ["F1"]
      and "into 'Ordner'" in err, repr(err))

store = world()
run(gsheets, ["gsheets", "copy", "S1"], store)
check("copy without a title is refused before any call",
      "expected 1 argument" in str(LAST_EXIT) and not calls, str(LAST_EXIT)[:60])
run(gsheets, ["gsheets", "copy", "S1", "Neu", "--into="], store)
check("an empty --into= is refused, not taken as no folder",
      "--into= is empty" in str(LAST_EXIT) and not calls, str(LAST_EXIT)[:60])
run(gsheets, ["gsheets", "trash", "S1", "--into=F1"], store)
check("--into= on another command is refused", "applies to `copy`" in str(LAST_EXIT)
      and not calls, str(LAST_EXIT)[:60])


class NoNames(Svc):
    def drives(self):
        raise RuntimeError("no")


store = world()
made = gdrive.copy("S1", "Neu", into="ROOT", svc=NoNames(store))
check("a folder name that cannot be read never fails a copy that landed",
      made["id"] == "COPY" and made["folder"] is None, str(made))

store = world()
out, err = run(gsheets, ["gsheets", "trash", "S2"], store)
check("trash moves a file into the bin", store["S2"]["trashed"] is True and
      writes()[0][3] == {"trashed": True}, str(writes()))
check("and says where from, how long the bin keeps it and how to bring it back",
      "trashed 'Zweite' from 'Ordner'" in out and "30 days" in out
      and "gsheets untrash S2" in out, out.strip())

store = world()
out, err = run(gsheets, ["gsheets", "trash", "F1"], store)
check("a folder names what it holds before anything is sent – count, nested folders, names",
      "5 item(s), 1 of them folders" in err and "'Vorlage'" in err and " and more" not in err,
      repr(err))
check("what is in the bin already is not counted", "'Weg'" not in err, repr(err))
check("a longer folder says there is more than it names, and a second page that there is more "
      "than it counted", gdrive.described((7, 0, list("abcde"), False)).endswith("'e' and more")
      and gdrive.described((1000, 0, list("abcde"), True)).startswith("1000 or more item(s)"),
      gdrive.described((1000, 0, list("abcde"), True)))
check("an empty folder says so", gdrive.described((0, 0, [], False)) == "nothing")
check("then goes into the bin with it", store["F1"]["trashed"] is True
      and out.startswith("trashed folder 'Ordner'"), out.strip())

store = world()
out, err = run(gsheets, ["gsheets", "trash", "--dry-run", "F1"], store)
check("a dry run names the folder's contents too, and sends nothing",
      "it would all go into the bin" in err and not store["F1"]["trashed"]
      and '"trashed": true' in out, repr(err))

store = world()
out, _ = run(gsheets, ["gsheets", "trash", "BIN"], store)
check("a file already in the bin is left as it is", not writes()
      and "in the bin already" in out, out.strip())

store = world()
out, _ = run(gsheets, ["gsheets", "trash", "TOP"], store)
check("at a shared drive's top level the drive is named, not the folder calling itself Drive",
      "from 'Immobilien'" in out, out.strip())

store = world()
run(gsheets, ["gsheets", "trash", "OTHER"], store)
check("a file this token may not write is refused with the reason, not Google's 403 alone",
      "'Fremd' was not made by these tools" in str(LAST_EXIT), str(LAST_EXIT)[:90])

store = world()
out, _ = run(gsheets, ["gsheets", "untrash", "BIN"], store)
check("untrash brings a file back where it was", store["BIN"]["trashed"] is False
      and "brought 'Weg' back into 'Ordner'" in out, out.strip())

store = world()
out, _ = run(gsheets, ["gsheets", "untrash", "S1"], store)
check("a file not in the bin is left as it is", not writes()
      and "is not in the bin" in out, out.strip())

store = world()
run(gsheets, ["gsheets", "untrash", "INGONE"], store)
check("untrash refuses while the file's folder is in the bin too, naming that folder",
      "'Alter Ordner', which is in the bin too" in str(LAST_EXIT) and not writes()
      and store["INGONE"]["trashed"], str(LAST_EXIT)[:90])

store = world()
out, _ = run(gsheets, ["gsheets", "untrash", "INHID"], store)
check("a folder that cannot be read is no reason to refuse – and where Drive moved the file, "
      "the line says so rather than naming its old folder",
      not store["INHID"]["trashed"] and "Drive put it in 'Immobilien', not where it was" in out,
      out.strip())

store = world()
run(gsheets, ["gsheets", "trash", "BROKEN"], store)
check("any other refusal keeps Google's own message", LAST_EXIT == "HTTP 500: Backend Error",
      str(LAST_EXIT))

store = world()
out, _ = run(gsheets, ["gsheets", "copy", "--dry-run", "S1", "Neu"], store)
check("a dry-run copy prints the request and makes nothing",
      '"name": "Neu"' in out and "COPY" not in store, out[:80])

store = world()
out, _ = run(gsheets, ["gsheets", "rename", "S1", "Vorlage [2026-12-16]"], store)
check("rename gives a file its new name", store["S1"]["name"] == "Vorlage [2026-12-16]"
      and writes()[0][3] == {"name": "Vorlage [2026-12-16]"}, str(writes()))
check("and prints the old one with the command that puts it back, quoted for the shell",
      "renamed 'Vorlage' to 'Vorlage [2026-12-16]'" in out
      and "`gsheets rename S1 Vorlage` puts the old name back" in out, out.strip())
store["S2"]["name"] = "Haus 1 [alt]"
out, _ = run(gsheets, ["gsheets", "rename", "S2", "Haus 1"], store)
check("an old name holding spaces or brackets is quoted in that command",
      "`gsheets rename S2 'Haus 1 [alt]'`" in out, out.strip())
out, _ = run(gsheets, ["gsheets", "rename", "S2", "Haus 1"], store)
check("a file already under the name is left as it is", not writes()
      and "has that name already" in out, out.strip())
run(gsheets, ["gsheets", "rename", "S2", "  "], store)
check("an empty name is refused before any call", "empty" in str(LAST_EXIT) and not calls,
      str(LAST_EXIT)[:60])
run(gsheets, ["gsheets", "rename", "S2"], store)
check("and so is no name at all", "expected 1 argument" in str(LAST_EXIT) and not calls,
      str(LAST_EXIT)[:60])
run(gsheets, ["gsheets", "rename", "OTHER", "Neu"], store)
check("a file this token may not write is refused with the reason for rename too",
      "rename: 'Fremd' was not made by these tools" in str(LAST_EXIT), str(LAST_EXIT)[:80])
store = world()
out, _ = run(gdocs, ["gdocs", "rename", "--dry-run", "S1", "Neu"], store)
check("gdocs renames too, and a dry run sends nothing",
      '"name": "Neu"' in out and store["S1"]["name"] == "Vorlage", out[:60])

store = world()
out, _ = run(gdocs, ["gdocs", "trash", "https://docs.google.com/document/d/S2/edit"], store)
check("gdocs has the same commands, naming itself in the hint",
      store["S2"]["trashed"] and "gdocs untrash S2" in out, out.strip())
run(gdocs, ["gdocs", "--tab=t.1", "trash", "S2"], store)
check("and refuses --tab= on them", "does not apply to `trash`" in str(LAST_EXIT),
      str(LAST_EXIT)[:60])
_, err = run(gdocs, ["gdocs", "copy", "S1", "Neu", "--into=F1"], store)
check("gdocs copies with --into= as gsheets does", writes()[0][3]["parents"] == ["F1"], str(err))

print(f"\nFAILURES: {', '.join(fails) or 'none'}")
sys.exit(1 if fails else 0)
